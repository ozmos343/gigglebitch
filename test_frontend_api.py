"""prove the web frontend's api calls match the api's contract.

usage:  .venv/bin/python test_frontend_api.py [base_url] [demo_image]
defaults: http://127.0.0.1:8000, assets/demo-tower.webp (in this repo).
the frontend lives in the separate gigglebitch-web repo: set
GIGGLE_FRONTEND_PATH to its index.html, or check gigglebitch-web out
next to this repo. without it the static checks are skipped and only
the live api checks run.

checks:
  static (no server needed):
  - the frontend posts renders to <api>/render with multipart
    image + dsl + seed, and no token anywhere in the page
  - it lists presets from GET /presets and registry data from
    GET /builder/primitives, with the bundled tables as fallback
  - no local js engine in the render path (no runPipeline/EFFECTS)
  - drag & drop zones exist for images and for .glitch files
  live (against base_url, no token — renders are public by design):
  - GET /presets returns 77, exactly the names in the frontend's
    bundled BUILTIN_PRESETS, with identical dsl text
  - GET /builder/primitives returns 29 effects, 20 blends, 16 palettes
  - a render shaped exactly like the frontend sends it (jpeg image
    + dsl + seed, no token) returns 200 + a valid png
  - every shipped preset renders 200 through POST /render with the
    preset= param on a small image (no token)
  - bad dsl -> clean 400, no png
exit 0 on all pass, 1 on any failure. prints one line per check.
"""

import io
import json
import os
import re
import sys
from pathlib import Path

import httpx
from PIL import Image

# when run as a script, base + demo come from argv; under pytest argv belongs
# to pytest, so fall back to env/defaults instead of eating a pytest flag.
_argv = sys.argv[1:] if __name__ == "__main__" else []
BASE = os.environ.get("GIGGLE_API_BASE") or (_argv[0] if len(_argv) > 0 else "http://127.0.0.1:8000")
HERE = Path(__file__).resolve().parent
DEMO = Path(_argv[1]) if len(_argv) > 1 else HERE / "assets" / "demo-tower.webp"
FRONTEND = Path(os.environ.get("GIGGLE_FRONTEND_PATH", "") or
                HERE.parent / "gigglebitch-web" / "index.html")

passed = 0
failed = []


def check(name, ok, extra=""):
    global passed
    if ok:
        passed += 1
        print(f"pass  {name}  {extra}")
    else:
        failed.append(name)
        print(f"FAIL  {name}  {extra}")


# ---------- static: the frontend file ----------
# the frontend lives in gigglebitch-web, not here: skip when absent.
inline = None
if FRONTEND.exists():
    html = FRONTEND.read_text()

    check("frontend posts renders to /render (preview)",
          'fetch(API_BASE + "/render", { method: "POST", body: fd })' in html)
    check("frontend render sends image + dsl + seed",
          all(s in html for s in ('fd.append("image",', 'fd.append("dsl",',
                                  'fd.append("seed",')))
    check("frontend lists presets from GET /presets",
          'apiGet("/presets")' in html)
    check("frontend reads registry from GET /builder/primitives",
          'apiGet("/builder/primitives")' in html)
    check("frontend api base defaults to the https api host",
          'return "https://api.casuconsulto.click";' in html)
    check("frontend api base is configurable (?api= / window override)",
          all(s in html for s in ('get("api")', "window.GIGGLE_API_URL")))
    check("frontend holds no shared api token; bearer only for the per-user auth session",
          "GIGGLE_API_TOKEN" not in html and html.count("Bearer") == 2)
    check("no local js engine in the render path",
          all(s not in html for s in ("runPipeline(", "EFFECTS[", "BLEND_FNS",
                                      "blendInto(", "imgFromImageData")))
    check("drag & drop: image zone on the stage",
          'id="imageDropZone"' in html
          and 'setupDropZone($("imageDropZone")' in html)
    check("drag & drop: .glitch zone on the preset panel",
          'id="presetDropZone"' in html
          and 'setupDropZone($("presetDropZone")' in html)
    check("drag & drop: page-wide fallback routes by file type",
          'window.addEventListener("drop"' in html)

    # bundled presets out of the frontend, for the live comparison
    m = re.search(r"const BUILTIN_PRESETS = (\{.*?\n\});", html, re.S)
    if not m:
        start = html.index("const BUILTIN_PRESETS = ")
        i = html.index("{", start)
        depth = 0
        j = i
        while True:
            c = html[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        inline = json.loads(html[i:j + 1])
    else:
        inline = json.loads(m.group(1))
    check("frontend bundles 77 presets", len(inline) == 77, f"got {len(inline)}")
else:
    print("skip static frontend checks (no frontend file — set GIGGLE_FRONTEND_PATH)")

# ---------- live: the api, no token ----------
client = httpx.Client(base_url=BASE, timeout=120.0, trust_env=False)
try:
    r = client.get("/presets")
    presets = {p["name"]: p for p in r.json().get("presets", [])}
    check("GET /presets returns 77", r.status_code == 200 and len(presets) == 77,
          f"got {len(presets)}")
    check("api preset names match the frontend bundle",
          inline is None or set(presets) == set(inline),
          f"missing={sorted(set(inline or {}) - set(presets))[:3]} "
          f"extra={sorted(set(presets) - set(inline or {}))[:3]}")
    diff = [n for n in (inline or {})
            if n in presets and inline[n] != presets[n].get("dsl", "")]
    check("api preset dsl matches the frontend bundle", not diff,
          f"differing={diff[:3]}")

    r = client.get("/builder/primitives")
    reg = r.json()
    check("GET /builder/primitives: 29 effects, 20 blends, 16 palettes",
          r.status_code == 200 and len(reg.get("effects", [])) == 29
          and len(reg.get("blends", [])) == 20
          and len(reg.get("palettes", [])) == 16,
          f"got {len(reg.get('effects', []))}/{len(reg.get('blends', []))}/"
          f"{len(reg.get('palettes', []))}")

    # a small image, like the frontend's 800px preview but smaller
    # so the 77-preset sweep stays fast.
    img = Image.open(DEMO).convert("RGB")
    img.thumbnail((400, 400))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    small_jpeg = buf.getvalue()

    # exactly the request the frontend sends: jpeg + dsl + seed, no token.
    r = client.post("/render", files={"image": ("preview.jpg", small_jpeg, "image/jpeg")},
                    data={"dsl": 'layer channel_shift amount 0.02 fade screen 0.8',
                          "seed": "343"})
    ok_png = r.status_code == 200 and r.headers.get("content-type") == "image/png"
    if ok_png:
        try:
            Image.open(io.BytesIO(r.content)).verify()
        except Exception as e:
            ok_png = False
            print(f"      png verify failed: {e}")
    check("frontend-shaped render (jpeg + dsl + seed, no token) -> 200 png",
          ok_png, f"status={r.status_code} bytes={len(r.content)}")

    # every shipped preset, via preset=, no token.
    bad = []
    for name in sorted(presets):
        rr = client.post("/render",
                         files={"image": ("preview.jpg", small_jpeg, "image/jpeg")},
                         data={"preset": name, "seed": "343"})
        if rr.status_code != 200:
            bad.append((name, rr.status_code))
    check("all 77 shipped presets render 200 (preset=, no token)", not bad,
          f"failing={bad[:5]}")

    r = client.post("/render", files={"image": ("preview.jpg", small_jpeg, "image/jpeg")},
                    data={"dsl": "layer nope_fx x 1", "seed": "343"})
    check("bad dsl -> clean 400", r.status_code == 400,
          f"status={r.status_code}")
finally:
    client.close()

print()
if failed:
    print(f"{len(failed)} FAILURES: {failed}")
    sys.exit(1)
print(f"all checks passed ({passed} checks)")
