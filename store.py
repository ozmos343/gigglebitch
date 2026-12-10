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
        -- community identity (spec: community-design §3, step 1):
        -- one account, many ways in. accounts hold the handle; providers
        -- and passkeys are links attached to the account. sessions are
        -- per-user bearer tokens (sha256-hashed at rest). challenges,
        -- exchange codes and merge tokens live in the db, not memory,
        -- so a deploy restart does not break a ceremony in flight.
        CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY,
            handle TEXT UNIQUE COLLATE NOCASE,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS account_providers (
            account_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            provider_user_id TEXT NOT NULL,
            provider_username TEXT,
            created_at TEXT,
            PRIMARY KEY (provider, provider_user_id),
            UNIQUE (account_id, provider)
        );
        CREATE TABLE IF NOT EXISTS passkey_credentials (
            credential_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            public_key TEXT NOT NULL,
            sign_count INTEGER NOT NULL DEFAULT 0,
            transports TEXT,
            created_at TEXT,
            last_used_at TEXT
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            created_at TEXT,
            expires_at TEXT,
            last_used_at TEXT
        );
        CREATE TABLE IF NOT EXISTS auth_challenges (
            challenge TEXT PRIMARY KEY,
            purpose TEXT NOT NULL,
            account_id TEXT,
            handle TEXT,
            expires_at TEXT,
            data TEXT
        );
        CREATE TABLE IF NOT EXISTS auth_exchange_codes (
            code_hash TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            expires_at TEXT,
            used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS auth_merge_tokens (
            token_hash TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            provider_user_id TEXT NOT NULL,
            expires_at TEXT
        );
        CREATE TABLE IF NOT EXISTS account_credentials (
            account_id TEXT PRIMARY KEY,
            email TEXT UNIQUE COLLATE NOCASE,
            salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS email_verification_tokens (
            token_hash TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            expires_at TEXT,
            used INTEGER NOT NULL DEFAULT 0
        );
        -- feedback from the web ui (added 2026-12-09): what people
        -- think of the tool, sent from directly inside gigglebitch.
        -- ip_hash is a sha256 of the sender's ip, kept only so the
        -- rate limit can tell senders apart — the raw ip is never
        -- stored. user_agent is stored as sent, capped at write time.
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message TEXT NOT NULL,
            name TEXT,
            contact TEXT,
            ip_hash TEXT,
            user_agent TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS feedback_created_idx ON feedback (created_at);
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
    # databases created before email signup gain the verified flag;
    # pre-existing (passkey/oauth) accounts are verified by
    # construction, so the default is 1 — only email accounts
    # created unverified ever carry 0.
    acols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
    if "email_verified" not in acols:
        conn.execute("ALTER TABLE accounts ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")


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


# ---------- community identity: accounts, providers, passkeys, sessions ----------
# (spec: community-design §3. the account is the hub; a provider is a
# way in, not the account. library/preset rows stay keyed by whatever
# owner id created them — a discord snowflake or an account id — and
# account_owner_ids() is the resolution: an account sees rows under
# its own id AND under any linked discord snowflake. no migration,
# no second copy: linking discord attaches the existing
# snowflake-keyed rows.)

import hashlib as _hashlib
import secrets as _secrets


def _account_dict(row) -> dict:
    keys = row.keys()
    return {"id": row["id"], "handle": row["handle"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "email_verified": bool(row["email_verified"]) if "email_verified" in keys else True}


def new_account_id() -> str:
    return "acc-" + _secrets.token_hex(6)


def create_account(handle: str, account_id: str | None = None,
                   email_verified: bool = True) -> dict:
    """create an account. raises StoreError(409) if the handle is taken
    (case-insensitive — the UNIQUE COLLATE NOCASE constraint).
    email_verified defaults True: passkey/oauth accounts are verified
    by construction. email registration passes False."""
    account_id = account_id or new_account_id()
    now = now_iso()
    with _lock:
        conn = _connect()
        try:
            try:
                conn.execute(
                    "INSERT INTO accounts (id, handle, created_at, updated_at, email_verified) VALUES (?,?,?,?,?)",
                    (account_id, handle, now, now, 1 if email_verified else 0),
                )
            except sqlite3.IntegrityError:
                raise StoreError(f"handle {handle!r} is already taken", 409)
            conn.commit()
        finally:
            conn.close()
    return get_account(account_id)


def get_account(account_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        return _account_dict(row) if row else None


def get_account_by_handle(handle: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE handle=? COLLATE NOCASE",
                           (handle,)).fetchone()
        return _account_dict(row) if row else None


def update_account_handle(account_id: str, handle: str) -> dict:
    """change handle. raises StoreError(409) if taken."""
    with _lock:
        conn = _connect()
        try:
            try:
                cur = conn.execute(
                    "UPDATE accounts SET handle=?, updated_at=? WHERE id=?",
                    (handle, now_iso(), account_id),
                )
            except sqlite3.IntegrityError:
                raise StoreError(f"handle {handle!r} is already taken", 409)
            if cur.rowcount == 0:
                raise StoreError(f"no account {account_id!r}", 404)
            conn.commit()
        finally:
            conn.close()
    return get_account(account_id)


def delete_account(account_id: str) -> bool:
    """delete the account and everything attached to it: provider links,
    passkeys, sessions, exchange codes, merge tokens. library/preset
    rows keyed by the account id are NOT deleted here — the merge path
    moves them first; a plain delete leaves orphaned rows behind by
    design (the same as deleting a discord user leaves their rows)."""
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
            conn.execute("DELETE FROM account_providers WHERE account_id=?", (account_id,))
            conn.execute("DELETE FROM passkey_credentials WHERE account_id=?", (account_id,))
            conn.execute("DELETE FROM sessions WHERE account_id=?", (account_id,))
            conn.execute("DELETE FROM auth_exchange_codes WHERE account_id=?", (account_id,))
            conn.execute("DELETE FROM auth_merge_tokens WHERE account_id=?", (account_id,))
            conn.execute("DELETE FROM account_credentials WHERE account_id=?", (account_id,))
            conn.execute("DELETE FROM email_verification_tokens WHERE account_id=?", (account_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def list_account_providers(account_id: str) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM account_providers WHERE account_id=? ORDER BY provider",
            (account_id,),
        ).fetchall()
        return [{"provider": r["provider"], "provider_user_id": r["provider_user_id"],
                 "provider_username": r["provider_username"],
                 "created_at": r["created_at"]} for r in rows]


def get_provider_link(provider: str, provider_user_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM account_providers WHERE provider=? AND provider_user_id=?",
            (provider, provider_user_id),
        ).fetchone()
        return dict(row) if row else None


def link_provider(account_id: str, provider: str, provider_user_id: str,
                  provider_username: str | None = None) -> dict:
    """attach a provider to an account. raises StoreError(409) if the
    provider id is already linked to a different account, or the
    account already has this provider linked."""
    with _lock:
        conn = _connect()
        try:
            existing = conn.execute(
                "SELECT account_id FROM account_providers WHERE provider=? AND provider_user_id=?",
                (provider, provider_user_id),
            ).fetchone()
            if existing and existing["account_id"] != account_id:
                raise StoreError(f"{provider} account is already linked to another account", 409)
            if existing:
                return dict(existing)
            try:
                conn.execute(
                    """INSERT INTO account_providers
                       (account_id, provider, provider_user_id, provider_username, created_at)
                       VALUES (?,?,?,?,?)""",
                    (account_id, provider, provider_user_id, provider_username, now_iso()),
                )
            except sqlite3.IntegrityError:
                raise StoreError(f"account already has {provider} linked", 409)
            conn.commit()
        finally:
            conn.close()
    return get_provider_link(provider, provider_user_id)


def unlink_provider(account_id: str, provider: str) -> bool:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "DELETE FROM account_providers WHERE account_id=? AND provider=?",
                (account_id, provider),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def account_owner_ids(account_id: str) -> list[str]:
    """every owner id an account's library/preset rows may be keyed
    under: its own account id, plus the discord snowflake of a linked
    discord provider, if any. a discord-linked account keeps seeing
    its snowflake-keyed rows; a passkey-only account sees only its
    account-keyed rows. order: account id first, snowflake second."""
    ids = [account_id]
    with _connect() as conn:
        row = conn.execute(
            "SELECT provider_user_id FROM account_providers "
            "WHERE account_id=? AND provider='discord'",
            (account_id,),
        ).fetchone()
        if row:
            ids.append(row["provider_user_id"])
    return ids


def count_ways_in(account_id: str) -> int:
    """providers + passkeys + email credential: unlinking the last way in is refused."""
    with _connect() as conn:
        n_providers = conn.execute(
            "SELECT COUNT(*) FROM account_providers WHERE account_id=?", (account_id,)
        ).fetchone()[0]
        n_passkeys = conn.execute(
            "SELECT COUNT(*) FROM passkey_credentials WHERE account_id=?", (account_id,)
        ).fetchone()[0]
        n_email = conn.execute(
            "SELECT COUNT(*) FROM account_credentials WHERE account_id=?", (account_id,)
        ).fetchone()[0]
        return n_providers + n_passkeys + n_email


# --- passkeys ---

def add_passkey(account_id: str, credential_id: str, public_key_b64: str,
                sign_count: int = 0, transports: str | None = None) -> dict:
    now = now_iso()
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """INSERT INTO passkey_credentials
                   (credential_id, account_id, public_key, sign_count, transports, created_at, last_used_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (credential_id, account_id, public_key_b64, sign_count, transports, now, None),
            )
            conn.commit()
        finally:
            conn.close()
    return get_passkey(credential_id)


def get_passkey(credential_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM passkey_credentials WHERE credential_id=?", (credential_id,)
        ).fetchone()
        return dict(row) if row else None


def list_passkeys(account_id: str) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM passkey_credentials WHERE account_id=? ORDER BY created_at",
            (account_id,),
        ).fetchall()
        return [{"id": r["credential_id"], "created_at": r["created_at"],
                 "last_used_at": r["last_used_at"]} for r in rows]


def list_passkey_rows(account_id: str) -> list[dict]:
    """full rows (with public keys) — for login ceremony verification."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM passkey_credentials WHERE account_id=? ORDER BY created_at",
            (account_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def update_passkey_sign_count(credential_id: str, sign_count: int) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE passkey_credentials SET sign_count=?, last_used_at=? WHERE credential_id=?",
            (sign_count, now_iso(), credential_id),
        )
        conn.commit()


# --- sessions ---

def create_session(account_id: str, token_hash: str, expires_at: str) -> dict:
    now = now_iso()
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                """INSERT INTO sessions (token_hash, account_id, created_at, expires_at, last_used_at)
                   VALUES (?,?,?,?,?)""",
                (token_hash, account_id, now, expires_at, now),
            )
            conn.commit()
        finally:
            conn.close()
    return {"token_hash": token_hash, "account_id": account_id,
            "created_at": now, "expires_at": expires_at}


def get_session(token_hash: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE token_hash=?", (token_hash,)
        ).fetchone()
        return dict(row) if row else None


def touch_session(token_hash: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE sessions SET last_used_at=? WHERE token_hash=?",
            (now_iso(), token_hash),
        )
        conn.commit()


def revoke_session(token_hash: str) -> bool:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def revoke_sessions_for_account(account_id: str) -> int:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM sessions WHERE account_id=?", (account_id,))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


# --- challenges (webauthn ceremonies + oauth state) ---

def save_challenge(challenge: str, purpose: str, account_id: str | None,
                   handle: str | None, expires_at: str, data: str) -> None:
    with _connect() as conn:
        conn.execute(
            """INSERT INTO auth_challenges (challenge, purpose, account_id, handle, expires_at, data)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(challenge) DO UPDATE
               SET purpose=excluded.purpose, account_id=excluded.account_id,
                   handle=excluded.handle, expires_at=excluded.expires_at, data=excluded.data""",
            (challenge, purpose, account_id, handle, expires_at, data),
        )
        conn.commit()


def get_challenge(challenge: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM auth_challenges WHERE challenge=?", (challenge,)
        ).fetchone()
        return dict(row) if row else None


def delete_challenge(challenge: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM auth_challenges WHERE challenge=?", (challenge,))
        conn.commit()


# --- exchange codes (oauth callback -> session) ---

def create_exchange_code(account_id: str, code_hash: str, expires_at: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO auth_exchange_codes (code_hash, account_id, expires_at, used) VALUES (?,?,?,0)",
            (code_hash, account_id, expires_at),
        )
        conn.commit()


def consume_exchange_code(code_hash: str) -> dict | None:
    """single-use: returns the row and marks it used, or None if
    unknown, expired, or already used."""
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM auth_exchange_codes WHERE code_hash=?", (code_hash,)
            ).fetchone()
            if row is None or row["used"]:
                return None
            if row["expires_at"] < now_iso():
                return None
            conn.execute(
                "UPDATE auth_exchange_codes SET used=1 WHERE code_hash=?", (code_hash,)
            )
            conn.commit()
            return dict(row)
        finally:
            conn.close()


# --- merge tokens ---

def create_merge_token(token_hash: str, account_id: str, provider: str,
                       provider_user_id: str, expires_at: str) -> None:
    """account_id is the OTHER account — the one whose stuff moves."""
    with _connect() as conn:
        conn.execute(
            """INSERT INTO auth_merge_tokens (token_hash, account_id, provider, provider_user_id, expires_at)
               VALUES (?,?,?,?,?)""",
            (token_hash, account_id, provider, provider_user_id, expires_at),
        )
        conn.commit()


def get_merge_token(token_hash: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM auth_merge_tokens WHERE token_hash=?", (token_hash,)
        ).fetchone()
        return dict(row) if row else None


def delete_merge_token(token_hash: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM auth_merge_tokens WHERE token_hash=?", (token_hash,))
        conn.commit()


def merge_accounts(source_id: str, target_id: str) -> None:
    """move everything from source into target, then delete source.
    providers move unless target already has that provider (then the
    source link is dropped — target's link wins). passkeys move.
    library + preset rows keyed by the source ACCOUNT id move to the
    target account id; rows keyed by the source's discord snowflake
    stay keyed by the snowflake — they remain visible through the
    moved discord link (account_owner_ids includes it), and the bot
    keeps resolving the snowflake to the (merged) account. sessions
    of the source are revoked."""
    with _lock:
        conn = _connect()
        try:
            for row in conn.execute(
                "SELECT * FROM account_providers WHERE account_id=?", (source_id,)
            ).fetchall():
                has = conn.execute(
                    "SELECT 1 FROM account_providers WHERE account_id=? AND provider=?",
                    (target_id, row["provider"]),
                ).fetchone()
                if has:
                    conn.execute(
                        "DELETE FROM account_providers WHERE account_id=? AND provider=?",
                        (source_id, row["provider"]),
                    )
                else:
                    conn.execute(
                        "UPDATE account_providers SET account_id=? WHERE account_id=? AND provider=?",
                        (target_id, source_id, row["provider"]),
                    )
            conn.execute(
                "UPDATE passkey_credentials SET account_id=? WHERE account_id=?",
                (target_id, source_id),
            )
            # the credential moves if the target has none; if both
            # accounts hold one, the target's wins and the source's is
            # dropped (an email belongs to at most one account).
            has_cred = conn.execute(
                "SELECT 1 FROM account_credentials WHERE account_id=?", (target_id,)
            ).fetchone()
            if has_cred:
                conn.execute(
                    "DELETE FROM account_credentials WHERE account_id=?", (source_id,))
            else:
                conn.execute(
                    "UPDATE account_credentials SET account_id=? WHERE account_id=?",
                    (target_id, source_id),
                )
            conn.execute(
                "UPDATE library SET owner_id=? WHERE scope='user' AND owner_id=?",
                (target_id, source_id),
            )
            conn.execute(
                "UPDATE presets SET owner_id=? WHERE scope='user' AND owner_id=?",
                (target_id, source_id),
            )
            conn.execute("DELETE FROM sessions WHERE account_id=?", (source_id,))
            conn.execute("DELETE FROM auth_exchange_codes WHERE account_id=?", (source_id,))
            conn.execute("DELETE FROM auth_merge_tokens WHERE account_id=?", (source_id,))
            conn.execute("DELETE FROM email_verification_tokens WHERE account_id=?", (source_id,))
            conn.execute("DELETE FROM accounts WHERE id=?", (source_id,))
            conn.commit()
        finally:
            conn.close()


def adopt_library_rows(browser_id: str, account_id: str) -> int:
    """reassign user-scope library rows saved under the anonymous
    browser id (builderWebUserId) to the account. returns the count."""
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "UPDATE library SET owner_id=? WHERE scope='user' AND owner_id=?",
                (account_id, browser_id),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


# --- email credentials + verification tokens ---

def set_account_verified(account_id: str) -> dict:
    """mark an account verified (after its email token is consumed)."""
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "UPDATE accounts SET email_verified=1, updated_at=? WHERE id=?",
                (now_iso(), account_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                raise StoreError(f"no account {account_id!r}", 404)
        finally:
            conn.close()
    return get_account(account_id)


def create_credential(account_id: str, email: str, salt: str, password_hash: str) -> dict:
    """store an email + password hash for an account. one credential
    per account; an email belongs to at most one account. raises
    StoreError(409) on a taken email."""
    now = now_iso()
    with _lock:
        conn = _connect()
        try:
            try:
                conn.execute(
                    """INSERT INTO account_credentials
                       (account_id, email, salt, password_hash, created_at, updated_at)
                       VALUES (?,?,?,?,?,?)""",
                    (account_id, email, salt, password_hash, now, now),
                )
            except sqlite3.IntegrityError:
                raise StoreError(
                    f"an account with email {email!r} already exists — "
                    "log in, or resend the verification email", 409)
            conn.commit()
        finally:
            conn.close()
    return get_credential(account_id)


def get_credential(account_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM account_credentials WHERE account_id=?", (account_id,)
        ).fetchone()
        return dict(row) if row else None


def get_credential_by_email(email: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM account_credentials WHERE email=? COLLATE NOCASE",
            (email,),
        ).fetchone()
        return dict(row) if row else None


def create_verification_token(account_id: str, token_hash: str, expires_at: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO email_verification_tokens (token_hash, account_id, expires_at, used) VALUES (?,?,?,0)",
            (token_hash, account_id, expires_at),
        )
        conn.commit()


def invalidate_verification_tokens(account_id: str) -> None:
    """drop an account's pending tokens (resend issues a fresh one)."""
    with _connect() as conn:
        conn.execute(
            "DELETE FROM email_verification_tokens WHERE account_id=? AND used=0",
            (account_id,),
        )
        conn.commit()


def consume_verification_token(token_hash: str) -> dict | None:
    """single-use: returns the row and marks it used, or None if
    unknown, expired, or already used. mirrors consume_exchange_code."""
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM email_verification_tokens WHERE token_hash=?",
                (token_hash,),
            ).fetchone()
            if row is None or row["used"]:
                return None
            if row["expires_at"] < now_iso():
                return None
            conn.execute(
                "UPDATE email_verification_tokens SET used=1 WHERE token_hash=?",
                (token_hash,),
            )
            conn.commit()
            return dict(row)
        finally:
            conn.close()


# ---------- feedback (web ui, added 2026-12-09) ----------

FEEDBACK_MAX_MESSAGE = 5000
FEEDBACK_MAX_NAME = 100
FEEDBACK_MAX_CONTACT = 200
FEEDBACK_RATE_LIMIT = 5          # sends per window, per ip hash
FEEDBACK_RATE_WINDOW_SECONDS = 600


def feedback_save(message: str, name: str | None = None,
                  contact: str | None = None, ip_hash: str | None = None,
                  user_agent: str | None = None) -> dict:
    """store one feedback message. raises StoreError(400) on a bad
    message — empty, or over the cap. name/contact are optional and
    capped by the caller; empty strings become None."""
    message = (message or "").strip()
    if not message:
        raise StoreError("message must not be empty", 400)
    if len(message) > FEEDBACK_MAX_MESSAGE:
        raise StoreError(
            f"message is too long (max {FEEDBACK_MAX_MESSAGE} characters)", 400)
    name = (name or "").strip() or None
    contact = (contact or "").strip() or None
    if name and len(name) > FEEDBACK_MAX_NAME:
        raise StoreError(
            f"name is too long (max {FEEDBACK_MAX_NAME} characters)", 400)
    if contact and len(contact) > FEEDBACK_MAX_CONTACT:
        raise StoreError(
            f"contact is too long (max {FEEDBACK_MAX_CONTACT} characters)", 400)
    if user_agent and len(user_agent) > 500:
        user_agent = user_agent[:500]
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO feedback (message, name, contact, ip_hash,"
            " user_agent, created_at) VALUES (?,?,?,?,?,?)",
            (message, name, contact, ip_hash, user_agent, now_iso()),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM feedback WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)


def feedback_recent(limit: int = 50, offset: int = 0) -> list[dict]:
    """newest first. the read side is for oz (session-gated in the
    api) — no pagination beyond limit/offset, no filtering yet."""
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM feedback ORDER BY created_at DESC, id DESC"
            " LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        return [dict(r) for r in rows]


def feedback_count_since(ip_hash: str, window_seconds: int) -> int:
    """sends from one ip hash inside the last window — the rate
    limit's count. window math is done in sql so a restart does not
    reset the limit."""
    if not ip_hash:
        return 0
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM feedback WHERE ip_hash=?"
            " AND created_at >= datetime('now', ?)",
            (ip_hash, f"-{int(window_seconds)} seconds")).fetchone()[0]


def feedback_total() -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
