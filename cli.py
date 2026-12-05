# gigglebitch/cli.py — the gigglebitch cli is a thin client over the api,
# exactly like the discord bot. it never renders through the engine
# directly: it posts to POST /render and the api resolves presets and
# palettes (user > server > global) and runs the engine itself.
#
# api selection, in order:
#   1. --api-url flag
#   2. GIGGLE_API_URL env (same as the bot)
#   3. the main instance, http://54.204.96.124:8000
# the main host is the default, never the only option — point the cli
# at any instance, including one you run yourself (see README).
#
# if the configured api is unreachable, the cli starts a local api
# instance itself (uvicorn on localhost, an ephemeral port, data in
# ~/.gigglebitch-data) and renders through that, then shuts it down.
# --no-local-api disables the fallback: unreachable api, hard failure.
# a locally-started instance has its own data — fresh seeds, its own
# sqlite, not the main instance's library/presets/palettes — so a
# render works, but your saved stuff from the main instance is not
# there. that is the intended consequence of one code path, not a bug.
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import click
import httpx

MAIN_API_URL = "http://54.204.96.124:8000"
HEALTH_TIMEOUT_S = 3.0
LOCAL_START_TIMEOUT_S = 15.0
LOCAL_DATA_DIR = Path.home() / ".gigglebitch-data"


def _api_url(flag_url: str | None) -> str:
    return (flag_url or os.environ.get("GIGGLE_API_URL") or MAIN_API_URL).rstrip("/")


def _headers() -> dict:
    token = os.environ.get("GIGGLE_API_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def _health_ok(base_url: str) -> bool:
    try:
        r = httpx.get(f"{base_url}/health", timeout=HEALTH_TIMEOUT_S, trust_env=False)
        return r.status_code == 200
    except Exception:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_local_api():
    """spawn a local api instance for this render. returns
    (base_url, proc). the caller shuts it down afterwards."""
    # cli.py sits next to server.py at the api repo root (it used to
    # live in gigglebitch/cli.py, one level down, when parent.parent
    # was right — the split moved it up, so the root is parent now).
    project_root = Path(__file__).resolve().parent
    port = _free_port()
    LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["GIGGLE_DATA_DIR"] = str(LOCAL_DATA_DIR)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(project_root), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    t0 = time.time()
    while time.time() - t0 < LOCAL_START_TIMEOUT_S:
        if proc.poll() is not None:
            raise RuntimeError("local api exited during startup")
        if _health_ok(base_url):
            return base_url, proc
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(f"local api did not answer /health in {LOCAL_START_TIMEOUT_S}s")


def _stop_local_api(proc) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()


def _render(base_url: str, image_bytes: bytes, filename: str,
            preset: str | None, dsl_text: str | None, seed: int,
            user_id: str) -> bytes:
    data = {"seed": str(seed), "user_id": user_id}
    if preset:
        data["preset"] = preset
    else:
        data["dsl"] = dsl_text or ""
    try:
        r = httpx.post(
            f"{base_url}/render",
            files={"image": (filename, image_bytes, "application/octet-stream")},
            data=data, headers=_headers(), timeout=300, trust_env=False,
        )
    except Exception as e:
        raise RuntimeError(f"could not reach the api at {base_url}: {e}") from e
    if r.status_code != 200:
        try:
            detail = r.json().get("detail") or r.text
            errors = r.json().get("errors") or []
        except Exception:
            detail, errors = r.text, []
        msg = f"api refused the render ({r.status_code}): {detail}"
        if errors and errors[0] != detail:
            msg += f" — {'; '.join(errors)}"
        raise RuntimeError(msg)
    return r.content


@click.group()
def main():
    """gigglebitch image pipeline — a thin client over the gigglebitch api."""
    pass


@main.command()
@click.argument("input_path", type=click.Path(exists=True))
@click.option("-o", "--output", "output_path", required=True, type=click.Path())
@click.option("-s", "--seed", default=0, help="Random seed for effects")
@click.option("-p", "--preset", help="Run a preset by name (resolved by the api)")
@click.option("-d", "--dsl", type=click.Path(exists=True), help="Run a custom pipeline from a DSL script file")
@click.option("-t", "--text", help="Run a custom pipeline from inline DSL text")
@click.option("--api-url", default=None,
              help="Api base url (default: $GIGGLE_API_URL, else the main instance)")
@click.option("--user-id", default="0",
              help="User id the api resolves presets/palettes for. default 0 "
                   "is the cli's own identity on that instance — pass your "
                   "discord id to use your saved palettes/presets")
@click.option("--no-local-api", is_flag=True, default=False,
              help="Do not start a local api if the configured one is unreachable — fail instead")
def run(input_path, output_path, seed, preset, dsl, text,
        api_url, user_id, no_local_api):
    """Process an image using a preset, a DSL file, or inline DSL text."""
    if sum(bool(x) for x in (preset, dsl, text)) != 1:
        click.echo("Error: Must specify exactly one of --preset, --dsl, or --text", err=True)
        sys.exit(1)
    dsl_text = None
    if dsl:
        try:
            dsl_text = Path(dsl).read_text(encoding="utf-8")
        except Exception as e:
            click.echo(f"Error reading DSL file: {e}", err=True)
            sys.exit(1)
    elif text:
        dsl_text = text
    try:
        image_bytes = Path(input_path).read_bytes()
    except Exception as e:
        click.echo(f"Error reading image: {e}", err=True)
        sys.exit(1)

    base_url = _api_url(api_url)
    local_proc = None
    if not _health_ok(base_url):
        if no_local_api:
            click.echo(
                f"Error: api at {base_url} is unreachable "
                f"(no /health in {HEALTH_TIMEOUT_S}s) and --no-local-api is set.",
                err=True)
            sys.exit(1)
        click.echo(f"api at {base_url} is unreachable — starting a local api instance...")
        try:
            base_url, local_proc = _start_local_api()
        except Exception as e:
            click.echo(f"Error: {e}", err=True)
            sys.exit(1)
        click.echo(f"local api up at {base_url} (data in {LOCAL_DATA_DIR}) — "
                   "fresh seeds, your saved stuff from the main instance is not here.")
    try:
        click.echo(f"Processing {input_path} with seed={seed} via {base_url}...")
        png = _render(base_url, image_bytes, Path(input_path).name,
                      preset, dsl_text, seed, user_id)
    except Exception as e:
        click.echo(f"Error processing pipeline: {e}", err=True)
        sys.exit(1)
    finally:
        if local_proc is not None:
            _stop_local_api(local_proc)
    try:
        Path(output_path).write_bytes(png)
    except Exception as e:
        click.echo(f"Error writing output: {e}", err=True)
        sys.exit(1)
    click.echo(f"Saved glitched image to {output_path}")


if __name__ == "__main__":
    main()
