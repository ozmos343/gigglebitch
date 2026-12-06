"""verify the gigglebitch dsl (v2) end to end: parser, converter,
validate endpoint, and the byte-identical proof against the current
baseline.

the baseline is test_baseline.json, captured Dec 5, 2026 from the
float32 engine (seed 343, demo tower): every preset at 1200px
(preview_1200) and at full res (fullres). it SUPERSEDES
test_v1_baseline.json (rendered Dec 4, 2026 against the old
float64 parser) — the v1 file is deleted and the old check is gone:
float32 + the feedback previous-state fix + the automata default
0.05 changed every render hash, so the v1 hashes are not a target
any more. the check now is: same seed twice = byte-identical, and
every render matches the new baseline.

checks:
  - every shipped preset (69 files + 8 builtins) parses with the
    new parser, and renders deterministically (same seed twice =
    byte-identical)
  - every preset matches the new baseline at 1200px, and a fixed
    subset of 8 (heaviest + automata + feedback + ascii) matches
    it at full res
  - converter: v1 samples convert to the exact v2 text; converting
    v2 text is a no-op; the cli entry point works
    (python -m gigglebitch.convert_v1); a lone % after a value survives
    conversion (so the "% with a space" rejection still fires)
  - no version marker: a `version 2` first line is rejected — there
    is nothing to distinguish from, so no marker exists
  - named layers: as/use, name-first form, flat copy (editing the
    named layer later does not change earlier uses), unknown layer
    with a did-you-mean, duplicate name, use before definition
  - use preset: inlining through a resolver (user > server > global
    is the caller's job — here a plain dict), unknown preset,
    self-reference cycle, nesting depth
  - new params parse: jitter / jitter_dist / rotation, palette mode
    word (palette alphabet mode density), explicit palette_mode,
    font_size, % on the same params as before, fractions, px units
  - invalid lines give dsl:line:col errors with did-you-mean
    suggestions (unknown effect / param / blend, duplicate param,
    >20 layers, bad %, bad fraction, bad px)
  - POST /dsl/validate (against a running server, base_url arg):
    accepts a good dsl (valid, layers, normalized round-trip),
    rejects a bad one with every error in dsl:line:col form,
    no image in or out
  - the registry carries the dsl in dsl_syntax + keywords (layer,
    use, as, blend, fade, mode) and the parser agrees with it on the %
    params (same check test_builder.py runs)

usage:  PYTHONHASHSEED=0 .venv/bin/python test_dsl_v2.py [base_url]
defaults: http://127.0.0.1:8000. the file re-execs itself with
PYTHONHASHSEED=0 when it is not set, because the engine derives
each step's rng from hash() and the baseline hashes were rendered
with PYTHONHASHSEED=0. exit 0 on all pass, 1 on any failure.
the /dsl/validate checks are skipped when no server answers.
"""

import os
import sys

if os.environ.get("PYTHONHASHSEED") != "0":
    os.environ["PYTHONHASHSEED"] = "0"
    os.execve(sys.executable, [sys.executable, *sys.argv], os.environ)

import glob
import hashlib
import io
import json
import subprocess
from pathlib import Path

import httpx
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gigglebitch.convert_v1 import convert_line, convert_text  # noqa: E402
from gigglebitch.dsl import (  # noqa: E402
    DslValidationError,
    compile_dsl,
    parse_layers,
    serialize_layers,
)
from gigglebitch.presets import PRESETS  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
DEMO = HERE.parent / "vercel-apps" / "gigglebitch" / "assets" / "demo-tower.webp"

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def render_png(pipeline, img):
    out = pipeline.run(img.copy())
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def test_image():
    src = Image.open(DEMO).convert("RGB")
    src.thumbnail((1200, 800))
    return src


def fullres_image():
    return Image.open(DEMO).convert("RGB")


# full-res subset: heaviest + automata + feedback + ascii, so the
# full-res baseline is verified where it matters most without
# rendering all 77 at 1920px on every run.
FULLRES_SUBSET = ["the_bureaucrat_of_broken_glass", "wet_socks",
                  "apostle_static", "vhs_ghost", "mildew_sonata",
                  "the_automata_eat_the_city", "feedback_chapel",
                  "braille_seance"]


def main():
    img = test_image()
    baseline = json.loads((HERE / "test_baseline.json").read_text())
    preview_base = baseline["preview_1200"]
    fullres_base = baseline["fullres"]

    # ---- every shipped preset parses, renders deterministically ----
    names = sorted(f.split("/")[-1][:-7] for f in glob.glob(str(HERE / "data" / "presets" / "*.glitch")))
    names = sorted(set(names) | set(PRESETS))
    check("77 shipped presets", len(names) == 77, str(len(names)))
    bad_parse = []
    for name in names:
        text = PRESETS.get(name)
        if text is None:
            text = (HERE / "data" / "presets" / f"{name}.glitch").read_text()
        try:
            compile_dsl(text, 343)
        except Exception as e:  # noqa: BLE001 - collecting names
            bad_parse.append(f"{name}: {e}")
    check("all 77 shipped presets parse", not bad_parse, str(bad_parse))

    # ---- byte-identical proof vs the current baseline ----
    # every preset matches the re-captured baseline at 1200px, and
    # the full-res subset matches it at native size. the v1 baseline
    # is superseded (float32 + feedback previous-state + automata
    # default 0.05 changed every hash) — there is no v1 comparison
    # left in this file.
    identical, differ, errors = [], [], []
    for name in names:
        text = PRESETS.get(name)
        if text is None:
            text = (HERE / "data" / "presets" / f"{name}.glitch").read_text()
        try:
            png = render_png(compile_dsl(text, 343), img)
            png2 = render_png(compile_dsl(text, 343), img)
            sha = hashlib.sha256(png).hexdigest()
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            continue
        if png != png2:
            errors.append(f"{name}: same seed twice differs")
            continue
        base = preview_base.get(name, {})
        if base.get("sha256") == sha:
            identical.append(name)
        else:
            differ.append(name)
    check("all 77 renders match the current baseline at 1200px",
          not differ and not errors,
          f"differs: {differ} errors: {errors}")
    print(f"    identical {len(identical)}/77 at 1200px")

    full_img = fullres_image()
    full_diff, full_err = [], []
    for name in FULLRES_SUBSET:
        text = PRESETS.get(name)
        if text is None:
            text = (HERE / "data" / "presets" / f"{name}.glitch").read_text()
        try:
            sha = hashlib.sha256(render_png(compile_dsl(text, 343), full_img)).hexdigest()
        except Exception as e:  # noqa: BLE001
            full_err.append(f"{name}: {e}")
            continue
        if fullres_base.get(name, {}).get("sha256") != sha:
            full_diff.append(name)
    check("full-res subset matches the current baseline",
          not full_diff and not full_err,
          f"differs: {full_diff} errors: {full_err}")

    # ---- converter ----
    check("converter: basic line",
          convert_line("channel_shift amount=0.03 | screen 0.8")
          == "layer channel_shift amount 0.03 fade screen 0.8", "")
    check("converter: no blend",
          convert_line("scanline bands=10 | normal") == "layer scanline bands 10 fade normal", "")
    check("converter: range + percent survive",
          convert_line("feedback decay=40%..80% | normal")
          == "layer feedback decay 40%..80% fade normal", "")
    check("converter: lone % survives (space-% still rejects)",
          convert_line("feedback decay=50 % | normal")
          == "layer feedback decay 50 % fade normal", "")
    check("converter: v2 text is a no-op",
          convert_text("layer scanline bands 12 fade screen 80%\nuse grain\n")
          == "layer scanline bands 12 fade screen 80%\nuse grain\n", "")
    check("converter: comments + blanks pass through",
          convert_text("# note\n\nlayer scanline bands 12 fade normal\n")
          == "# note\n\nlayer scanline bands 12 fade normal\n", "")
    r = subprocess.run([sys.executable, "-m", "gigglebitch.convert_v1"],
                       input="scanline bands=10 | normal\n", capture_output=True,
                       text=True, cwd=str(HERE),
                       env={**os.environ, "PYTHONHASHSEED": "0"})
    check("converter: cli entry point (stdin -> stdout)",
          r.returncode == 0 and r.stdout.strip() == "layer scanline bands 10 fade normal",
          r.stdout[:100] + r.stderr[:100])

    # ---- trailing comments: # runs to end of line, anywhere ----
    layers, errs = parse_layers(
        "layer scanline bands 12 # the bands\nlayer invert # and invert\n", 343)
    check("trailing comment: layer lines parse clean",
          not errs and len(layers) == 2, str([e.format() for e in errs]))
    plain, _ = parse_layers("layer scanline bands 12\nlayer invert\n", 343)
    check("trailing comment: same layers as without the comment",
          [l.effect for l in layers] == [l.effect for l in plain]
          and {k: (v.raw, v.value) for k, v in layers[0].params.items()}
          == {k: (v.raw, v.value) for k, v in plain[0].params.items()}, "")
    layers, errs = parse_layers(
        "sub soft { # a sub\n  layer blur radius 8 # inside the body\n} # closes it\nsoft\n", 343)
    check("trailing comment: sub def + body + closing brace parse clean",
          not errs and len(layers) == 1, str([e.format() for e in errs]))
    layers, errs = parse_layers(
        "layer blur( # a paren with a comment in it\n  radius: 8 # (parens here are inert)\n)\n", 343)
    check("trailing comment: parens inside a comment do not unbalance the join",
          not errs and len(layers) == 1, str([e.format() for e in errs]))
    layers, errs = parse_layers("# only a comment\nlayer invert # tail\n", 343)
    check("trailing comment: full-line comment + trailing comment together",
          not errs and len(layers) == 1, str([e.format() for e in errs]))
    try:
        compile_dsl("layer nosuchfx 1 # note\n", 343)
        check("trailing comment: error still points at the bad token", False, "it parsed")
    except DslValidationError as e:
        check("trailing comment: error still points at the bad token",
              e.errors[0].line == 1 and "nosuchfx" in e.format_all()[0],
              e.format_all()[0])

    # ---- no version marker ----
    try:
        compile_dsl("version 2\nlayer scanline bands 12 fade normal\n", 343)
        check("no version marker: `version 2` line is rejected", False, "it parsed")
    except DslValidationError as e:
        check("no version marker: `version 2` line is rejected",
              "version" in e.format_all()[0] and e.errors[0].line == 1,
              e.format_all()[0])

    # ---- named layers ----
    layers, errs = parse_layers(
        "layer ascii palette dense cell 10 as grain\n"
        "use grain\n"
        "layer scanline bands 12 fade screen 80%\n", 343)
    check("named layers: parse clean", not errs, str([e.format() for e in errs]))
    check("named layers: use expands to the named layer",
          len(layers) == 3 and layers[1].kind == "use"
          and layers[1].expanded[0][1].name == "grain", "")
    pipe = compile_dsl(
        "layer ascii palette dense cell 10 as grain\nuse grain\n", 343)
    check("named layers: flat copy renders twice the glyphs",
          len(pipe.steps) == 2 and pipe.steps[0][1].name == pipe.steps[1][1].name, "")
    layers, errs = parse_layers("layer grain as ascii palette dense cell 10\nuse grain\n", 343)
    check("named layers: name-first form", not errs and layers[0].name == "grain",
          str([e.format() for e in errs]))
    try:
        compile_dsl("use grain\nlayer ascii palette dense cell 10 as grain\n", 343)
        check("named layers: use before definition is rejected", False, "it parsed")
    except DslValidationError as e:
        check("named layers: use before definition is rejected",
              "unknown layer 'grain'" in e.format_all()[0], e.format_all()[0])
    try:
        compile_dsl("layer ascii palette dense cell 10 as grain\n"
                    "layer scanline bands 12 as grain\n", 343)
        check("named layers: duplicate name is rejected", False, "it parsed")
    except DslValidationError as e:
        check("named layers: duplicate name is rejected",
              "already defined" in e.format_all()[0], e.format_all()[0])
    try:
        compile_dsl("layer ascii palette dense cell 10 as gran\nuse grain\n", 343)
        check("named layers: unknown layer suggests a close name", False, "it parsed")
    except DslValidationError as e:
        check("named layers: unknown layer suggests a close name",
              "did you mean `gran`" in e.format_all()[0], e.format_all()[0])
    # flat copy, not a live link: the serialiser writes the use back
    ser = serialize_layers(parse_layers(
        "layer ascii palette dense cell 10 as grain\nuse grain\n", 343)[0])
    check("named layers: serialise round-trips",
          ser == "layer ascii palette dense cell 10 as grain\nuse grain\n", repr(ser))

    # ---- use preset ----
    resolver = {"vhs_ghost": PRESETS["vhs_ghost"],
                "loop": "use preset loop\n"}
    layers, errs = parse_layers("use preset vhs_ghost\nlayer scanline bands 4 fade normal\n",
                                343, preset_resolver=resolver.get)
    check("use preset: inlines the preset's layers",
          not errs and len(layers) == 2 and layers[0].kind == "use_preset"
          and len(layers[0].expanded) == 3,
          str([e.format() for e in errs]))
    pipe = compile_dsl("use preset vhs_ghost\n", 343, preset_resolver=resolver.get)
    check("use preset: compiles to the preset's 3 steps", len(pipe.steps) == 3, "")
    try:
        compile_dsl("use preset no_such_preset\n", 343, preset_resolver=resolver.get)
        check("use preset: unknown preset is rejected", False, "it parsed")
    except DslValidationError as e:
        check("use preset: unknown preset is rejected",
              "unknown preset 'no_such_preset'" in e.format_all()[0], e.format_all()[0])
    try:
        compile_dsl("use preset loop\n", 343, preset_resolver=resolver.get)
        check("use preset: self-reference is rejected", False, "it parsed")
    except DslValidationError as e:
        check("use preset: self-reference is rejected",
              "uses itself" in e.format_all()[0], e.format_all()[0])
    try:
        compile_dsl("\n".join(f"layer scanline bands {i} fade normal" for i in range(1, 22)) + "\n", 343)
        check("20-layer cap is enforced", False, "it parsed")
    except DslValidationError as e:
        check("20-layer cap is enforced", "max is 20" in e.format_all()[0], e.format_all()[0])

    # ---- new params parse ----
    for dsl, label in [
        ("layer ascii palette dense cell 10 jitter 0.5 fade normal\n", "jitter"),
        ("layer ascii palette dense cell 10 jitter 50% fade normal\n", "jitter %"),
        ("layer ascii palette dense cell 10 jitter 0.5 jitter_dist normal fade normal\n", "jitter_dist"),
        ("layer ascii palette dense cell 10 rotation 15 fade normal\n", "rotation"),
        ("layer ascii palette alphabet mode density cell 10 fade normal\n", "palette mode word"),
        ("layer ascii palette alphabet palette_mode density cell 10 fade normal\n", "palette_mode param"),
        ("layer ascii palette dense cell 10 font_size 14 fade normal\n", "font_size"),
        ("layer channel_shift amount 1/8 fade screen 80%\n", "fraction"),
        ("layer ascii palette dense cell 10px fade normal\n", "px unit"),
        ("layer feedback decay 40%..80% fade normal\n", "range with %"),
        ("layer scanline bands 8..24 fade normal\n", "int range"),
    ]:
        try:
            compile_dsl(dsl, 343)
            check(f"parses: {label}", True)
        except Exception as e:  # noqa: BLE001
            check(f"parses: {label}", False, str(e))

    # ---- errors are dsl:line:col with suggestions ----
    def expect_error(dsl, needle, label):
        try:
            compile_dsl(dsl, 343)
            check(f"error: {label}", False, "it parsed")
        except DslValidationError as e:
            got = e.format_all()
            check(f"error: {label}",
                  bool(got) and got[0].startswith("dsl:") and needle in got[0],
                  got[0] if got else "")
        except Exception as e:  # noqa: BLE001
            check(f"error: {label}", False, f"wrong exception: {e!r}")

    expect_error("layer scnaline bands 12 fade normal\n", "did you mean `scanline`",
                 "unknown effect suggests scanline")
    expect_error("layer scanline bandz 12 fade normal\n", "did you mean `bands`",
                 "unknown param suggests bands")
    expect_error("layer scanline bands 12 fade scren 80%\n", "did you mean `screen`",
                 "unknown blend suggests screen")
    expect_error("layer scanline bands 12 fade normal\nlayer scanline bands 12 fade normal\n"
                 "layer scanline bands 12 fade normal\nlayer scnaline bands 12 fade normal\n",
                 "dsl:4:", "error names the line (4th line)")
    expect_error("layer scanline bands 12.5 fade normal\n", "whole number",
                 "non-integer int param")
    expect_error("layer feedback decay 0.5 % fade normal\n", "unknown parameter",
                 "% with a space is not a value")
    expect_error("layer sine_warp wavelength 50% fade normal\n", "does not accept percentages",
                 "% on pixels")
    expect_error("layer feedback decay 1/0 fade normal\n", "invalid fraction",
                 "zero denominator fraction")
    expect_error("layer ascii palette dense cell 10px fade normal\nlayer scanline bands 12px fade normal\n",
                 "does not take px", "px on a count param")
    # the `layer` keyword is optional now (paren spec §1): a bare
    # effect line is a layer, not an error.
    _bl, _be = parse_layers("scanline bands 12\n")
    check("bare effect line is a layer (keyword optional)",
          not _be and len(_bl) == 1 and _bl[0].effect == "scanline"
          and _bl[0].layer_keyword is False, str(_be))

    # ---- ranges (Dec 4 audit, applied): widened extremes parse,
    # out-of-range plain floats and % both fail naming the param ----
    for dsl, label in [
        ("layer feedback decay 0 fade normal\n", "decay 0"),
        ("layer feedback decay 1 fade normal\n", "decay 1"),
        ("layer feedback decay 90% fade normal\n", "decay 90% (now inside 0-1)"),
        ("layer channel_shift amount 1 fade normal\n", "amount 1"),
        ("layer ghost_ascii dim 0 fade normal\n", "dim 0"),
        ("layer ghost_ascii dim 1 fade normal\n", "dim 1"),
        ("layer automata thresh 0 fade normal\n", "thresh 0"),
        ("layer automata thresh 1 fade normal\n", "thresh 1"),
        ("layer automata density 0 fade normal\n", "density 0"),
        ("layer automata density 100% fade normal\n", "density 100%"),
        ("layer scanline bands 1 fade normal\n", "bands 1"),
        ("layer scanline bands 100 fade normal\n", "bands 100"),
        ("layer ascii cell 4 fade normal\n", "cell 4 (admits shipped cell=5)"),
        ("layer bit_plane plane 0 fade normal\n", "plane 0 (LSB)"),
        ("layer bit_plane plane 7 fade normal\n", "plane 7 (MSB)"),
        ("layer moire angle 6.28 fade normal\n", "angle 2pi"),
        ("layer sine_warp wavelength 2000 fade normal\n", "wavelength 2000"),
        ("layer row_echo echoes 30 fade normal\n", "echoes 30"),
        ("layer feedback shift 0 fade normal\n", "shift 0"),
        ("layer ascii font_size 64 fade normal\n", "font_size 64"),
        ("layer ascii jitter 2.0 fade normal\n", "jitter 2.0 (no cap)"),
        ("layer ascii rotation 720 fade normal\n", "rotation 720 (no cap)"),
        ("layer block_displace blocks 500 fade normal\n", "blocks 500 (no cap)"),
        ("layer block_displace blocks 1000 fade normal\n", "blocks 1000 (no cap)"),
    ]:
        try:
            compile_dsl(dsl, 343)
            check(f"range: {label} parses", True)
        except Exception as e:  # noqa: BLE001
            check(f"range: {label} parses", False, str(e))
    for dsl, needle, label in [
        ("layer feedback decay 1.5 fade normal\n", "feedback decay is 1.5",
         "plain float above range"),
        ("layer feedback decay 150% fade normal\n", "feedback decay is 150%",
         "% above range"),
        ("layer channel_shift amount 2 fade normal\n", "channel_shift amount is 2",
         "plain amount above 1"),
        ("layer scanline bands 200 fade normal\n", "scanline bands is 200",
         "bands above 100"),
        ("layer scanline bands 0 fade normal\n", "scanline bands is 0",
         "bands below 1"),
        ("layer ascii cell 2 fade normal\n", "ascii cell is 2",
         "cell below floor 4"),
        ("layer voronoi_shatter cells 21 fade normal\n", "voronoi_shatter cells is 21",
         "voronoi cap still enforced"),
        ("layer bit_plane plane 8 fade normal\n", "bit_plane plane is 8",
         "plane above 7"),
        ("layer moire angle 7 fade normal\n", "moire angle is 7",
         "angle above 2pi"),
        ("layer sine_warp wavelength 3 fade normal\n", "sine_warp wavelength is 3",
         "wavelength below 5"),
        ("layer pixel_sort thresh 300 fade normal\n", "pixel_sort thresh is 300",
         "thresh above 255"),
        ("layer dither levels 1 fade normal\n", "dither levels is 1",
         "levels below 2"),
        ("layer ascii font_size 65 fade normal\n", "ascii font_size is 65",
         "font_size above 64"),
        ("layer ascii jitter -1 fade normal\n", "ascii jitter is -1",
         "negative jitter"),
        ("layer block_displace blocks 0 fade normal\n",
         "block_displace blocks is 0", "blocks below 1"),
        ("layer feedback decay 0.4..1.5 fade normal\n", "feedback decay is 1.5",
         "range end above range"),
        ("layer scanline bands 8 fade screen 1.2\n", "blend opacity is 1.2",
         "plain blend opacity above 1"),
    ]:
        expect_error(dsl, needle, label)

    # ---- automata density is a true probability (engine-level) ----
    # white image, thresh 0.5, iterations 0 (no life steps, so the
    # mask is the raw grid): density 0 flips nothing, density 1
    # flips everything, density 0.5 flips about half.
    import numpy as np  # noqa: E402
    import random as _random  # noqa: E402
    from gigglebitch.filters.glitch import CellularErosion  # noqa: E402

    white = np.ones((64, 64, 3), dtype=float)
    for density, lo, hi, label in [
        (0.0, 0.14, 0.16, "density 0 flips nothing"),
        (1.0, 0.99, 1.01, "density 1 flips everything"),
        (0.5, 0.50, 0.65, "density 0.5 flips about half"),
    ]:
        fx = CellularErosion(iterations=0, thresh=0.5, density=density, mode="erode")
        out = fx.apply(white.copy(), _random.Random(343))
        mean = float(out.mean())
        check(f"automata: {label}", lo <= mean <= hi, f"mean {mean:.3f}")

    # ---- registry agrees with the parser ----
    reg = json.loads((HERE / "primitives.json").read_text())
    from gigglebitch.dsl import PERCENT_PARAMS  # noqa: E402
    reg_percent = {(fx["name"], p["name"]) for fx in reg["effects"]
                   for p in fx["params"] if p.get("percent")}
    dsl_percent = {(fx, p) for fx, ps in PERCENT_PARAMS.items() for p in ps}
    check("registry: % markers match parser table", reg_percent == dsl_percent,
          f"registry-only {reg_percent - dsl_percent} parser-only {dsl_percent - reg_percent}")
    import re as _re  # noqa: E402
    from gigglebitch.dsl import PARAM_RANGES  # noqa: E402

    def _reg_range(s):
        m = _re.match(r"^(-?[\d.]+) to (-?[\d.]+)$", s)
        if m:
            return (float(m.group(1)), float(m.group(2)))
        m = _re.match(r"^(-?[\d.]+) and up", s)
        if m:
            return (float(m.group(1)), None)
        return None

    reg_ranges = {(fx["name"], p["name"]): _reg_range(p["range"])
                  for fx in reg["effects"] for p in fx["params"] if p.get("range")}
    dsl_ranges = {(fx, pn): (float(lo), float(hi) if hi is not None else None)
                  for fx, ps in PARAM_RANGES.items()
                  for pn, (lo, hi) in ps.items()}
    check("registry: ranges match parser table", reg_ranges == dsl_ranges,
          f"mismatch {[k for k in set(reg_ranges) | set(dsl_ranges) if reg_ranges.get(k) != dsl_ranges.get(k)]}")
    check("registry: dsl_syntax is the new syntax",
          "layer <effect>" in reg["dsl_syntax"] and "param=value" not in reg["dsl_syntax"]
          and "| blend" not in reg["dsl_syntax"], "")
    check("registry: keywords layer/use/as/sub/alias/?/$/!/blend/fade/mode/parens",
          [k["name"] for k in reg.get("keywords", [])] == ["layer", "use", "as", "sub", "alias", "?", "$", "!", "blend", "fade", "mode", "parens"],
          str([k["name"] for k in reg.get("keywords", [])]))

    # ---- POST /dsl/validate, when a server answers ----
    try:
        c = httpx.Client(base_url=BASE, timeout=30, trust_env=False)
        c.get("/health").raise_for_status()
        server_up = True
    except Exception:
        server_up = False
        print("skip  /dsl/validate checks (no server on " + BASE + ")")
    if server_up:
        r = c.post("/dsl/validate", json={
            "dsl": "layer channel_shift amount 3% fade screen 80%\nlayer scanline bands 12 fade normal\n",
            "seed": 343})
        body = r.json()
        check("/dsl/validate accepts a good dsl",
              r.status_code == 200 and body.get("valid") is True and body.get("layers") == 2,
              r.text[:200])
        check("/dsl/validate normalizes (values as written)",
              body.get("normalized", "").startswith("layer channel_shift amount 3% fade screen 80%"),
              body.get("normalized", "")[:120])
        r = c.post("/dsl/validate", json={
            "dsl": "layer scnaline bands 12 fade normal\nlayer scanline bandz 4 fade normal\n",
            "seed": 343})
        body = r.json()
        check("/dsl/validate rejects with every error, dsl:line:col",
              r.status_code == 200 and body.get("valid") is False
              and len(body.get("errors", [])) == 2
              and body["errors"][0].startswith("dsl:1:")
              and body["errors"][1].startswith("dsl:2:"),
              r.text[:300])
        r = c.post("/dsl/validate", json={"dsl": "use preset vhs_ghost\n", "seed": 343})
        check("/dsl/validate resolves use preset",
              r.status_code == 200 and r.json().get("valid") is True, r.text[:200])
        r = c.get("/builder/primitives")
        reg2 = r.json()
        check("/builder/primitives carries keywords + new dsl_syntax",
              r.status_code == 200 and "keywords" in reg2
              and "layer <effect>" in reg2.get("dsl_syntax", ""), "")

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all checks passed")


if __name__ == "__main__":
    main()
