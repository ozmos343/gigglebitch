"""verify the gigglebitch image library + scoped presets against a running api.

usage:  .venv/bin/python test_library.py [base_url] [demo_image]
defaults: http://127.0.0.1:8000, ~/workspace/vercel-apps/gigglebitch/assets/demo-tower.webp

checks (test user 111111, other user 222222, guild 333333 — all cleaned up):
  - fresh upload with custom id stores original + output as tower/vhs_ghost
  - reglitch by image_id, nested chain tower/vhs_ghost/wet_socks
  - repeat slug -> tower/vhs_ghost/2
  - dsl hash slug tower/dsl-<sha256[:6]>, custom slug override
  - unknown image_id -> 404, bad dsl -> 400, id collision -> 409,
    path traversal / slashed base id -> 400
  - opt-in saving (2026-12-04): ephemeral /glitch stores nothing
    (fresh upload and image_id reglitch); id: / save:true / slug:
    opt in; save:true with no id stores under auto gig-xxxxxx;
    slug alone stores output + auto base
  - /library add: direct store, no render, custom id / auto id /
    collision 409 / slashed id 400
  - preset precedence user > server > global, scoped save/share/delete
  - library share to a server, reglitch by another user, unshare -> 404
  - library delete, library list/show
  - image_id repeat render byte-identical (determinism)
exit 0 on all pass, 1 on any failure. prints one line per check.
"""

import hashlib
import io
import json
import shutil
import sys
from pathlib import Path

import httpx
from PIL import Image

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
DEMO = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / "workspace/vercel-apps/gigglebitch/assets/demo-tower.webp"
HERE = Path(__file__).resolve().parent

USER = "111111"
OTHER = "222222"
GUILD = "333333"
DSL = 'layer channel_shift amount 0.03 fade screen 0.8\nlayer scanline bands 10 fade normal'

failures = []
created_ids = []  # (scope, owner, id) library entries to clean up
created_presets = []  # (scope, owner/guild, name) presets to clean up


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


def main():
    demo = DEMO.read_bytes()
    print(f"base {BASE}  demo {DEMO} ({len(demo)} bytes)")

    with httpx.Client(base_url=BASE, timeout=300, trust_env=False) as c:
        try:
            _run(c, demo)
        finally:
            _cleanup(c)

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all library checks passed")


def _run(c, demo):
    r = c.get("/health")
    check("health", r.status_code == 200 and r.json().get("status") == "ok", r.text[:200])

    # belt and braces: a previous test_api run may have left its
    # unscoped test preset behind (its cleanup is api-based now, but
    # older runs were file-based) — drop it so the count check is clean.
    c.delete("/presets/test-preset-tacitus")

    r = c.get("/presets")
    check("unscoped presets still == 77", len(r.json().get("presets", [])) == 77,
          f"got {len(r.json().get('presets', []))}")

    # seeded global demo tower (sqlite rebuild): /glitch image_id:tower
    # works out of the box, no upload — checked first, before any
    # personal "tower" exists to shadow it.
    r = c.get("/library/tower", params={"owner_id": OTHER, "guild_id": GUILD})
    check("seeded global tower resolves for a user with no copy",
          r.status_code == 200 and r.json().get("scope") == "global", r.text[:200])
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": OTHER, "guild_id": GUILD,
                                "image_id": "tower"})
    check("seeded global tower reglitchable by anyone, no upload",
          r.status_code == 200, r.text[:200] if r.status_code != 200 else "")

    # --- fresh upload, custom id ---
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 343, "user_id": USER, "id": "tower"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("fresh upload custom id renders", r.status_code == 200,
          png_ok(r.content) if r.status_code == 200 else r.text[:300])
    check("fresh upload entry id tower/vhs_ghost", r.headers.get("X-Giggle-Entry-Id") == "tower/vhs_ghost",
          str(dict(r.headers)))
    check("fresh upload base id tower", r.headers.get("X-Giggle-Base-Id") == "tower", "")
    created_ids.append(("user", USER, "tower"))
    created_ids.append(("user", USER, "tower/vhs_ghost"))

    r = c.get("/library/tower", params={"scope": "user", "owner_id": USER})
    check("library show tower (original stored)", r.status_code == 200 and r.json().get("id") == "tower",
          r.text[:200])
    r = c.get("/library", params={"scope": "user", "owner_id": USER})
    ids = [e["id"] for e in r.json().get("entries", [])]
    check("library list has tower + tower/vhs_ghost",
          "tower" in ids and "tower/vhs_ghost" in ids, str(ids))
    r = c.get("/library/tower/vhs_ghost/image", params={"scope": "user", "owner_id": USER})
    check("library image download is png", r.status_code == 200 and r.content.startswith(b"\x89PNG"),
          str(r.status_code))

    # --- reglitch by image_id, nested chain (save:true opts in) ---
    r = c.post("/render", data={"preset": "wet_socks", "seed": 343, "user_id": USER, "image_id": "tower/vhs_ghost", "save": "true"})
    check("reglitch by image_id renders", r.status_code == 200,
          png_ok(r.content) if r.status_code == 200 else r.text[:300])
    check("nested chain id tower/vhs_ghost/wet_socks",
          r.headers.get("X-Giggle-Entry-Id") == "tower/vhs_ghost/wet_socks",
          r.headers.get("X-Giggle-Entry-Id", ""))
    created_ids.append(("user", USER, "tower/vhs_ghost/wet_socks"))

    # --- repeat slug -> /2 ---
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 343, "user_id": USER, "image_id": "tower", "save": "true"})
    check("repeat slug renders", r.status_code == 200, r.text[:200] if r.status_code != 200 else "")
    check("repeat slug id tower/vhs_ghost/2",
          r.headers.get("X-Giggle-Entry-Id") == "tower/vhs_ghost/2",
          r.headers.get("X-Giggle-Entry-Id", ""))
    created_ids.append(("user", USER, "tower/vhs_ghost/2"))

    # --- dsl hash slug (save:true — a bare dsl no longer stores) ---
    expect_slug = "dsl-" + hashlib.sha256(DSL.strip().encode()).hexdigest()[:6]
    r = c.post("/render", data={"dsl": DSL, "seed": 7, "user_id": USER, "image_id": "tower", "save": "true"})
    check("dsl render by image_id", r.status_code == 200, r.text[:200] if r.status_code != 200 else "")
    check(f"dsl hash slug tower/{expect_slug}",
          r.headers.get("X-Giggle-Entry-Id") == f"tower/{expect_slug}",
          r.headers.get("X-Giggle-Entry-Id", ""))
    created_ids.append(("user", USER, f"tower/{expect_slug}"))

    # --- custom slug overrides preset name ---
    r = c.post("/render", data={"preset": "apostle_static", "seed": 7, "user_id": USER,
                                "image_id": "tower", "slug": "mycool"})
    check("custom slug id tower/mycool",
          r.status_code == 200 and r.headers.get("X-Giggle-Entry-Id") == "tower/mycool",
          r.headers.get("X-Giggle-Entry-Id", "") if r.status_code == 200 else r.text[:200])
    created_ids.append(("user", USER, "tower/mycool"))

    # --- determinism: same image_id + preset + seed twice -> identical bytes ---
    r1 = c.post("/render", data={"preset": "wet_socks", "seed": 343, "user_id": USER, "image_id": "tower/vhs_ghost", "save": "true"})
    r2 = c.post("/render", data={"preset": "wet_socks", "seed": 343, "user_id": USER, "image_id": "tower/vhs_ghost", "save": "true"})
    h1, h2 = hashlib.sha256(r1.content).hexdigest(), hashlib.sha256(r2.content).hexdigest()
    check("image_id repeat render byte-identical", r1.status_code == 200 and r2.status_code == 200 and h1 == h2,
          f"{h1[:16]} vs {h2[:16]}")
    # these two created tower/vhs_ghost/wet_socks/2 and /3
    created_ids.append(("user", USER, "tower/vhs_ghost/wet_socks/2"))
    created_ids.append(("user", USER, "tower/vhs_ghost/wet_socks/3"))

    # --- errors ---
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER, "image_id": "nope"})
    check("unknown image_id -> 404", r.status_code == 404, str(r.status_code))
    r = c.post("/render", data={"dsl": "layer not_a_real_effect amount 1 fade normal\n", "seed": 7,
                                "user_id": USER, "image_id": "tower"})
    check("bad dsl with image_id -> 400", r.status_code == 400, str(r.status_code))
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER, "id": "tower"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("custom id collision -> 409", r.status_code == 409, str(r.status_code))
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER, "image_id": "../etc/passwd"})
    check("path traversal image_id -> 400", r.status_code == 400, str(r.status_code))
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER, "id": "a/b"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("slashed base id -> 400", r.status_code == 400, str(r.status_code))
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER})
    check("both image and image_id missing -> 400", r.status_code == 400, str(r.status_code))

    # --- ephemeral by default: fresh upload, no id/save/slug -> nothing stored ---
    r = c.get("/library", params={"scope": "user", "owner_id": USER})
    count_before = len(r.json().get("entries", []))
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("ephemeral render still returns png", r.status_code == 200,
          png_ok(r.content) if r.status_code == 200 else r.text[:200])
    check("ephemeral render has no entry id", r.headers.get("X-Giggle-Entry-Id") is None,
          str(r.headers.get("X-Giggle-Entry-Id")))
    check("ephemeral render reports stored=false", r.headers.get("X-Giggle-Stored") == "false",
          str(r.headers.get("X-Giggle-Stored")))
    r = c.get("/library", params={"scope": "user", "owner_id": USER})
    check("ephemeral render stored nothing", len(r.json().get("entries", [])) == count_before,
          f"{count_before} -> {len(r.json().get('entries', []))}")

    # --- ephemeral reglitch by image_id stores nothing either ---
    r = c.get("/library", params={"scope": "user", "owner_id": USER})
    count_before = len(r.json().get("entries", []))
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": USER, "image_id": "tower"})
    check("ephemeral reglitch renders", r.status_code == 200, r.text[:200] if r.status_code != 200 else "")
    check("ephemeral reglitch has no entry id", r.headers.get("X-Giggle-Entry-Id") is None, "")
    r = c.get("/library", params={"scope": "user", "owner_id": USER})
    check("ephemeral reglitch stored nothing", len(r.json().get("entries", [])) == count_before,
          f"{count_before} -> {len(r.json().get('entries', []))}")

    # --- slug alone opts in: fresh upload + slug stores output + auto base ---
    r = c.post("/render", data={"preset": "apostle_static", "seed": 7, "user_id": USER, "slug": "sluggy"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    slug_base = r.headers.get("X-Giggle-Base-Id", "")
    check("slug-alone render stores output", r.status_code == 200 and
          r.headers.get("X-Giggle-Entry-Id") == f"{slug_base}/sluggy" and slug_base.startswith("gig-"),
          f"base={slug_base} entry={r.headers.get('X-Giggle-Entry-Id')}")
    check("slug-alone render reports stored=true", r.headers.get("X-Giggle-Stored") == "true", "")
    if slug_base:
        created_ids.append(("user", USER, slug_base))
        created_ids.append(("user", USER, f"{slug_base}/sluggy"))

    # --- save:true with no id: stores under auto gig- id ---
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER, "save": "true"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    base = r.headers.get("X-Giggle-Base-Id", "")
    check("save:true auto id gig-xxxxxx", r.status_code == 200 and base.startswith("gig-") and len(base) == 10,
          base)
    check("save:true entry id is <auto>/vhs_ghost",
          r.headers.get("X-Giggle-Entry-Id") == f"{base}/vhs_ghost",
          r.headers.get("X-Giggle-Entry-Id", ""))
    if base:
        created_ids.append(("user", USER, base))
        created_ids.append(("user", USER, f"{base}/vhs_ghost"))

    # --- image_id reglitch with save:true stores the iteration ---
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": USER,
                                "image_id": "tower", "save": "true"})
    check("reglitch save:true stores iteration",
          r.status_code == 200 and r.headers.get("X-Giggle-Stored") == "true" and
          r.headers.get("X-Giggle-Entry-Id", "").startswith("tower/wet_socks"),
          r.headers.get("X-Giggle-Entry-Id", ""))
    if r.headers.get("X-Giggle-Entry-Id"):
        created_ids.append(("user", USER, r.headers["X-Giggle-Entry-Id"]))

    # --- /library add: direct store, no render ---
    r = c.post("/library", data={"user_id": USER, "id": "direct"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("library add custom id -> 201", r.status_code == 201 and r.json().get("id") == "direct",
          r.text[:200])
    created_ids.append(("user", USER, "direct"))
    r = c.get("/library/direct/image", params={"scope": "user", "owner_id": USER})
    check("library add image is the original png", r.status_code == 200 and r.content.startswith(b"\x89PNG"),
          str(r.status_code))
    r = c.post("/library", data={"user_id": USER},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    auto_id = r.json().get("id", "") if r.status_code == 201 else ""
    check("library add auto id gig-xxxxxx", r.status_code == 201 and auto_id.startswith("gig-") and len(auto_id) == 10,
          auto_id)
    if auto_id:
        created_ids.append(("user", USER, auto_id))
    r = c.post("/library", data={"user_id": USER, "id": "direct"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("library add id collision -> 409", r.status_code == 409, str(r.status_code))
    r = c.post("/library", data={"user_id": USER, "id": "a/b"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("library add slashed id -> 400", r.status_code == 400, str(r.status_code))

    # --- scoped presets: precedence user > server > global ---
    r = c.post("/presets", json={"name": "vhs_ghost", "dsl": DSL, "scope": "user", "user_id": USER})
    check("user preset can shadow a global name -> 201", r.status_code == 201, r.text[:200])
    created_presets.append(("user", USER, "vhs_ghost"))
    r = c.get("/presets/vhs_ghost", params={"user_id": USER})
    check("resolve vhs_ghost for user -> source user",
          r.status_code == 200 and r.json().get("source") == "user", r.text[:200])
    r = c.get("/presets/vhs_ghost", params={"user_id": OTHER, "guild_id": GUILD})
    check("resolve vhs_ghost for other user, no server preset yet -> global",
          r.status_code == 200 and r.json().get("source") in ("builtin", "file"), r.text[:200])
    r = c.post("/presets", json={"name": "vhs_ghost", "dsl": DSL, "scope": "server", "guild_id": GUILD})
    check("server preset save -> 201", r.status_code == 201, r.text[:200])
    created_presets.append(("server", GUILD, "vhs_ghost"))
    r = c.get("/presets/vhs_ghost", params={"user_id": OTHER, "guild_id": GUILD})
    check("resolve vhs_ghost for other user in guild -> source server",
          r.status_code == 200 and r.json().get("source") == "server", r.text[:200])
    r = c.get("/presets/vhs_ghost", params={"user_id": USER, "guild_id": GUILD})
    check("user still beats server for the owner",
          r.status_code == 200 and r.json().get("source") == "user", r.text[:200])
    r = c.get("/presets", params={"user_id": USER, "guild_id": GUILD})
    names = {p["name"]: p["source"] for p in r.json().get("presets", [])}
    check("scoped list dedupes vhs_ghost to user layer", names.get("vhs_ghost") == "user", str(names.get("vhs_ghost")))
    r = c.post("/render", data={"preset": "vhs_ghost", "seed": 7, "user_id": USER, "image_id": "tower", "save": "true"})
    check("render with user-shadowed preset works", r.status_code == 200,
          r.text[:200] if r.status_code != 200 else "")
    created_ids.append(("user", USER, "tower/vhs_ghost/3"))

    # --- library share / reglitch by another user / unshare ---
    r = c.post(f"/library/tower/share", json={"user_id": USER, "guild_id": GUILD})
    check("share tower to server -> 200", r.status_code == 200 and r.json().get("scope") == "server",
          r.text[:300])
    created_ids.append(("server", GUILD, "tower"))
    r = c.get("/library", params={"scope": "server", "guild_id": GUILD})
    ids = [e["id"] for e in r.json().get("entries", [])]
    check("server library lists tower", "tower" in ids, str(ids))
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": OTHER, "guild_id": GUILD,
                                "image_id": "tower", "save": "true"})
    check("other user reglitches shared tower", r.status_code == 200,
          r.text[:200] if r.status_code != 200 else "")
    check("other user's output lands in their own library",
          r.headers.get("X-Giggle-Entry-Id") == "tower/wet_socks",
          r.headers.get("X-Giggle-Entry-Id", ""))
    created_ids.append(("user", OTHER, "tower"))
    created_ids.append(("user", OTHER, "tower/wet_socks"))
    r = c.post(f"/library/tower/unshare", json={"user_id": USER, "guild_id": GUILD})
    check("unshare tower -> 200", r.status_code == 200, r.text[:300])
    created_ids.remove(("server", GUILD, "tower"))
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": OTHER, "guild_id": GUILD,
                                "image_id": "tower"})
    # the server copy is gone, but the seeded GLOBAL tower is still
    # there — so this now reglitches the global entry, not a 404.
    check("after unshare, other user reglitches the global tower instead",
          r.status_code == 200, r.text[:200] if r.status_code != 200 else "")
    r = c.get("/library", params={"scope": "server", "guild_id": GUILD})
    check("after unshare, server library no longer lists tower",
          "tower" not in [e["id"] for e in r.json().get("entries", [])],
          str([e["id"] for e in r.json().get("entries", [])]))
    r = c.get("/library/tower", params={"owner_id": OTHER, "guild_id": GUILD})
    check("after unshare, tower resolves to the global entry for other user",
          r.status_code == 200 and r.json().get("scope") == "global", r.text[:200])

    # --- three ways into the server library (sqlite rebuild) ---
    # 1. reference share (default): linked lifecycle — deleting the
    #    personal entry takes the server reference with it.
    r = c.post("/library", data={"user_id": USER, "id": "ref-tower"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("reference: library add ref-tower -> 201", r.status_code == 201, r.text[:200])
    created_ids.append(("user", USER, "ref-tower"))
    ref_blob = r.json().get("blob_id", "")
    r = c.post("/library/ref-tower/share", json={"user_id": USER, "guild_id": GUILD})
    check("reference share -> 200, mode reference",
          r.status_code == 200 and r.json().get("share_mode") == "reference", r.text[:300])
    check("reference share: same blob as the personal entry",
          r.json().get("blob_id") == ref_blob and bool(ref_blob),
          f"personal={ref_blob} server={r.json().get('blob_id')}")
    created_ids.append(("server", GUILD, "ref-tower"))
    r = c.delete("/library/ref-tower", params={"scope": "user", "owner_id": USER})
    check("delete the personal ref-tower -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("user", USER, "ref-tower"))
    created_ids.remove(("server", GUILD, "ref-tower"))
    r = c.get("/library/ref-tower", params={"scope": "server", "owner_id": GUILD, "guild_id": GUILD})
    check("after personal delete, server reference is gone -> 404",
          r.status_code == 404, str(r.status_code))

    # 2. copy share (copy=true): detached — server copy stays after
    #    the personal entry is deleted, and it is its own blob.
    r = c.post("/library", data={"user_id": USER, "id": "copy-tower"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("copy: library add copy-tower -> 201", r.status_code == 201, r.text[:200])
    created_ids.append(("user", USER, "copy-tower"))
    copy_blob = r.json().get("blob_id", "")
    r = c.post("/library/copy-tower/share", json={"user_id": USER, "guild_id": GUILD, "copy": True})
    check("copy share -> 200, mode copy",
          r.status_code == 200 and r.json().get("share_mode") == "copy", r.text[:300])
    check("copy share: its own blob, not the personal blob",
          r.json().get("blob_id") != copy_blob and bool(r.json().get("blob_id")),
          f"personal={copy_blob} server={r.json().get('blob_id')}")
    created_ids.append(("server", GUILD, "copy-tower"))
    r = c.delete("/library/copy-tower", params={"scope": "user", "owner_id": USER})
    check("delete the personal copy-tower -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("user", USER, "copy-tower"))
    r = c.get("/library/copy-tower", params={"scope": "server", "owner_id": GUILD, "guild_id": GUILD})
    check("after personal delete, server copy stays -> 200",
          r.status_code == 200, r.text[:200])
    r = c.get("/library/copy-tower/image", params={"scope": "server", "owner_id": GUILD, "guild_id": GUILD})
    check("server copy image still downloads", r.status_code == 200 and r.content.startswith(b"\x89PNG"),
          str(r.status_code))
    r = c.delete("/library/copy-tower", params={"scope": "server", "owner_id": USER, "guild_id": GUILD})
    check("uploader can delete the server copy -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("server", GUILD, "copy-tower"))

    # 3. direct server upload: no personal entry, usable by others,
    #    deletable only by the uploader.
    r = c.post("/library", data={"user_id": USER, "guild_id": GUILD, "id": "direct-server", "scope": "server"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("direct server upload -> 201, scope server, mode direct",
          r.status_code == 201 and r.json().get("scope") == "server"
          and r.json().get("share_mode") == "direct", r.text[:300])
    created_ids.append(("server", GUILD, "direct-server"))
    r = c.get("/library/direct-server", params={"scope": "user", "owner_id": USER})
    check("direct server upload created no personal entry -> 404",
          r.status_code == 404, str(r.status_code))
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": OTHER, "guild_id": GUILD,
                                "image_id": "direct-server"})
    check("other user reglitches the direct server entry", r.status_code == 200,
          r.text[:200] if r.status_code != 200 else "")
    r = c.delete("/library/direct-server", params={"scope": "server", "owner_id": OTHER, "guild_id": GUILD})
    check("non-uploader cannot delete a direct server entry -> 403",
          r.status_code == 403, str(r.status_code))
    r = c.delete("/library/direct-server", params={"scope": "server", "owner_id": USER, "guild_id": GUILD})
    check("uploader deletes the direct server entry -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("server", GUILD, "direct-server"))

    # --- global library (third scope; needs GIGGLE_OWNERS=111111 on
    #     the server under test — the test user is the owner) ---
    r = c.post("/library", data={"user_id": OTHER, "id": "glob", "scope": "global"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("global add by a non-owner -> 403, not a silent personal add",
          r.status_code == 403, r.text[:200])
    r = c.get("/library/glob", params={"scope": "user", "owner_id": OTHER})
    check("failed global add created no personal entry -> 404",
          r.status_code == 404, str(r.status_code))
    r = c.post("/library", data={"user_id": USER, "id": "glob", "scope": "global"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("global add by the owner -> 201, scope global, starts empty otherwise",
          r.status_code == 201 and r.json().get("scope") == "global", r.text[:300])
    created_ids.append(("global", USER, "glob"))
    r = c.get("/library", params={"scope": "global"})
    check("global library lists glob",
          any(e["id"] == "glob" for e in r.json().get("entries", [])), r.text[:200])
    r = c.post("/render", data={"preset": "wet_socks", "seed": 7, "user_id": OTHER, "guild_id": GUILD,
                                "image_id": "glob"})
    check("other user reglitches a global entry (no personal/server copy)",
          r.status_code == 200, r.text[:200] if r.status_code != 200 else "")
    # personal entry shadows the global one with the same id
    r = c.post("/library", data={"user_id": OTHER, "id": "glob"},
               files={"image": ("demo-tower.webp", demo, "image/webp")})
    check("personal glob add -> 201", r.status_code == 201, r.text[:200])
    created_ids.append(("user", OTHER, "glob"))
    r = c.get("/library/glob", params={"owner_id": OTHER, "guild_id": GUILD})
    check("personal entry shadows global with same id",
          r.status_code == 200 and r.json().get("scope") == "user", r.text[:200])
    r = c.delete("/library/glob", params={"scope": "user", "owner_id": OTHER})
    check("delete the shadowing personal glob -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("user", OTHER, "glob"))
    r = c.get("/library/glob", params={"owner_id": OTHER, "guild_id": GUILD})
    check("after personal delete, global glob resolves again",
          r.status_code == 200 and r.json().get("scope") == "global", r.text[:200])
    r = c.post("/library/glob/unshare", json={"user_id": USER, "guild_id": GUILD})
    check("unshare does not apply to global -> 400",
          r.status_code == 400, str(r.status_code))
    r = c.delete("/library/glob", params={"scope": "global", "owner_id": OTHER})
    check("delete global by a non-owner -> 403", r.status_code == 403, str(r.status_code))
    r = c.delete("/library/glob", params={"scope": "global", "owner_id": USER})
    check("delete global by the adder -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("global", USER, "glob"))

    # --- preset share ---
    r = c.post("/presets", json={"name": "test-lib-preset", "dsl": DSL, "scope": "user", "user_id": USER})
    check("save scoped test preset -> 201", r.status_code == 201, r.text[:200])
    created_presets.append(("user", USER, "test-lib-preset"))
    r = c.post("/presets/test-lib-preset/share", json={"user_id": USER, "guild_id": GUILD})
    check("share preset to server -> 200", r.status_code == 200, r.text[:200])
    created_presets.append(("server", GUILD, "test-lib-preset"))
    r = c.get("/presets/test-lib-preset", params={"user_id": OTHER, "guild_id": GUILD})
    check("other user resolves shared preset as server",
          r.status_code == 200 and r.json().get("source") == "server", r.text[:200])

    # --- delete library entry ---
    r = c.delete("/library/tower/mycool", params={"scope": "user", "owner_id": USER})
    check("delete library entry -> 200", r.status_code == 200, r.text[:200])
    created_ids.remove(("user", USER, "tower/mycool"))
    r = c.get("/library/tower/mycool", params={"scope": "user", "owner_id": USER})
    check("deleted entry is gone -> 404", r.status_code == 404, str(r.status_code))


def _cleanup(c):
    # delete library entries (deepest first, so index stays consistent)
    for scope, owner, entry_id in sorted(created_ids, key=lambda t: -t[2].count("/")):
        try:
            if scope == "user":
                c.delete(f"/library/{entry_id}", params={"scope": "user", "owner_id": owner})
            elif scope == "global":
                c.delete(f"/library/{entry_id}", params={"scope": "global", "owner_id": owner})
            else:
                c.delete(f"/library/{entry_id}", params={"scope": "server", "owner_id": owner, "guild_id": owner})
        except Exception:
            pass
    for scope, owner, name in created_presets:
        try:
            if scope == "user":
                c.delete(f"/presets/{name}", params={"scope": "user", "user_id": owner})
            else:
                c.delete(f"/presets/{name}", params={"scope": "server", "guild_id": owner})
        except Exception:
            pass
    # belt and braces: presets are sqlite now and library rows are
    # deleted via the api above — nothing on disk to sweep except
    # builder previews under the data dir (GIGGLE_DATA_DIR, or the
    # local data-local default). unreferenced blobs are deleted by
    # the store itself when their last row goes.
    import os
    data_dir = Path(os.environ.get("GIGGLE_DATA_DIR") or (HERE / "data-local"))
    for d in (data_dir / "library" / "user" / USER,
              data_dir / "library" / "user" / OTHER,
              data_dir / "library" / "server" / GUILD):
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
