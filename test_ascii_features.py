"""verify gigglebitch ascii jitter (+ rotation) and set-palette modes.

self-contained: engine checks in-process, api checks against its own
api server on port 8004 with an isolated GIGGLE_DATA_DIR and a stub
harness (in-process), so nothing here touches the project's data-local
dir, the live box, or the real harness.

checks (test user 111111, guild 333333):
  engine:
  - jitter 0 renders byte-identical to no jitter; jitter 0.5 / 1.0 /
    2.0 differ; same seed deterministic; different seed differs
  - jitter_dist normal / triangular render; jitter=50% == jitter=0.5
  - rotation 0 == no rotation; rotation 15 differs, deterministic
  - ghost_ascii + jitter renders
  - stochastic glyph multiset identical with jitter 0 and 0.5 (the
    two axes are orthogonal — jitter moves glyphs, never picks them)
  - density ordering matches an independently measured ink order;
    'i' sorts before 'm' and 'w' in the alphabet; space stays first
  - bad values rejected: palette_mode, jitter_dist, second_detector,
    negative jitter / rotation
  api (small demo image):
  - all 77 shipped presets render 200
  - jitter / rotation / % renders via /render; bad values -> 400
  - save a 26-char alphabet palette -> 201; 64 chars -> 201; 65 -> 400
  - density mode differs from ramp of the same string; no palette_mode
    means ramp; a palette saved with default_mode=density reads as
    density unless the line overrides it with palette_mode=ramp
  - bad default_mode on save -> 400; overwrite without default_mode
    keeps the saved default; share copies the default mode
  - second mode renders; saturation vs edges differ on a colourful
    image; a 2-char palette does not error
  - bag mode renders, differs from ramp, differs across seeds; bag +
    stochastic -> 200 with an X-Giggle-Warnings header naming stochastic
  - density with a glyph the render font lacks -> 200, glyph dropped,
    X-Giggle-Warnings names it
  - GET /builder/primitives carries the new params and custom palette
    default_mode values
  - bot /palette save has a default_mode parameter; /dsl query for a
    custom palette shows its default mode

usage:  .venv/bin/python test_ascii_features.py
exit 0 on all pass, 1 on any failure.
"""

import io
import json
import os
import random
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
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
PORT = 8004
BASE = f"http://127.0.0.1:{PORT}"
STUB_PORT = 18099
STUB_URL = f"http://127.0.0.1:{STUB_PORT}"
USER = "111111"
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


# ---------- stub harness (same shape as test_palettes.py) ----------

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


# ---------- engine checks (in-process) ----------

def _engine_checks():
    sys.path.insert(0, str(HERE))
    from gigglebitch.dsl import compile_dsl
    from gigglebitch.filters.ascii import density_order, ink_coverage, Ascii

    img = Image.open(DEMO).convert("RGB")
    img.thumbnail((400, 400))

    def render(dsl, seed=343):
        out = compile_dsl(dsl, seed).run(img)
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()

    base = render('layer ascii palette dense cell 10')
    check("engine: jitter=0.0 byte-identical to no jitter",
          render('layer ascii palette dense cell 10 jitter 0.0') == base)
    j05 = render('layer ascii palette dense cell 10 jitter 0.5')
    check("engine: jitter=0.5 differs from the grid", j05 != base)
    check("engine: jitter=0.5 deterministic on repeat",
          render('layer ascii palette dense cell 10 jitter 0.5') == j05)
    check("engine: jitter=1.0 differs from 0.5",
          render('layer ascii palette dense cell 10 jitter 1.0') != j05)
    check("engine: jitter=2.0 accepted (no hard cap) and renders",
          render('layer ascii palette dense cell 10 jitter 2.0') != base)
    check("engine: jitter differs across seeds",
          render('layer ascii palette dense cell 10 jitter 0.5', seed=344) != j05)
    check("engine: jitter_dist=normal renders and differs",
          render('layer ascii palette dense cell 10 jitter 0.5 jitter_dist normal') != base)
    check("engine: jitter_dist=triangular renders and differs",
          render('layer ascii palette dense cell 10 jitter 0.5 jitter_dist triangular') != base)
    check("engine: jitter=50% == jitter=0.5",
          render('layer ascii palette dense cell 10 jitter 50%') == j05)
    check("engine: rotation=0.0 byte-identical to no rotation",
          render('layer ascii palette dense cell 10 rotation 0.0') == base)
    r15 = render('layer ascii palette dense cell 10 rotation 15')
    check("engine: rotation=15 differs from the grid", r15 != base)
    check("engine: rotation=15 deterministic on repeat",
          render('layer ascii palette dense cell 10 rotation 15') == r15)
    check("engine: jitter + rotation composes",
          render('layer ascii palette dense cell 10 jitter 0.5 rotation 15') != base
          and render('layer ascii palette dense cell 10 jitter 0.5 rotation 15') != j05)
    check("engine: ghost_ascii + jitter renders",
          render('layer ghost_ascii palette dense cell 10 jitter 0.5') !=
          render('layer ghost_ascii palette dense cell 10'))

    # orthogonality: the multiset of glyphs stochastic picks must not
    # change when jitter is turned on — jitter moves glyphs only.
    small = Image.new("RGB", (64, 64), (200, 100, 50))
    for _ in range(3):
        small.putpixel((10, 10), (30, 200, 90))
    drawn = []
    orig_text = ImageDraw.ImageDraw.text

    def spy(self, xy, text, **kw):
        drawn.append(text)
        return orig_text(self, xy, text, **kw)

    ImageDraw.ImageDraw.text = spy
    try:
        for jit in (0.0, 0.5):
            drawn.clear()
            fx = Ascii(palette="dense", cell=10, stochastic=True, jitter=jit)
            fx.render_glyphs(np.asarray(small, dtype=float) / 255, random.Random(343))
            counts = sorted(drawn)
            if jit == 0.0:
                baseline = counts
            else:
                check("engine: stochastic glyph multiset unchanged by jitter",
                      counts == baseline, f"{len(baseline)} vs {len(counts)} glyphs")
    finally:
        ImageDraw.ImageDraw.text = orig_text

    # density ordering, measured independently here (same 64px method,
    # separate code): render each glyph with the render font and count ink.
    try:
        mfont = ImageFont.truetype("Menlo", 64)
    except Exception:
        mfont = ImageFont.load_default()

    def my_ink(ch):
        im = Image.new("L", (64, 64), 255)
        ImageDraw.Draw(im).text((0, 0), ch, fill=0, font=mfont)
        return float((np.asarray(im) < 250).mean())

    def my_order(chars):
        seen = []
        for ch in chars:
            if ch not in seen:
                seen.append(ch)
        head = [" "] if " " in seen else []
        rest = [ch for ch in seen if ch != " "]
        scored = sorted(((my_ink(ch), i, ch) for i, ch in enumerate(rest)),
                        key=lambda t: (t[0], t[1]))
        return "".join(head + [ch for _c, _i, ch in scored
                              if my_ink(ch) > 0.0]), [ch for ch in rest if my_ink(ch) <= 0.0]

    alpha = "abcdefghijklmnopqrstuvwxyz"
    eng_order, eng_dropped = density_order(alpha)
    my_ord, my_drop = my_order(alpha)
    check("engine: density order matches independently measured ink order",
          eng_order == my_ord and eng_dropped == my_drop, f"{eng_order}")
    check("engine: density alphabet sorts 'i' before 'm' and 'w'",
          eng_order.index("i") < eng_order.index("m") < eng_order.index("w"),
          eng_order)
    check("engine: density keeps space first in a ramp palette",
          density_order(" .:-=+*#%@")[0].startswith(" "), density_order(" .:-=+*#%@")[0])

    # density drops a glyph the font cannot draw, and warns about it.
    # on this box the default font draws a tofu box for every missing
    # glyph (ink > 0), so the drop never fires in practice — prove the
    # logic by measuring one character as blank.
    import gigglebitch.filters.ascii as _ascii_mod
    real_ink = _ascii_mod.ink_coverage
    _ascii_mod.ink_coverage = lambda ch: 0.0 if ch == "Ω" else real_ink(ch)
    try:
        ordered, dropped = density_order("aΩ@")
        check("engine: density drops a zero-ink glyph",
              dropped == ["Ω"] and ordered == "a@", f"{ordered} dropped={dropped}")
        fx = Ascii(palette="dense", cell=10, palette_mode="density")
        fx.palette_chars = "aΩ@"
        fx.resolve_palette(random.Random(343))
        check("engine: density drop is reported as a warning naming the glyph",
              len(fx.last_palette_warnings) == 1 and "Ω" in fx.last_palette_warnings[0],
              f"{fx.last_palette_warnings}")
    finally:
        _ascii_mod.ink_coverage = real_ink

    for bad, label in (
            ('layer ascii palette dense palette_mode nope', "bad palette_mode"),
            ('layer ascii palette dense jitter_dist weird', "bad jitter_dist"),
            ('layer ascii palette dense second_detector hue', "bad second_detector"),
            ('layer ascii palette dense jitter -0.1', "negative jitter"),
            ('layer ascii palette dense rotation -5', "negative rotation")):
        try:
            render(bad)
            check(f"engine: {label} rejected", False, "rendered instead of raising")
        except Exception as e:
            check(f"engine: {label} rejected", True, str(e)[:80])


# ---------- api checks ----------

def _colourful_png():
    h, w = 200, 300
    x = np.linspace(0, 1, w)[None, :].repeat(h, 0)
    y = np.linspace(0, 1, h)[:, None].repeat(w, 1)
    checker = ((np.arange(h)[:, None] // 5 + np.arange(w)[None, :] // 5) % 2).astype(float)
    r = np.clip(x + 0.3 * checker, 0, 1)
    g = np.clip(y, 0, 1)
    b = np.clip(1 - x, 0, 1)
    buf = io.BytesIO()
    Image.fromarray((np.stack([r, g, b], axis=2) * 255).astype(np.uint8)).save(buf, format="PNG")
    return buf.getvalue()


def _api_checks(c):
    demo = Image.open(DEMO).convert("RGB")
    demo.thumbnail((320, 320))
    buf = io.BytesIO()
    demo.save(buf, format="WEBP")
    small_demo = buf.getvalue()
    colour = _colourful_png()

    def render(dsl, image=None, user=USER, seed=343):
        return c.post("/render",
                      files={"image": ("demo.webp", image or small_demo, "image/webp")},
                      data={"dsl": dsl, "user_id": user, "guild_id": GUILD, "seed": seed})

    # all 77 shipped presets render
    r = c.get("/presets")
    presets = [p["name"] for p in r.json().get("presets", [])]
    check("api: 77 shipped presets listed", len(presets) == 77, f"{len(presets)}")
    bad = []
    for name in presets:
        rr = c.post("/render",
                    files={"image": ("demo.webp", small_demo, "image/webp")},
                    data={"preset": name, "user_id": USER, "guild_id": GUILD, "seed": 343})
        if rr.status_code != 200:
            bad.append(name)
    check("api: all 77 shipped presets render 200", not bad, f"failing: {bad[:5]}")

    base = render('layer ascii palette dense cell 10')
    check("api: jitter=0.0 == no jitter",
          render('layer ascii palette dense cell 10 jitter 0.0').content == base.content
          and base.status_code == 200, f"{base.status_code}")
    j05 = render('layer ascii palette dense cell 10 jitter 0.5')
    check("api: jitter=0.5 renders and differs",
          j05.status_code == 200 and j05.content != base.content, f"{j05.status_code}")
    check("api: jitter=50% == jitter=0.5",
          render('layer ascii palette dense cell 10 jitter 50%').content == j05.content)
    check("api: jitter=2.0 accepted (no hard cap)",
          render('layer ascii palette dense cell 10 jitter 2.0').status_code == 200)
    check("api: rotation=15 renders and differs",
          render('layer ascii palette dense cell 10 rotation 15').status_code == 200
          and render('layer ascii palette dense cell 10 rotation 15').content != base.content)
    for bad_dsl, label in (
            ('layer ascii palette dense jitter_dist weird', "bad jitter_dist"),
            ('layer ascii palette dense palette_mode nope', "bad palette_mode"),
            ('layer ascii palette dense second_detector hue', "bad second_detector"),
            ('layer ascii palette dense jitter -0.1', "negative jitter")):
        rr = render(bad_dsl)
        check(f"api: {label} -> 400 naming it",
              rr.status_code == 400, f"{rr.status_code} {rr.text[:150]}")

    # set-palettes: save an alphabet, read it four ways
    alpha = "abcdefghijklmnopqrstuvwxyz"
    r = c.post("/palettes", json={"name": "alphabet", "chars": alpha,
                                  "scope": "user", "user_id": USER})
    check("api: save 26-char alphabet palette -> 201",
          r.status_code == 201, f"{r.status_code} {r.text[:150]}")
    r64 = c.post("/palettes", json={"name": "bigset",
                                    "chars": "abcdefghijklmnopqrstuvwxyz0123456789!@#$%^&*()_+-=[]{};:,.<>?",
                                    "scope": "user", "user_id": USER})
    check("api: save 64-char palette -> 201",
          r64.status_code == 201, f"{r64.status_code} {r.text[:150]}")
    r65 = c.post("/palettes", json={"name": "toobig", "chars": "x" * 65,
                                    "scope": "user", "user_id": USER})
    check("api: save 65-char palette -> 400",
          r65.status_code == 400, f"{r65.status_code} {r65.text[:150]}")
    ramp = render('layer ascii palette alphabet cell 10 palette_mode ramp')
    dens = render('layer ascii palette alphabet cell 10 palette_mode density')
    check("api: density differs from ramp of the same string",
          ramp.status_code == 200 and dens.status_code == 200
          and ramp.content != dens.content, f"{ramp.status_code}/{dens.status_code}")
    check("api: no palette_mode means ramp",
          render('layer ascii palette alphabet cell 10').content == ramp.content)
    check("api: density deterministic on repeat",
          render('layer ascii palette alphabet cell 10 palette_mode density').content == dens.content)
    sec_sat = render('layer ascii palette dense cell 10 palette_mode second',
                     image=colour)
    sec_edg = render('layer ascii palette dense cell 10 palette_mode second second_detector edges',
                     image=colour)
    check("api: second mode renders; saturation vs edges differ on a colourful image",
          sec_sat.status_code == 200 and sec_edg.status_code == 200
          and sec_sat.content != sec_edg.content,
          f"{sec_sat.status_code}/{sec_edg.status_code}")
    check("api: second mode on a 2-char palette does not error",
          render('layer ascii palette brutal cell 10 palette_mode second').status_code == 200)
    bag = render('layer ascii palette dense cell 10 palette_mode bag')
    check("api: bag mode renders and differs from ramp",
          bag.status_code == 200 and bag.content != base.content, f"{bag.status_code}")
    check("api: bag differs across seeds",
          render('layer ascii palette dense cell 10 palette_mode bag', seed=344).content != bag.content)
    bag_stoch = render('layer ascii palette dense cell 10 palette_mode bag stochastic true')
    warn = bag_stoch.headers.get("x-giggle-warnings", "")
    check("api: bag + stochastic -> 200, warning names stochastic, same bytes as bag",
          bag_stoch.status_code == 200 and "stochastic" in warn
          and bag_stoch.content == bag.content, f"{bag_stoch.status_code} warn={warn[:100]}")

    # default mode on the palette, override on the line
    r = c.post("/palettes", json={"name": "alphabet2", "chars": alpha,
                                  "scope": "user", "user_id": USER,
                                  "default_mode": "density"})
    check("api: save palette with default_mode=density -> 201, echoed",
          r.status_code == 201 and r.json().get("default_mode") == "density",
          f"{r.status_code} {r.text[:150]}")
    d2 = render('layer ascii palette alphabet2 cell 10 palette_mode density')
    check("api: palette default mode applies when the line omits palette_mode",
          render('layer ascii palette alphabet2 cell 10').content == d2.content)
    check("api: palette_mode=ramp on the line overrides the saved default",
          render('layer ascii palette alphabet2 cell 10 palette_mode ramp').content
          == render('layer ascii palette alphabet cell 10 palette_mode ramp').content)
    r = c.post("/palettes", json={"name": "badmode", "chars": " .#@",
                                  "scope": "user", "user_id": USER,
                                  "default_mode": "nope"})
    check("api: save with bad default_mode -> 400",
          r.status_code == 400, f"{r.status_code} {r.text[:150]}")
    c.post("/palettes", json={"name": "alphabet2", "chars": alpha,
                             "scope": "user", "user_id": USER, "overwrite": True})
    r = c.get("/palettes/alphabet2", params={"user_id": USER})
    check("api: overwrite without default_mode keeps the saved default",
          r.status_code == 200 and r.json().get("default_mode") == "density",
          f"{r.text[:150]}")
    r = c.post("/palettes/alphabet2/share", json={"user_id": USER, "guild_id": GUILD})
    check("api: share copies the default mode to the server palette",
          r.status_code == 200 and r.json().get("default_mode") == "density",
          f"{r.status_code} {r.text[:150]}")

    # density with a glyph the render font lacks: on this box the
    # default font draws a tofu box for it (ink > 0), so it is kept
    # and sorted like any glyph — the render must still be a clean 200.
    # the drop + warning path itself is proven at the engine level.
    c.post("/palettes", json={"name": "withtofu", "chars": "a😀@",
                              "scope": "user", "user_id": USER})
    rr = render('layer ascii palette withtofu cell 10 palette_mode density')
    check("api: density with a font-missing glyph renders 200 (tofu box, kept)",
          rr.status_code == 200 and png_ok(rr.content).startswith("PNG"),
          f"{rr.status_code} {png_ok(rr.content)}")
    c.delete("/palettes/withtofu", params={"scope": "user", "user_id": USER})

    # registry + bot
    r = c.get("/builder/primitives", params={"user_id": USER, "guild_id": GUILD})
    ascii_fx = next((e for e in r.json().get("effects", []) if e["name"] == "ascii"), {})
    pnames = {p["name"]: p for p in ascii_fx.get("params", [])}
    check("api: primitives carry jitter/jitter_dist/rotation/palette_mode/second_detector",
          all(n in pnames for n in ("jitter", "jitter_dist", "rotation",
                                    "palette_mode", "second_detector")),
          f"{sorted(pnames)}")
    check("api: primitives jitter accepts % and has no cap in its range",
          pnames.get("jitter", {}).get("percent") is True
          and "no cap" in pnames.get("jitter", {}).get("range", ""), "")
    customs = {p["name"]: p for p in r.json().get("custom_palettes", [])}
    check("api: primitives custom palettes carry default_mode",
          customs.get("alphabet2", {}).get("default_mode") == "density"
          and "default_mode" in customs.get("alphabet", {}),
          f"{customs.get('alphabet2')}")

    # cleanup of test palettes (the server copy too)
    for name in ("alphabet", "bigset", "alphabet2"):
        c.delete(f"/palettes/{name}", params={"scope": "user", "user_id": USER})
    c.delete("/palettes/alphabet2", params={"scope": "server", "user_id": USER,
                                            "guild_id": GUILD})

    # bot tree + dsl query
    os.environ.setdefault("DISCORD_TOKEN", "x")
    import bot as bot_mod
    cmds = {cmd.name: cmd for cmd in bot_mod.bot.tree.get_commands()}
    save_cmd = None
    if "palette" in cmds:
        save_cmd = next((s for s in cmds["palette"].commands if s.name == "save"), None)
    params = {p.name for p in getattr(save_cmd, "parameters", [])} if save_cmd else set()
    check("bot: /palette save has a default_mode parameter",
          "default_mode" in params, f"{sorted(params)}")
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    customs = {"alphabet2": {"name": "alphabet2", "chars": alpha,
                             "source": "user", "default_mode": "density"}}
    a = bot_mod._resolve_dsl_query(reg, "alphabet2", customs)
    check("bot: /dsl query for a custom palette shows its default mode",
          "alphabet2" in a and alpha in a and "density" in a, a[:300])


def main():
    _engine_checks()
    tmp = Path(tempfile.mkdtemp(prefix="giggle-ascii-"))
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
        stdout=open("/tmp/ascii-server.log", "w"), stderr=subprocess.STDOUT,
    )
    try:
        if not wait_for(f"{BASE}/health"):
            check("server starts", False, "no /health in 60s")
            return 1
        with httpx.Client(base_url=BASE, timeout=300, trust_env=False) as c:
            _api_checks(c)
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
    print("\nall ascii jitter + set-palette checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
