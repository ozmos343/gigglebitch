"""standalone renderer (sidecar) checks.

starts the gigglebitch-renderer binary on a test port, renders
through it via run_pipeline with GIGGLE_RENDERER_URL set, and
checks the hashes match in-process rust exactly, the /health mode
reporting in each dispatch state, and the fallback chain
(sidecar down -> in-process rust -> python).

also checks the transport itself, with raw HTTP: the multipart
request shape (negatives -> clean 400s), the oversized-body cap,
and the two response modes — buffered (Content-Length, the
default) vs streaming (?stream=1, chunked), same pixels.

run: .venv/bin/python test_sidecar.py
needs the release binary: cargo build --release --bin gigglebitch-renderer
from rust/gigglebitch-core (skips nothing — a missing binary fails
with instructions, like test_rust.py does for the extension).
"""

import base64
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
BIN = HERE / "rust" / "gigglebitch-core" / "target" / "release" / "gigglebitch-renderer"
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
CASES = [
    ("cel stack 1200px", CEL, 1200, 800),
    ("cel stack full res", CEL, 1920, 1280),
    ("bureaucrat 1200px", "preset the_bureaucrat_of_broken_glass", 1200, 800),
    ("bureaucrat full res", "preset the_bureaucrat_of_broken_glass", 1920, 1280),
    ("vhs_ghost", "preset vhs_ghost", 1200, 800),
    ("wet_socks", "preset wet_socks", 1200, 800),
    ("apostle_static", "preset apostle_static", 1200, 800),
]


def _dsl_for(case):
    dsl = case[1]
    if dsl.startswith("preset "):
        from gigglebitch.presets import PRESETS

        name = dsl[len("preset "):]
        if name in PRESETS:
            return PRESETS[name]
        # the shipped .glitch files live in data/presets/ (the
        # api seeds the global layer from there); gigglebitch/
        # presets/ holds only the 8 builtins above.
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
        GIGGLE_API_TOKEN="test-token",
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


def main():
    from gigglebitch._rust import (
        renderer_mode,
        sidecar_available,
        sidecar_url,
    )

    if not BIN.exists():
        print("sidecar binary not built — run this first:")
        print("  cargo build --release --bin gigglebitch-renderer")
        print("  (from rust/gigglebitch-core)")
        raise SystemExit(1)

    # ---- sidecar up, hashes match in-process rust ----
    proc = _start_sidecar()
    try:
        check("sidecar starts + /health", _wait_health(SIDECAR_URL))
        r = httpx.get(SIDECAR_URL + "/health", timeout=5, trust_env=False)
        h = r.json()
        check("sidecar health shape", h.get("effects") == 29 and h.get("blends") == 20
              and h.get("service") == "gigglebitch-renderer", str(h))

        os.environ["GIGGLE_RENDERER_URL"] = SIDECAR_URL
        os.environ["GIGGLE_RUST_CORE"] = "0"  # the only rust path is the sidecar
        check("renderer_mode is rust-sidecar", renderer_mode() == "rust-sidecar",
              renderer_mode())
        check("sidecar_available true", sidecar_available())

        for name, dsl_text, w, hgt in CASES:
            dsl = _dsl_for((name, dsl_text, w, hgt))
            img = _tower(w, hgt)
            got = _render(dsl, img)
            os.environ.pop("GIGGLE_RENDERER_URL", None)
            os.environ["GIGGLE_RUST_CORE"] = "1"
            want = _render(dsl, img)
            os.environ["GIGGLE_RENDERER_URL"] = SIDECAR_URL
            os.environ["GIGGLE_RUST_CORE"] = "0"
            check(f"sidecar == in-process rust: {name}",
                  _sha(got) == _sha(want), f"{_sha(got)[:12]} vs {_sha(want)[:12]}")

        # ---- raw transport checks: multipart negatives, both modes ----
        def _mp(parts, boundary="testboundary123"):
            """build a multipart body by hand: parts is a list of
            (name, filename_or_None, content_type, body_bytes)."""
            out = bytearray()
            for name, filename, ctype, data in parts:
                out += f"--{boundary}\r\n".encode()
                disp = f'Content-Disposition: form-data; name="{name}"'
                if filename is not None:
                    disp += f'; filename="{filename}"'
                out += disp.encode() + b"\r\n"
                if ctype:
                    out += f"Content-Type: {ctype}\r\n".encode()
                out += b"\r\n" + data + b"\r\n"
            out += f"--{boundary}--\r\n".encode()
            return bytes(out), f"multipart/form-data; boundary={boundary}"

        def _post_render(body, ctype, url=SIDECAR_URL + "/render"):
            return httpx.post(url, content=body,
                              headers={"Content-Type": ctype},
                              timeout=10, trust_env=False)

        # a 2x2 invert: solid (10,20,30) -> (245,235,225) everywhere.
        tiny = Image.new("RGB", (2, 2), (10, 20, 30))
        meta = {"width": 2, "height": 2, "seed": 343,
                "steps": [{"op": "effect", "effect": "invert", "params": {},
                           "blend": "normal", "opacity": 1.0, "index": 0}]}
        img_bytes = tiny.tobytes()
        want_pixels = bytes([245, 235, 225]) * 4
        good_parts = [
            ("image", "image.rgb", "application/octet-stream", img_bytes),
            ("meta", None, "application/json", json.dumps(meta).encode()),
        ]
        body, ctype = _mp(good_parts)
        r = _post_render(body, ctype)
        check("multipart buffered 200 + Content-Length",
              r.status_code == 200
              and r.headers.get("content-length") is not None
              and r.headers.get("transfer-encoding") is None,
              f"{r.status_code} {dict(r.headers)}")
        check("multipart buffered pixels correct",
              r.status_code == 200 and r.content == want_pixels,
              f"{r.status_code} {len(r.content)} bytes")
        r = _post_render(body, ctype, SIDECAR_URL + "/render?stream=1")
        check("streaming 200 + chunked",
              r.status_code == 200
              and r.headers.get("transfer-encoding") == "chunked"
              and r.headers.get("content-length") is None,
              f"{r.status_code} {dict(r.headers)}")
        check("streaming pixels == buffered pixels",
              r.status_code == 200 and r.content == want_pixels,
              f"{r.status_code} {len(r.content)} bytes")
        r = _post_render(body, ctype, SIDECAR_URL + "/render?stream=0")
        check("stream=0 stays buffered",
              r.status_code == 200
              and r.headers.get("content-length") is not None
              and r.headers.get("transfer-encoding") is None,
              f"{r.status_code} {dict(r.headers)}")

        old_json = json.dumps({
            "image_b64": base64.b64encode(img_bytes).decode("ascii"),
            "width": 2, "height": 2, "seed": 343,
            "steps": meta["steps"],
        }).encode()
        r = _post_render(old_json, "application/json")
        check("old JSON body -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        body, ctype = _mp([good_parts[1]])  # meta only, no image
        r = _post_render(body, ctype)
        check("missing image part -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        body, ctype = _mp([good_parts[0]])  # image only, no meta
        r = _post_render(body, ctype)
        check("missing meta part -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        body, ctype = _mp([good_parts[0],
                           ("meta", None, "application/json", b"not json")])
        r = _post_render(body, ctype)
        check("bad meta JSON -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        trunc = (b"--testboundary123\r\n"
                 b'Content-Disposition: form-data; name="meta"\r\n\r\n'
                 + json.dumps(meta).encode())  # no closing boundary
        r = _post_render(trunc, "multipart/form-data; boundary=testboundary123")
        check("truncated multipart -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        bad_meta = dict(meta, width=4, height=4)
        body, ctype = _mp([
            ("image", "image.rgb", "application/octet-stream", img_bytes),
            ("meta", None, "application/json", json.dumps(bad_meta).encode()),
        ])
        r = _post_render(body, ctype)
        check("image size mismatch -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        body, ctype = _mp([good_parts[0], good_parts[0], good_parts[1]])
        r = _post_render(body, ctype)
        check("duplicate image part -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        big = b"x" * (80 * 1024 * 1024 + 1)
        r = _post_render(big, "multipart/form-data; boundary=testboundary123")
        check("oversized body -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")
        check("sidecar still healthy after transport abuse",
              _wait_health(SIDECAR_URL, timeout=5))

        # ---- fallback: sidecar down -> in-process rust, then python ----
        proc.terminate()
        proc.wait(timeout=10)
        check("sidecar_available false after stop", not sidecar_available())
        # the hash loop left the flag at "0" (sidecar-only); the
        # fallback mode needs the flag back on first.
        os.environ["GIGGLE_RUST_CORE"] = "1"
        check("renderer_mode falls to rust-in-process",
              renderer_mode() == "rust-in-process", renderer_mode())
        img = _tower()
        got = _render(CEL, img)
        os.environ.pop("GIGGLE_RENDERER_URL", None)
        want = _render(CEL, img)
        check("sidecar-down fallback renders via in-process rust",
              _sha(got) == _sha(want))
        os.environ["GIGGLE_RENDERER_URL"] = SIDECAR_URL
        os.environ["GIGGLE_RUST_CORE"] = "0"
        got = _render(CEL, img)
        os.environ.pop("GIGGLE_RENDERER_URL", None)
        want = _render(CEL, img)
        check("sidecar-down fallback renders via python",
              _sha(got) == _sha(want))
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        os.environ.pop("GIGGLE_RENDERER_URL", None)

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
    print("all sidecar checks passed")


if __name__ == "__main__":
    main()
