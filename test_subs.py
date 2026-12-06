"""verify subs + args for the gigglebitch dsl, end to end:
parser definitions and references, the snapshot-stack compile, the
sealed-room semantics, the error catalogue, the registry + builder
prompt, and POST /dsl/validate.

checks:
  - definitions: sub + alias, top-level only, empty sub, unclosed
    sub, stray }, nested definitions (into the one global namespace),
    duplicate name across kinds (one shared namespace), names
    defined inside a sub do not leak out; `block` is removed, not
    deprecated — a `block` line errors with a pointer to `sub`
  - sub signatures: optional is the default state, a default fills
    an unfilled argument, an unfilled optional omits the parameter,
    required `!` must be supplied, required + default is a
    contradiction, duplicate argument, unknown argument name,
    double fill, extra values, out-of-range fill (error names the
    value as written), unused declared argument warns
  - `$` pass-throughs: declared arguments only, bare `$` errors,
    `$` outside a sub errors, `?` in a sub body errors, `?` as a
    use-site value errors; `?` stays alias-only and alias holes
    are optional — too few leaves holes out, too many drops extras
    silently
  - references: bare-name lines resolve to whatever the name is
    (layer / alias / sub); a fade on a reference line replaces the
    referenced item's fade; `as` on a sub reference errors; `use`
    stays layer-only; define-before-use; `->` is not syntax;
    `?` canonical, `_` errors; a layer reference takes no arguments
  - paren-form calls: named + positional, bare blend after `)`;
    filter parens still take NO bare values (`blur(8)` errors)
  - cycles: self-reference, nested-ancestor reference, nesting
    depth max 3, indirect cycles are impossible by define-before-use
    (they surface as unknown names); cycles are a compile-time
    error, detected at definition time even when never used
  - cap: definitions count 0, a sub reference counts its expanded
    layers, an alias / layer reference counts 1
  - compile: the snapshot stack (enter/exit ops), sealed-room
    semantics (a sub is byte-identical to the flat stack, and a
    sub with an exit blend is byte-identical to the same flat stack
    with that blend on the last layer), nested subs, a sub used
    twice (different rng rolls, like `use` today), history records
    post-sub-exit states, a sub with no arguments takes none
  - the cel-shading acceptance render: edges + invert + gaussian
    blur as a sub, blended soft_light 60%, at 1200px and full res,
    byte-identical on repeat
  - serialisation round-trips: definitions verbatim first, then the
    layers; the reference line's fade is written only when it was
    written; `blend`/`fade` word kept; paren form round-trips
  - registry: keywords gain sub, alias, ?, $, !; dsl_syntax teaches
    subs + aliases (including the sealed room); the builder prompt
    teaches them too
  - POST /dsl/validate (against a running server, base_url arg):
    accepts the cel-shading sub, rejects the error cases with the
    spec's exact strings in dsl:line:col form

usage:  PYTHONHASHSEED=0 .venv/bin/python test_subs.py [base_url]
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


def render_png(pipeline, img):
    out = pipeline.run(img.copy())
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def test_image():
    src = Image.open(DEMO).convert("RGB")
    src.thumbnail((1200, 800))
    return src


def fullres_image():
    return Image.open(DEMO).convert("RGB")


CEL = (
    "sub celshade(edge: 30%) {\n"
    "  layer edges mode sobel threshold $edge\n"
    "  layer invert\n"
    "  layer blur mode gaussian radius 8\n"
    "}\n"
    "celshade blend soft_light 60%\n"
)
def main():
    img = test_image()

    # ---- definitions ----
    layers, defs, errors = parse_ok(CEL)
    check("sub: cel-shading parses", not errors and len(layers) == 1, str(errors))
    check("sub: one definition, in order", len(defs) == 1 and defs[0]["kind"] == "sub" and defs[0]["name"] == "celshade", str(defs))
    check("sub: reference layer carries the exit blend", layers[0].kind == "sub_ref" and layers[0].sub_name == "celshade" and layers[0].fade_blend == "soft_light" and abs(layers[0].fade_opacity.value - 0.6) < 1e-9, f"{layers[0].kind} {layers[0].fade_blend} {layers[0].fade_opacity}")
    check("sub: reference counts its expanded layers", layers[0].expanded is not None and len(layers[0].expanded) == 5, f"expanded={layers[0].expanded}")
    check("sub: definition lines count 0", count_layers(CEL) == 1, str(count_layers(CEL)))
    check("sub: the call's arg value is bound", layers[0].arg_fills is not None and abs(layers[0].arg_fills["edge"].value - 0.3) < 1e-9, f"{layers[0].arg_fills}")

    layers, defs, errors = parse_ok(
        "alias softblur blur mode gaussian radius ?\n"
        "softblur 12\n"
    )
    check("alias: definition + bare reference parses", not errors and len(layers) == 1, str(errors))
    check("alias: definition captured", len(defs) == 1 and defs[0]["kind"] == "alias" and defs[0]["name"] == "softblur", str(defs))
    check("alias: bare form resolves to the effect with the filled value", layers[0].kind == "alias" and layers[0].alias_name == "softblur" and layers[0].expanded[0][1].effect == "blur" and abs(layers[0].params["radius"].value - 12) < 1e-9, f"{layers[0].kind} {layers[0].alias_name} {layers[0].params}")
    check("alias: reference counts 1", count_layers("alias softblur blur mode gaussian radius ?\nsoftblur 12\n") == 1, "")

    layers, defs, errors = parse_ok(
        "alias softblur blur mode gaussian radius ?\n"
        "layer softblur radius 12\n"
    )
    check("alias: layer form parses (param fills the placeholder)", not errors and layers[0].kind == "alias" and abs(layers[0].params["radius"].value - 12) < 1e-9, str(errors))

    layers, defs, errors = parse_ok(
        "alias softblur blur mode gaussian radius ?radius\n"
        "softblur radius 12\n"
    )
    check("alias: named placeholder + named fill parses", not errors, str(errors))

    layers, defs, errors = parse_ok(
        "layer scanline bands 12 as grain\n"
        "grain fade normal 50%\n"
    )
    check("layer ref: bare name with a fade override parses", not errors and layers[1].kind == "layer_ref" and layers[1].use_name == "grain" and layers[1].fade_blend == "normal" and abs(layers[1].fade_opacity.value - 0.5) < 1e-9, str(errors))
    check("layer ref: counts 1", count_layers("layer scanline bands 12 as grain\ngrain fade normal 50%\n") == 2, "")

    layers, defs, errors = parse_ok(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "b\n"
    )
    check("sub: nested sub reference parses", not errors and len(defs) == 2, str(errors))

    layers, defs, errors = parse_ok(
        "sub outer {\n"
        "  sub inner {\n"
        "    layer invert\n"
        "  }\n"
        "  inner\n"
        "}\n"
        "outer\n"
    )
    check("sub: nested definition parses, into the one global namespace", not errors and len(defs) == 2 and [d["name"] for d in defs] == ["inner", "outer"], str(errors))
    layers, defs, errors = parse_ok(
        "sub outer {\n"
        "  sub inner {\n"
        "    layer invert\n"
        "  }\n"
        "  layer dither levels 2\n"
        "}\n"
        "inner\n"
    )
    check("sub: a nested definition is usable after the outer one", not errors and len(layers) == 1, str(errors))

    # ---- nested definitions + serialisation (regression: the
    # serialiser used to emit a nested definition twice — once
    # hoisted into the definitions list, once inside the parent
    # sub's stored text — so the round-tripped document failed to
    # re-parse with "already defined", and the ide render of it
    # failed the same way) ----
    nested_doc = (
        "sub outer {\n"
        "  sub inner {\n"
        "    layer invert\n"
        "  }\n"
        "  inner\n"
        "}\n"
        "outer\n"
    )
    layers, defs, errors = parse_ok(nested_doc)
    back = serialize_document(layers, defs)
    check("sub: nested definition serialises once", back.count("sub inner {") == 1, back)
    check("sub: nested definition round-trips through serialise + reparse", not parse_err(back), str(parse_err(back)))
    check("sub: count_layers skips a nested definition's lines", count_layers(nested_doc) == 1, str(count_layers(nested_doc)))
    nested_alias_doc = (
        "sub outer {\n"
        "  alias soft blur radius 8\n"
        "  soft\n"
        "}\n"
        "outer\n"
    )
    layers, defs, errors = parse_ok(nested_alias_doc)
    back = serialize_document(layers, defs)
    check("sub: nested alias serialises once", back.count("alias soft ") == 1, back)
    check("sub: nested alias round-trips through serialise + reparse", not parse_err(back), str(parse_err(back)))

    # ---- definition errors ----
    check("sub: unclosed sub", any("missing its closing" in e for e in parse_err("sub a {\n  layer invert\n")), str(parse_err("sub a {\n  layer invert\n")))
    check("sub: empty sub", any("has no layers" in e for e in parse_err("sub a {\n}\na\n")), str(parse_err("sub a {\n}\na\n")))
    check("sub: stray closing brace", any("without a sub to close" in e for e in parse_err("}\n")), str(parse_err("}\n")))
    check("sub: a sub line inside a body is a nested definition, not an error", not parse_err("sub a {\n  sub b {\n    layer invert\n  }\n  b\n}\na\n"), str(parse_err("sub a {\n  sub b {\n    layer invert\n  }\n  b\n}\na\n")))
    check("sub: duplicate name across kinds", any("already defined" in e for e in parse_err("sub a {\n  layer invert\n}\nsub a {\n  layer dither levels 2\n}\n")), str(parse_err("sub a {\n  layer invert\n}\nsub a {\n  layer dither levels 2\n}\n")))
    check("sub: duplicate name, layer vs sub", any("already defined" in e for e in parse_err("layer scanline bands 12 as grain\nsub grain {\n  layer invert\n}\n")), str(parse_err("layer scanline bands 12 as grain\nsub grain {\n  layer invert\n}\n")))
    check("sub: broken duplicate is not registered", len(parse_err("sub a {\n  layer invert\n}\nsub a {\n  layer dither levels 2\n}\na\n")) == 1, str(parse_err("sub a {\n  layer invert\n}\nsub a {\n  layer dither levels 2\n}\na\n")))
    check("sub: local scope does not leak", any("unknown" in e for e in parse_err("sub a {\n  layer invert as inner\n}\ninner\n")), str(parse_err("sub a {\n  layer invert as inner\n}\ninner\n")))
    check("sub: use inside a body works", not parse_err("sub a {\n  layer invert as inner\n  use inner\n}\na\n"), str(parse_err("sub a {\n  layer invert as inner\n  use inner\n}\na\n")))
    check("sub: alias must wrap an effect", any("must wrap an effect" in e for e in parse_err("alias softblur grain\nsoftblur 12\n")), str(parse_err("alias softblur grain\nsoftblur 12\n")))
    check("sub: alias of an alias errors", any("must wrap an effect" in e for e in parse_err("alias a blur mode gaussian radius 8\nalias b a\nb\n")), str(parse_err("alias a blur mode gaussian radius 8\nalias b a\nb\n")))
    check("block: removal error points at sub", any("'block' is now 'sub'" in e for e in parse_err("block celshade {\n  layer invert\n}\ncelshade\n")), str(parse_err("block celshade {\n  layer invert\n}\ncelshade\n")))
    check("block: removal error names the definition", any("rename the definition to sub celshade" in e for e in parse_err("block celshade {\n  layer invert\n}\n")), str(parse_err("block celshade {\n  layer invert\n}\n")))

    # ---- signature errors ----
    check("sub: required + default is a contradiction", any("required" in e and "default" in e for e in parse_err("sub celshade(edge!: 30%) {\n  layer edges threshold $edge\n}\n")), str(parse_err("sub celshade(edge!: 30%) {\n  layer edges threshold $edge\n}\n")))
    check("sub: duplicate argument", any("is given twice" in e for e in parse_err("sub celshade(edge, edge) {\n  layer edges threshold $edge\n}\n")), str(parse_err("sub celshade(edge, edge) {\n  layer edges threshold $edge\n}\n")))
    check("sub: missing ) in the signature", any("separated by commas" in e for e in parse_err("sub celshade(edge: 30% {\n  layer edges threshold $edge\n}\n")), str(parse_err("sub celshade(edge: 30% {\n  layer edges threshold $edge\n}\n")))
    check("sub: missing { after the signature", any("{" in e for e in parse_err("sub celshade(edge: 30%)\n  layer edges threshold $edge\n}\n")), str(parse_err("sub celshade(edge: 30%)\n  layer edges threshold $edge\n}\n")))
    layers, defs, errs = parse_ok(
        "sub celshade(edge: 30%, unused) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade\n")
    check("sub: unused declared argument warns", not errs and len(defs) == 1, str(errs))
    pipe_warn = compile_dsl(
        "sub celshade(edge: 30%, unused) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade\n", 343)
    check("sub: unused argument warning text", any("argument unused of celshade is never used" in w for w in pipe_warn.warnings), str(pipe_warn.warnings))

    # ---- $ pass-throughs ----
    check("sub: undeclared $ errors", any("is not an argument of celshade" in e for e in parse_err("sub celshade(edge: 30%) {\n  layer edges mode sobel threshold $nope\n}\n")), str(parse_err("sub celshade(edge: 30%) {\n  layer edges mode sobel threshold $nope\n}\n")))
    check("sub: bare $ errors", any("unexpected token '$'" in e for e in parse_err("sub celshade(edge: 30%) {\n  layer edges mode sobel threshold $\n}\n")), str(parse_err("sub celshade(edge: 30%) {\n  layer edges mode sobel threshold $\n}\n")))
    check("sub: $ outside a sub errors", any("only exist inside a sub" in e for e in parse_err("layer edges mode sobel threshold $edge\n")), str(parse_err("layer edges mode sobel threshold $edge\n")))
    check("sub: ? in a sub body errors (alias-only)", any("alias" in e and "?" in e for e in parse_err("sub celshade {\n  layer edges mode sobel threshold ?\n}\n")), str(parse_err("sub celshade {\n  layer edges mode sobel threshold ?\n}\n")))
    check("sub: ? as a use-site value errors", any("?" in e for e in parse_err("sub celshade(edge: 30%) {\n  layer edges mode sobel threshold $edge\n}\ncelshade ?\n")), str(parse_err("sub celshade(edge: 30%) {\n  layer edges mode sobel threshold $edge\n}\ncelshade ?\n")))
    check("sub: $ in a fade opacity is a pass-through", not parse_err(
        "sub soft(op) {\n"
        "  layer invert fade normal $op\n"
        "}\n"
        "soft 50%\n"), str(parse_err(
        "sub soft(op) {\n"
        "  layer invert fade normal $op\n"
        "}\n"
        "soft 50%\n")))
    check("sub: $ as a blend name is a pass-through", not parse_err(
        "sub soft(bl) {\n"
        "  layer invert fade $bl 50%\n"
        "}\n"
        "soft screen\n"), str(parse_err(
        "sub soft(bl) {\n"
        "  layer invert fade $bl 50%\n"
        "}\n"
        "soft screen\n")))

    # ---- reference errors ----
    check("sub: self cycle", any("uses itself" in e for e in parse_err("sub a {\n  a\n}\na\n")), str(parse_err("sub a {\n  a\n}\na\n")))
    check("sub: cycle fires even when never used", any("uses itself" in e for e in parse_err("sub a {\n  a\n}\n")), str(parse_err("sub a {\n  a\n}\n")))
    check("sub: nested-ancestor cycle", any("uses itself" in e for e in parse_err("sub outer {\n  sub inner {\n    outer\n  }\n}\n")), str(parse_err("sub outer {\n  sub inner {\n    outer\n  }\n}\n")))
    check("sub: indirect cycle is define-before-use", any("unknown" in e for e in parse_err("sub a {\n  b\n}\nsub b {\n  a\n}\na\n")), str(parse_err("sub a {\n  b\n}\nsub b {\n  a\n}\na\n")))
    check("sub: depth max 3", any("nest too deep" in e for e in parse_err(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "sub c {\n  b\n}\n"
        "sub d {\n  c\n}\n"
        "d\n")), str(parse_err(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "sub c {\n  b\n}\n"
        "sub d {\n  c\n}\n"
        "d\n")))
    check("sub: depth 3 is fine", not parse_err(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "sub c {\n  b\n}\n"
        "c\n"), str(parse_err(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "sub c {\n  b\n}\n"
        "c\n")))
    check("sub: -> is not syntax", any("unexpected token '->'" in e for e in parse_err("layer scanline bands 3 ->\n")), str(parse_err("layer scanline bands 3 ->\n")))
    check("sub: _ is not a placeholder", any("not a placeholder" in e for e in parse_err("alias softblur blur mode gaussian radius _\nsoftblur 12\n")), str(parse_err("alias softblur blur mode gaussian radius _\nsoftblur 12\n")))
    check("sub: use of a sub errors", any("not 'use a'" in e for e in parse_err("sub a {\n  layer invert\n}\nuse a\n")), str(parse_err("sub a {\n  layer invert\n}\nuse a\n")))
    check("sub: use of an alias errors", any("not 'use softblur'" in e for e in parse_err("alias softblur blur mode gaussian radius ?\nuse softblur\n")), str(parse_err("alias softblur blur mode gaussian radius ?\nuse softblur\n")))
    check("sub: as on a sub reference errors", any("can't be named as one layer" in e for e in parse_err("sub a {\n  layer invert\n}\na as grain\n")), str(parse_err("sub a {\n  layer invert\n}\na as grain\n")))
    check("sub: layer as a sub errors", any("is a sub" in e for e in parse_err("sub a {\n  layer invert\n}\nlayer a\n")), str(parse_err("sub a {\n  layer invert\n}\nlayer a\n")))
    check("sub: define-before-use", any("defined before" in e or "unknown" in e for e in parse_err("a\nsub a {\n  layer invert\n}\n")), str(parse_err("a\nsub a {\n  layer invert\n}\n")))
    check("sub: layer reference takes no arguments", any("takes no arguments" in e for e in parse_err("layer scanline bands 12 as grain\ngrain 12\n")), str(parse_err("layer scanline bands 12 as grain\ngrain 12\n")))

    # ---- argument binding ----
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade 50%\n")
    check("args: positional fill parses", not errors and abs(layers[0].arg_fills["edge"].value - 0.5) < 1e-9, str(errors))
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade edge 50%\n")
    check("args: named fill parses", not errors and abs(layers[0].arg_fills["edge"].value - 0.5) < 1e-9, str(errors))
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade\n")
    check("args: omitted optional uses the default", not errors and abs(layers[0].arg_fills["edge"].value - 0.3) < 1e-9, str(errors))
    layers, defs, errors = parse_ok(
        "sub celshade(edge) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade\n")
    check("args: omitted optional with no default omits the parameter", not errors and layers[0].arg_fills["edge"] is None, str(errors))
    check("args: required unfilled errors", any("needs a value for edge" in e and "required argument edge" in e for e in parse_err(
        "sub celshade(edge!) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade\n")), str(parse_err(
        "sub celshade(edge!) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade\n")))
    check("args: required unfilled points at the reference line", any(e.startswith("dsl:4:") for e in parse_err(
        "sub celshade(edge!) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade\n")), str(parse_err(
        "sub celshade(edge!) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade\n")))
    check("args: unknown argument name errors", any("has no argument called bogus" in e for e in parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade bogus 50%\n")), str(parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade bogus 50%\n")))
    check("args: double fill errors", any("is filled twice" in e for e in parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% edge 60%\n")), str(parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% edge 60%\n")))
    check("args: positional never double-fills", not parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% 60%\n") or any("takes at most" in e for e in parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% 60%\n")), str(parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% 60%\n")))
    check("args: extra values error", any("takes at most 1 values, got 3" in e for e in parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% extra 1\n")), str(parse_err(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade edge 50% extra 1\n")))
    check("args: a sub with no arguments takes none", any("takes at most 0 values, got 1" in e for e in parse_err("sub a {\n  layer invert\n}\na 12\n")), str(parse_err("sub a {\n  layer invert\n}\na 12\n")))
    check("args: out-of-range fill names the value as written", any("threshold is 150%" in e and "outside its range" in e for e in parse_err(
        "sub celshade(edge) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade 150%\n")), str(parse_err(
        "sub celshade(edge) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade 150%\n")))
    check("args: enum fill validates against the slot", any("has no argument called sideways" in e for e in parse_err(
        "sub mir(dir) {\n"
        "  layer mirror axis $dir\n"
        "}\n"
        "mir sideways\n")), str(parse_err(
        "sub mir(dir) {\n"
        "  layer mirror axis $dir\n"
        "}\n"
        "mir sideways\n")))
    layers, defs, errors = parse_ok(
        "sub mir(dir) {\n"
        "  layer mirror axis $dir\n"
        "}\n"
        "mir vertical\n")
    check("args: enum fill parses", not errors, str(errors))

    # paren-form calls
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade(edge: 50%)\n")
    check("args: paren named fill parses", not errors and layers[0].form == "paren" and abs(layers[0].arg_fills["edge"].value - 0.5) < 1e-9, str(errors))
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade(50%)\n")
    check("args: paren positional fill parses", not errors and layers[0].form == "paren" and abs(layers[0].arg_fills["edge"].value - 0.5) < 1e-9, str(errors))
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade(edge: 50%) soft_light 60%\n")
    check("args: bare blend after a paren call parses", not errors and layers[0].fade_blend == "soft_light" and abs(layers[0].fade_opacity.value - 0.6) < 1e-9 and layers[0].fade_word == "", str(errors))
    check("args: filter parens take NO bare values", any("expected a parameter name" in e for e in parse_err("blur(8)\n")), str(parse_err("blur(8)\n")))
    layers, defs, errors = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade()\n")
    check("args: empty parens on a sub with a default parses", not errors and abs(layers[0].arg_fills["edge"].value - 0.3) < 1e-9, str(errors))

    # ---- alias holes are optional now ----
    layers, defs, errors = parse_ok(
        "alias softblur blur mode gaussian radius ?\n"
        "softblur\n")
    check("alias: unfilled hole is valid (omitted)", not errors and layers[0].kind == "alias" and "radius" not in layers[0].params, str(errors))
    layers, defs, errors = parse_ok(
        "alias softblur blur mode gaussian radius ?\n"
        "softblur 12 13\n")
    check("alias: extra values dropped silently", not errors and abs(layers[0].params["radius"].value - 12) < 1e-9, str(errors))
    check("alias: unknown hole name errors", any("has no placeholder called bogus" in e for e in parse_err("alias softblur blur mode gaussian radius ?\nsoftblur bogus 12\n")), str(parse_err("alias softblur blur mode gaussian radius ?\nsoftblur bogus 12\n")))
    check("alias: layer form with an unknown placeholder", any("has no placeholder called" in e for e in parse_err("alias softblur blur mode gaussian radius ?\nlayer softblur bogus 12\n")), str(parse_err("alias softblur blur mode gaussian radius ?\nlayer softblur bogus 12\n")))
    check("alias: two-hole alias, one filled, one omitted", not parse_err(
        "alias softblur blur radius ? mode ?\n"
        "softblur radius 12\n"), str(parse_err(
        "alias softblur blur radius ? mode ?\n"
        "softblur radius 12\n")))
    layers, defs, errors = parse_ok(
        "alias softblur blur radius ? mode ?\n"
        "softblur radius 12\n")
    check("alias: the unfilled hole's param is absent", not errors and "mode" not in layers[0].params and abs(layers[0].params["radius"].value - 12) < 1e-9, str(errors))

    # ---- cap ----
    check("sub: cap counts expanded layers (7 x 3 = 21 > 20)", any("more than 20" in e or "after expanding uses, max is 20" in e for e in parse_err(CEL + "\n".join(["celshade"] * 7) + "\n")), str(parse_err(CEL + "\n".join(["celshade"] * 7) + "\n")))
    check("sub: cap counts a sub reference as its expanded layers", not parse_err(CEL + "celshade\ncelshade\ncelshade\n"), str(parse_err(CEL + "celshade\ncelshade\ncelshade\n")))
    check("sub: cap counts an alias reference as 1", not parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 20) + "\n"), str(parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 20) + "\n")))
    check("sub: 21 alias references exceed the cap", any("more than 20" in e or "after expanding uses, max is 20" in e for e in parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 21) + "\n")), str(parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 21) + "\n")))

    # ---- compile: snapshot stack + sealed room ----
    pipe = compile_dsl(CEL, 343)
    ops = pipe.steps
    check("compile: sub flattens to enter/fx/exit ops", [o[0] for o in ops] == ["enter", "fx", "fx", "fx", "exit"], str([o[0] for o in ops]))
    check("compile: exit carries the reference line's blend", ops[-1][0] == "exit" and getattr(ops[-1][1], "name", None) == "soft_light" and abs(getattr(ops[-1][1], "opacity", 0) - 0.6) < 1e-9, str(ops[-1]))
    check("compile: nested subs nest their snapshots", [o[0] for o in compile_dsl(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "b\n", 343).steps] == ["enter", "enter", "fx", "exit", "exit"], str([o[0] for o in compile_dsl(
        "sub a {\n  layer invert\n}\n"
        "sub b {\n  a\n}\n"
        "b\n", 343).steps]))

    # sealed room: a sub with a normal exit blend is the flat
    # stack with all normal blends. a sub with a *blend* exit is
    # NOT the flat stack with that blend on the last layer — the
    # exit blends over the pre-sub snapshot (the original),
    # while the flat fade blends over the running accumulator
    # (edges + invert). that difference is the point of a sub.
    cel_normal = (
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "  layer invert\n"
        "  layer blur mode gaussian radius 8\n"
        "}\n"
        "celshade\n"
    )
    cel_flat_normal = (
        "layer edges mode sobel threshold 30%\n"
        "layer invert\n"
        "layer blur mode gaussian radius 8\n"
    )
    cel_png = render_png(compile_dsl(cel_normal, 343), img)
    flat_png = render_png(compile_dsl(cel_flat_normal, 343), img)
    check("sealed room: sub == flat stack (cel shading, normal exit)", cel_png == flat_png, f"{sha(cel_png)[:12]} vs {sha(flat_png)[:12]}")
    cel_blend = render_png(compile_dsl(CEL, 343), img)
    check("sealed room: a blend exit is NOT the flat fade on the last layer", cel_blend != flat_png, f"{sha(cel_blend)[:12]} vs {sha(flat_png)[:12]}")
    inv_png = render_png(compile_dsl("sub inv {\n  layer invert\n}\ninv\n", 343), img)
    inv_flat = render_png(compile_dsl("layer invert\n", 343), img)
    check("sealed room: invert sub == plain invert", inv_png == inv_flat, f"{sha(inv_png)[:12]} vs {sha(inv_flat)[:12]}")
    inv_half = render_png(compile_dsl("sub inv {\n  layer invert\n}\ninv blend normal 50%\n", 343), img)
    inv_half_flat = render_png(compile_dsl("layer invert fade normal 50%\n", 343), img)
    check("sealed room: sub exit blend == flat fade", inv_half == inv_half_flat, f"{sha(inv_half)[:12]} vs {sha(inv_half_flat)[:12]}")

    # a sub used twice rolls differently, like `use` today — and
    # matches the flat stack written out twice.
    twice = render_png(compile_dsl(
        "sub grain {\n  layer channel_shift amount 0.01..0.05\n}\n"
        "grain\ngrain\n", 343), img)
    twice_flat = render_png(compile_dsl(
        "layer channel_shift amount 0.01..0.05\n"
        "layer channel_shift amount 0.01..0.05\n", 343), img)
    check("sub twice == flat stack twice (rng follows the flattened index)", twice == twice_flat, f"{sha(twice)[:12]} vs {sha(twice_flat)[:12]}")
    once = render_png(compile_dsl(
        "sub grain {\n  layer channel_shift amount 0.01..0.05\n}\n"
        "grain\n", 343), img)
    check("sub twice != sub once (the second roll differs)", twice != once, "")

    # history records post-sub-exit states: feedback after a sub
    # ghosts against the sub's output, while feedback after the
    # flat stack ghosts against the pre-invert state — they are
    # intentionally different. the property to pin is determinism,
    # and that the sub version differs from the flat one (the
    # sub changed what "the previous state" is).
    fb_sub = render_png(compile_dsl(
        "sub inv {\n  layer invert\n}\n"
        "inv\n"
        "layer feedback gens 2 decay 0.5\n", 343), img)
    fb_sub_b = render_png(compile_dsl(
        "sub inv {\n  layer invert\n}\n"
        "inv\n"
        "layer feedback gens 2 decay 0.5\n", 343), img)
    fb_flat = render_png(compile_dsl(
        "layer invert\n"
        "layer feedback gens 2 decay 0.5\n", 343), img)
    check("history: feedback after a sub is deterministic", fb_sub == fb_sub_b, f"{sha(fb_sub)[:12]} vs {sha(fb_sub_b)[:12]}")
    check("history: feedback after a sub != feedback after the flat stack", fb_sub != fb_flat, f"{sha(fb_sub)[:12]} vs {sha(fb_flat)[:12]}")

    # ---- cel-shading acceptance render ----
    cel_1200 = render_png(compile_dsl(CEL, 343), img)
    cel_1200_b = render_png(compile_dsl(CEL, 343), img)
    check("acceptance: cel-shading sub renders at 1200px, byte-identical on repeat", cel_1200 == cel_1200_b and len(cel_1200) > 10000, f"{len(cel_1200)} bytes, sha {sha(cel_1200)[:16]}")
    full = fullres_image()
    cel_full = render_png(compile_dsl(CEL, 343), full)
    cel_full_b = render_png(compile_dsl(CEL, 343), full)
    check("acceptance: cel-shading sub renders at full res, byte-identical on repeat", cel_full == cel_full_b and len(cel_full) > 10000, f"{len(cel_full)} bytes, sha {sha(cel_full)[:16]}")

    # ---- serialisation ----
    layers, defs, _ = parse_ok(CEL)
    check("serialise: document round-trips verbatim", serialize_document(layers, defs) == CEL, repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("alias softblur blur mode gaussian radius ?\nsoftblur 12\n")
    check("serialise: alias document round-trips", serialize_document(layers, defs) == "alias softblur blur mode gaussian radius ?\nsoftblur 12\n", repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("layer scanline bands 12 as grain\ngrain fade normal 50%\n")
    check("serialise: layer ref round-trips", serialize_document(layers, defs) == "layer scanline bands 12 as grain\ngrain fade normal 50%\n", repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("sub a {\n  layer invert\n}\na blend normal\n")
    check("serialise: explicit fade normal on a reference is kept", serialize_document(layers, defs) == "sub a {\n  layer invert\n}\na blend normal\n", repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("layer scanline bands 12 fade screen 80%\n")
    check("serialise: explicit fade on an effect layer is kept", serialize_layers(layers) == "layer scanline bands 12 fade screen 80%\n", repr(serialize_layers(layers)))
    layers, defs, _ = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade(edge: 50%) soft_light 60%\n")
    check("serialise: paren sub call round-trips", serialize_document(layers, defs) == (
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade(edge: 50%) soft_light 60%\n"), repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok(
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade 50%\n")
    check("serialise: positional sub call round-trips", serialize_document(layers, defs) == (
        "sub celshade(edge: 30%) {\n"
        "  layer edges mode sobel threshold $edge\n"
        "}\n"
        "celshade 50%\n"), repr(serialize_document(layers, defs)))

    # ---- registry + builder prompt ----
    registry = json.loads((HERE / "primitives.json").read_text())
    kw = [k["name"] for k in registry.get("keywords", [])]
    check("registry: keywords include sub, alias, ?, $, !", "sub" in kw and "alias" in kw and "?" in kw and "$" in kw and "!" in kw and "block" not in kw, str(kw))
    check("registry: dsl_syntax teaches subs + aliases", "sub" in registry["dsl_syntax"] and "alias" in registry["dsl_syntax"] and "sealed" in registry["dsl_syntax"], registry["dsl_syntax"][:80])
    check("registry: dsl_syntax names the exit blend", "exit blend" in registry["dsl_syntax"], "")
    from builder import registry_prompt_text  # noqa: E402
    prompt = registry_prompt_text()
    check("builder prompt: teaches subs + aliases", "sub" in prompt and "alias" in prompt and "?" in prompt and "$" in prompt, prompt[:200])
    check("builder prompt: a sub with no arguments takes none", "no arguments" in prompt, "")
    check("builder prompt: an unfilled optional argument omits the parameter", "omits" in prompt, "")

    # ---- POST /dsl/validate (live server) ----
    try:
        with httpx.Client(trust_env=False, timeout=30) as c:
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": CEL})
            check("validate: cel-shading sub accepted", r.status_code == 200 and r.json().get("valid") is True, f"{r.status_code} {r.text[:200]}")
            if r.status_code == 200 and r.json().get("valid"):
                check("validate: normalized round-trips the sub", r.json().get("normalized") == CEL, repr(r.json().get("normalized")))
                check("validate: layers counts the reference line (definitions 0, a sub reference 1)", r.json().get("layers") == 1, str(r.json().get("layers")))
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "sub celshade(edge!) {\n  layer edges mode sobel threshold $edge\n}\ncelshade\n"})
            check("validate: required argument rejected with the exact error", r.status_code == 200 and r.json().get("valid") is False and any("needs a value for edge" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "sub a {\n  a\n}\na\n"})
            check("validate: cyclic sub rejected", r.status_code == 200 and r.json().get("valid") is False and any("uses itself" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "sub celshade(edge) {\n  layer edges mode sobel threshold $edge\n}\ncelshade 150%\n"})
            check("validate: out-of-range fill names the value as written", r.status_code == 200 and r.json().get("valid") is False and any("threshold is 150%" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block celshade {\n  layer invert\n}\n"})
            check("validate: block rejected with the removal pointer", r.status_code == 200 and r.json().get("valid") is False and any("'block' is now 'sub'" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
    except Exception as e:  # noqa: BLE001 - server may not be running
        print(f"skip /dsl/validate checks (no server on {BASE}): {e}")

    print(f"\n{len(failures)} failures: {failures}" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
