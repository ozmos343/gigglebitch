"""verify gigglebitch sqlite storage: legacy migration + deploy survival.

self-contained: starts its own api server on port 8002 with an
isolated GIGGLE_DATA_DIR, so nothing here touches the project's
data-local dir or the live box.

checks:
  - migration: legacy fixture files (library/index.json + png,
    presets-user/*.glitch, presets/user/<uid>/*.glitch,
    presets/server/<gid>/*.glitch) import into sqlite on first
    start, ids/lineage/owner/scope preserved, legacy files left
    alone (not deleted), re-running the migration imports nothing
    twice
  - deploy survival: add a library entry + a user preset, render
    two variations from the same image_id with NO re-upload, then
    simulate a redeploy with the OLD wipe-y rsync command
    (rsync -a --delete of a code tree whose data/ is empty, the
    command that used to delete live entries) over the live code
    tree, restart the server, and assert the entry + preset are
    STILL there — because the data dir lives outside the code tree
  - global seed: the demo tower is seeded as global `tower` on
    first start, idempotent on restart

usage:  .venv/bin/python test_storage.py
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
PORT = 8002
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "storage-test-token"
USER = "111111"
OTHER = "222222"
GUILD = "333333"
DSL = 'layer channel_shift amount 0.03 fade screen 0.8\nlayer scanline bands 10 fade normal'
DEMO = Path.home() / "workspace/vercel-apps/gigglebitch/assets/demo-tower.webp"

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def red_png():
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def wait_for_health(c, timeout=60):
    for _ in range(int(timeout * 2)):
        try:
            if c.get("/health").status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def start_server(data_dir):
    env = dict(os.environ, PYTHONHASHSEED="0", GIGGLE_API_TOKEN=TOKEN,
               GIGGLE_API_URL=BASE, GIGGLE_DATA_DIR=str(data_dir),
               GIGGLE_OWNERS=USER)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=HERE, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc, env


def main():
    tmp = Path(tempfile.mkdtemp(prefix="giggle-storage-test-"))
    data_dir = tmp / "data"
    try:
        _migration(tmp)
        _deploy_survival(tmp, data_dir)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all storage checks passed")


def _migration(tmp):
    """legacy fixture import, in-process (this process sets
    GIGGLE_DATA_DIR before importing store, so the store under test
    is the isolated one)."""
    os.environ["GIGGLE_DATA_DIR"] = str(tmp / "mig-data")
    sys.path.insert(0, str(HERE))
    import store

    fixture = tmp / "legacy-fixture"
    lib = fixture / "library" / "user" / USER
    lib.mkdir(parents=True)
    png = red_png()
    (lib / "old-tower.png").write_bytes(png)
    (fixture / "library" / "index.json").write_text(json.dumps({
        f"user:{USER}:old-tower": {
            "id": "old-tower", "scope": "user", "owner_id": USER,
            "guild_id": None, "source_id": None, "preset": None,
            "dsl": None, "seed": None, "slug": None,
            "created_at": "2026-12-04T00:00:00+00:00",
            "width": 400, "height": 300, "bytes": len(png),
            "path": f"user/{USER}/old-tower.png",
        },
    }))
    (fixture / "presets-user").mkdir(parents=True)
    (fixture / "presets-user" / "old-preset.glitch").write_text(DSL)
    scoped = fixture / "presets" / "user" / USER
    scoped.mkdir(parents=True)
    (scoped / "scoped-preset.glitch").write_text(DSL)
    srv = fixture / "presets" / "server" / GUILD
    srv.mkdir(parents=True)
    (srv / "server-preset.glitch").write_text(DSL)

    report = store.init_store()
    check("migration: init seeds 77 globals", report.get("seeded_globals") == 77,
          str(report.get("seeded_globals")))
    check("migration: demo tower seeded as global tower",
          report.get("seeded_global_tower") is True, str(report))
    report = store.migrate_legacy(fixture)
    check("migration: library entry imported",
          store.library_get("user", USER, "old-tower") is not None,
          str(store.library_get("user", USER, "old-tower")))
    entry = store.library_get("user", USER, "old-tower")
    check("migration: entry image bytes are the fixture png",
          entry is not None and store.library_image_path(entry).read_bytes() == png,
          "")
    check("migration: legacy unscoped preset imported",
          "old-preset" in store.presets_by_scope("user", ""), "")
    check("migration: scoped user preset imported",
          "scoped-preset" in store.presets_by_scope("user", USER), "")
    check("migration: server preset imported",
          "server-preset" in store.presets_by_scope("server", GUILD), "")
    check("migration: legacy files left alone (not deleted)",
          (lib / "old-tower.png").exists()
          and (fixture / "presets-user" / "old-preset.glitch").exists(), "")
    report2 = store.migrate_legacy(fixture)
    check("migration: re-running imports nothing twice",
          report2.get("library_imported", 0) == 0 and report2.get("presets_imported", 0) == 0,
          str(report2))
    check("migration: global tower seed is idempotent on re-init",
          store.seed_global_library() is False, "")


def _deploy_survival(tmp, data_dir):
    demo = DEMO.read_bytes()
    headers = {"Authorization": f"Bearer {TOKEN}"}

    # a pristine copy of the code tree — the redeploy source. live
    # data subdirs are excluded (as the deploy command excludes them);
    # shipped presets in data/presets/*.glitch ARE included.
    pristine = tmp / "pristine"
    excludes = ["--exclude=.venv", "--exclude=__pycache__", "--exclude=.env",
                "--exclude=data-local", "--exclude=data/library",
                "--exclude=data/presets-user", "--exclude=data/presets/user",
                "--exclude=data/presets/server", "--exclude=data/builder",
                # rust build artifacts: the crate's target dir is ~500 MB
                # and must never ship (Dec 5, 2026 — it filled /tmp and
                # broke this test with rsync exit 11).
                "--exclude=rust/gigglebitch-core/target"]
    subprocess.run(["rsync", "-a", *excludes, f"{HERE}/", f"{pristine}/"],
                   check=True, capture_output=True)

    proc, _env = start_server(data_dir)
    try:
        with httpx.Client(base_url=BASE, timeout=120, trust_env=False) as c:
            check("deploy: server up", wait_for_health(c), "")
            r = c.get("/health", headers=headers)
            check("deploy: global tower seeded on first start",
                  r.json().get("migration", {}).get("seeded_global_tower") is True,
                  str(r.json().get("migration")))
            r = c.post("/library", data={"user_id": USER, "id": "survive-tower"},
                       files={"image": ("demo-tower.webp", demo, "image/webp")},
                       headers=headers)
            check("deploy: add survive-tower -> 201", r.status_code == 201, r.text[:200])
            r = c.post("/presets", json={"name": "survive-preset", "dsl": DSL,
                                         "scope": "user", "user_id": USER}, headers=headers)
            check("deploy: save survive-preset -> 201", r.status_code == 201, r.text[:200])
            # two variations from the same image_id, no re-upload
            r1 = c.post("/render", data={"preset": "vhs_ghost", "seed": 343, "user_id": USER,
                                         "image_id": "survive-tower"}, headers=headers)
            r2 = c.post("/render", data={"preset": "wet_socks", "seed": 343, "user_id": USER,
                                         "image_id": "survive-tower"}, headers=headers)
            check("deploy: two variations from one image_id, no re-upload",
                  r1.status_code == 200 and r2.status_code == 200
                  and r1.content != r2.content, f"{r1.status_code} {r2.status_code}")
            r = c.get("/library/survive-tower", params={"scope": "user", "owner_id": USER},
                      headers=headers)
            check("deploy: entry still listed before redeploy", r.status_code == 200, r.text[:200])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    # simulate the redeploy with the OLD wipe-y command: rsync --delete
    # of a code tree whose live data is empty, over the live code tree.
    # the data dir is outside the code tree, so this must not touch it.
    subprocess.run(["rsync", "-a", "--delete", *excludes,
                    f"{pristine}/", f"{HERE}/"],
                   check=True, capture_output=True)

    proc, _env = start_server(data_dir)
    try:
        with httpx.Client(base_url=BASE, timeout=120, trust_env=False) as c:
            check("deploy: server up after redeploy", wait_for_health(c), "")
            r = c.get("/library/survive-tower", params={"scope": "user", "owner_id": USER},
                      headers=headers)
            check("deploy: library entry SURVIVED the redeploy",
                  r.status_code == 200 and r.json().get("id") == "survive-tower", r.text[:200])
            r = c.get("/presets/survive-preset", params={"user_id": USER}, headers=headers)
            check("deploy: user preset SURVIVED the redeploy",
                  r.status_code == 200 and r.json().get("source") == "user", r.text[:200])
            r = c.post("/render", data={"preset": "vhs_ghost", "seed": 343, "user_id": USER,
                                        "image_id": "survive-tower"}, headers=headers)
            check("deploy: reglitch still works after redeploy",
                  r.status_code == 200, r.text[:200] if r.status_code != 200 else "")
            r = c.get("/library/tower", params={"owner_id": OTHER, "guild_id": GUILD},
                      headers=headers)
            check("deploy: seeded global tower still resolves after redeploy",
                  r.status_code == 200 and r.json().get("scope") == "global", r.text[:200])
            # cleanup, then counts back to 0 (except the seeded global tower)
            c.delete("/library/survive-tower", params={"scope": "user", "owner_id": USER},
                     headers=headers)
            c.delete("/presets/survive-preset", params={"scope": "user", "user_id": USER},
                     headers=headers)
            r = c.get("/health", headers=headers)
            check("deploy: library back to 0 after cleanup",
                  r.json().get("library_entries") == 1,  # the seeded global tower
                  str(r.json().get("library_entries")))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
