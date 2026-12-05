"""api /health modes + render fallback over HTTP (sidecar) — api half.

sidecar-vs-in-process-rust hash checks and the raw transport checks
live in test_sidecar.py in the gigglebitch-core repo. this file
starts the api with a live or dead sidecar url and checks the
/health mode reporting and the render fallback chain.

the sidecar binary lives in gigglebitch-core
(rust/gigglebitch-core/target/release/gigglebitch-renderer): set
GIGGLE_SIDECAR_BIN to a built binary, or check out gigglebitch-core
next to this repo. without a binary this file fails with
instructions, like test_sidecar.py does.

run: .venv/bin/python test_api_sidecar.py
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from PIL import Image

HERE = Path(__file__).parent
BIN = Path(os.environ.get(
    "GIGGLE_SIDECAR_BIN",
    str(HERE.parent / "gigglebitch-core" / "rust" / "gigglebitch-core"
        / "target" / "release" / "gigglebitch-renderer")))
SIDECAR_PORT = 18099
SIDECAR_URL = f"http://127.0.0.1:{SIDECAR_PORT}"
API_PORT = 18080
API_BASE = f"http://127.0.0.1:{API_PORT}"
DEAD_URL = "http://127.0.0.1:18098"  # nothing listens here

FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def _sha(img):
    return hashlib.sha256(img.tobytes()).hexdigest()


def _tower(w=1200, h=800):
    img = Image.open(HERE / "assets" / "demo-tower.webp").convert("RGB")
    return img.resize((w, h)) if (w, h) != img.size else img


def _render(dsl, img, seed=343):
    from gigglebitch._rust import run_pipeline
    from gigglebitch.dsl import compile_dsl

    return run_pipeline(compile_dsl(dsl, seed), img)


CEL = "layer edges mode sobel threshold 30%\nlayer invert\nlayer blur mode gaussian radius 8"


def _dsl_for(case):
    dsl = case[1]
    if dsl.startswith("preset "):
        from gigglebitch.presets import PRESETS

        name = dsl[len("preset "):]
        if name in PRESETS:
            return PRESETS[name]
        # the shipped .glitch files live in the installed engine
        # package (gigglebitch/shipped_presets/); a repo-root
        # data/presets/ checkout is the legacy fallback.
        import importlib.resources as _res
        try:
            return (_res.files("gigglebitch") / "shipped_presets"
                    / f"{name}.glitch").read_text(encoding="utf-8")
        except Exception:
            return (HERE / "data" / "presets" / f"{name}.glitch").read_text(encoding="utf-8")
    return dsl


def _wait_health(url, timeout=10):
    for _ in range(int(timeout * 10)):
        try:
            r = httpx.get(url + "/health", timeout=2, trust_env=False)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def _start_sidecar():
    env = dict(os.environ, GIGGLE_RENDERER_PORT=str(SIDECAR_PORT))
    proc = subprocess.Popen(
        [str(BIN)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    return proc


def _start_api(data_dir, renderer_url, rust_core):
    env = dict(
        os.environ,
        PYTHONHASHSEED="0",
        GIGGLE_API_TOKEN="",
        GIGGLE_API_URL=API_BASE,
        GIGGLE_DATA_DIR=str(data_dir),
        GIGGLE_OWNERS="111111",
        GIGGLE_RENDERER_URL=renderer_url,
        GIGGLE_RUST_CORE=rust_core,
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(API_PORT)],
        cwd=str(HERE), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc

def _parse_mixed(body, boundary):
    """parse a multipart/x-mixed-replace body into a list
    of (content_type, body_bytes), in order."""
    delim = ("--" + boundary).encode()
    parts = []
    idx = 0
    while True:
        i = body.find(delim, idx)
        if i == -1:
            break
        after = i + len(delim)
        if body[after:after + 2] == b"--":
            break
        assert body[after:after + 2] == b"\r\n", body[after:after + 10]
        h = body.find(b"\r\n\r\n", after)
        assert h != -1, "part headers never end"
        headers = body[after + 2:h].decode()
        ctype = [l.split(":", 1)[1].strip() for l in headers.split("\r\n")
                 if l.lower().startswith("content-type:")][0]
        start = h + 4
        j = body.find(b"\r\n" + delim, start)
        assert j != -1, "part never ends"
        parts.append((ctype, body[start:j]))
        idx = j + 2
    return parts


def main():
    if not BIN.exists():
        print("sidecar binary not built — build it in gigglebitch-core first:")
        print("  cargo build --release --bin gigglebitch-renderer")
        print("  (from rust/gigglebitch-core) — or set GIGGLE_SIDECAR_BIN")
        raise SystemExit(1)

# ---- API /health modes + render fallback, over HTTP ----
tmp = Path(tempfile.mkdtemp(prefix="giggle-sidecar-test-"))
try:
    # dead sidecar URL + flag on: mode is rust-in-process,
    # renders still succeed (fallback), sidecar reported down.
    api = _start_api(tmp / "data", DEAD_URL, "1")
    try:
        check("api up (dead sidecar)", _wait_health(API_BASE))
        h = httpx.get(API_BASE + "/health", timeout=5, trust_env=False).json()
        check("api /health mode rust-in-process (sidecar down)",
              h.get("renderer", {}).get("mode") == "rust-in-process",
              str(h.get("renderer")))
        check("api /health sidecar configured+unavailable",
              h.get("renderer", {}).get("sidecar", {}).get("configured") is True
              and h.get("renderer", {}).get("sidecar", {}).get("available") is False,
              str(h.get("renderer")))
        img = _tower()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        r = httpx.post(API_BASE + "/render", files={"image": ("tower.png", buf.getvalue(), "image/png")},
                       data={"dsl": CEL, "seed": "343"}, timeout=60, trust_env=False)
        check("api /render 200 with dead sidecar (fallback)", r.status_code == 200,
              f"{r.status_code} {r.text[:200]}")
        # /preview/stream with the sidecar down is a plain
        # buffered PNG, not a multipart stream.
        r = httpx.post(API_BASE + "/preview/stream", files={"image": ("tower.png", buf.getvalue(), "image/png")},
                       data={"dsl": CEL, "seed": "343"}, timeout=60, trust_env=False)
        check("api /preview/stream falls back to plain PNG (sidecar down)",
              r.status_code == 200
              and r.headers.get("content-type") == "image/png",
              f"{r.status_code} {r.headers.get('content-type')}")
        if r.status_code == 200 and r.headers.get("content-type") == "image/png":
            got = Image.open(io.BytesIO(r.content)).convert("RGB")
            os.environ["GIGGLE_RUST_CORE"] = "1"
            want = _render(CEL, img)
            check("fallback preview png == in-process rust render",
                  _sha(got) == _sha(want))
    finally:
        api.terminate()
        api.wait(timeout=10)

    # live sidecar: mode is rust-sidecar, render 200.
    proc = _start_sidecar()
    try:
        check("sidecar restarts", _wait_health(SIDECAR_URL))
        api = _start_api(tmp / "data", SIDECAR_URL, "1")
        try:
            check("api up (live sidecar)", _wait_health(API_BASE))
            h = httpx.get(API_BASE + "/health", timeout=5, trust_env=False).json()
            check("api /health mode rust-sidecar",
                  h.get("renderer", {}).get("mode") == "rust-sidecar",
                  str(h.get("renderer")))
            img = _tower()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            r = httpx.post(API_BASE + "/render", files={"image": ("tower.png", buf.getvalue(), "image/png")},
                           data={"dsl": CEL, "seed": "343"}, timeout=60, trust_env=False)
            check("api /render 200 via sidecar", r.status_code == 200,
                  f"{r.status_code} {r.text[:200]}")
            if r.status_code == 200:
                got = Image.open(io.BytesIO(r.content)).convert("RGB")
                os.environ["GIGGLE_RUST_CORE"] = "1"
                want = _render(CEL, img)
                check("api sidecar render == in-process rust",
                      _sha(got) == _sha(want))
            # /preview/stream: bureaucrat at 800px is 9 fx
            # layers -> 9 JPEG frames + final PNG, the PNG
            # byte-identical to the buffered /render.
            img800 = _tower(800, 533)
            buf800 = io.BytesIO()
            img800.save(buf800, format="PNG")
            bureau = _dsl_for(("bureaucrat 1200px",
                               "preset the_bureaucrat_of_broken_glass", 1200, 800))
            r = httpx.post(API_BASE + "/render", files={"image": ("tower.png", buf800.getvalue(), "image/png")},
                           data={"dsl": bureau, "seed": "343"}, timeout=60, trust_env=False)
            ref_png = r.content if r.status_code == 200 else b""
            r = httpx.post(API_BASE + "/preview/stream", files={"image": ("tower.png", buf800.getvalue(), "image/png")},
                           data={"dsl": bureau, "seed": "343"}, timeout=60, trust_env=False)
            stream_ok = False
            stream_detail = f"{r.status_code} {r.headers.get('content-type')}"
            if (r.status_code == 200
                    and r.headers.get("content-type", "").startswith("multipart/x-mixed-replace")):
                boundary = r.headers["content-type"].split("boundary=")[1]
                parts = _parse_mixed(r.content, boundary)
                jpegs = [p for p in parts if p[0] == "image/jpeg"]
                pngs = [p for p in parts if p[0] == "image/png"]
                sizes = {Image.open(io.BytesIO(b)).size for _, b in jpegs}
                stream_ok = (len(jpegs) == 9 and len(pngs) == 1
                             and sizes == {(400, 266)}
                             and pngs[0][1] == ref_png)
                stream_detail = (f"{len(parts)} parts, {len(jpegs)} jpeg "
                                 f"{sorted(sizes)}, final png "
                                 f"{'== /render' if pngs and pngs[0][1] == ref_png else '!= /render'}")
            check("api /preview/stream 9 jpeg frames + final png == /render",
                  stream_ok, stream_detail)
        finally:
            api.terminate()
            api.wait(timeout=10)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    os.environ.pop("GIGGLE_RENDERER_URL", None)
    os.environ.pop("GIGGLE_RUST_CORE", None)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURES: {FAILURES}")
        raise SystemExit(1)
    print("all sidecar api checks passed")


if __name__ == "__main__":
    main()
