"""verify builder correlation ids end to end.

the bot sends one X-Request-ID per user message / turn attempt; the
api middleware accepts it (or generates one), echoes it on the
response, and every log line for that request carries [rid=...] —
including the turn lifecycle lines, which run off the event loop in
a to_thread worker. this test proves the id survives that hop and
that both sides log it, using the same stub harness + live server
pattern as test_builder.py.

also checks, in-process, that a failed bot api call logs the full
exception (traceback) with its rid — the text that was missing
entirely on Dec 6, when the bot reported "could not reach the
gigglebitch api:" with no cause and kept no logs at all.

usage:  .venv/bin/python test_request_id.py
exit 0 on all pass, 1 on any failure.
"""

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_builder import StubHarness  # noqa: E402 — same stub harness

PORT = 8002
BASE = f"http://127.0.0.1:{PORT}"
STUB_PORT = 18098
STUB_URL = f"http://127.0.0.1:{STUB_PORT}"
USER = "111111"
TOKEN = "request-id-test-token"
RID = "testrid001ab"  # 12 hex chars, like the bot generates

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def _wait_up(client, timeout=20):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            if client.get("/health", timeout=5).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def main():
    data_dir = Path(tempfile.mkdtemp(prefix="giggle-rid-test-"))
    err_file = tempfile.NamedTemporaryFile(prefix="giggle-rid-server-",
                                          suffix=".log", delete=False)
    err_path = Path(err_file.name)
    err_file.close()
    stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), StubHarness)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    server_env = dict(os.environ, PYTHONHASHSEED="0", HARNESS_URL=STUB_URL,
                      GIGGLE_API_TOKEN=TOKEN, GIGGLE_API_URL=BASE,
                      GIGGLE_DATA_DIR=str(data_dir))
    err_fh = open(err_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=HERE, env=server_env, stdout=subprocess.DEVNULL, stderr=err_fh)
    try:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        with httpx.Client(base_url=BASE, timeout=30, trust_env=False) as c:
            check("server comes up", _wait_up(c), "")
            r = c.get("/health", headers={**headers, "X-Request-ID": RID})
            check("health echoes a sent X-Request-ID",
                  r.status_code == 200 and r.headers.get("x-request-id") == RID,
                  f"{r.status_code} {r.headers.get('x-request-id')}")
            r = c.get("/health", headers=headers)
            gen = r.headers.get("x-request-id", "")
            check("health without X-Request-ID gets one generated",
                  r.status_code == 200 and re.fullmatch(r"[0-9a-f]{12}", gen or "") is not None,
                  f"{r.status_code} {gen!r}")
            r = c.post("/builder/sessions", data={"user_id": USER},
                       headers={**headers, "X-Request-ID": RID})
            check("create session with rid", r.status_code == 201, r.text[:200])
            sid = r.json().get("id", "")
            r = c.post(f"/builder/sessions/{sid}/turn",
                       json={"user_id": USER, "message": "add a cel-shading group to this preset"},
                       headers={**headers, "X-Request-ID": RID}, timeout=120)
            check("turn with rid", r.status_code == 200, r.text[:200])
            check("turn response names a model",
                  bool(r.json().get("model")) and "tools_used" in r.json(),
                  r.text[:200])
            r = c.post(f"/builder/sessions/{sid}/close", json={"user_id": USER},
                       headers={**headers, "X-Request-ID": RID})
            check("close session with rid", r.status_code == 200, r.text[:200])
        err_fh.flush()
        time.sleep(0.5)  # let the server flush its stderr
        server_log = err_path.read_text(errors="replace")
        rid_lines = [ln for ln in server_log.splitlines() if f"[rid={RID}]" in ln]
        check("api log: http line carries the rid",
              any("http GET /health -> 200" in ln for ln in rid_lines),
              f"{len(rid_lines)} rid lines")
        check("api log: turn start carries the rid (into run_turn)",
              any("turn start session=" in ln for ln in rid_lines),
              "")
        check("api log: turn ok carries the rid (out of the to_thread worker)",
              any("turn ok session=" in ln for ln in rid_lines),
              "")
        check("api log: turn done carries the rid",
              any("turn done session=" in ln for ln in rid_lines),
              "")
        check("api log: session created/closed carry the rid",
              any("session created id=" in ln for ln in rid_lines)
              and any("session closed id=" in ln for ln in rid_lines),
              "")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        err_fh.close()
        stub.shutdown()
        shutil.rmtree(data_dir, ignore_errors=True)
        err_path.unlink(missing_ok=True)

    # bot side, in-process: a failed api call logs the full exception
    # with its rid. the api url is a closed port, so the call fails
    # immediately with a connection error.
    os.environ["DISCORD_TOKEN"] = "x"
    os.environ["GIGGLE_API_URL"] = "http://127.0.0.1:9"
    import bot as bot_mod
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    capture = _Capture()
    bot_mod.log.addHandler(capture)
    try:
        asyncio.run(bot_mod._api_post("/builder/sessions/x/turn",
                                      json_body={"user_id": USER, "message": "hi"},
                                      request_id=RID))
        check("bot: failed api call raises", False, "no exception raised")
    except Exception as e:
        check("bot: failed api call raises", True, type(e).__name__)
    bot_mod.log.removeHandler(capture)
    failed = [r for r in records
              if f"rid={RID}" in r.getMessage() and r.levelno >= logging.ERROR]
    check("bot log: failed call logged with rid + traceback",
          len(failed) == 1 and failed[0].exc_info is not None,
          f"{len(failed)} error records")
    check("bot log: failure line names the call",
          failed and "api POST /builder/sessions/x/turn" in failed[0].getMessage(),
          failed[0].getMessage() if failed else "")

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all request-id checks passed")


if __name__ == "__main__":
    main()
