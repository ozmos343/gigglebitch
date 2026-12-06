"""gigglebitch storage — sqlite metadata + png files on disk, all under
GIGGLE_DATA_DIR, outside the deploy tree.

layout (pinned 2026-12-04, after a deploy wiped the old file-based
library that lived inside the deploy tree):
  $GIGGLE_DATA_DIR/
    giggle.db                  — the single sqlite file (library + presets)
    library/user/<user_id>/<id segments>.png    — personal entries
    library/server/<guild_id>/<id segments>.png — server-shared entries
    builder/sessions.json      — builder sessions (24h ttl)
    builder/images/  builder/previews/          — ephemeral builder files
    legacy/                        — moved-aside old data/ on first migration
  presets: NO files in the data dir. dsl text lives in sqlite only.
  the 69 shipped globals are seeded from the installed engine
  package (gigglebitch/shipped_presets/*.glitch, plus the 8 builtins
  from gigglebitch.presets).
  palettes: character strings in sqlite only (palettes table). the
  16 shipped palettes are seeded as system rows (scope=global,
  owner_id='system', system=1) from the engine's PALETTES dict —
  the table is the source of truth, the dict is only the seed.

  images are stored as content-addressed blobs under
  $GIGGLE_DATA_DIR/blobs/<first 2 hex>/<blob id>.png; a library row
  points at a blob id, and a blob file is deleted only when no row
  references it any more. the human-readable id/lineage
  (tower/vhs_ghost) is the addressing oz sees; blobs are internal.

  three ways into the server library (do not collapse them):
  1. share by REFERENCE (default): the server row points at the
     SAME blob as the personal entry — no byte copy. lifecycle is
     LINKED: deleting the personal entry deletes the server
     reference too. unshare removes just the pointer.
  2. share by COPY (copy=true): the server row gets its OWN blob
     (same bytes, separate blob id). lifecycle is DETACHED: the
     server copy stays even if the personal entry is deleted.
  3. upload DIRECTLY to the server library: stored straight into
     library/server/<guild_id>/, never creates a personal entry.
     only the uploader can delete/unshare it.

there are three library scopes — user, server, and global. the
global library is seeded with the demo tower on first start (see
seed_global_library) and otherwise starts empty; resolution for
an id is user > server > global. scope first, then owner, then
id segments, so a user id can never collide with a guild id.

migration: on startup, legacy files are imported if found, in
  $GIGGLE_DATA_DIR/legacy/  (the box's old data/ moved there before
  the first sqlite deploy) and in <code>/data/ (local dev / tests):
    library/index.json + <scope>/<owner>/<id>.png files
    presets-user/*.glitch            (legacy unscoped user presets)
    presets/user/<uid>/*.glitch     (scoped user presets)
    presets/server/<gid>/*.glitch   (scoped server presets)
  legacy files are left alone — the migration never deletes them.
  it is idempotent: re-running it inserts nothing twice.
"""

import json
import os
import re
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# data dir: env var, else a data-local dir under the project (local dev).
# on the ec2 box the .env sets GIGGLE_DATA_DIR=/home/ubuntu/gigglebitch-data.
# never point this at the code tree's data/ — that is the deploy tree,
# and deploys must never touch live data.
DATA_DIR = Path(os.environ.get("GIGGLE_DATA_DIR") or (BASE_DIR / "data-local")).resolve()
DB_PATH = DATA_DIR / "giggle.db"
LIBRARY_DIR = DATA_DIR / "library"
BLOBS_DIR = DATA_DIR / "blobs"
BUILDER_DIR = DATA_DIR / "builder"
LEGACY_CODE_DATA = BASE_DIR / "data"

_lock = threading.Lock()
LAST_MIGRATION: dict = {"ran": False}


class StoreError(Exception):
    """a storage failure with an http status the api should return."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect():
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _init_schema(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS library (
            scope TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            id TEXT NOT NULL,
            guild_id TEXT,
            source_id TEXT,
            preset TEXT,
            dsl TEXT,
            seed INTEGER,
            slug TEXT,
            shared_by TEXT,
            created_at TEXT,
            width INTEGER,
            height INTEGER,
            bytes INTEGER,
            path TEXT NOT NULL,
            PRIMARY KEY (scope, owner_id, id)
        );
        CREATE TABLE IF NOT EXISTS presets (
            scope TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            name TEXT NOT NULL,
            dsl TEXT NOT NULL,
            source TEXT NOT NULL,
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (scope, owner_id, name)
        );
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS palettes (
            scope TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            name TEXT NOT NULL,
            chars TEXT NOT NULL,
            shared_by TEXT,
            created_at TEXT,
            updated_at TEXT,
            system INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (scope, owner_id, name)
        );
        """
    )
    # pre-blob databases (created before the blob redesign) gain the
    # new columns; rows are backfilled in init_store().
    cols = {r[1] for r in conn.execute("PRAGMA table_info(library)").fetchall()}
    for col, ddl in (
        ("blob_id", "TEXT"),
        ("mode", "TEXT"),
        ("ref_of", "TEXT"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE library ADD COLUMN {col} {ddl}")
    # databases created before system palettes gain the flag column;
    # the seed below marks the shipped rows as system.
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(palettes)").fetchall()}
    if "system" not in pcols:
        conn.execute("ALTER TABLE palettes ADD COLUMN system INTEGER NOT NULL DEFAULT 0")
    # databases created before palette default modes gain the column:
    # NULL means "no default set" and the palette reads as ramp.
    if "default_mode" not in pcols:
        conn.execute("ALTER TABLE palettes ADD COLUMN default_mode TEXT")


def _count_layers(dsl_text: str) -> int:
    """display count for a preset's listing: block and alias
    definitions count 0, reference lines count 1 — the same rule
    the parser enforces. delegated to the dsl so the two can never
    disagree."""
    from gigglebitch.dsl import count_layers
    return count_layers(dsl_text)


def _entry_from_row(row) -> dict:
    entry = {
        "id": row["id"],
        "scope": row["scope"],
        # for server entries the api historically reports owner_id as
        # the contributor who shared it, not the guild the entry is
        # keyed under — keep that shape so /library share/unshare
        # ownership checks keep working. global entries work the same
        # way: owner_id is the adder (recorded as shared_by).
        "owner_id": row["shared_by"] if row["scope"] in ("server", "global") and row["shared_by"] else row["owner_id"],
        "guild_id": row["guild_id"],
        "source_id": row["source_id"],
        "preset": row["preset"],
        "dsl": row["dsl"],
        "seed": row["seed"],
        "slug": row["slug"],
        "created_at": row["created_at"],
        "width": row["width"],
        "height": row["height"],
        "bytes": row["bytes"],
        "path": row["path"],
    }
    if row["shared_by"]:
        entry["shared_by"] = row["shared_by"]
    try:
        entry["blob_id"] = row["blob_id"]
        entry["share_mode"] = row["mode"]
    except Exception:
        pass
    return entry


def library_image_path(entry: dict) -> Path:
    # blobs live under $GIGGLE_DATA_DIR/blobs/; pre-blob rows keep
    # their old library/<scope>/<owner>/<id>.png path.
    path = entry["path"]
    if path.startswith("blobs/"):
        return DATA_DIR / path
    return LIBRARY_DIR / path


def blob_path(blob_id: str) -> Path:
    return BLOBS_DIR / blob_id[:2] / f"{blob_id}.png"


def blob_relpath(blob_id: str) -> str:
    return f"blobs/{blob_id[:2]}/{blob_id}.png"


def blob_refcount(blob_id: str) -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM library WHERE blob_id=?", (blob_id,)
        ).fetchone()[0]


def blob_count() -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(DISTINCT blob_id) FROM library WHERE blob_id IS NOT NULL"
        ).fetchone()[0]


def _store_blob(png_bytes: bytes, blob_id: str | None = None) -> str:
    # write png bytes as a blob (content-addressed by sha256 unless a
    # blob id is given, e.g. a detached copy's own id). returns the id.
    import hashlib

    if blob_id is None:
        blob_id = hashlib.sha256(png_bytes).hexdigest()
    path = blob_path(blob_id)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png_bytes)
    return blob_id


def _delete_blob_if_unreferenced(blob_id: str | None) -> None:
    if not blob_id:
        return
    if blob_refcount(blob_id) == 0:
        blob_path(blob_id).unlink(missing_ok=True)


def library_relpath(scope: str, owner_id: str, entry_id: str) -> str:
    return f"{scope}/{owner_id}/" + "/".join(entry_id.split("/")) + ".png"


# ---------- seeding: shipped globals ----------

def seed_globals(conn=None) -> int:
    """seed/update the 69 shipped .glitch files + 8 builtins as
    scope=global presets. idempotent: re-running refreshes the dsl
    (so a shipped preset edit in the code tree propagates) and
    inserts nothing twice. returns the number of global presets."""
    own_conn = conn is None
    conn = conn or _connect()
    try:
        shipped = {}
        # the 69 shipped .glitch files live in the installed engine
        # package (gigglebitch/shipped_presets/); a repo-root
        # data/presets/ checkout is the legacy fallback.
        preset_files = []
        try:
            import importlib.resources as _res
            pkg_dir = _res.files("gigglebitch") / "shipped_presets"
            if pkg_dir.is_dir():
                preset_files = sorted(pkg_dir.glob("*.glitch"))
        except Exception:
            preset_files = []
        if not preset_files:
            preset_dir = BASE_DIR / "data" / "presets"
            if preset_dir.exists():
                preset_files = sorted(preset_dir.glob("*.glitch"))
        for f in preset_files:
            # f is a Traversable (a Path for a plain install): name +
            # read_text are the portable interface, not Path methods.
            shipped[f.name[:-len(".glitch")]] = (f.read_text(encoding="utf-8"), "file")
        try:
            from gigglebitch.presets import PRESETS

            for name, dsl in PRESETS.items():
                shipped[name] = (dsl.strip() + "\n", "builtin")
        except Exception:
            pass
        now = now_iso()
        for name, (dsl, source) in shipped.items():
            conn.execute(
                """INSERT INTO presets (scope, owner_id, name, dsl, source, created_at, updated_at)
                   VALUES ('global', '', ?, ?, ?, ?, ?)
                   ON CONFLICT(scope, owner_id, name) DO UPDATE
                   SET dsl=excluded.dsl, source=excluded.source, updated_at=excluded.updated_at""",
                (name, dsl, source, now, now),
            )
        conn.commit()
        return len(shipped)
    finally:
        if own_conn:
            conn.close()


def seed_system_palettes(conn=None) -> int:
    """seed the 16 shipped palettes as scope=global, owner_id='system',
    system=1 rows — they ARE the global palette layer now, not a
    dict the api consults beside the table. idempotent: re-running
    refreshes the chars (so a shipped palette edit in the engine
    propagates) and inserts nothing twice. returns the count (16).
    the engine's PALETTES dict is only the seed source here — the
    table is the source of truth once seeded."""
    own_conn = conn is None
    conn = conn or _connect()
    try:
        now = now_iso()
        for name, chars in builtin_palettes().items():
            conn.execute(
                """INSERT INTO palettes (scope, owner_id, name, chars, shared_by,
                                        created_at, updated_at, system)
                   VALUES ('global', 'system', ?, ?, NULL, ?, ?, 1)
                   ON CONFLICT(scope, owner_id, name) DO UPDATE
                   SET chars=excluded.chars, system=1, updated_at=excluded.updated_at""",
                (name, chars, now, now),
            )
        conn.commit()
        return len(builtin_palettes())
    finally:
        if own_conn:
            conn.close()


# ---------- migration from the old file layout ----------

def _migrate_library_from_root(conn, root: Path, report: dict) -> None:
    """root is a data/ dir (code tree) or a data dir's legacy/ subdir.
    imports library/index.json entries, then any png files the index
    missed. files are copied, never moved or deleted."""
    lib_dir = root / "library"
    if not lib_dir.exists():
        return
    index = {}
    index_file = lib_dir / "index.json"
    if index_file.exists():
        try:
            index = json.loads(index_file.read_text(encoding="utf-8"))
        except Exception:
            index = {}
    seen = set()
    for key, entry in index.items():
        try:
            scope = entry["scope"]
            # server entries are keyed by guild; the entry's owner_id
            # may be the contributor after a share — key by guild.
            pk_owner = entry.get("guild_id") or entry["owner_id"] if scope == "server" else entry["owner_id"]
            entry_id = entry["id"]
        except Exception:
            report["library_skipped"] += 1
            continue
        src = lib_dir / entry.get("path", "")
        if not src.exists():
            report["library_skipped"] += 1
            continue
        png_bytes = src.read_bytes()
        blob_id = _store_blob(png_bytes)
        rel = blob_relpath(blob_id)
        shared_by = entry.get("shared_by")
        if scope == "server" and not shared_by and entry.get("owner_id") != pk_owner:
            shared_by = entry.get("owner_id")
        cur = conn.execute(
            "SELECT 1 FROM library WHERE scope=? AND owner_id=? AND id=?",
            (scope, pk_owner, entry_id),
        ).fetchone()
        if cur:
            continue
        conn.execute(
            """INSERT INTO library
               (scope, owner_id, id, guild_id, source_id, preset, dsl, seed, slug,
                shared_by, created_at, width, height, bytes, path, blob_id, mode, ref_of)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (scope, pk_owner, entry_id, entry.get("guild_id"),
             entry.get("source_id"), entry.get("preset"), entry.get("dsl"),
             entry.get("seed"), entry.get("slug"), shared_by,
             entry.get("created_at") or now_iso(),
             entry.get("width") or 0, entry.get("height") or 0,
             entry.get("bytes") or len(png_bytes), rel, blob_id,
             "personal" if scope == "user" else "copy", None),
        )
        seen.add((scope, pk_owner, entry_id))
        report["library_imported"] += 1
    # png files the index missed (index lost / never written)
    for png in sorted(lib_dir.rglob("*.png")):
        try:
            rel = png.relative_to(lib_dir)
            scope, owner = rel.parts[0], rel.parts[1]
            entry_id = "/".join(rel.parts[2:])[:-4]
            if scope not in ("user", "server") or (scope, owner, entry_id) in seen:
                continue
        except Exception:
            continue
        cur = conn.execute(
            "SELECT 1 FROM library WHERE scope=? AND owner_id=? AND id=?",
            (scope, owner, entry_id),
        ).fetchone()
        if cur:
            continue
        png_bytes = png.read_bytes()
        blob_id = _store_blob(png_bytes)
        rel = blob_relpath(blob_id)
        conn.execute(
            """INSERT INTO library
               (scope, owner_id, id, guild_id, source_id, preset, dsl, seed, slug,
                shared_by, created_at, width, height, bytes, path, blob_id, mode, ref_of)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (scope, owner, entry_id, owner if scope == "server" else None,
             None, None, None, None, None, None,
             datetime.fromtimestamp(png.stat().st_mtime, timezone.utc).isoformat(),
             0, 0, len(png_bytes), rel, blob_id,
             "personal" if scope == "user" else "copy", None),
        )
        report["library_imported"] += 1


def _migrate_presets_from_root(conn, root: Path, report: dict) -> None:
    """imports legacy preset .glitch files. the shipped data/presets/*.glitch
    files are NOT legacy — they are the seed source, handled by seed_globals."""

    def _import_file(path: Path, scope: str, owner_id: str):
        name = path.stem
        dsl = path.read_text(encoding="utf-8")
        cur = conn.execute(
            "SELECT 1 FROM presets WHERE scope=? AND owner_id=? AND name=?",
            (scope, owner_id, name),
        ).fetchone()
        if cur:
            return
        now = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO presets (scope, owner_id, name, dsl, source, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (scope, owner_id, name, dsl, scope, now, now),
        )
        report["presets_imported"] += 1

    legacy_user = root / "presets-user"
    if legacy_user.exists():
        for f in sorted(legacy_user.glob("*.glitch")):
            _import_file(f, "user", "")
    scoped = root / "presets"
    if scoped.exists():
        for owner_dir in sorted((scoped / "user").glob("*")) if (scoped / "user").exists() else []:
            if owner_dir.is_dir():
                for f in sorted(owner_dir.glob("*.glitch")):
                    _import_file(f, "user", owner_dir.name)
        for owner_dir in sorted((scoped / "server").glob("*")) if (scoped / "server").exists() else []:
            if owner_dir.is_dir():
                for f in sorted(owner_dir.glob("*.glitch")):
                    _import_file(f, "server", owner_dir.name)


def _migrate_builder_from_root(root: Path, report: dict) -> None:
    """builder sessions are ephemeral (24h ttl) but cheap to carry
    over: copy sessions.json + images/previews if the new home lacks
    them. never deletes the originals."""
    src_dir = root / "builder"
    if not src_dir.exists():
        return
    BUILDER_DIR.mkdir(parents=True, exist_ok=True)
    sessions_src = src_dir / "sessions.json"
    sessions_dst = BUILDER_DIR / "sessions.json"
    if sessions_src.exists() and not sessions_dst.exists():
        shutil.copyfile(sessions_src, sessions_dst)
        report["builder_sessions_moved"] += 1
    for sub in ("images", "previews"):
        src_sub = src_dir / sub
        if not src_sub.exists():
            continue
        dst_sub = BUILDER_DIR / sub
        dst_sub.mkdir(parents=True, exist_ok=True)
        for f in sorted(src_sub.glob("*.png")):
            if not (dst_sub / f.name).exists():
                shutil.copyfile(f, dst_sub / f.name)
                report["builder_files_moved"] += 1


def migrate_legacy(legacy_root: Path | None = None) -> dict:
    """import legacy files into sqlite. legacy_root is a single extra
    root to scan (used by tests with fixture dirs); the default scan
    always covers $GIGGLE_DATA_DIR/legacy/ first, then <code>/data/."""
    report = {
        "library_imported": 0, "library_skipped": 0,
        "presets_imported": 0, "builder_sessions_moved": 0,
        "builder_files_moved": 0,
    }
    roots = []
    if legacy_root is not None:
        roots.append(Path(legacy_root))
    roots.append(DATA_DIR / "legacy")
    roots.append(LEGACY_CODE_DATA)
    with _lock:
        conn = _connect()
        try:
            _init_schema(conn)
            for root in roots:
                if root.exists():
                    _migrate_library_from_root(conn, root, report)
                    _migrate_presets_from_root(conn, root, report)
                    _migrate_builder_from_root(root, report)
            conn.commit()
        finally:
            conn.close()
    return report


def init_store() -> dict:
    """create the data dir + sqlite, seed globals, migrate legacy.
    safe to call on every startup — everything here is idempotent."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    BLOBS_DIR.mkdir(parents=True, exist_ok=True)
    BUILDER_DIR.mkdir(parents=True, exist_ok=True)
    (BUILDER_DIR / "images").mkdir(parents=True, exist_ok=True)
    (BUILDER_DIR / "previews").mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = _connect()
        try:
            _init_schema(conn)
            seeded = seed_globals(conn)
            seeded_palettes = seed_system_palettes(conn)
            # backfill pre-blob rows: move their file bytes into a blob
            # and point the row at it. server rows were copies, so they
            # stay detached (mode=copy); user rows are personal.
            for row in conn.execute(
                "SELECT * FROM library WHERE blob_id IS NULL"
            ).fetchall():
                old_path = LIBRARY_DIR / row["path"]
                if not old_path.exists():
                    continue
                png_bytes = old_path.read_bytes()
                blob_id = _store_blob(png_bytes)
                conn.execute(
                    "UPDATE library SET blob_id=?, path=?, mode=? WHERE scope=? AND owner_id=? AND id=?",
                    (blob_id, blob_relpath(blob_id),
                     "personal" if row["scope"] == "user" else "copy",
                     row["scope"], row["owner_id"], row["id"]),
                )
            conn.commit()
        finally:
            conn.close()
    migration = migrate_legacy()
    # one-shot dsl migration: any stored user/server preset still
    # written in the old format is converted in place. shipped
    # globals are seeded from the .glitch files above, so they are
    # already in the new format. idempotent — a converted text
    # converts to itself.
    migrated, migration_failed = migrate_preset_text(None)
    seeded_tower = seed_global_library()
    report = {"seeded_globals": seeded,
              "seeded_system_palettes": seeded_palettes,
              "seeded_global_tower": seeded_tower,
              "presets_migrated": migrated,
              "presets_migration_failed": migration_failed,
              "data_dir": str(DATA_DIR), **migration, "ran": True}
    LAST_MIGRATION.clear()
    LAST_MIGRATION.update(report)
    return report


# ---------- library ----------

def seed_global_library() -> bool:
    """seed the demo tower as the global library entry `tower`
    (added_by oz), so /glitch image_id:tower works out of the box
    with no upload. idempotent: if a global `tower` already exists,
    nothing is seeded. the global library otherwise starts empty —
    no seed images are invented. added_by is the first id in
    GIGGLE_OWNERS when set, else the label "oz"."""
    if library_get("global", "global", "tower") is not None:
        return False
    demo = BASE_DIR / "assets" / "demo-tower.webp"
    if not demo.exists():
        return False
    from PIL import Image
    import io

    img = Image.open(demo)
    img.load()
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    owners = sorted(global_owners())
    library_store(
        "global", "global", "tower", buf.getvalue(),
        source_id=None, preset=None, dsl_text=None, seed=None, slug=None,
        guild_id=None, shared_by=owners[0] if owners else "oz", mode="direct",
    )
    return True


def library_total() -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM library").fetchone()[0]


def library_all() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM library ORDER BY created_at, id").fetchall()
        return [_entry_from_row(r) for r in rows]


def library_count(scope: str, owner_id: str) -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM library WHERE scope=? AND owner_id=?",
            (scope, owner_id),
        ).fetchone()[0]


def library_get(scope: str, owner_id: str, entry_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM library WHERE scope=? AND owner_id=? AND id=?",
            (scope, owner_id, entry_id),
        ).fetchone()
        return _entry_from_row(row) if row else None


def library_find(entry_id: str, user_id: str | None, guild_id: str | None) -> dict | None:
    """personal first, then the guild's server library, then the
    global library — user > server > global, same as presets. a
    personal or server entry with the same id shadows the global one."""
    if user_id:
        entry = library_get("user", user_id, entry_id)
        if entry:
            return entry
    if guild_id:
        entry = library_get("server", guild_id, entry_id)
        if entry:
            return entry
    return library_get("global", "global", entry_id)


def library_list(scope: str, owner_id: str | None = None, guild_id: str | None = None) -> list[dict]:
    with _connect() as conn:
        if scope == "user":
            rows = conn.execute(
                "SELECT * FROM library WHERE scope='user' AND owner_id=? ORDER BY created_at, id",
                (owner_id,),
            ).fetchall()
        elif scope == "server":
            rows = conn.execute(
                "SELECT * FROM library WHERE scope='server' AND guild_id=? ORDER BY created_at, id",
                (guild_id,),
            ).fetchall()
        elif scope == "global":
            rows = conn.execute(
                "SELECT * FROM library WHERE scope='global' ORDER BY created_at, id"
            ).fetchall()
        else:  # all: user + server + global for this caller
            rows = conn.execute(
                """SELECT * FROM library
                   WHERE (scope='user' AND owner_id=?) OR (scope='server' AND guild_id=?)
                      OR scope='global'
                   ORDER BY created_at, id""",
                (owner_id, guild_id),
            ).fetchall()
        return [_entry_from_row(r) for r in rows]


def global_owners() -> set:
    """discord user ids allowed to add to / delete from the global
    library, from GIGGLE_OWNERS (comma-separated). oz's id is not
    hardcoded anywhere — it must be set in the environment on the box.
    empty means nobody can add globally (safe default)."""
    return {v.strip() for v in os.environ.get("GIGGLE_OWNERS", "").split(",") if v.strip()}


def library_store(scope: str, owner_id: str, entry_id: str, png_bytes: bytes,
                  source_id: str | None, preset: str | None, dsl_text: str | None,
                  seed: int | None, slug: str | None, guild_id: str | None = None,
                  shared_by: str | None = None, blob_id: str | None = None,
                  mode: str = "personal", ref_of: str | None = None) -> dict:
    """store png bytes + metadata. the bytes go to a content-addressed
    blob; the row points at the blob id. raises StoreError(409) on
    collision/cap. mode is personal / reference / copy / direct."""
    from PIL import Image
    import io

    if scope == "global" and mode == "personal":
        mode = "direct"
    cap = 500 if scope == "server" else 100
    with _lock:
        conn = _connect()
        try:
            if conn.execute(
                "SELECT 1 FROM library WHERE scope=? AND owner_id=? AND id=?",
                (scope, owner_id, entry_id),
            ).fetchone():
                raise StoreError(
                    f"library entry {entry_id!r} already exists in scope {scope}", 409)
            if scope == "global":
                # curated, not per-user: one overall guard, not a cap
                # per adder. 1000 entries is far above a curated pool.
                total = conn.execute(
                    "SELECT COUNT(*) FROM library WHERE scope='global'"
                ).fetchone()[0]
                if total >= 1000:
                    raise StoreError(
                        "global library is full (max 1000 entries) — delete some entries first", 409)
            else:
                count = conn.execute(
                    "SELECT COUNT(*) FROM library WHERE scope=? AND owner_id=?",
                    (scope, owner_id),
                ).fetchone()[0]
                if count >= cap:
                    raise StoreError(
                        f"library is full for {scope} {owner_id} (max {cap} entries) — delete some entries first", 409)
            try:
                img = Image.open(io.BytesIO(png_bytes))
                img.load()
                w, h = img.width, img.height
            except Exception:
                w, h = 0, 0
            blob_id = _store_blob(png_bytes, blob_id)
            rel = blob_relpath(blob_id)
            conn.execute(
                """INSERT INTO library
                   (scope, owner_id, id, guild_id, source_id, preset, dsl, seed, slug,
                    shared_by, created_at, width, height, bytes, path, blob_id, mode, ref_of)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (scope, owner_id, entry_id, guild_id, source_id, preset, dsl_text,
                 seed, slug, shared_by, now_iso(), w, h, len(png_bytes), rel,
                 blob_id, mode, ref_of),
            )
            conn.commit()
        finally:
            conn.close()
    return library_get(scope, owner_id, entry_id)


def library_delete(scope: str, owner_id: str, entry_id: str) -> bool:
    """delete one row. deleting a personal entry also deletes any
    server REFERENCE rows pointing at it (linked lifecycle); COPY and
    DIRECT server rows are detached and stay. a blob file is deleted
    only when no row references it any more."""
    blob_ids = []
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM library WHERE scope=? AND owner_id=? AND id=?",
                (scope, owner_id, entry_id),
            ).fetchone()
            if row is None:
                return False
            blob_ids.append(row["blob_id"])
            conn.execute(
                "DELETE FROM library WHERE scope=? AND owner_id=? AND id=?",
                (scope, owner_id, entry_id),
            )
            if scope == "user":
                # linked lifecycle: reference shares of this entry go too
                ref_of = f"user:{owner_id}:{entry_id}"
                refs = conn.execute(
                    "SELECT * FROM library WHERE scope='server' AND mode='reference' AND ref_of=?",
                    (ref_of,),
                ).fetchall()
                for ref in refs:
                    blob_ids.append(ref["blob_id"])
                    conn.execute(
                        "DELETE FROM library WHERE scope='server' AND owner_id=? AND id=?",
                        (ref["owner_id"], ref["id"]),
                    )
            conn.commit()
        finally:
            conn.close()
    for blob_id in set(b for b in blob_ids if b):
        _delete_blob_if_unreferenced(blob_id)
    return True


def library_next_iteration(source_id: str, slug: str, user_id: str) -> str:
    candidate = f"{source_id}/{slug}"
    if library_get("user", user_id, candidate) is None:
        return candidate
    n = 2
    while True:
        candidate = f"{source_id}/{slug}/{n}"
        if library_get("user", user_id, candidate) is None:
            return candidate
        n += 1


def library_share(entry: dict, user_id: str, guild_id: str, overwrite: bool = False,
                  copy: bool = False) -> dict:
    """share a personal entry into a guild's server library.
    reference (default, copy=False): the server row points at the SAME
    blob — no byte copy; deleting the personal entry deletes the
    reference too (linked lifecycle).
    copy (copy=True): the server row gets its OWN blob (same bytes,
    separate blob id) — detached; the server copy stays even if the
    personal entry is deleted. raises StoreError(409) if another
    user already shared the same id and overwrite is false."""
    import hashlib
    import secrets as _secrets

    existing = library_get("server", guild_id, entry["id"])
    if existing is not None:
        if existing.get("shared_by") not in (None, user_id) and not overwrite:
            raise StoreError(
                f"server library already has {entry['id']!r} shared by someone else", 409)
        library_delete("server", guild_id, entry["id"])
    src = library_image_path(entry)
    if not src.exists():
        raise StoreError(f"library file for {entry['id']!r} is missing", 404)
    png_bytes = src.read_bytes()
    if copy:
        # detached: its own blob id, so the copy survives the personal
        # entry being deleted — and so it is never the same blob.
        blob_id = hashlib.sha256(png_bytes).hexdigest() + "-" + _secrets.token_hex(4)
        mode, ref_of = "copy", None
    else:
        blob_id = entry.get("blob_id") or _store_blob(png_bytes)
        mode, ref_of = "reference", f"user:{user_id}:{entry['id']}"
    return library_store(
        "server", guild_id, entry["id"], png_bytes,
        source_id=entry.get("source_id"), preset=entry.get("preset"),
        dsl_text=entry.get("dsl"), seed=entry.get("seed"),
        slug=entry.get("slug"), guild_id=guild_id, shared_by=user_id,
        blob_id=blob_id, mode=mode, ref_of=ref_of,
    )


# ---------- presets ----------

def _preset_dict(scope: str, owner_id: str, name: str, dsl: str, source: str) -> dict:
    return {"name": name, "source": source, "dsl": dsl, "layers": _count_layers(dsl)}


def presets_by_scope(scope: str, owner_id: str) -> dict:
    """name -> dsl text for one preset layer (sqlite)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM presets WHERE scope=? AND owner_id=? ORDER BY name",
            (scope, owner_id),
        ).fetchall()
    return {r["name"]: r["dsl"] for r in rows}


def presets_all_flat() -> dict:
    """legacy flat view: name -> {name, source, dsl, layers}.
    builtin wins on collision — same as the old all_presets()."""
    out = {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM presets WHERE scope='global' ORDER BY name"
        ).fetchall()
        for r in rows:
            out[r["name"]] = _preset_dict("global", "", r["name"], r["dsl"], r["source"])
        rows = conn.execute(
            "SELECT * FROM presets WHERE scope='user' AND owner_id='' ORDER BY name"
        ).fetchall()
        for r in rows:
            out[r["name"]] = _preset_dict("user", "", r["name"], r["dsl"], "user")
        # builtins overwrite file globals on collision, as before
        rows = conn.execute(
            "SELECT * FROM presets WHERE scope='global' AND source='builtin' ORDER BY name"
        ).fetchall()
        for r in rows:
            out[r["name"]] = _preset_dict("global", "", r["name"], r["dsl"], "builtin")
    return out


def presets_resolved(user_id: str | None = None, guild_id: str | None = None) -> dict:
    """name -> {name, source, dsl, layers}, resolution user > server > global.
    layer order, as before: global file, global builtin, server,
    legacy unscoped user, scoped user."""
    out = {}
    with _connect() as conn:
        for scope, owner, source_label in (
            ("global", "", None),
            ("server", guild_id, "server"),
            ("user", "", "user"),
            ("user", user_id, "user"),
        ):
            if owner is None:
                continue
            rows = conn.execute(
                "SELECT * FROM presets WHERE scope=? AND owner_id=? ORDER BY name",
                (scope, owner),
            ).fetchall()
            for r in rows:
                source = source_label or r["source"]
                out[r["name"]] = _preset_dict(scope, owner, r["name"], r["dsl"], source)
    return out


def preset_resolve(name: str, user_id: str | None = None, guild_id: str | None = None):
    if user_id or guild_id:
        return presets_resolved(user_id, guild_id).get(name)
    return presets_all_flat().get(name)


def migrate_preset_text(convert_fn) -> tuple:
    """one-shot migration: apply convert_fn(dsl) to every stored
    user/server preset (shipped globals are seeded from the .glitch
    files, so they are not touched here). returns (converted,
    failed) — failed is a list of (scope, owner_id, name) left
    untouched. idempotent: converting an already converted text
    changes nothing, so it is safe to run on every startup."""
    from gigglebitch.convert_v1 import convert_text  # lazy: convert_v1 is standalone

    convert_fn = convert_fn or convert_text
    converted = 0
    failed = []
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT scope, owner_id, name, dsl FROM presets WHERE scope != 'global'"
            ).fetchall()
            for r in rows:
                new = convert_fn(r["dsl"])
                if new == r["dsl"]:
                    continue
                try:
                    conn.execute(
                        "UPDATE presets SET dsl=?, updated_at=? "
                        "WHERE scope=? AND owner_id=? AND name=?",
                        (new, now_iso(), r["scope"], r["owner_id"], r["name"]),
                    )
                    converted += 1
                except Exception:
                    failed.append((r["scope"], r["owner_id"], r["name"]))
            conn.commit()
        finally:
            conn.close()
    return converted, failed


def preset_save(scope: str, owner_id: str, name: str, dsl: str,
                overwrite: bool = False) -> dict:
    """save a user/server preset. scope='user', owner_id='' is the
    legacy unscoped layer. raises StoreError(409) on collision, or
    on a shipped name for the unscoped layer (as before)."""
    dsl_text = dsl.strip() + "\n"
    with _lock:
        conn = _connect()
        try:
            existing = conn.execute(
                "SELECT * FROM presets WHERE scope=? AND owner_id=? AND name=?",
                (scope, owner_id, name),
            ).fetchone()
            if existing and not overwrite:
                raise StoreError(
                    f"{scope} preset {name!r} already exists — send overwrite=true to replace it", 409)
            if scope == "user" and owner_id == "":
                glob = conn.execute(
                    "SELECT 1 FROM presets WHERE scope='global' AND name=?", (name,)
                ).fetchone()
                if glob and not existing:
                    raise StoreError(
                        f"{name!r} is a shipped preset, pick another name", 409)
            now = now_iso()
            conn.execute(
                """INSERT INTO presets (scope, owner_id, name, dsl, source, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(scope, owner_id, name) DO UPDATE
                   SET dsl=excluded.dsl, updated_at=excluded.updated_at""",
                (scope, owner_id, name, dsl_text, scope, now, now),
            )
            conn.commit()
        finally:
            conn.close()
    return {"name": name, "source": scope, "layers": _count_layers(dsl_text), "dsl": dsl_text}


def preset_delete(scope: str, owner_id: str, name: str) -> bool:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "DELETE FROM presets WHERE scope=? AND owner_id=? AND name=?",
                (scope, owner_id, name),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def preset_share(name: str, user_id: str, guild_id: str, overwrite: bool = False) -> dict:
    """copy a personal preset into the server layer. raises StoreError."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM presets WHERE scope='user' AND owner_id=? AND name=?",
            (user_id, name),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM presets WHERE scope='user' AND owner_id='' AND name=?",
                (name,),
            ).fetchone()
        if row is None:
            raise StoreError(f"no user preset named {name!r} to share", 404)
        dsl_text = row["dsl"]
    return preset_save("server", guild_id, name, dsl_text, overwrite=overwrite)


# ---------- custom palettes ----------

def builtin_palettes() -> dict:
    """the 16 shipped palettes, name -> chars darkest to brightest,
    from the engine itself (gigglebitch/filters/ascii.py PALETTES).
    these are the global layer: they can never be overwritten or
    deleted, and a custom palette may not take a builtin name."""
    try:
        from gigglebitch.filters.ascii import PALETTES

        return dict(PALETTES)
    except Exception:
        return {}


PALETTE_MODES = ("ramp", "density", "second", "bag")


def _palette_dict(scope: str, owner_id: str, name: str, chars: str,
                  shared_by: str | None = None, system: bool = False,
                  default_mode: str | None = None) -> dict:
    return {"name": name, "chars": chars, "source": scope,
            "shared_by": shared_by, "system": bool(system),
            "default_mode": default_mode}


def _palette_row_dict(row) -> dict:
    keys = row.keys()
    return _palette_dict(row["scope"], row["owner_id"], row["name"],
                         row["chars"], row["shared_by"],
                         system=bool(row["system"]) if "system" in keys else False,
                         default_mode=row["default_mode"] if "default_mode" in keys else None)


def palettes_by_scope(scope: str, owner_id: str | None = None) -> dict:
    """name -> palette dict for one palette layer (sqlite). owner_id
    None means any owner — used for the global layer, whose rows are
    owned by 'system'."""
    with _connect() as conn:
        if owner_id is None:
            rows = conn.execute(
                "SELECT * FROM palettes WHERE scope=? ORDER BY name",
                (scope,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM palettes WHERE scope=? AND owner_id=? ORDER BY name",
                (scope, owner_id),
            ).fetchall()
    return {r["name"]: _palette_row_dict(r) for r in rows}


def palettes_resolved(user_id: str | None = None, guild_id: str | None = None) -> dict:
    """name -> {name, chars, source, system}, resolution user > server
    > global — all three layers from the table. the global layer is
    the seeded system palettes; a custom palette may not take a
    system name (enforced at save), so no custom ever shadows one."""
    out = {}
    for name, pal in palettes_by_scope("global").items():
        out[name] = pal
    if guild_id:
        for name, pal in palettes_by_scope("server", guild_id).items():
            out[name] = pal
    if user_id:
        for name, pal in palettes_by_scope("user", user_id).items():
            out[name] = pal
    return out


def palette_resolve(name: str, user_id: str | None = None,
                    guild_id: str | None = None) -> dict | None:
    return palettes_resolved(user_id, guild_id).get(name)


def palette_save(scope: str, owner_id: str, name: str, chars: str,
                 overwrite: bool = False, shared_by: str | None = None,
                 default_mode: str | None = None) -> dict:
    """save a user/server custom palette. raises StoreError(409) on a
    system name or on a collision without overwrite; 400 on a scope
    that is not user/server (the global layer is system-seeded only,
    never written by a save), or on a default_mode that is not one of
    the four palette modes. default_mode is the palette's default
    reading mode: a render that omits palette_mode uses it, a render
    that sets palette_mode overrides it; None means ramp."""
    if scope not in ("user", "server"):
        raise StoreError("palettes can only be saved to the user or server layer", 400)
    if default_mode is not None and default_mode not in PALETTE_MODES:
        raise StoreError(
            f"unknown palette default mode {default_mode!r} — expected one of {', '.join(PALETTE_MODES)}", 400)
    if name in builtin_palettes():
        raise StoreError(
            f"{name!r} is a shipped palette, pick another name", 409)
    now = now_iso()
    with _lock:
        conn = _connect()
        try:
            existing = conn.execute(
                "SELECT * FROM palettes WHERE scope=? AND owner_id=? AND name=?",
                (scope, owner_id, name),
            ).fetchone()
            if existing and existing["system"]:
                raise StoreError(
                    f"{name!r} is a system palette and cannot be overwritten", 409)
            if existing and not overwrite:
                raise StoreError(
                    f"{scope} palette {name!r} already exists — send overwrite=true to replace it", 409)
            # an overwrite that does not name a default mode keeps the
            # one already saved; only an explicit default_mode changes it.
            if existing and default_mode is None and "default_mode" in existing.keys():
                default_mode = existing["default_mode"]
            conn.execute(
                """INSERT INTO palettes (scope, owner_id, name, chars, shared_by, created_at, updated_at, system, default_mode)
                   VALUES (?,?,?,?,?,?,?,0,?)
                   ON CONFLICT(scope, owner_id, name) DO UPDATE
                   SET chars=excluded.chars, shared_by=excluded.shared_by,
                       default_mode=excluded.default_mode,
                       updated_at=excluded.updated_at""",
                (scope, owner_id, name, chars, shared_by, now, now, default_mode),
            )
            conn.commit()
        finally:
            conn.close()
    return {"name": name, "chars": chars, "source": scope, "default_mode": default_mode}


def palette_delete(scope: str, owner_id: str, name: str) -> bool:
    """delete a user/server palette. returns False if no such row.
    raises StoreError(400) on a system palette — the shipped ones
    can never be deleted."""
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM palettes WHERE scope=? AND owner_id=? AND name=?",
                (scope, owner_id, name),
            ).fetchone()
            if row is not None and row["system"]:
                raise StoreError(
                    f"{name!r} is a system palette and cannot be deleted", 400)
            cur = conn.execute(
                "DELETE FROM palettes WHERE scope=? AND owner_id=? AND name=?",
                (scope, owner_id, name),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def palette_total() -> int:
    """custom (non-system) palettes in the table."""
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM palettes WHERE system=0").fetchone()[0]


def palette_system_total() -> int:
    """seeded system palettes in the table — 16 on a healthy instance."""
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM palettes WHERE system=1").fetchone()[0]


def palette_share(name: str, user_id: str, guild_id: str, overwrite: bool = False) -> dict:
    """copy a personal palette into the server layer. raises StoreError(409)
    if another user already shared the same name and overwrite is false."""
    existing = None
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM palettes WHERE scope='user' AND owner_id=? AND name=?",
            (user_id, name),
        ).fetchone()
        if row is None:
            raise StoreError(f"no user palette named {name!r} to share", 404)
        chars = row["chars"]
        default_mode = row["default_mode"] if "default_mode" in row.keys() else None
        existing = conn.execute(
            "SELECT * FROM palettes WHERE scope='server' AND owner_id=? AND name=?",
            (guild_id, name),
        ).fetchone()
    if existing is not None:
        if existing["shared_by"] not in (None, user_id) and not overwrite:
            raise StoreError(
                f"server palettes already have {name!r} shared by someone else", 409)
    return palette_save("server", guild_id, name, chars,
                        overwrite=overwrite, shared_by=user_id,
                        default_mode=default_mode)
