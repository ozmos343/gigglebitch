"""standalone renderer (sidecar) checks.

starts the gigglebitch-renderer binary on a test port, renders
through it via run_pipeline with GIGGLE_RENDERER_URL set, and
checks the hashes match in-process rust exactly, the /health mode
reporting in each dispatch state, the fallback chain
(sidecar down -> in-process rust -> python), and that the api
/health merges the sidecar's cancellation counters
(renders_cancelled / previews_cancelled) — present and equal to
the sidecar's own values when it is up, null when it is down.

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
import threading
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

    # ---- session guard units (no server needed) ----
    import server as _srv
    s1 = _srv._session_claim("guard-test")
    check("session guard: first claim is current",
          _srv._session_is_current("guard-test", s1))
    s2 = _srv._session_claim("guard-test")
    check("session guard: older claim goes stale on a newer claim",
          not _srv._session_is_current("guard-test", s1)
          and _srv._session_is_current("guard-test", s2))
    check("session guard: untokened is always current",
          _srv._session_is_current(None, None)
          and _srv._session_is_current(None, _srv._session_claim(None)))
    check("session guard: sessions are independent",
          _srv._session_is_current("guard-test", s2)
          and _srv._session_claim("guard-other") is not None
          and _srv._session_is_current("guard-test", s2))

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

        # ---- /preview: one JPEG per layer + final raw RGB ----
        body, ctype = _mp(good_parts)
        r = httpx.post(SIDECAR_URL + "/preview", content=body,
                       headers={"Content-Type": ctype},
                       timeout=10, trust_env=False)
        check("preview 200 + multipart/x-mixed-replace + chunked",
              r.status_code == 200
              and r.headers.get("content-type", "").startswith("multipart/x-mixed-replace")
              and r.headers.get("transfer-encoding") == "chunked",
              f"{r.status_code} {dict(r.headers)}")
        preview_ok = False
        preview_detail = f"{r.status_code}"
        if r.status_code == 200:
            boundary = r.headers["content-type"].split("boundary=")[1]
            parts = _parse_mixed(r.content, boundary)
            # one layer -> one JPEG (2x2 native, never upscaled)
            # + final raw RGB == the buffered render pixels.
            if len(parts) == 2:
                (ct0, jpeg), (ct1, raw) = parts
                im = Image.open(io.BytesIO(jpeg))
                preview_ok = (ct0 == "image/jpeg" and im.size == (2, 2)
                              and ct1 == "application/octet-stream"
                              and raw == want_pixels)
                preview_detail = (f"{len(parts)} parts, jpeg {im.size} "
                                  f"{len(jpeg)}B, final {len(raw)}B")
            else:
                preview_detail = f"{len(parts)} parts, want 2"
        check("preview 1 layer -> 1 jpeg + final raw RGB == buffered",
              preview_ok, preview_detail)
        r = _post_render(body, ctype, SIDECAR_URL + "/preview")
        # same request, re-sent: the boundary is random per
        # request, so the two responses differ — but the parts
        # must parse the same way.
        check("preview boundary is random per request",
              r.status_code == 200
              and r.headers.get("content-type", "").split("boundary=")[1]
              != boundary,
              f"{r.status_code} {r.headers.get('content-type')}")
        body, ctype = _mp([good_parts[1]])  # meta only, no image
        r = httpx.post(SIDECAR_URL + "/preview", content=body,
                       headers={"Content-Type": ctype},
                       timeout=10, trust_env=False)
        check("preview missing image part -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:120]}")

        # ---- preview final part == buffered render, all 7 hash cases ----
        # the hook only runs on the /preview path, so this is the
        # proof it moves no pixel: for each case the final raw RGB
        # part of the preview stream must hash-identically match
        # the buffered /render pixels, and the frame count must be
        # one per fx op plus one per block exit.
        for name, dsl_text, w, hgt in CASES:
            dsl = _dsl_for((name, dsl_text, w, hgt))
            img = _tower(w, hgt)
            ref = _render(dsl, img)
            ref_sha = _sha(ref)
            from gigglebitch._rust import pipeline_to_steps
            from gigglebitch.dsl import compile_dsl
            pipe = compile_dsl(dsl, 343)
            meta = {"width": w, "height": hgt, "seed": 343,
                    "steps": pipeline_to_steps(pipe)}
            rgb = img.convert("RGB").tobytes()
            body, ctype = _mp([
                ("image", "image.rgb", "application/octet-stream", rgb),
                ("meta", None, "application/json", json.dumps(meta).encode()),
            ])
            r = httpx.post(SIDECAR_URL + "/preview", content=body,
                           headers={"Content-Type": ctype},
                           timeout=60, trust_env=False)
            ok = False
            detail = f"{r.status_code}"
            if r.status_code == 200:
                boundary = r.headers["content-type"].split("boundary=")[1]
                parts = _parse_mixed(r.content, boundary)
                jpegs = [p for p in parts if p[0] == "image/jpeg"]
                raws = [p for p in parts if p[0] == "application/octet-stream"]
                n_fx = sum(1 for s in meta["steps"] if s["op"] == "effect")
                n_exit = sum(1 for s in meta["steps"] if s["op"] == "exit")
                ok = (len(jpegs) == n_fx + n_exit and len(raws) == 1
                      and hashlib.sha256(raws[0][1]).hexdigest() == ref_sha)
                detail = (f"{len(jpegs)} jpeg (want {n_fx + n_exit}), "
                          f"final {'== buffered' if raws and hashlib.sha256(raws[0][1]).hexdigest() == ref_sha else '!= buffered'}")
            check(f"preview final == buffered, frames per layer: {name}",
                  ok, detail)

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

        # ---- session token: same-session abandon + counters ----
        # cel at 1200px takes ~1.7s on this box (edges sobel is the
        # slow layer), so a second request 100ms later reliably
        # lands while the first is still in flight. the timings
        # below are generous on purpose: the assertions only need
        # the overlap, not a particular speed.
        from gigglebitch._rust import pipeline_to_steps
        from gigglebitch.dsl import compile_dsl

        def _health():
            return httpx.get(SIDECAR_URL + "/health", timeout=5,
                             trust_env=False).json()

        def _mp_sidecar_render(dsl_text, w, hgt):
            img = _tower(w, hgt)
            meta = {"width": w, "height": hgt, "seed": 343,
                    "steps": pipeline_to_steps(compile_dsl(dsl_text, 343))}
            return _mp([
                ("image", "image.rgb", "application/octet-stream",
                 img.tobytes()),
                ("meta", None, "application/json",
                 json.dumps(meta).encode()),
            ])

        def _post_session(dsl_text, session, url=SIDECAR_URL + "/render"):
            body, ctype = _mp_sidecar_render(dsl_text, 1200, 800)
            headers = {"Content-Type": ctype}
            if session is not None:
                headers["X-Giggle-Session"] = session
            return httpx.post(url, content=body, headers=headers,
                              timeout=30, trust_env=False)

        def _post_thread(results, key, dsl_text, session,
                         url=SIDECAR_URL + "/render"):
            def run():
                try:
                    results[key] = _post_session(dsl_text, session, url)
                except Exception as e:  # noqa: BLE001 — thread errors are data
                    results[key] = e
            t = threading.Thread(target=run, daemon=True)
            t.start()
            return t

        check("health reports cancelled counters",
              "renders_cancelled" in _health()
              and "previews_cancelled" in _health(),
              str(_health()))
        # two same-token renders: the first is abandoned (499),
        # the second completes. the counter moves by exactly one.
        # the body is pre-built so the thread posts immediately:
        # building it inside the thread let the main thread's
        # second post overtake the first on a loaded box (the
        # first run flaked exactly that way — A completed 200
        # and B answered 499).
        _body_s, _ctype_s = _mp_sidecar_render(CEL, 1200, 800)

        def _post_built(session, results, key):
            try:
                results[key] = httpx.post(
                    SIDECAR_URL + "/render", content=_body_s,
                    headers={"Content-Type": _ctype_s,
                             **({"X-Giggle-Session": session}
                                if session is not None else {})},
                    timeout=30, trust_env=False)
            except Exception as e:  # noqa: BLE001 — thread errors are data
                results[key] = e

        h0 = _health()
        res = {}
        t_a = threading.Thread(target=_post_built,
                               args=("test-session-1", res, "a"), daemon=True)
        t_a.start()
        time.sleep(0.1)
        r_b = httpx.post(
            SIDECAR_URL + "/render", content=_body_s,
            headers={"Content-Type": _ctype_s,
                     "X-Giggle-Session": "test-session-1"},
            timeout=30, trust_env=False)
        t_a.join(timeout=30)
        r_a = res["a"]
        h1 = _health()
        check("same-token second render completes 200",
              r_b.status_code == 200, f"{r_b.status_code} {r_b.text[:120]}")
        check("same-token first render answers 499 (superseded)",
              getattr(r_a, "status_code", None) == 499,
              f"{getattr(r_a, 'status_code', r_a)} "
              f"{getattr(r_a, 'text', '')[:120]}")
        check("renders_cancelled +1 for the abandoned render",
              h1.get("renders_cancelled", 0) - h0.get("renders_cancelled", 0) == 1,
              f"{h0.get('renders_cancelled')} -> {h1.get('renders_cancelled')}")
        check("abandoned render is not counted failed",
              h1.get("renders_failed", 0) == h0.get("renders_failed", 0),
              f"{h0.get('renders_failed')} -> {h1.get('renders_failed')}")

        # queued replacement: A in flight, B queued behind it,
        # C (same token) arrives while B is still queued — B is
        # dropped without starting and C takes its place. B may
        # instead be taken by the worker and cancelled in flight
        # if A aborts fast, and B/C may arrive at the sidecar in
        # either order (B posts from a thread); the invariant
        # holds in every case — A is abandoned, exactly one of
        # B/C completes, the other is abandoned, and the counter
        # moves by exactly two (A + the abandoned one). the
        # bodies are pre-built (same shared body as above) so the
        # threads post immediately.
        h0 = _health()
        res = {}
        t_a = threading.Thread(target=_post_built,
                               args=("test-session-2", res, "a"), daemon=True)
        t_a.start()
        time.sleep(0.1)
        t_b = threading.Thread(target=_post_built,
                               args=("test-session-2", res, "b"), daemon=True)
        t_b.start()
        time.sleep(0.15)
        r_c = httpx.post(
            SIDECAR_URL + "/render", content=_body_s,
            headers={"Content-Type": _ctype_s,
                     "X-Giggle-Session": "test-session-2"},
            timeout=30, trust_env=False)
        t_a.join(timeout=30)
        t_b.join(timeout=30)
        r_a, r_b = res["a"], res["b"]
        h1 = _health()
        codes = {getattr(r_a, "status_code", None),
                 getattr(r_b, "status_code", None), r_c.status_code}
        check("queued replacement: A answers 499",
              getattr(r_a, "status_code", None) == 499,
              f"{getattr(r_a, 'status_code', r_a)}")
        check("queued replacement: exactly one of B/C completes, "
              "the other answers 499",
              codes == {200, 499},
              f"A {getattr(r_a, 'status_code', r_a)} "
              f"B {getattr(r_b, 'status_code', r_b)} C {r_c.status_code}")
        check("renders_cancelled +2 (A + the abandoned one)",
              h1.get("renders_cancelled", 0) - h0.get("renders_cancelled", 0) == 2,
              f"{h0.get('renders_cancelled')} -> {h1.get('renders_cancelled')}")

        # different tokens queue in order: neither cancels the
        # other, both complete, the counter does not move.
        h0 = _health()
        res = {}
        t_a = _post_thread(res, "a", CEL, "test-session-3a")
        time.sleep(0.1)
        r_b = _post_session(CEL, "test-session-3b")
        t_a.join(timeout=30)
        r_a = res["a"]
        h1 = _health()
        check("different tokens: both complete 200",
              getattr(r_a, "status_code", None) == 200
              and r_b.status_code == 200,
              f"A {getattr(r_a, 'status_code', r_a)} "
              f"B {r_b.status_code}")
        check("different tokens: cancelled counter does not move",
              h1.get("renders_cancelled", 0) == h0.get("renders_cancelled", 0),
              f"{h0.get('renders_cancelled')} -> {h1.get('renders_cancelled')}")

        # no token behaves as today: an untokened render completes
        # 200 and is never cancelled by a tokened one behind it.
        h0 = _health()
        res = {}
        t_a = _post_thread(res, "a", CEL, None)
        time.sleep(0.1)
        r_b = _post_session(CEL, "test-session-4")
        t_a.join(timeout=30)
        r_a = res["a"]
        h1 = _health()
        check("untokened render completes 200 despite a tokened queue",
              getattr(r_a, "status_code", None) == 200
              and r_b.status_code == 200,
              f"A {getattr(r_a, 'status_code', r_a)} "
              f"B {r_b.status_code}")
        check("untokened render is not counted cancelled",
              h1.get("renders_cancelled", 0) == h0.get("renders_cancelled", 0),
              f"{h0.get('renders_cancelled')} -> {h1.get('renders_cancelled')}")

        # preview: same-token abandon ends the first stream early
        # (no final octet-stream part) and the second completes
        # with one. previews_cancelled moves by one.
        def _post_preview_stream(dsl_text, session):
            body, ctype = _mp_sidecar_render(dsl_text, 1200, 800)
            headers = {"Content-Type": ctype}
            if session is not None:
                headers["X-Giggle-Session"] = session
            with httpx.stream("POST", SIDECAR_URL + "/preview",
                              content=body, headers=headers,
                              timeout=30, trust_env=False) as r:
                return r.status_code, r.read()

        h0 = _health()
        res = {}
        t_a = _post_thread(res, "a", CEL, "test-session-5",
                           url=SIDECAR_URL + "/preview")
        # the preview thread posts with _post_session, which reads
        # the whole body: reuse it, then check for the final part.
        time.sleep(0.1)
        code_b, body_b = _post_preview_stream(CEL, "test-session-5")
        t_a.join(timeout=30)
        r_a = res["a"]
        h1 = _health()
        check("same-token preview: second completes with final part",
              code_b == 200
              and b"application/octet-stream" in body_b,
              f"{code_b} final={b'application/octet-stream' in body_b}")
        check("same-token preview: first stream ends early, no final part",
              getattr(r_a, "status_code", None) == 200
              and b"application/octet-stream" not in r_a.content,
              f"{getattr(r_a, 'status_code', r_a)} "
              f"final={b'application/octet-stream' in getattr(r_a, 'content', b'')}")
        check("previews_cancelled +1 for the abandoned preview",
              h1.get("previews_cancelled", 0) - h0.get("previews_cancelled", 0) == 1,
              f"{h0.get('previews_cancelled')} -> {h1.get('previews_cancelled')}")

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
            # the counters are the sidecar's: with it down the
            # api reports them null, and still answers /health.
            check("api /health cancelled counters null (sidecar down)",
                  h.get("renderer", {}).get("sidecar", {}).get("renders_cancelled") is None
                  and h.get("renderer", {}).get("sidecar", {}).get("previews_cancelled") is None,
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
                # the merged counters equal the sidecar's own
                # /health values — the behaviour is observable
                # through the api, not only on the box.
                sh = httpx.get(SIDECAR_URL + "/health", timeout=5,
                               trust_env=False).json()
                check("api /health carries the sidecar cancelled counters",
                      h.get("renderer", {}).get("sidecar", {}).get("renders_cancelled")
                      == sh.get("renders_cancelled")
                      and h.get("renderer", {}).get("sidecar", {}).get("previews_cancelled")
                      == sh.get("previews_cancelled"),
                      f"api={h.get('renderer')} sidecar={sh}")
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

                # session token through the api: two overlapping
                # /render calls with the same session header — the
                # first is superseded (499), the second completes,
                # and the sidecar's cancelled counter moves by
                # exactly one, which proves the header reached the
                # sidecar (the api-side guard alone would stop A
                # before the sidecar only if A were still
                # validating; the 500ms delay puts A in the sidecar
                # main render first).
                def _api_render(session, results, key):
                    try:
                        results[key] = httpx.post(
                            API_BASE + "/render",
                            files={"image": ("tower.png", buf.getvalue(), "image/png")},
                            data={"dsl": CEL, "seed": "343"}, timeout=60,
                            headers={"X-Giggle-Session": session} if session else {},
                            trust_env=False)
                    except Exception as e:  # noqa: BLE001 — thread errors are data
                        results[key] = e

                h0 = httpx.get(SIDECAR_URL + "/health", timeout=5,
                               trust_env=False).json()
                res = {}
                t_a = threading.Thread(
                    target=_api_render, args=("api-test-session", res, "a"),
                    daemon=True)
                t_a.start()
                time.sleep(0.5)
                r_b = httpx.post(
                    API_BASE + "/render",
                    files={"image": ("tower.png", buf.getvalue(), "image/png")},
                    data={"dsl": CEL, "seed": "343"}, timeout=60,
                    headers={"X-Giggle-Session": "api-test-session"},
                    trust_env=False)
                t_a.join(timeout=60)
                r_a = res["a"]
                h1 = httpx.get(SIDECAR_URL + "/health", timeout=5,
                               trust_env=False).json()
                check("api same-session: second /render completes 200",
                      r_b.status_code == 200,
                      f"{r_b.status_code} {r_b.text[:120]}")
                check("api same-session: first /render answers 499",
                      getattr(r_a, "status_code", None) == 499,
                      f"{getattr(r_a, 'status_code', r_a)} "
                      f"{getattr(r_a, 'text', '')[:120]}")
                check("api same-session: sidecar renders_cancelled +1",
                      h1.get("renders_cancelled", 0) - h0.get("renders_cancelled", 0) == 1,
                      f"{h0.get('renders_cancelled')} -> {h1.get('renders_cancelled')}")
                # and the api's merged counter moved with it.
                h_api = httpx.get(API_BASE + "/health", timeout=5,
                                  trust_env=False).json()
                check("api same-session: api /health renders_cancelled tracks the sidecar",
                      h_api.get("renderer", {}).get("sidecar", {}).get("renders_cancelled")
                      == h1.get("renders_cancelled"),
                      str(h_api.get("renderer")))

                # same-session preview: two overlapping
                # /preview/stream calls — the first stream ends
                # early with no final png part, the second
                # completes with one, and the cancelled counter
                # moves by one. the first stream must end CLEANLY
                # (a well-formed multipart body, closing delimiter
                # and all) — a superseded stream is not an error,
                # so the server must not abort the chunked body
                # mid-chunk (which a strict client reads as a
                # protocol error).
                def _api_preview(session, results, key):
                    try:
                        with httpx.stream(
                                "POST", API_BASE + "/preview/stream",
                                files={"image": ("tower.png", buf.getvalue(), "image/png")},
                                data={"dsl": CEL, "seed": "343"}, timeout=60,
                                headers={"X-Giggle-Session": session},
                                trust_env=False) as r:
                            results[key] = (r.status_code, r.read())
                    except Exception as e:  # noqa: BLE001 — thread errors are data
                        results[key] = e

                h0 = httpx.get(SIDECAR_URL + "/health", timeout=5,
                               trust_env=False).json()
                res = {}
                t_a = threading.Thread(
                    target=_api_preview, args=("api-test-session-p", res, "a"),
                    daemon=True)
                t_a.start()
                time.sleep(0.5)
                with httpx.stream(
                        "POST", API_BASE + "/preview/stream",
                        files={"image": ("tower.png", buf.getvalue(), "image/png")},
                        data={"dsl": CEL, "seed": "343"}, timeout=60,
                        headers={"X-Giggle-Session": "api-test-session-p"},
                        trust_env=False) as r_b:
                    code_b, body_b = r_b.status_code, r_b.read()
                t_a.join(timeout=60)
                r_a = res["a"]
                h1 = httpx.get(SIDECAR_URL + "/health", timeout=5,
                               trust_env=False).json()
                code_a, body_a = r_a if isinstance(r_a, tuple) else (None, b"")
                check("api same-session: second /preview/stream completes with a final png part",
                      code_b == 200 and b"Content-Type: image/png" in body_b,
                      f"{code_b} final={'image/png' in str(body_b[:2000])}")
                check("api same-session: first /preview/stream ends early with no final png part",
                      code_a == 200 and b"Content-Type: image/png" not in body_a,
                      f"{code_a} {r_a if not isinstance(r_a, tuple) else len(body_a)}")
                check("api same-session: first /preview/stream ends cleanly (closing delimiter present)",
                      code_a == 200 and body_a.rstrip().endswith(b"--"),
                      f"{code_a} tail={body_a[-40:]!r}" if isinstance(r_a, tuple) else str(r_a))
                check("api same-session: sidecar previews_cancelled +1",
                      h1.get("previews_cancelled", 0) - h0.get("previews_cancelled", 0) == 1,
                      f"{h0.get('previews_cancelled')} -> {h1.get('previews_cancelled')}")
                h_api = httpx.get(API_BASE + "/health", timeout=5,
                                  trust_env=False).json()
                check("api same-session: api /health previews_cancelled tracks the sidecar",
                      h_api.get("renderer", {}).get("sidecar", {}).get("previews_cancelled")
                      == h1.get("previews_cancelled"),
                      str(h_api.get("renderer")))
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
