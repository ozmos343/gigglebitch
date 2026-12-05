"""verify the gigglebitch cli is a thin client over the api.

self-contained: starts its own api server on port 8005 with an
isolated GIGGLE_DATA_DIR (no token, no harness), then runs the cli
as a subprocess (`python -m gigglebitch.cli run ...`).

checks:
  - --api-url <test server> --preset vhs_ghost -> exit 0, valid png
  - --api-url + --text with a custom palette saved for user "cli"
    -> exit 0, png differs from the dense render (the cli resolves
    palettes through the api, not the engine)
  - GIGGLE_API_URL env with no --api-url -> exit 0
  - --api-url dead + --no-local-api -> nonzero exit, says unreachable
  - --api-url dead, no flag -> the cli starts a local api instance
    itself, renders through it, exits 0, shuts it down; the local
    data dir (under a temp HOME) gains its own giggle.db — fresh
    seeds, not the test server's data
  - --preset with an unknown name -> nonzero exit, clean api error
  - the cli source never renders through the engine directly: no
    compile_dsl / pipeline.run / engine palette import in cli.py

usage:  .venv/bin/python test_cli.py
exit 0 on all pass, 1 on any failure.
"""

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

HERE = Path(__file__).resolve().parent
PORT = 8005
BASE = f"http://127.0.0.1:{PORT}"
DEMO = HERE.parent / "vercel-apps" / "gigglebitch" / "assets" / "demo-tower.webp"

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def png_ok(data: bytes) -> str:
    if not data.startswith(b"\x89PNG"):
        return "not a png"
    img = Image.open(io.BytesIO(data))
    img.load()
    return f"{img.format} {img.width}x{img.height}"


def wait_for(url, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(url, timeout=5, trust_env=False)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def run_cli(args, env_extra=None, timeout=180):
    env = dict(os.environ)
    env.pop("GIGGLE_API_URL", None)
    env.pop("GIGGLE_API_TOKEN", None)
    if env_extra:
        env.update(env_extra)
    out = subprocess.run(
        [sys.executable, "-m", "gigglebitch.cli"] + args,
        cwd=str(HERE), env=env, capture_output=True, text=True, timeout=timeout,
    )
    return out


def main():
    tmp = Path(tempfile.mkdtemp(prefix="giggle-cli-"))
    data_dir = tmp / "data"
    demo = tmp / "demo.webp"
    demo.write_bytes(DEMO.read_bytes())
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["GIGGLE_DATA_DIR"] = str(data_dir)
    env.pop("GIGGLE_API_TOKEN", None)
    env.pop("GIGGLE_OWNERS", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(HERE), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        if not wait_for(f"{BASE}/health"):
            check("server starts", False, "no /health in 60s")
            return 1
        _run(tmp, demo)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    if failures:
        print(f"\n{len(failures)} FAILURES: {failures}")
        return 1
    print("\nall cli checks passed")
    return 0


def _run(tmp, demo):
    out1 = tmp / "out1.png"
    r = run_cli(["run", str(demo), "-o", str(out1), "--preset", "vhs_ghost",
                 "--api-url", BASE])
    check("cli --api-url --preset -> exit 0, valid png",
          r.returncode == 0 and out1.exists() and png_ok(out1.read_bytes()).startswith("PNG"),
          f"rc={r.returncode} {r.stdout[-200:]} {r.stderr[-200:]}")

    # a custom palette for the cli's default user id (0), resolved via the api
    with httpx.Client(base_url=BASE, timeout=60, trust_env=False) as c:
        c.post("/palettes", json={"name": "inkblot", "chars": " .#@",
                                  "scope": "user", "user_id": "0"})
    out2 = tmp / "out2.png"
    r = run_cli(["run", str(demo), "-o", str(out2), "--text",
                 'layer ascii palette inkblot cell 10 fade normal', "--api-url", BASE])
    out3 = tmp / "out3.png"
    r3 = run_cli(["run", str(demo), "-o", str(out3), "--text",
                  'layer ascii palette dense cell 10 fade normal', "--api-url", BASE])
    check("cli --text with a custom palette -> exit 0, png differs from dense",
          r.returncode == 0 and r3.returncode == 0 and out2.exists() and out3.exists()
          and png_ok(out2.read_bytes()).startswith("PNG")
          and out2.read_bytes() != out3.read_bytes(),
          f"rc={r.returncode}/{r3.returncode} {r.stderr[-200:]}")

    out4 = tmp / "out4.png"
    r = run_cli(["run", str(demo), "-o", str(out4), "--preset", "vhs_ghost"],
                env_extra={"GIGGLE_API_URL": BASE})
    check("cli GIGGLE_API_URL env (no --api-url) -> exit 0, valid png",
          r.returncode == 0 and out4.exists() and png_ok(out4.read_bytes()).startswith("PNG"),
          f"rc={r.returncode} {r.stderr[-200:]}")

    out5 = tmp / "out5.png"
    r = run_cli(["run", str(demo), "-o", str(out5), "--preset", "vhs_ghost",
                 "--api-url", "http://127.0.0.1:9", "--no-local-api"])
    check("cli dead api + --no-local-api -> nonzero exit, says unreachable",
          r.returncode != 0 and "unreachable" in (r.stdout + r.stderr).lower()
          and not out5.exists(),
          f"rc={r.returncode} {r.stdout[-200:]} {r.stderr[-200:]}")

    fake_home = tmp / "fakehome"
    fake_home.mkdir()
    out6 = tmp / "out6.png"
    r = run_cli(["run", str(demo), "-o", str(out6), "--preset", "vhs_ghost",
                 "--api-url", "http://127.0.0.1:9"],
                env_extra={"HOME": str(fake_home)})
    local_db = fake_home / ".gigglebitch-data" / "giggle.db"
    check("cli dead api, fallback on -> starts a local api, renders, exits 0",
          r.returncode == 0 and out6.exists() and png_ok(out6.read_bytes()).startswith("PNG")
          and "local api" in (r.stdout + r.stderr).lower(),
          f"rc={r.returncode} {r.stdout[-300:]} {r.stderr[-300:]}")
    check("fallback local instance has its own data dir + sqlite (not the main data)",
          local_db.exists(), f"{local_db}")
    if local_db.exists():
        import sqlite3
        conn = sqlite3.connect(str(local_db))
        n = conn.execute("SELECT COUNT(*) FROM palettes WHERE system=1").fetchone()[0]
        conn.close()
        check("fallback local instance seeded its own 16 system palettes",
              n == 16, f"system={n}")

    out7 = tmp / "out7.png"
    r = run_cli(["run", str(demo), "-o", str(out7), "--preset", "nope123",
                 "--api-url", BASE])
    check("cli unknown preset -> nonzero exit, clean api error",
          r.returncode != 0 and "nope123" in (r.stdout + r.stderr),
          f"rc={r.returncode} {r.stdout[-200:]} {r.stderr[-200:]}")

    src = (HERE / "gigglebitch" / "cli.py").read_text(encoding="utf-8")
    check("cli never renders through the engine directly (no compile_dsl/pipeline.run/engine import)",
          "compile_dsl" not in src and "pipeline.run" not in src
          and "from gigglebitch.dsl" not in src and "from gigglebitch.filters" not in src
          and "PALETTES" not in src,
          "")


if __name__ == "__main__":
    sys.exit(main())
