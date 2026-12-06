"""verify the gigglebitch dsl help: /dsl command + in-thread `help`.

checks (no server, no discord login — the bot module is imported and
its pure helpers + on_message are driven with mocks):
  - /dsl exists in the command tree, with an optional `query` param
  - query resolution from the live registry shape (primitives.json):
    one effect, one blend, one palette, one detector, fade, syntax,
    blends/palettes/detectors/effects lists, and an unknown name with
    suggestions (including a typo, via close matches)
  - fade IS the blend: the fade answer lists all 20 blends, says the
    blend name is the fade type and the opacity is the fade amount,
    default normal 1.0 — and "there is no fade type" appears nowhere
    in bot.py, the cheat sheet, or the README
  - the full-sheet path reads DSL-CHEAT-SHEET.md from disk (the single
    source for the file attachment)
  - `help <effect>` in a builder thread answers with that filter's
    help and makes NO turn call and NO model call (no POST to /turn);
    bare `help` answers with how to ask, also with no turn call;
    `help fade` answers with the blends; control words (save) still
    work and a plain message still becomes a turn
  - the registry fetch is cached (60s): two calls, one http call

usage:  .venv/bin/python test_dsl.py
exit 0 on all pass, 1 on any failure.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

HERE = Path(__file__).resolve().parent

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


class FakeResp:
    def __init__(self, status_code, payload=None, content=b""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = content

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


def main():
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    sheet = (HERE / "DSL-CHEAT-SHEET.md").read_text(encoding="utf-8")
    bot_src = (HERE / "bot.py").read_text(encoding="utf-8")
    readme = (HERE / "README.md").read_text(encoding="utf-8")

    # ---- resolution, pure functions on the registry ----
    sys.path.insert(0, str(HERE))
    os.environ.setdefault("DISCORD_TOKEN", "x")
    import bot

    a = bot._resolve_dsl_query(reg, "scanline")
    check("effect: scanline detail has bands + default 12",
          "bands" in a and "12" in a and "scanline" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "overlay")
    check("blend: overlay detail",
          "overlay" in a and "darkens darks" in a and "fade" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "wet_socks")
    check("palette: wet_socks detail",
          "wet_socks" in a and "palette" in a, a[:200])
    # palette characters come from the engine file, not from memory:
    # parse gigglebitch/filters/ascii.py PALETTES independently and compare
    import ast as _ast
    _src = (HERE / "gigglebitch" / "filters" / "ascii.py").read_text(encoding="utf-8")
    _engine_palettes = {}
    for _node in _ast.parse(_src).body:
        if isinstance(_node, _ast.Assign) and any(
                isinstance(t, _ast.Name) and t.id == "PALETTES" for t in _node.targets):
            _engine_palettes = _ast.literal_eval(_node.value)
    check("bot palette chars == engine PALETTES (parsed, not copied)",
          bot._PALETTE_CHARS == _engine_palettes
          and len(bot._PALETTE_CHARS) == len(reg["palettes"]) == 16,
          f"bot={len(bot._PALETTE_CHARS)} engine={len(_engine_palettes)}")
    check("palette answer shows exact characters, darkest to brightest",
          all(f"`{_engine_palettes[p]}`" in bot._resolve_dsl_query(reg, p)
              for p in reg["palettes"]),
          "wet_socks: " + bot._resolve_dsl_query(reg, "wet_socks")[:200])
    a = bot._resolve_dsl_query(reg, "palettes")
    check("palettes list shows every palette's exact characters",
          all(f"`{_engine_palettes[p]}`" in a for p in reg["palettes"])
          and len(a) < 2000, f"{len(a)} chars")
    check("cheat sheet palette table matches the engine",
          "` .:-=+*#%@`" in sheet and "`  əɪʊæɔŋʃ`" in sheet
          and "`  ~`" in sheet, "")
    a = bot._resolve_dsl_query(reg, "edges")
    check("edges answers both meanings (effect + detector)",
          "edge detection" in a and "where detail is" in a, a[:200])
    check("edges is suggested once, not twice",
          bot._dsl_all_names(reg).count("edges") == 1, "")
    a = bot._resolve_dsl_query(reg, "fade")
    check("fade: all 20 blends, blend is the fade type, default normal 1.0",
          all(f"`{b['name']}`" in a for b in reg["blends"])
          and "the blend name is the fade type" in a
          and "normal 1.0" in a
          and "there is no fade" not in a.lower(), f"{len(a)} chars")
    check("fade: secondary controls from the registry",
          "feedback decay" in a and "ghost_ascii dim" in a
          and "glyph_opacity" in a and "channel_smear mode" in a, "")
    a = bot._resolve_dsl_query(reg, "syntax")
    check("syntax: dsl_syntax line",
          "one line = one layer" in a and "max 20 layers" in a, a[:150])
    a = bot._resolve_dsl_query(reg, "blends")
    check("blends list: all 20 names",
          all(b["name"] in a for b in reg["blends"]), "")
    a = bot._resolve_dsl_query(reg, "palettes")
    check("palettes list: all 16 names",
          all(p in a for p in reg["palettes"]), "")
    a = bot._resolve_dsl_query(reg, "detectors")
    check("detectors list: all 4 names",
          all(d in a for d in reg["detectors"]), "")
    a = bot._resolve_dsl_query(reg, "effects")
    check("effects list: all 29 names",
          all(e["name"] in a for e in reg["effects"]), "")
    a = bot._resolve_dsl_query(reg, "scnaline")
    check("unknown typo suggests scanline",
          "no effect" in a and "scanline" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "zzzznothing")
    check("unknown name: no such effect + category hint",
          "no effect" in a and "/dsl query:blends" in a, a[:200])
    # ---- keywords resolve from the registry, like everything else ----
    a = bot._resolve_dsl_query(reg, "layer")
    check("keyword: layer answers with the layer line shape",
          "layer <effect>" in a and "layer" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "use")
    check("keyword: use answers (named layer + preset)",
          "use <name>" in a and "use preset" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "as")
    check("keyword: as answers (names a layer)",
          "as <name>" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "mode")
    check("keyword: mode answers (palette reading modes)",
          "palette <name> mode" in a and "density" in a, a[:200])
    a = bot._resolve_dsl_query(reg, "syntax")
    check("syntax: example is the dsl (layer lines, no param=value)",
          "layer channel_shift" in a and "amount=" not in a and "| screen" not in a,
          a[:300])
    check("keyword names in autocomplete/suggestions",
          all(k in bot._dsl_all_names(reg) for k in
              ["layer", "use", "as", "sub", "alias", "?", "$", "!", "blend", "fade", "mode"]), "")
    check("every answer under 2000 chars",
          all(len(bot._resolve_dsl_query(reg, q)) < 2000 for q in
              ["scanline", "ascii", "ghost_ascii", "fade", "syntax", "blends",
               "palettes", "detectors", "effects", "overlay", "wet_socks", "help",
               "layer", "use", "as", "sub", "alias", "?", "$", "!", "mode"]),
          "")

    # ---- no old-format surface anywhere in docs or commands ----
    # the dsl is the only dsl: no param=value lines, no pipe blends,
    # no version marker, no mention of an old format in anything the
    # user reads (bot replies, cheat sheet, README).
    for label, text in [("bot.py", bot_src), ("cheat sheet", sheet), ("README", readme)]:
        check(f"no param=value dsl in {label}",
              "param=value" not in text
              and not any(f"| {b}" in text for b in
                          ["screen", "normal", "overlay", "multiply",
                           "difference", "add", "hard_light"]), "")
        check(f"no version marker / old-format mention in {label}",
              "version 2" not in text and "the old format" not in text
              and "old dsl" not in text.lower(), "")
    check("help overview names examples",
          "help scanline" in bot._DSL_HELP_OVERVIEW and "/dsl" in bot._DSL_HELP_OVERVIEW, "")

    # ---- fade wording: nowhere in the bot or docs ----
    for label, text in [("bot.py", bot_src), ("cheat sheet", sheet), ("README", readme)]:
        check(f"no 'there is no fade type' in {label}",
              "there is no fade type" not in text.lower()
              and "there is no fade" not in text.lower(), "")

    # ---- cheat sheet is the single source for the file attachment ----
    check("cheat sheet exists and is the full sheet",
          len(sheet) > 10000 and "## fades — the blend is the fade" in sheet,
          f"{len(sheet)} chars")
    check("cheat sheet help section matches the bot",
          "/dsl query:scanline" in sheet and "help scanline" in sheet, "")

    # ---- /dsl in the command tree, query optional ----
    env = dict(os.environ, DISCORD_TOKEN="x", GIGGLE_API_URL="http://127.0.0.1:8000")
    out = subprocess.run(
        [sys.executable, "-c",
         "import bot; "
         "cmds={c.name: c for c in bot.bot.tree.get_commands()}; "
         "d=cmds['dsl']; "
         "print(sorted(p.name for p in d.parameters)); "
         "print([p.required for p in d.parameters if p.name=='query'])"],
        capture_output=True, text=True, cwd=HERE, env=env, timeout=60)
    lines = out.stdout.strip().splitlines()
    check("/dsl exists with optional query param",
          len(lines) == 2 and "'query'" in lines[0] and lines[1].strip() == "[False]",
          out.stdout.strip() or out.stderr[-300:])

    # ---- registry cache: two fetches, one http call ----
    calls = {"n": 0}

    async def fake_get(path, params=None):
        calls["n"] += 1
        return FakeResp(200, reg)

    bot._api_get = fake_get
    bot._REGISTRY_CACHE = {"at": 0.0, "data": None}

    async def cache_check():
        r1 = await bot._get_registry()
        r2 = await bot._get_registry()
        return r1 is r2

    check("registry fetch cached (60s)",
          asyncio.run(cache_check()) and calls["n"] == 1, f"http calls={calls['n']}")

    # ---- on_message: help never becomes a turn ----
    session = {"id": "bld-test", "owner_id": "111111", "dsl": 'layer scanline bands 12',
               "turns": 0, "thread_id": "123"}

    async def fake_get2(path, params=None):
        if path.startswith("/builder/sessions/by-thread/"):
            return FakeResp(200, session)
        if path.endswith("/preview"):
            return FakeResp(200, content=b"\x89PNG\r\n\x1a\nfake")
        return FakeResp(404, {"detail": "not found"})

    post_calls = []

    async def fake_post(path, json_body=None, data=None, files=None):
        post_calls.append(path)
        if "/turn" in path:
            raise AssertionError("turn was called for a help message")
        return FakeResp(200, {"dsl": session["dsl"], "model": "x", "turns": 1})

    bot._api_get = fake_get2
    bot._api_post = fake_post
    bot._REGISTRY_CACHE = {"at": time.monotonic(), "data": reg}

    def make_message(text):
        channel = MagicMock(spec=discord.Thread)
        channel.id = 123
        channel.send = AsyncMock()
        author = MagicMock()
        author.bot = False
        author.id = 111111
        return SimpleNamespace(author=author, channel=channel, content=text), channel

    async def run_help():
        msg, ch = make_message("help scanline")
        await bot.on_message(msg)
        sent = ch.send.await_args.args[0] if ch.send.await_args else ""
        return sent, list(post_calls)

    sent, posts = asyncio.run(run_help())
    check("help scanline: answers with the filter, no turn call",
          "scanline" in sent and "bands" in sent and not posts,
          f"sent={sent[:120]!r} posts={posts}")

    async def run_help_bare():
        msg, ch = make_message("help")
        await bot.on_message(msg)
        return ch.send.await_args.args[0] if ch.send.await_args else "", list(post_calls)

    sent, posts = asyncio.run(run_help_bare())
    check("bare help: how to ask, no turn call",
          "help scanline" in sent and not posts, f"sent={sent[:120]!r}")

    async def run_help_fade():
        msg, ch = make_message("help fade")
        await bot.on_message(msg)
        return ch.send.await_args.args[0] if ch.send.await_args else "", list(post_calls)

    sent, posts = asyncio.run(run_help_fade())
    check("help fade: blends, no turn call",
          all(b["name"] in sent for b in reg["blends"]) and not posts, "")

    async def run_help_unknown():
        msg, ch = make_message("help zzzznothing")
        await bot.on_message(msg)
        return ch.send.await_args.args[0] if ch.send.await_args else "", list(post_calls)

    sent, posts = asyncio.run(run_help_unknown())
    check("help unknown: no such effect, no turn call",
          "no effect" in sent and not posts, f"sent={sent[:120]!r}")

    async def run_save():
        post_calls.clear()
        msg, ch = make_message("save wet_again")
        await bot.on_message(msg)
        return list(post_calls), ch.send.await_args.args[0] if ch.send.await_args else ""

    posts, sent = asyncio.run(run_save())
    check("control word save still works (no turn)",
          any("/save" in p for p in posts) and not any("/turn" in p for p in posts)
          and "saved preset" in sent, f"posts={posts}")

    async def run_turn():
        post_calls.clear()
        msg, ch = make_message("make it look like old vhs static")
        await bot.on_message(msg)
        return list(post_calls)

    posts = asyncio.run(run_turn())
    check("plain message still becomes a turn",
          any("/turn" in p for p in posts), f"posts={posts}")

    # ---- help sits after the controls, before the turn, in on_message ----
    src = bot_src
    help_at = src.find('low.startswith("help ")')
    turn_at = src.find('"/builder/sessions/{session[\'id\']}/turn"')
    done_at = src.find('low == "done"')
    check("help intercept is after done, before the turn call",
          0 < done_at < help_at < turn_at, f"done={done_at} help={help_at} turn={turn_at}")

    print(f"\n{'ALL PASS' if not failures else f'{len(failures)} FAILURES: {failures}'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
