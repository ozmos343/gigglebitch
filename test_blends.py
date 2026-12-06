"""verify the gigglebitch cheap blend batch (Photoshop suite, per-channel
modes) + blend/fade as interchangeable words.

checks:
  engine (in-process, numpy):
  - 20 blends total: the 7 originals + 13 new (darken, lighten,
    color_dodge, color_burn, linear_burn, soft_light, vivid_light,
    linear_light, pin_light, hard_mix, exclusion, subtract, divide)
  - known input/output vectors per new blend, incl. the 0/1 extremes
    (color dodge at s=1, color burn at s=0, divide by zero -> 1)
  - no NaN/inf on an 11x11 grid over [0,1] for every new blend
  - opacity interplay: opacity 0 returns the base untouched, 1 returns
    the mixed value, 0.5 the midpoint — for a new blend (soft_light)
    and an old one (multiply)
  - determinism: same arrays twice give identical bytes
  registry + parser:
  - registry blends == engine blends (20, every one with a description)
  - keywords are layer/use/as/sub/alias/?/$/!/blend/fade/mode, blend first;
    dsl_syntax says blend is preferred and fade is a synonym
  - `blend` and `fade` parse to the same blend + opacity, render
    byte-identical (same seed), and the serialiser keeps the word the
    line used (blend stays blend, fade stays fade)
  - errors: unknown blend names a did-you-mean; blend/fade twice on
    one line is an error; a bare `blend` with no name is an error
  bot:
  - /dsl query `blend` and `fade` both list all 20 blends; a single
    new blend answers with its detail; the cheat sheet lists all 20
  api (own server on port 8005, isolated data dir, stub harness):
  - GET /health lists 20 blends; GET /builder/primitives 20 blends
  - every new blend renders 200 off a small test image; blend and
    fade renders are byte-identical at the same seed
  - POST /dsl/validate accepts `blend`, rejects an unknown blend
  - all 77 shipped presets still render 200

usage:  .venv/bin/python test_blends.py
exit 0 on all pass, 1 on any failure.
"""

import io
import json
import os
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
PORT = 8005
BASE = f"http://127.0.0.1:{PORT}"
STUB_PORT = 18098
STUB_URL = f"http://127.0.0.1:{STUB_PORT}"

failures = []

NEW_BLANDS = ["darken", "lighten", "color_dodge", "color_burn",
              "linear_burn", "soft_light", "vivid_light", "linear_light",
              "pin_light", "hard_mix", "exclusion", "subtract", "divide"]


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def _test_image():
    """128x96 gradient + checker, small enough that 13 renders are fast."""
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
    from gigglebitch.blend import BLENDS
    from gigglebitch.dsl import compile_dsl, parse_layers, serialize_layers

    check("engine: 20 blends (7 + 13 new)",
          len(BLENDS) == 20 and all(b in BLENDS for b in NEW_BLANDS),
          f"got {len(BLENDS)}: {sorted(BLENDS)}")

    # (blend, b, s, expected apply() value) — hand-computed from the
    # W3C / Photoshop definitions. out-of-range results are checked
    # through __call__ (which clips) separately, below.
    vectors = [
        ("darken", 0.2, 0.7, 0.2), ("darken", 0.8, 0.3, 0.3),
        ("lighten", 0.2, 0.7, 0.7), ("lighten", 0.8, 0.3, 0.8),
        ("color_dodge", 0.5, 0.5, 1.0), ("color_dodge", 0.25, 0.5, 0.5),
        ("color_dodge", 0.5, 0.0, 0.5), ("color_dodge", 0.5, 1.0, 1.0),
        ("color_dodge", 0.0, 0.9, 0.0),
        ("color_burn", 0.5, 0.5, 0.0), ("color_burn", 0.75, 0.5, 0.5),
        ("color_burn", 0.5, 0.0, 0.0), ("color_burn", 0.5, 1.0, 0.5),
        ("color_burn", 1.0, 0.2, 1.0),
        ("linear_burn", 0.6, 0.7, 0.3),
        ("soft_light", 0.5, 0.5, 0.5),
        ("soft_light", 0.25, 0.25, 0.15625),
        ("soft_light", 0.5, 1.0, 0.7071067811865476),
        ("soft_light", 0.1, 0.9, 0.2568),
        ("vivid_light", 0.5, 0.25, 0.0), ("vivid_light", 0.5, 0.75, 1.0),
        ("vivid_light", 0.5, 0.5, 0.5), ("vivid_light", 0.9, 0.4, 0.875),
        ("linear_light", 0.5, 0.75, 1.0), ("linear_light", 0.5, 0.25, 0.0),
        ("linear_light", 0.3, 0.6, 0.5),
        ("pin_light", 0.3, 0.2, 0.3), ("pin_light", 0.3, 0.7, 0.4),
        ("pin_light", 0.8, 0.2, 0.4), ("pin_light", 0.1, 0.8, 0.6),
        ("hard_mix", 0.5, 0.75, 1.0), ("hard_mix", 0.5, 0.25, 0.0),
        ("hard_mix", 0.9, 0.4, 1.0), ("hard_mix", 0.1, 0.4, 0.0),
        ("exclusion", 0.5, 0.5, 0.5), ("exclusion", 0.2, 0.7, 0.62),
        ("exclusion", 0.0, 0.0, 0.0), ("exclusion", 1.0, 1.0, 0.0),
        ("subtract", 0.7, 0.3, 0.4),
        ("divide", 0.5, 0.5, 1.0), ("divide", 0.25, 0.5, 0.5),
    ]
    bad = []
    for name, b, s, exp in vectors:
        got = float(BLENDS[name]().apply(np.array(b), np.array(s)))
        if abs(got - exp) > 1e-9:
            bad.append((name, b, s, got, exp))
    check("vectors: 41 known input/output pairs", not bad, str(bad[:3]))

    # clipping happens in __call__: out-of-range apply() results land
    # on 0/1, and divide-by-zero is 1, never NaN/inf.
    clipped = [
        ("linear_burn", 0.2, 0.3, 0.0), ("subtract", 0.2, 0.5, 0.0),
        ("divide", 0.9, 0.3, 1.0), ("divide", 0.5, 0.0, 1.0),
        ("divide", 0.0, 0.0, 1.0), ("add", 0.8, 0.5, 1.0),
    ]
    bad = []
    for name, b, s, exp in clipped:
        got = float(BLENDS[name]()(np.array(b), np.array(s)))
        if abs(got - exp) > 1e-9:
            bad.append((name, b, s, got, exp))
    check("clipping: out-of-range + divide-by-zero land on 0/1",
          not bad, str(bad[:3]))

    # grid sweep: finite everywhere, no floating-point warnings.
    grid = np.linspace(0, 1, 11)
    bb, ss = np.meshgrid(grid, grid)
    bad = []
    with np.errstate(all="raise"):
        for name in NEW_BLANDS:
            try:
                out = BLENDS[name]().apply(bb, ss)
            except FloatingPointError as e:
                bad.append((name, str(e)))
                continue
            if not np.isfinite(out).all():
                bad.append((name, "non-finite"))
    check("grid sweep: all 13 new blends finite on [0,1]^2", not bad, str(bad[:3]))

    # opacity interplay: 0 -> base untouched, 1 -> mixed, 0.5 -> midpoint.
    # float32 engine (Dec 5, 2026): __call__ casts to float32, so the
    # tolerances are float32 scale (1e-6), not float64 (1e-12).
    for name in ("soft_light", "multiply", "exclusion"):
        cls = BLENDS[name]
        b, s = np.array(0.3), np.array(0.8)
        mixed = float(np.clip(cls().apply(b, s), 0, 1))
        ok = (abs(float(cls(opacity=0.0)(b, s)) - 0.3) < 1e-6
              and abs(float(cls(opacity=1.0)(b, s)) - mixed) < 1e-6
              and abs(float(cls(opacity=0.5)(b, s)) - (0.3 + mixed) / 2) < 1e-6)
        check(f"opacity: {name} 0/0.5/1", ok,
              f"mixed={mixed:.4f}")
    # determinism: same arrays twice, identical bytes.
    a1 = BLENDS["vivid_light"]()(bb, ss)
    a2 = BLENDS["vivid_light"]()(bb, ss)
    check("determinism: same inputs, identical output",
          np.array_equal(a1, a2), "")

    # ---- registry + parser ----
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    check("registry: 20 blends == engine, all with descriptions",
          {b["name"] for b in reg["blends"]} == set(BLENDS)
          and len(reg["blends"]) == 20
          and all(b.get("description") for b in reg["blends"]), "")
    check("registry: keywords layer/use/as/sub/alias/?/$/!/blend/fade/mode/parens, blend first",
          [k["name"] for k in reg.get("keywords", [])]
          == ["layer", "use", "as", "sub", "alias", "?", "$", "!", "blend", "fade", "mode", "parens"], "")
    check("registry: dsl_syntax prefers blend, fade is a synonym",
          "blend screen 80%" in reg["dsl_syntax"]
          and "fade is accepted as a synonym for blend" in reg["dsl_syntax"], "")

    fade_layers, fade_errs = parse_layers(
        "layer scanline bands 12 fade screen 80%\n", 343)
    blend_layers, blend_errs = parse_layers(
        "layer scanline bands 12 blend screen 80%\n", 343)
    check("parser: blend and fade parse to the same blend + opacity",
          not fade_errs and not blend_errs
          and fade_layers[0].fade_blend == blend_layers[0].fade_blend == "screen"
          and fade_layers[0].fade_value == blend_layers[0].fade_value == 0.8, "")
    check("serialiser: keeps the word the line used",
          serialize_layers(fade_layers).strip()
          == "layer scanline bands 12 fade screen 80%"
          and serialize_layers(blend_layers).strip()
          == "layer scanline bands 12 blend screen 80%", "")
    img = Image.open(io.BytesIO(_test_image()))
    p1 = compile_dsl("layer scanline bands 12 fade screen 80%\n", 343)
    p2 = compile_dsl("layer scanline bands 12 blend screen 80%\n", 343)
    r1 = p1.run(img)
    r2 = p2.run(img)
    check("render: blend and fade byte-identical at the same seed",
          _png_bytes(r1) == _png_bytes(r2), "")
    _, errs = parse_layers("layer scanline bands 12 blend scren 80%\n", 343)
    check("parser: unknown blend names a did-you-mean",
          errs and "scren" in errs[0].format()
          and "did you mean" in errs[0].format()
          and "screen" in errs[0].format(), errs[0].format() if errs else "")
    _, errs = parse_layers(
        "layer scanline bands 12 fade screen 80% blend overlay 50%\n", 343)
    check("parser: blend/fade twice on one line is an error",
          errs and "twice" in errs[0].format(), errs[0].format() if errs else "")
    _, errs = parse_layers("layer scanline bands 12 blend\n", 343)
    check("parser: bare blend with no name is an error",
          errs and "blend needs a blend name" in errs[0].format(),
          errs[0].format() if errs else "")
    _, errs = parse_layers("layer scanline bands 12 fade\n", 343)
    check("parser: bare fade with no name is an error (unchanged)",
          errs and "fade needs a blend name" in errs[0].format(),
          errs[0].format() if errs else "")

    # ---- bot + cheat sheet ----
    os.environ.setdefault("DISCORD_TOKEN", "x")
    import bot
    a = bot._resolve_dsl_query(reg, "blend")
    check("bot: query blend lists all 20 blends",
          all(b["name"] in a for b in reg["blends"]), f"{len(a)} chars")
    a = bot._resolve_dsl_query(reg, "fade")
    check("bot: query fade lists all 20 blends too",
          all(b["name"] in a for b in reg["blends"]), f"{len(a)} chars")
    a = bot._resolve_dsl_query(reg, "soft_light")
    check("bot: query soft_light has its detail",
          "soft_light" in a and "softly" in a, a[:200])
    sheet = (HERE / "DSL-CHEAT-SHEET.md").read_text(encoding="utf-8")
    check("cheat sheet: lists all 20 blends + Photoshop note",
          all(f"`{b}`" in sheet for b in NEW_BLANDS)
          and "Photoshop" in sheet
          and "fade` is accepted as a synonym" in sheet, "")


def _png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class StubHarness(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self._json({"data": [
                {"id": "stub-good:free",
                 "pricing": {"input_per_1m_usd": 0.0, "output_per_1m_usd": 0.0}},
            ]})
        else:
            self._json({"detail": "not found"}, 404)

    def do_POST(self):
        self._json({"detail": "not found"}, 404)


def _wait_for(url, timeout=60):
    for _ in range(int(timeout * 2)):
        try:
            with httpx.Client(timeout=5, trust_env=False) as c:
                if c.get(url).status_code == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _api_checks(c):
    img = _test_image()
    r = c.get("/health")
    h = r.json()
    check("api: /health lists 20 blends",
          r.status_code == 200 and len(h.get("blends", [])) == 20
          and set(h["blends"]) == set(NEW_BLANDS) | {
              "normal", "multiply", "screen", "overlay", "difference",
              "add", "hard_light"},
          f"got {h.get('blends')}")
    r = c.get("/builder/primitives")
    reg = r.json()
    check("api: /builder/primitives lists 20 blends",
          r.status_code == 200 and len(reg.get("blends", [])) == 20, "")
    bad = []
    for name in NEW_BLANDS:
        r = c.post("/render", files={"image": ("t.png", img, "image/png")},
                   data={"dsl": f"layer scanline bands 12 blend {name} 50%\n",
                         "seed": "343"})
        if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
            bad.append((name, r.status_code))
    check("api: every new blend renders 200", not bad, str(bad[:3]))
    # blend vs fade byte-identical through the api
    dsl_fade = "layer scanline bands 12 fade soft_light 50%\n"
    dsl_blend = "layer scanline bands 12 blend soft_light 50%\n"
    r1 = c.post("/render", files={"image": ("t.png", img, "image/png")},
                data={"dsl": dsl_fade, "seed": "343"})
    r2 = c.post("/render", files={"image": ("t.png", img, "image/png")},
                data={"dsl": dsl_blend, "seed": "343"})
    check("api: blend/fade renders byte-identical",
          r1.status_code == 200 and r1.content == r2.content, "")
    r = c.post("/dsl/validate", json={"dsl": dsl_blend, "seed": 343})
    check("api: /dsl/validate accepts blend",
          r.status_code == 200 and r.json().get("valid") is True,
          r.text[:200])
    r = c.post("/dsl/validate",
               json={"dsl": "layer scanline bands 12 blend nope 50%\n", "seed": 343})
    check("api: /dsl/validate rejects an unknown blend",
          r.status_code == 200 and r.json().get("valid") is False
          and "nope" in str(r.json().get("errors", "")), r.text[:200])
    # heavy transparency stacking, oz's shape: weird blends at low opacity
    stack = ("layer scanline bands 12 blend color_dodge 20%\n"
             "layer channel_shift amount 0.03 blend exclusion 30%\n"
             "layer ascii palette dense cell 10 blend hard_mix 15%\n")
    r = c.post("/render", files={"image": ("t.png", img, "image/png")},
               data={"dsl": stack, "seed": "343"})
    check("api: heavy-transparency stack renders 200",
          r.status_code == 200 and r.content.startswith(b"\x89PNG"),
          f"{r.status_code}")
    # shipped presets still render
    r = c.get("/presets")
    names = [p["name"] for p in r.json().get("presets", [])]
    bad = []
    for name in names:
        rr = c.post("/render", files={"image": ("t.png", img, "image/png")},
                    data={"preset": name, "seed": "343"})
        if rr.status_code != 200:
            bad.append((name, rr.status_code))
    check("api: all 77 shipped presets still render 200",
          len(names) == 77 and not bad, f"names={len(names)} bad={bad[:3]}")


def main():
    _engine_checks()
    tmp = Path(tempfile.mkdtemp(prefix="giggle-blends-"))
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
        stdout=open("/tmp/blends-server.log", "w"), stderr=subprocess.STDOUT,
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
    if failures:
        print(f"\n{len(failures)} FAILURES: {failures}")
        return 1
    print("\nall blend batch checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
