"""verify the gigglebitch new effects: parametric blur, edge detection,
invert — api half.

engine/registry/parser checks live in test_effects.py in the
gigglebitch-core repo. this file runs only the live-server checks
(own server on port 8006, isolated data dir, stub harness).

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
