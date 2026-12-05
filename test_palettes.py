"""verify gigglebitch custom palettes against a running api.

self-contained: starts its own api server on port 8003 with an
isolated GIGGLE_DATA_DIR and HARNESS_URL pointing at a stub harness
(in-process), so nothing here touches the project's data-local dir,
the live box, or the real harness. the stub returns whatever dsl the
test sets in STUB_DSL.

checks (test user 111111, other user 222222, guild 333333):
  - the 16 shipped palettes are seeded into the palettes table as
    system rows (scope global, system=true): GET /palettes
    include=builtin -> 16, /health reports system_palettes 16
  - save a user palette -> 201, chars echoed, font note present
  - render with it actually uses its chars: reversed-chars palette
    renders different bytes, and both differ from dense
  - a render with a custom palette never touches the engine's
    PALETTES dict: dense renders byte-identical before and after a
    custom render, and in-process the engine renders resolved chars
    passed on palette_chars while PALETTES stays exactly as imported
    (no injection anywhere: server.py has no palette_context and no
    PALETTES mutation)
  - builtin name save -> 409; duplicate without overwrite -> 409,
    with overwrite -> 201
  - chars validation: 1 char, 65 chars (cap is 64 now, for set-palettes),
    only spaces, control char
    -> 400 each
  - unknown palette in dsl -> 400 naming the palette, no fallback
    to dense (a render that fell back would be 200)
  - layer precedence user > server > builtin for the same name
  - share -> another user resolves + renders with it; share
    collision from a different user -> 409
  - delete user palette -> 404 after; delete a builtin -> 400;
    server palette deleted by its sharer -> gone for the other user
  - GET /palettes include filters: builtin == 16 shipped
  - GET /builder/primitives?user_id= includes custom palettes and
    extends the ascii palette values with their names
  - builder turn whose dsl uses a custom palette -> 200, dsl kept,
    preview renders; turn with an unknown palette -> 400, old dsl
    kept, no turn consumed
  - bot command tree has /palette save/list/delete/share, and
    /dsl query:<custom> answers with that palette's characters

usage:  .venv/bin/python test_palettes.py
exit 0 on all pass, 1 on any failure.
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from PIL import Image

HERE = Path(__file__).resolve().parent
PORT = 8003
BASE = f"http://127.0.0.1:{PORT}"
STUB_PORT = 18098
STUB_URL = f"http://127.0.0.1:{STUB_PORT}"
USER = "111111"
OTHER = "222222"
GUILD = "333333"
DEMO = HERE.parent / "vercel-apps" / "gigglebitch" / "assets" / "demo-tower.webp"

failures = []
STUB_DSL = {"text": 'layer channel_shift amount 0.02 fade screen 0.8'}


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


# ---------- stub harness ----------

class StubHarness(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self._json({"data": [
                {"id": "stub-good:free",
                 "pricing": {"input_per_1m_usd": 0.0, "output_per_1m_usd": 0.0}},
            ]})
        else:
            self._json({"detail": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        content = "```\n" + STUB_DSL["text"] + "```\n"
        self._json({"choices": [{"message": {"role": "assistant", "content": content}}],
                    "model": "stub-good:free", "usage": {"total_tokens": 10}})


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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="giggle-palettes-"))
    data_dir = tmp / "data"
    stub = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), StubHarness)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["GIGGLE_DATA_DIR"] = str(data_dir)
    env["HARNESS_URL"] = STUB_URL
    env.pop("GIGGLE_API_TOKEN", None)
    env.pop("GIGGLE_OWNERS", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
         "--port", str(PORT)],
        cwd=str(HERE), env=env,
        stdout=open("/tmp/pal-server.log", "w"), stderr=subprocess.STDOUT,
    )
    try:
        if not wait_for(f"{BASE}/health"):
            check("server starts", False, "no /health in 60s")
            return 1
        demo = DEMO.read_bytes()
        with httpx.Client(base_url=BASE, timeout=300, trust_env=False) as c:
            _run(c, demo)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        stub.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    if failures:
        print(f"\n{len(failures)} FAILURES: {failures}")
        return 1
    print("\nall custom-palette checks passed")
    return 0


def _run(c, demo):
    # ---- system seed: the 16 shipped palettes live in the table ----
    r = c.get("/palettes", params={"include": "builtin"})
    builtins = r.json().get("palettes", []) if r.status_code == 200 else []
    check("system seed: GET /palettes include=builtin -> 16 system rows",
          r.status_code == 200 and r.json().get("count") == 16
          and all(p.get("source") == "global" and p.get("system") is True
                  for p in builtins),
          f"{r.status_code} count={r.json().get('count')}")
    r = c.get("/health")
    check("system seed: /health reports system_palettes 16, custom 0",
          r.status_code == 200 and r.json().get("system_palettes") == 16
          and r.json().get("custom_palettes") == 0,
          f"{r.json().get('system_palettes')}/{r.json().get('custom_palettes')}")
    check("no injection: server.py has no palette_context or PALETTES mutation",
          "palette_context" not in (HERE / "server.py").read_text()
          and "PALETTES.update" not in (HERE / "server.py").read_text()
          and "PALETTES[" not in (HERE / "server.py").read_text(), "")

    # ---- save ----
    r = c.post("/palettes", json={"name": "inkblot", "chars": " .#@",
                                  "scope": "user", "user_id": USER})
    check("save user palette -> 201, chars echoed, font note present",
          r.status_code == 201 and r.json().get("chars") == " .#@"
          and "font_note" in r.json(), f"{r.status_code} {r.text[:200]}")
    r = c.post("/palettes", json={"name": "dense", "chars": " .#@",
                                  "scope": "user", "user_id": USER})
    check("builtin name save -> 409", r.status_code == 409, f"{r.status_code} {r.text[:150]}")
    r = c.post("/palettes", json={"name": "inkblot", "chars": " .#@",
                                  "scope": "user", "user_id": USER})
    check("duplicate without overwrite -> 409", r.status_code == 409, f"{r.status_code}")
    r = c.post("/palettes", json={"name": "inkblot", "chars": " .#@%",
                                  "scope": "user", "user_id": USER, "overwrite": True})
    check("duplicate with overwrite -> 201, new chars",
          r.status_code == 201 and r.json().get("chars") == " .#@%", f"{r.status_code} {r.text[:150]}")
    # back to the canonical chars for the render checks below
    c.post("/palettes", json={"name": "inkblot", "chars": " .#@",
                              "scope": "user", "user_id": USER, "overwrite": True})
    for label, chars in (("1 char", "x"), ("65 chars", "x" * 65),
                         ("only spaces", "   "), ("control char", "ab\x01c")):
        r = c.post("/palettes", json={"name": "badpal", "chars": chars,
                                      "scope": "user", "user_id": USER})
        check(f"chars validation {label} -> 400", r.status_code == 400,
              f"{r.status_code} {r.text[:150]}")

    # ---- render actually uses the custom chars ----
    def render(dsl, user=USER):
        return c.post("/render", files={"image": ("demo.webp", demo, "image/webp")},
                      data={"dsl": dsl, "user_id": user, "guild_id": GUILD})
    # the reversed-chars palette must be saved first, like any custom palette
    c.post("/palettes", json={"name": "inkblot-rev", "chars": "@#. ",
                              "scope": "user", "user_id": USER})
    r0 = render('layer ascii palette dense cell 10 fade normal')
    r1 = render('layer ascii palette inkblot cell 10 fade normal')
    r2 = render('layer ascii palette inkblot-rev cell 10 fade normal')
    r3 = render('layer ascii palette dense cell 10 fade normal')
    check("render with custom palette -> 200 png",
          r1.status_code == 200 and png_ok(r1.content).startswith("PNG"),
          f"{r1.status_code}")
    check("reversed-chars palette renders different bytes (chars are used)",
          r1.status_code == 200 and r2.status_code == 200 and r1.content != r2.content,
          f"{len(r1.content)} vs {len(r2.content)}")
    check("custom palette render differs from dense",
          r1.status_code == 200 and r3.status_code == 200 and r1.content != r3.content,
          f"{len(r1.content)} vs {len(r3.content)}")
    check("no injection: dense renders byte-identical before and after custom renders",
          r0.status_code == 200 and r3.status_code == 200 and r0.content == r3.content,
          f"{len(r0.content)} vs {len(r3.content)}")
    r = render('layer ascii palette nope123 cell 10 fade normal')
    check("unknown palette in dsl -> 400 naming the palette, no dense fallback",
          r.status_code == 400 and "nope123" in r.text,
          f"{r.status_code} {r.text[:200]}")

    # ---- precedence user > server > builtin ----
    c.post("/palettes", json={"name": "shared1", "chars": "AB",
                              "scope": "user", "user_id": USER})
    c.post("/palettes", json={"name": "shared1", "chars": "CD",
                              "scope": "server", "user_id": USER, "guild_id": GUILD})
    r = c.get("/palettes/shared1", params={"user_id": USER, "guild_id": GUILD})
    check("precedence: user palette wins over server for the same name",
          r.status_code == 200 and r.json().get("chars") == "AB"
          and r.json().get("source") == "user", f"{r.status_code} {r.text[:150]}")
    r = c.get("/palettes/shared1", params={"user_id": OTHER, "guild_id": GUILD})
    check("precedence: other user sees the server palette",
          r.status_code == 200 and r.json().get("chars") == "CD"
          and r.json().get("source") == "server", f"{r.status_code} {r.text[:150]}")

    # ---- share ----
    c.post("/palettes", json={"name": "mypal", "chars": " .oO@",
                              "scope": "user", "user_id": USER})
    r = c.post("/palettes/mypal/share", json={"user_id": USER, "guild_id": GUILD})
    check("share user palette to server -> 200",
          r.status_code == 200 and r.json().get("source") == "server",
          f"{r.status_code} {r.text[:150]}")
    r = c.get("/palettes/mypal", params={"user_id": OTHER, "guild_id": GUILD})
    check("shared palette resolves for another user",
          r.status_code == 200 and r.json().get("chars") == " .oO@"
          and r.json().get("source") == "server", f"{r.status_code} {r.text[:150]}")
    r = render('layer ascii palette mypal cell 10 fade normal', user=OTHER)
    check("other user renders with the shared palette",
          r.status_code == 200 and png_ok(r.content).startswith("PNG"),
          f"{r.status_code} {r.text[:150]}")
    c.post("/palettes", json={"name": "mypal", "chars": "ZZ",
                              "scope": "user", "user_id": OTHER})
    r = c.post("/palettes/mypal/share", json={"user_id": OTHER, "guild_id": GUILD})
    check("share collision from a different user -> 409",
          r.status_code == 409, f"{r.status_code} {r.text[:150]}")

    # ---- list / primitives ----
    r = c.get("/palettes", params={"include": "builtin"})
    check("GET /palettes include=builtin == 16 shipped",
          r.status_code == 200 and r.json().get("count") == 16
          and all(p["source"] == "global" for p in r.json()["palettes"]),
          f"{r.status_code} {r.json().get('count')}")
    r = c.get("/palettes", params={"user_id": USER, "guild_id": GUILD})
    names = {p["name"]: p for p in r.json().get("palettes", [])}
    # for the sharer, their own user row wins over the server copy (user > server)
    check("GET /palettes resolved: user inkblot + mypal, builtin dense",
          names.get("inkblot", {}).get("source") == "user"
          and names.get("mypal", {}).get("source") == "user"
          and names.get("dense", {}).get("source") == "global",
          f"{sorted(names)[:8]}")
    # include= filters the resolved list, and both users above have
    # their own "mypal" row — so use a third user with no own row: the
    # shared copy is what they resolve
    r = c.get("/palettes", params={"include": "server", "user_id": "555555",
                                   "guild_id": GUILD})
    names = {p["name"]: p for p in r.json().get("palettes", [])}
    check("GET /palettes include=server for a third user: mypal is the shared copy",
          names.get("mypal", {}).get("source") == "server"
          and names.get("mypal", {}).get("chars") == " .oO@",
          f"{names.get('mypal')}")
    r = c.get("/builder/primitives", params={"user_id": USER, "guild_id": GUILD})
    customs = {p["name"]: p for p in r.json().get("custom_palettes", [])}
    ascii_fx = next((e for e in r.json().get("effects", []) if e["name"] == "ascii"), {})
    pal_param = next((p for p in ascii_fx.get("params", []) if p["name"] == "palette"), {})
    check("GET /builder/primitives lists customs + extends palette values",
          "inkblot" in customs and customs["inkblot"]["chars"] == " .#@"
          and "inkblot" in pal_param.get("values", [])
          and "mypal" in pal_param.get("values", []),
          f"customs={sorted(customs)} values={'inkblot' in pal_param.get('values', [])}")
    check("GET /builder/primitives palette list comes from the store (system + custom)",
          "dense" in r.json().get("palettes", [])
          and "inkblot" in r.json().get("palettes", [])
          and "mypal" in r.json().get("palettes", []),
          f"{r.json().get('palettes', [])[:5]}...")

    # ---- builder turns ----
    r = c.post("/builder/sessions", data={"user_id": USER, "guild_id": GUILD,
                                          "thread_id": "424242", "image_id": "tower"})
    sid = r.json().get("id") if r.status_code == 201 else None
    check("builder session created for palette turns",
          r.status_code == 201 and sid, f"{r.status_code} {r.text[:150]}")
    if sid:
        STUB_DSL["text"] = 'layer ascii palette inkblot cell 10 fade normal'
        r = c.post(f"/builder/sessions/{sid}/turn",
                   json={"user_id": USER, "message": "make it ascii with my inkblot palette"})
        check("builder turn with a custom palette -> 200, dsl kept",
              r.status_code == 200 and "palette inkblot" in r.json().get("dsl", ""),
              f"{r.status_code} {r.text[:200]}")
        r = c.get(f"/builder/sessions/{sid}/preview")
        check("builder preview renders with the custom palette",
              r.status_code == 200 and png_ok(r.content).startswith("PNG"),
              f"{r.status_code} {r.text[:150]}")
        turns_before = c.get(f"/builder/sessions/{sid}").json().get("turns")
        STUB_DSL["text"] = 'layer ascii palette nope123 cell 10 fade normal'
        r = c.post(f"/builder/sessions/{sid}/turn",
                   json={"user_id": USER, "message": "use palette nope123"})
        after = c.get(f"/builder/sessions/{sid}").json()
        check("builder turn with unknown palette -> 400 naming it, old dsl kept, no turn consumed",
              r.status_code == 400 and "nope123" in r.text
              and after.get("turns") == turns_before
              and "palette inkblot" in (after.get("dsl") or ""),
              f"{r.status_code} {r.text[:200]} turns {turns_before}->{after.get('turns')}")
        c.post(f"/builder/sessions/{sid}/close", json={"user_id": USER})

    # ---- delete ----
    r = c.delete("/palettes/inkblot", params={"scope": "user", "user_id": USER})
    check("delete user palette -> 200", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
    r = c.get("/palettes/inkblot", params={"user_id": USER})
    check("deleted palette -> 404", r.status_code == 404, f"{r.status_code}")
    r = c.delete("/palettes/dense", params={"scope": "user", "user_id": USER})
    check("delete a builtin -> 400, builtin survives",
          r.status_code == 400, f"{r.status_code} {r.text[:150]}")
    r = c.get("/palettes/dense", params={"user_id": USER})
    check("builtin still resolves after delete attempt",
          r.status_code == 200 and r.json().get("chars") == " .:-=+*#%@",
          f"{r.status_code} {r.text[:150]}")
    r = c.delete("/palettes/mypal", params={"scope": "server", "user_id": USER,
                                            "guild_id": GUILD})
    check("sharer deletes the server palette -> 200", r.status_code == 200,
          f"{r.status_code} {r.text[:150]}")
    # the other user saved their own "mypal" in the collision check above,
    # so remove that first — otherwise their own row resolves and the
    # server copy's absence is masked
    c.delete("/palettes/mypal", params={"scope": "user", "user_id": OTHER})
    r = c.get("/palettes/mypal", params={"user_id": OTHER, "guild_id": GUILD})
    check("server palette gone for the other user after delete",
          r.status_code == 404, f"{r.status_code}")

    # ---- bot command tree + dsl query for customs ----
    sys.path.insert(0, str(HERE))
    os.environ.setdefault("DISCORD_TOKEN", "x")
    import bot as bot_mod
    cmds = {cmd.name: cmd for cmd in bot_mod.bot.tree.get_commands()}
    check("bot tree has /palette group",
          "palette" in cmds, f"{sorted(cmds)}")
    if "palette" in cmds:
        subs = {s.name for s in cmds["palette"].commands}
        check("bot /palette has save/list/delete/share",
              subs == {"save", "list", "delete", "share"}, f"{subs}")
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    customs = {"inkblot": {"name": "inkblot", "chars": " .#@", "source": "user"}}
    a = bot_mod._resolve_dsl_query(reg, "inkblot", customs)
    check("/dsl query:<custom palette> answers with its characters",
          "inkblot" in a and " .#@" in a and "custom" in a, a[:200])
    a = bot_mod._resolve_dsl_query(reg, "palettes", customs)
    check("/dsl query:palettes lists customs with characters",
          "inkblot" in a and " .#@" in a, a[:300])
    check("bot /dsl autocomplete includes custom palette names",
          "inkblot" in bot_mod._dsl_all_names(reg, customs), "")

    # ---- engine: resolved chars via palette_chars, PALETTES untouched ----
    sys.path.insert(0, str(HERE))
    from gigglebitch.dsl import compile_dsl
    from gigglebitch.filters.ascii import PALETTES as ENGINE_PALETTES
    before = dict(ENGINE_PALETTES)
    img = Image.new("RGB", (64, 64), (200, 100, 50))
    # characters travel on palette_chars, not in the dsl text — set
    # them on the compiled effect exactly the way the api does, then run
    lit = compile_dsl('layer ascii palette inkblot cell 10 fade normal', 343)
    lit.steps[0][1].palette_chars = " .#@"
    out_lit = lit.run(img)
    dense = compile_dsl('layer ascii palette dense cell 10 fade normal', 343)
    out_dense = dense.run(img)
    import io as _io
    b_lit = _io.BytesIO(); out_lit.save(b_lit, format="PNG")
    b_dense = _io.BytesIO(); out_dense.save(b_dense, format="PNG")
    check("engine: palette_chars render differently from dense",
          b_lit.getvalue() != b_dense.getvalue(), "")
    check("engine: PALETTES dict unchanged after a palette_chars render",
          dict(ENGINE_PALETTES) == before
          and " .#@" not in ENGINE_PALETTES
          and len(ENGINE_PALETTES) == 16, f"{sorted(ENGINE_PALETTES)}")
    unknown = compile_dsl('layer ascii palette inkblot cell 10 fade normal', 343)
    out_unknown = unknown.run(img)
    b_unk = _io.BytesIO(); out_unknown.save(b_unk, format="PNG")
    check("engine standalone: an unknown palette name still falls back to dense",
          b_unk.getvalue() == b_dense.getvalue(), "")


if __name__ == "__main__":
    sys.exit(main())
