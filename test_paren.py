"""verify the paren form + layer-optional for the gigglebitch dsl,
end to end: the parenthesised filter, the optional `layer` keyword,
bare values on single-parameter effects, the error catalogue, the
serialiser's form preservation, the registry + builder prompt + bot,
and POST /dsl/validate.

checks:
  - paren form: `blur(radius: 8)` parses with form paren and the
    inner text verbatim; comma / newline / both separators; a
    multi-line paren keeps its layout and round-trips verbatim;
    empty parens are valid; the blend goes after the closing paren
    with the keyword optional (`blur(radius: 8) normal 50%`,
    `blur(radius: 8) fade overlay 60%`); `as` trailing and
    name-first; `?` placeholders inside parens in aliases and
    blocks; `palette_mode` via a `mode:` pair after a `palette:` pair
  - layer-optional: a line starting with an effect name is a layer;
    the serialiser writes `layer` only when it was written; old
    keyworded presets keep working unchanged
  - bare values: allowed only on a flat line when the effect has
    exactly one parameter — numbers and enums alike (`mirror
    vertical`, `hist_kidnap flat`, `pixelate 12`); `blur 8` errors;
    never inside parens
  - shadowing: a bare name that is both an effect and a file-defined
    sub/alias/layer resolves to the definition, with a validate
    warning; `layer` is the escape hatch
  - errors (all dsl:line:col): unclosed paren (at the opening
    paren), `)` without a filter to close, missing separator
    (`filter(a:1 b:2)`), unknown param with did-you-mean, missing
    colon, range error naming the value as written, `,` / `:` outside
    parens
  - cap: a multi-line paren layer counts 1; 21 paren layers error
  - compile: a paren preset renders byte-identical to its flat
    equivalent, byte-identical on repeat
  - serialisation round-trips: flat stays flat, paren stays paren
    (including multi-line), `layer` stays written-or-not; the
    validate endpoint's `normalized` round-trips both forms
  - registry: dsl_syntax teaches parens + the optional keyword; a
    `parens` keyword entry; the builder prompt teaches flat-short /
    paren-long; the bot answers `/dsl query:parens` and `query:(`
  - POST /dsl/validate (against a running server, base_url arg):
    accepts a paren preset, rejects the error cases with the spec's
    exact strings, surfaces the shadowing warning

usage:  PYTHONHASHSEED=0 .venv/bin/python test_paren.py [base_url]
defaults: http://127.0.0.1:8000. the file re-execs itself with
PYTHONHASHSEED=0 when it is not set, because the engine derives
each step's rng from hash(). exit 0 on all pass, 1 on any failure.
the /dsl/validate checks are skipped when no server answers.
"""

import os
import sys

if os.environ.get("PYTHONHASHSEED") != "0":
    os.environ["PYTHONHASHSEED"] = "0"
    os.execve(sys.executable, [sys.executable, *sys.argv], os.environ)

import hashlib
import io
import json
from pathlib import Path

import httpx
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gigglebitch.dsl import (  # noqa: E402
    DslValidationError,
    compile_dsl,
    count_layers,
    parse_document,
    parse_layers,
    serialize_document,
    serialize_layers,
)

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
DEMO = HERE.parent / "vercel-apps" / "gigglebitch" / "assets" / "demo-tower.webp"

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def parse_ok(text, seed=343):
    layers, defs, errors = parse_document(text, seed)
    return layers, defs, [e.format() for e in errors]


def parse_err(text, seed=343):
    _, _, errors = parse_ok(text, seed)
    return errors


def render_png(pipe, img):
    buf = io.BytesIO()
    pipe.run(img.copy()).save(buf, format="PNG")
    return buf.getvalue()


def main():
    # ---------- paren form: parse ----------
    layers, _, errs = parse_ok("blur(radius: 8)\n")
    check("paren: parses", not errs, str(errs))
    check("paren: one layer", len(layers) == 1, str(len(layers)))
    if layers:
        l = layers[0]
        check("paren: effect + params",
              l.effect == "blur" and l.params["radius"].raw == "8"
              and l.params["radius"].value == 8, str(l.params))
        check("paren: form + keyword + inner text",
              l.form == "paren" and l.layer_keyword is False
              and l.paren_text == "radius: 8",
              f"form={l.form} kw={l.layer_keyword} text={l.paren_text!r}")
    layers, _, errs = parse_ok("layer blur(radius: 8)\n")
    check("paren: keyworded keeps the keyword",
          not errs and layers and layers[0].layer_keyword is True, str(errs))

    # separators: comma, newline, both
    for text in ("blur(mode: gaussian, radius: 8)\n",
                 "blur(mode: gaussian\nradius: 8)\n",
                 "blur(mode: gaussian,\nradius: 8)\n"):
        layers, _, errs = parse_ok(text)
        check(f"paren: separator {text.splitlines()[0][:30]!r}",
              not errs and len(layers) == 1
              and layers[0].params["mode"].value == "gaussian"
              and layers[0].params["radius"].value == 8, str(errs))
    # multi-line: layout kept verbatim, round-trips verbatim
    multi = "blur(\n  mode: gaussian,\n  radius: 8\n)\n"
    layers, _, errs = parse_ok(multi)
    check("paren: multi-line parses", not errs, str(errs))
    if layers:
        check("paren: multi-line inner text verbatim",
              layers[0].paren_text == "\n  mode: gaussian,\n  radius: 8\n",
              repr(layers[0].paren_text))
        check("paren: multi-line round-trips verbatim",
              serialize_layers(layers) == multi,
              repr(serialize_layers(layers)))
    # empty parens
    layers, _, errs = parse_ok("blur()\n")
    check("paren: empty parens valid",
          not errs and layers and layers[0].params == {}, str(errs))
    # blend after the closing paren, keyword optional
    for text, blend, op in (("blur(radius: 8) normal 50%\n", "normal", 0.5),
                            ("blur(radius: 8) fade overlay 60%\n", "overlay", 0.6),
                            ("blur(radius: 8) screen\n", "screen", 1.0)):
        layers, _, errs = parse_ok(text)
        check(f"paren: blend after paren {text.strip()!r}",
              not errs and layers and layers[0].fade_blend == blend
              and layers[0].fade_value == op, str(errs))
    # as: trailing and name-first
    layers, _, errs = parse_ok("blur(radius: 8) as soft\n")
    check("paren: trailing as",
          not errs and layers and layers[0].name == "soft", str(errs))
    layers, _, errs = parse_ok("soft as blur(radius: 8)\n")
    check("paren: name-first as",
          not errs and layers and layers[0].name == "soft"
          and layers[0].effect == "blur", str(errs))
    layers, _, errs = parse_ok("layer soft as blur(radius: 8)\n")
    check("paren: keyworded name-first as",
          not errs and layers and layers[0].name == "soft"
          and layers[0].layer_keyword is True, str(errs))
    # palette_mode via a mode: pair after a palette: pair
    layers, _, errs = parse_ok(
        "ascii(palette: dense, mode: ramp, cell: 10)\n")
    check("paren: palette mode pair",
          not errs and layers
          and layers[0].params["palette_mode"].value == "ramp"
          and layers[0].params["cell"].value == 10, str(errs))
    # ? inside parens in an alias + a block
    layers, defs, errs = parse_ok(
        "alias softblur blur(radius: ?)\nsoftblur 12\n")
    check("paren: alias with ? in parens",
          not errs and layers and layers[0].params["radius"].value == 12,
          str(errs))
    layers, defs, errs = parse_ok(
        "block celshade {\n  edges(mode: sobel, threshold: ?)\n  invert\n"
        "  blur(mode: gaussian, radius: 8)\n}\ncelshade 30%\n")
    check("paren: block with ? in parens",
          not errs and layers and len(defs) == 1, str(errs))
    # trailing comma before ) is fine
    layers, _, errs = parse_ok("blur(radius: 8,)\n")
    check("paren: trailing comma fine", not errs, str(errs))

    # ---------- layer-optional ----------
    layers, _, errs = parse_ok("scanline bands 12\n")
    check("optional: bare effect is a layer",
          not errs and layers and layers[0].effect == "scanline"
          and layers[0].layer_keyword is False, str(errs))
    check("optional: serialiser omits the keyword",
          serialize_layers(layers) == "scanline bands 12\n",
          repr(serialize_layers(layers)))
    layers, _, errs = parse_ok("layer scanline bands 12\n")
    check("optional: keyworded round-trips keyworded",
          serialize_layers(layers) == "layer scanline bands 12\n",
          repr(serialize_layers(layers)))
    # mixed document round-trips both forms
    doc = ("layer scanline bands 12\n"
           "blur(radius: 8) normal 50%\n"
           "mirror vertical\n")
    layers, defs, errs = parse_ok(doc)
    check("optional: mixed doc round-trips",
          not errs and serialize_document(layers, defs) == doc,
          repr(serialize_document(layers, defs)) if not errs else str(errs))

    # ---------- bare values ----------
    for text, effect, param, value in (
            ("mirror vertical\n", "mirror", "axis", "vertical"),
            ("hist_kidnap flat\n", "hist_kidnap", "target", "flat"),
            ("pixelate 12\n", "pixelate", "size", 12),
            ("layer mirror horizontal\n", "mirror", "axis", "horizontal")):
        layers, _, errs = parse_ok(text)
        check(f"bare: {text.strip()!r}",
              not errs and layers and layers[0].effect == effect
              and layers[0].params[param].value == value, str(errs))
    check("bare: blur 8 errors (multi-param effect)",
          parse_err("blur 8\n") == [
              "dsl:1:6: unknown parameter '8' on blur — expected one of "
              "angle, mode, radius"],
          str(parse_err("blur 8\n")))
    check("bare: no bare value inside parens",
          parse_err("blur(8)\n") == [
              "dsl:1:6: expected a parameter name in a parenthesised "
              "filter, got '8'"],
          str(parse_err("blur(8)\n")))

    # ---------- shadowing ----------
    layers, _, errs = parse_ok(
        "alias blur blur(mode: gaussian, radius: ?)\nblur 12\n")
    check("shadow: bare name resolves to the definition",
          not errs and layers and layers[0].kind == "alias"
          and layers[0].params["radius"].value == 12, str(errs))
    pipe = compile_dsl(
        "alias blur blur(mode: gaussian, radius: ?)\nblur 12\n", 343)
    check("shadow: validate warning on the pipeline",
          any("definition wins" in w for w in
              getattr(pipe, "warnings", [])),
          str(getattr(pipe, "warnings", [])))
    layers, _, errs = parse_ok(
        "alias blur blur(mode: gaussian, radius: ?)\n"
        "layer blur radius 12\n")
    check("shadow: `layer` is the escape hatch",
          not errs and layers and layers[-1].kind == "effect"
          and layers[-1].effect == "blur", str(errs))

    # ---------- errors ----------
    check("error: unclosed paren at the opening paren",
          parse_err("blur(radius: 8\n") == [
              "dsl:1:5: 'blur' is missing its closing ')'"],
          str(parse_err("blur(radius: 8\n")))
    check("error: ) without a filter to close",
          parse_err("blur radius 8)\n") == [
              "dsl:1:14: ')' without a filter to close"],
          str(parse_err("blur radius 8)\n")))
    check("error: missing separator",
          parse_err("blur(radius: 8 mode: gaussian)\n") == [
              "dsl:1:16: pairs inside (...) need a comma or a newline "
              "between them — 'blur(radius: 8 mode: gaussian)' has neither"],
          str(parse_err("blur(radius: 8 mode: gaussian)\n")))
    check("error: unknown param with did-you-mean",
          parse_err("blur(radiu: 8)\n") == [
              "dsl:1:6: unknown parameter 'radiu' on blur — expected one "
              "of angle, mode, radius; did you mean `radius`?"],
          str(parse_err("blur(radiu: 8)\n")))
    check("error: missing colon",
          parse_err("blur(radius 8)\n") == [
              "dsl:1:6: 'radius' needs a ':' after it in a parenthesised "
              "filter, e.g. 'radius: 8'"],
          str(parse_err("blur(radius 8)\n")))
    check("error: range names the value as written",
          parse_err("edges(threshold: 150%)\n") == [
              "dsl:1:18: edges threshold is 150%, outside its range "
              "0.0 to 1.0"],
          str(parse_err("edges(threshold: 150%)\n")))
    check("error: , outside parens",
          parse_err("blur radius 8, mode gaussian\n") == [
              "dsl:1:14: ',' has no meaning outside a parenthesised filter"],
          str(parse_err("blur radius 8, mode gaussian\n")))
    check("error: : outside parens",
          parse_err("blur radius: 8\n") == [
              "dsl:1:12: ':' has no meaning outside a parenthesised filter"],
          str(parse_err("blur radius: 8\n")))
    check("error: ? outside a definition, in parens",
          parse_err("blur(radius: ?)\n") == [
              "dsl:1:14: '?' is a placeholder — it can only appear inside "
              "a block or alias definition"],
          str(parse_err("blur(radius: ?)\n")))
    check("error: duplicate param in parens",
          parse_err("blur(radius: 8, radius: 9)\n") == [
              "dsl:1:17: parameter 'radius' appears twice on one layer"],
          str(parse_err("blur(radius: 8, radius: 9)\n")))

    # ---------- cap ----------
    check("cap: multi-line paren layer counts 1",
          count_layers("blur(\n  radius: 8\n)\n") == 1, "")
    check("cap: 21 paren layers error",
          "21 layers after expanding uses, max is 20" in str(
              _cap_error("\n".join("blur(radius: 8)" for _ in range(21)))),
          "")
    check("cap: definitions still count 0",
          count_layers("block celshade {\n  edges(mode: sobel)\n}\n"
                       "celshade\n") == 1, "")

    # ---------- compile + render ----------
    img = Image.open(DEMO).convert("RGB") if DEMO.exists() else None
    if img is None:
        print("skip  render checks (no demo image)")
    else:
        flat = render_png(compile_dsl(
            "layer blur mode gaussian radius 8\nlayer invert\n", 343), img)
        paren = render_png(compile_dsl(
            "blur(mode: gaussian, radius: 8)\ninvert\n", 343), img)
        check("render: paren identical to flat",
              flat == paren, "")
        paren2 = render_png(compile_dsl(
            "blur(mode: gaussian, radius: 8)\ninvert\n", 343), img)
        check("render: paren byte-identical on repeat",
              paren == paren2, "")
        check("render: multi-line paren identical to flat",
              render_png(compile_dsl(
                  "blur(\n  mode: gaussian,\n  radius: 8\n)\ninvert\n",
                  343), img) == flat, "")

    # ---------- registry / builder prompt / bot ----------
    reg = json.loads((HERE / "primitives.json").read_text())
    check("registry: dsl_syntax teaches parens + optional keyword",
          "blur(radius: 8)" in reg["dsl_syntax"]
          and "the `layer` keyword is optional" in reg["dsl_syntax"], "")
    parens_kw = [k for k in reg["keywords"] if k["name"] == "parens"]
    check("registry: parens keyword entry",
          len(parens_kw) == 1 and "blur(mode: gaussian, radius: 8)"
          in parens_kw[0]["usage"],
          "")
    sys.path.insert(0, str(HERE))
    from builder import registry_prompt_text  # noqa: E402
    prompt = registry_prompt_text(reg)
    check("builder: prompt teaches flat-short / paren-long",
          "parenthesised form for layers with three or more parameters"
          in prompt and "blur(mode: gaussian, radius: 8)" in prompt, "")
    check("builder: prompt teaches the optional keyword",
          "the `layer` keyword is optional" in prompt, "")
    sys.path.insert(0, str(HERE))
    import bot as botmod  # noqa: E402
    for q in ("parens", "("):
        ans = botmod._resolve_dsl_query(reg, q)
        check(f"bot: /dsl query:{q} answers",
              "blur(radius: 8)" in ans and "keyword `parens`" in ans,
              ans[:120])

    # ---------- POST /dsl/validate ----------
    try:
        r = httpx.get(BASE + "/health", timeout=5)
        r.raise_for_status()
    except Exception:
        print(f"skip  /dsl/validate checks (no server on {BASE})")
    else:
        def validate(dsl):
            r = httpx.post(BASE + "/dsl/validate",
                           json={"dsl": dsl, "seed": 343}, timeout=30)
            r.raise_for_status()
            return r.json()
        out = validate("blur(radius: 8)\ninvert\n")
        check("validate: paren preset valid",
              out["valid"] and out["layers"] == 2, str(out))
        check("validate: normalized round-trips the paren form",
              out["normalized"] == "blur(radius: 8)\ninvert\n",
              repr(out["normalized"]))
        out = validate("blur(\n  mode: gaussian,\n  radius: 8\n)\n")
        check("validate: normalized keeps multi-line layout",
              out["normalized"] == "blur(\n  mode: gaussian,\n  radius: 8\n)\n",
              repr(out["normalized"]))
        out = validate("blur(radius: 8 mode: gaussian)\n")
        check("validate: missing separator, exact string",
              not out["valid"] and out["errors"] == [
                  "dsl:1:16: pairs inside (...) need a comma or a newline "
                  "between them — 'blur(radius: 8 mode: gaussian)' has "
                  "neither"], str(out))
        out = validate("blur(radius: 8\n")
        check("validate: unclosed paren, exact string",
              not out["valid"] and out["errors"] == [
                  "dsl:1:5: 'blur' is missing its closing ')'"], str(out))
        out = validate(
            "alias blur blur(mode: gaussian, radius: ?)\nblur 12\n")
        check("validate: shadowing warning surfaces",
              out["valid"] and any("definition wins" in w
                                   for w in out["warnings"]),
              str(out))

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        return 1
    print("all checks passed")
    return 0


def _cap_error(text):
    try:
        compile_dsl(text, 343)
    except DslValidationError as e:
        return e
    return None


if __name__ == "__main__":
    raise SystemExit(main())
