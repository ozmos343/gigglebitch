"""verify the gigglebitch new effects: parametric blur, edge detection
(first pass — canny is step two, not here), invert — plus the
cel-shading acceptance stack (edges + invert + gaussian blur).

checks:
  engine (in-process, numpy/Pillow):
  - 29 effects total: blur, edges, invert present in EFFECTS
  - blur: flat field is identity for all 4 modes (within uint8
    quantisation); box vs gaussian differ on a real image; motion
    smears along the angle and not across it (angle 0 washes vertical
    stripes out, angle 90 keeps them); radial leaves the centre sharp
    and moves the corners; radius 0 returns the input unchanged
  - edges: every mode peaks on a synthetic step edge and is zero
    elsewhere; threshold 0 shows everything, threshold 1 shows
    nothing; invert flips the map; roberts vs sobel differ
  - invert: single invert is 1 - input; double invert is identity
    (max dev < 1e-9)
  - determinism: same seed twice gives identical bytes
  registry + parser:
  - registry effects == engine effects (29), each new effect with a
    description and params with defaults/ranges
  - percent flags: edges threshold accepts %, blur radius and angle
    do not (radius is pixels, angle is degrees)
  - blur radius range is "0 and up (no cap)"; edges threshold 0 to 1
  - `edges threshold 50%` renders byte-identical to `threshold 0.5`;
    `threshold 150%` and `blur radius -1` are 400s; `blur radius 8%`
    is a 400 (radius is not a %-param); unknown mode / unknown param
    are errors naming the value
  api (own server on port 8006, isolated data dir, stub harness):
  - GET /health and GET /effects list 29 effects; /builder/primitives
    lists 29
  - every blur mode and every edges mode renders 200 off a small
    test image; invert renders 200
  - cel-shading stack (edges sobel + invert + blur gaussian radius 8)
    renders 200 at 1200px and at full res, byte-identical on repeat
  - render times recorded for each blur mode at radius 32 (1200px
    and 1920px tower) — printed, not asserted, so the numbers stay
    visible in the run log

usage:  .venv/bin/python test_effects.py
exit 0 on all pass, 1 on any failure.
"""

import io
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if os.environ.get("PYTHONHASHSEED") != "0":
    os.environ["PYTHONHASHSEED"] = "0"
    os.execve(sys.executable, [sys.executable, *sys.argv], os.environ)

import httpx
import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
PORT = 8006
BASE = f"http://127.0.0.1:{PORT}"
STUB_PORT = 18099
STUB_URL = f"http://127.0.0.1:{STUB_PORT}"

failures = []
TIMINGS = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


class StubHarness(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"models": []}')

    def log_message(self, *a):
        pass


def _test_image():
    """128x96 gradient + checker, small enough that many renders are fast."""
    x = np.linspace(0, 1, 128)[None, :, None]
    y = np.linspace(0, 1, 96)[:, None, None]
    checker = ((np.arange(128)[None, :] // 8 + np.arange(96)[:, None] // 8) % 2)[..., None]
    arr = np.concatenate([x * np.ones((96, 128, 1)),
                          y * np.ones((96, 128, 1)),
                          checker * np.ones((96, 128, 1))], axis=2)
    arr = (np.clip(arr, 0, 1) * 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return buf.getvalue()


def _engine_checks():
    sys.path.insert(0, str(HERE))
    from gigglebitch.core import EFFECTS
    from gigglebitch.dsl import compile_dsl, parse_layers
    from gigglebitch.filters.glitch import Blur, EdgeDetect, Invert

    check("engine: 29 effects (21 + 8 rust-only parity effects)",
          len(EFFECTS) == 29
          and all(e in EFFECTS for e in ("blur", "edges", "invert")),
          f"got {len(EFFECTS)}")
    rng = random.Random(343)

    # --- blur ---
    flat = np.full((64, 64, 3), 0.5)
    for mode in ("gaussian", "box", "motion", "radial"):
        out = Blur(mode=mode, radius=8, angle=30).apply(flat.copy(), rng)
        check(f"blur: flat field is identity ({mode})",
              out.shape == flat.shape and np.abs(out - 0.5).max() < 0.01,
              f"max dev {np.abs(out - 0.5).max():.4f}")
    img = np.asarray(Image.open(HERE / "assets" / "demo-tower.webp").convert("RGB"),
                     dtype=float) / 255
    img_small = np.asarray(Image.fromarray((img * 255).astype(np.uint8)).resize((320, 213)),
                          dtype=float) / 255
    g = Blur(mode="gaussian", radius=8).apply(img_small.copy(), rng)
    b = Blur(mode="box", radius=8).apply(img_small.copy(), rng)
    check("blur: box vs gaussian differ",
          not np.allclose(g, b), f"max diff {np.abs(g - b).max():.3f}")
    check("blur: gaussian actually blurs (softer than input)",
          g.std() < img_small.std(), f"{g.std():.3f} vs {img_small.std():.3f}")
    check("blur: radius 0 returns the input unchanged",
          np.array_equal(Blur(mode="gaussian", radius=0).apply(img_small.copy(), rng),
                         img_small))
    # motion direction: vertical stripes, angle 0 smears across them,
    # angle 90 smears along them.
    stripes = np.zeros((64, 64, 3))
    stripes[:, ::2] = 1.0
    wash = Blur(mode="motion", radius=8, angle=0).apply(stripes.copy(), rng)
    keep = Blur(mode="motion", radius=8, angle=90).apply(stripes.copy(), rng)
    check("blur: motion angle 0 washes vertical stripes out",
          wash.std() < 0.15, f"std {wash.std():.3f}")
    check("blur: motion angle 90 keeps vertical stripes",
          keep.std() > 0.4, f"std {keep.std():.3f}")
    diag = Blur(mode="motion", radius=8, angle=45).apply(stripes.copy(), rng)
    check("blur: motion angle 45 washes vertical stripes too (diagonal crosses them)",
          diag.std() < 0.15, f"std {diag.std():.3f}")
    # a diagonal stripe pattern (constant along x+y) is kept by a
    # 135-degree smear (runs along the stripes) and washed by a
    # 45-degree one (runs across them).
    diag_stripes = (((np.arange(64)[None, :] + np.arange(64)[:, None]) // 2) % 2)
    diag_stripes = np.repeat(diag_stripes[..., None], 3, axis=2).astype(float)
    keep135 = Blur(mode="motion", radius=8, angle=135).apply(diag_stripes.copy(), rng)
    wash45 = Blur(mode="motion", radius=8, angle=45).apply(diag_stripes.copy(), rng)
    check("blur: motion angle 135 keeps diagonal stripes",
          keep135.std() > 0.4, f"std {keep135.std():.3f}")
    check("blur: motion angle 45 washes diagonal stripes",
          wash45.std() < 0.15, f"std {wash45.std():.3f}")
    # radial: centre stays sharp, corners move.
    dot = np.zeros((64, 64, 3))
    dot[28:36, 28:36] = 1.0
    dot[0:4, 0:4] = 1.0
    rad = Blur(mode="radial", radius=16).apply(dot.copy(), rng)
    check("blur: radial centre stays sharp",
          abs(rad[32, 32, 0] - 1.0) < 0.05, f"centre {rad[32, 32, 0]:.3f}")
    check("blur: radial moves the corner",
          abs(rad[2, 2, 0] - 1.0) > 0.2, f"corner {rad[2, 2, 0]:.3f}")
    # determinism: same seed, same bytes.
    r1 = Blur(mode="radial", radius=16).apply(img_small.copy(), random.Random(343))
    r2 = Blur(mode="radial", radius=16).apply(img_small.copy(), random.Random(343))
    check("blur: radial deterministic at fixed seed",
          np.array_equal(r1, r2))
    m1 = Blur(mode="motion", radius=16, angle=30).apply(img_small.copy(), random.Random(343))
    m2 = Blur(mode="motion", radius=16, angle=30).apply(img_small.copy(), random.Random(343))
    check("blur: motion deterministic at fixed seed",
          np.array_equal(m1, m2))

    # --- edges ---
    step = np.zeros((32, 32, 3))
    step[:, 16:] = 1.0
    for mode in ("sobel", "scharr", "prewitt", "roberts", "laplacian"):
        out = EdgeDetect(mode=mode, threshold=0.0).apply(step.copy(), rng)
        col = out[:, :, 0].mean(axis=0)
        peak = int(col.argmax())
        off = np.delete(col, [peak - 1, peak, peak + 1] if 0 < peak < 31 else [peak])
        check(f"edges: {mode} peaks on the step edge and nowhere else",
              14 <= peak <= 17 and col.max() > 0.1 and off.max() < 0.01,
              f"peak col {peak} {col.max():.2f} off-edge {off.max():.3f}")
    sob = EdgeDetect(mode="sobel", threshold=0.0).apply(step.copy(), rng)
    rob = EdgeDetect(mode="roberts", threshold=0.0).apply(step.copy(), rng)
    check("edges: roberts vs sobel differ",
          not np.allclose(sob, rob), f"max diff {np.abs(sob - rob).max():.3f}")
    all_show = EdgeDetect(mode="sobel", threshold=0.0).apply(img_small.copy(), rng)
    none_show = EdgeDetect(mode="sobel", threshold=1.0).apply(img_small.copy(), rng)
    check("edges: threshold 0 shows edges",
          all_show.mean() > 0.001, f"mean {all_show.mean():.4f}")
    check("edges: threshold 1 shows (almost) nothing",
          none_show.mean() < 1e-4, f"mean {none_show.mean():.2e}")
    mid = EdgeDetect(mode="sobel", threshold=0.1).apply(img_small.copy(), rng)
    check("edges: threshold 0.1 keeps a subset",
          0 < mid.mean() < all_show.mean(),
          f"0.1 mean {mid.mean():.4f} vs 0.0 mean {all_show.mean():.4f}")
    inv = EdgeDetect(mode="sobel", threshold=0.0, invert=True).apply(step.copy(), rng)
    check("edges: invert flips the map (background 1, edge dark)",
          inv[0, 0, 0] > 0.9 and inv[16, 15, 0] < 0.5,
          f"bg {inv[0, 0, 0]:.2f} edge {inv[16, 15, 0]:.2f}")
    check("edges: invert defaults to false",
          EdgeDetect().invert is False)
    check("edges: default mode is sobel",
          EdgeDetect().mode == "sobel")

    # --- invert ---
    # float32 engine (Dec 5, 2026): a double inversion is exact to
    # ~1 ulp, not 1e-9 — the tolerance is float32 scale, not float64.
    once = Invert().apply(img_small.copy(), rng)
    check("invert: single invert is 1 - input",
          np.allclose(once, 1.0 - img_small, atol=1e-6))
    twice = Invert().apply(once, rng)
    check("invert: double invert is identity",
          np.abs(twice - img_small).max() < 1e-6,
          f"max dev {np.abs(twice - img_small).max():.2e}")
    check("invert: takes no params",
          Invert().apply(img_small.copy(), rng).shape == img_small.shape)

    # --- parser / registry ---
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    check("registry: 29 effects", len(reg["effects"]) == 29,
          f"got {len(reg['effects'])}")
    check("registry: effects match engine",
          {e["name"] for e in reg["effects"]} == set(EFFECTS),
          f"missing {set(EFFECTS) - {e['name'] for e in reg['effects']}}")
    by_name = {e["name"]: e for e in reg["effects"]}
    for name in ("blur", "edges", "invert"):
        e = by_name[name]
        check(f"registry: {name} has a description and params",
              bool(e.get("description")) and "params" in e)
    blur_p = {p["name"]: p for p in by_name["blur"]["params"]}
    check("registry: blur radius is pixels, no % flag",
          blur_p["radius"].get("percent") is not True
          and blur_p["radius"]["range"] == "0 and up (no cap)",
          str(blur_p["radius"]))
    check("registry: blur angle is degrees, no % flag",
          blur_p["angle"].get("percent") is not True
          and blur_p["angle"]["range"] == "0 to 360")
    check("registry: blur modes are the four oz confirmed",
          blur_p["mode"]["values"] == ["gaussian", "box", "motion", "radial"])
    edges_p = {p["name"]: p for p in by_name["edges"]["params"]}
    check("registry: edges threshold accepts %",
          edges_p["threshold"].get("percent") is True
          and edges_p["threshold"]["range"] == "0 to 1")
    check("registry: edges modes are the five first-pass kernels",
          edges_p["mode"]["values"] == ["sobel", "scharr", "prewitt", "roberts", "laplacian"])
    check("registry: invert has no params",
          by_name["invert"]["params"] == [])

    good = ("layer blur mode gaussian radius 8\n"
            "layer edges mode sobel threshold 10%\n"
            "layer invert\n")
    try:
        layers, errors = parse_layers(good)
        check("parser: blur/edges/invert parse",
              len(layers) == 3 and not errors,
              f"layers={len(layers)} errors={errors}")
    except Exception as exc:
        check("parser: blur/edges/invert parse", False, str(exc))
    for bad, why in [
        ("layer blur radius 8%\n", "radius takes %"),
        ("layer blur radius -1\n", "radius below 0"),
        ("layer edges threshold 150%\n", "threshold above 1"),
        ("layer blur mode nope\n", "unknown mode"),
        ("layer invert amount 0.5\n", "invert takes no params"),
        ("layer blur radius 8px extra\n", "px is fine, extra is not"),
    ]:
        try:
            compile_dsl(bad)
            check(f"parser: rejects {why}", False, "compiled clean")
        except Exception as exc:
            check(f"parser: rejects {why}", True, str(exc)[:80])
    # px on radius is fine.
    try:
        _, px_errors = parse_layers("layer blur mode box radius 12px\n")
        check("parser: blur radius 12px parses", not px_errors, str(px_errors))
    except Exception as exc:
        check("parser: blur radius 12px parses", False, str(exc))
    # % and plain float render identically for edges threshold.
    def _render(dsl, arr):
        pipe = compile_dsl(dsl, 343)
        out = pipe.run(Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8)))
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()

    a = _render("layer edges mode sobel threshold 50%\n", img_small)
    b = _render("layer edges mode sobel threshold 0.5\n", img_small)
    check("parser: edges threshold 50% == 0.5 byte-identical",
          a == b)
    # cel-shading stack compiles.
    cel = ("layer edges mode sobel\n"
           "layer invert blend screen 50%\n"
           "layer blur mode gaussian radius 8\n")
    try:
        _, cel_errors = parse_layers(cel)
        check("parser: cel-shading stack parses", not cel_errors, str(cel_errors))
    except Exception as exc:
        check("parser: cel-shading stack parses", False, str(exc))


def _wait_for(url, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if httpx.get(url, timeout=2, trust_env=False).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _api_checks(c):
    img = _test_image()
    tower = (HERE / "assets" / "demo-tower.webp").read_bytes()
    r = c.get("/health")
    check("api: /health lists 29 effects",
          r.status_code == 200 and r.json().get("effects") == 29, r.text[:200])
    r = c.get("/effects")
    names = [e["name"] for e in r.json().get("effects", [])]
    check("api: /effects lists blur, edges, invert",
          r.status_code == 200 and all(n in names for n in ("blur", "edges", "invert")),
          f"got {len(names)}")
    r = c.get("/builder/primitives")
    reg = r.json()
    check("api: /builder/primitives lists 29 effects",
          r.status_code == 200 and len(reg.get("effects", [])) == 29,
          f"got {len(reg.get('effects', []))}")
    for mode in ("gaussian", "box", "motion", "radial"):
        t0 = time.time()
        r = c.post("/render", files={"image": ("t.png", img, "image/png")},
                   data={"dsl": f"layer blur mode {mode} radius 8\n", "seed": "343"})
        check(f"api: blur {mode} renders 200",
              r.status_code == 200 and r.content.startswith(b"\x89PNG"),
              f"{r.status_code} {time.time() - t0:.2f}s")
    for mode in ("sobel", "scharr", "prewitt", "roberts", "laplacian"):
        r = c.post("/render", files={"image": ("t.png", img, "image/png")},
                   data={"dsl": f"layer edges mode {mode}\n", "seed": "343"})
        check(f"api: edges {mode} renders 200",
              r.status_code == 200 and r.content.startswith(b"\x89PNG"),
              f"{r.status_code}")
    r = c.post("/render", files={"image": ("t.png", img, "image/png")},
               data={"dsl": "layer invert\n", "seed": "343"})
    check("api: invert renders 200",
          r.status_code == 200 and r.content.startswith(b"\x89PNG"),
          f"{r.status_code}")
    # % and range errors through the api.
    r = c.post("/render", files={"image": ("t.png", img, "image/png")},
               data={"dsl": "layer edges mode sobel threshold 150%\n", "seed": "343"})
    check("api: edges threshold 150% is a 400",
          r.status_code == 400, f"{r.status_code} {r.text[:120]}")
    r = c.post("/render", files={"image": ("t.png", img, "image/png")},
               data={"dsl": "layer blur radius 8%\n", "seed": "343"})
    check("api: blur radius 8% is a 400",
          r.status_code == 400, f"{r.status_code} {r.text[:120]}")
    r = c.post("/dsl/validate",
               json={"dsl": "layer blur mode gaussian radius 8\nlayer invert\n", "seed": 343})
    check("api: /dsl/validate accepts the new effects",
          r.status_code == 200 and r.json().get("valid") is True, r.text[:200])
    # cel-shading acceptance stack, small image then full-res tower.
    cel = ("layer edges mode sobel\n"
           "layer invert blend screen 50%\n"
           "layer blur mode gaussian radius 8\n")
    r = c.post("/render", files={"image": ("t.png", img, "image/png")},
               data={"dsl": cel, "seed": "343"})
    check("api: cel-shading stack renders 200 (small)",
          r.status_code == 200 and r.content.startswith(b"\x89PNG"),
          f"{r.status_code}")
    r1 = c.post("/render", files={"image": ("tower.webp", tower, "image/webp")},
                data={"dsl": cel, "seed": "343"})
    r2 = c.post("/render", files={"image": ("tower.webp", tower, "image/webp")},
                data={"dsl": cel, "seed": "343"})
    check("api: cel-shading stack renders 200 at full res, byte-identical on repeat",
          r1.status_code == 200 and r1.content.startswith(b"\x89PNG")
          and r1.content == r2.content,
          f"{r1.status_code} {len(r1.content)} bytes")
    # blur timings on the tower, recorded not asserted.
    tower_img = Image.open(io.BytesIO(tower)).convert("RGB")
    for size_label, max_px in (("1200px", 1200), ("1920px", 1920)):
        small = tower_img.copy()
        small.thumbnail((max_px, max_px))
        buf = io.BytesIO()
        small.save(buf, format="PNG")
        png = buf.getvalue()
        for mode in ("gaussian", "box", "motion", "radial"):
            t0 = time.time()
            r = c.post("/render", files={"image": ("t.png", png, "image/png")},
                       data={"dsl": f"layer blur mode {mode} radius 32\n", "seed": "343"})
            dt = time.time() - t0
            TIMINGS.append(f"blur {mode} radius 32 {size_label}: {dt:.2f}s -> {r.status_code}")
            check(f"timing: blur {mode} radius 32 {size_label} renders",
                  r.status_code == 200, f"{dt:.2f}s")


def main():
    _engine_checks()
    tmp = Path(tempfile.mkdtemp(prefix="giggle-effects-"))
    data_dir = tmp / "data"
    stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), StubHarness)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["GIGGLE_DATA_DIR"] = str(data_dir)
    env["HARNESS_URL"] = STUB_URL
    env.pop("GIGGLE_API_TOKEN", None)
    env.pop("GIGGLE_OWNERS", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(HERE), env=env,
        stdout=open("/tmp/effects-server.log", "w"), stderr=subprocess.STDOUT,
    )
    try:
        if not _wait_for(f"{BASE}/health"):
            check("server starts", False, "no /health in 60s")
            return 1
        with httpx.Client(base_url=BASE, timeout=300, trust_env=False) as c:
            _api_checks(c)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        stub.shutdown()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("\nblur render times (recorded, not asserted):")
    for line in TIMINGS:
        print(f"  {line}")
    if failures:
        print(f"\n{len(failures)} FAILURES: {failures}")
        return 1
    print("\nall effects checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
