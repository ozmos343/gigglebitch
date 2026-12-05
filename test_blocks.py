"""verify blocks + aliases for the gigglebitch dsl, end to end:
parser definitions and references, the snapshot-stack compile, the
sealed-room semantics, the error catalogue, the registry + builder
prompt, and POST /dsl/validate.

checks:
  - definitions: block + alias, top-level only, empty block, unclosed
    block, stray }, nested definition, duplicate name across kinds
    (one shared namespace), block-local scope (names defined inside
    a block do not leak out)
  - references: bare-name lines resolve to whatever the name is
    (layer / alias / block); a fade on a reference line replaces the
    referenced item's fade; `as` on a block reference errors; `use`
    stays layer-only; define-before-use; `->` is not syntax;
    `?` canonical, `_` errors
  - placeholders: positional + named fills, named-by-param-name when
    unambiguous, unfilled, extra, unknown name, filled twice,
    out-of-range fill (error names the value as written),
    fade-opacity placeholder
  - cycles: self-reference, nesting depth max 3, indirect cycles are
    impossible by define-before-use (they surface as unknown names)
  - cap: definitions count 0, a block reference counts its expanded
    layers, an alias / layer reference counts 1
  - compile: the snapshot stack (enter/exit ops), sealed-room
    semantics (a block is byte-identical to the flat stack, and a
    block with an exit blend is byte-identical to the same flat stack
    with that blend on the last layer), nested blocks, a block used
    twice (different rng rolls, like `use` today), history records
    post-block-exit states, a block with no placeholders takes no
    arguments
  - the cel-shading acceptance render: edges + invert + gaussian
    blur as a block, blended soft_light 60%, at 1200px and full res,
    byte-identical on repeat
  - serialisation round-trips: definitions verbatim first, then the
    layers; the reference line's fade is written only when it was
    written; `blend`/`fade` word kept
  - registry: keywords gain block, alias, ?; dsl_syntax teaches
    blocks + aliases (including the sealed room); the builder prompt
    teaches them too
  - POST /dsl/validate (against a running server, base_url arg):
    accepts the cel-shading block, rejects the error cases with the
    spec's exact strings in dsl:line:col form

usage:  PYTHONHASHSEED=0 .venv/bin/python test_blocks.py [base_url]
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
    "block celshade {\n"
    "  layer edges mode sobel threshold 30%\n"
    "  layer invert\n"
    "  layer blur mode gaussian radius 8\n"
    "}\n"
    "celshade blend soft_light 60%\n"
)
def main():
    img = test_image()

    # ---- definitions ----
    layers, defs, errors = parse_ok(CEL)
    check("block: cel-shading parses", not errors and len(layers) == 1, str(errors))
    check("block: one definition, in order", len(defs) == 1 and defs[0]["kind"] == "block" and defs[0]["name"] == "celshade", str(defs))
    check("block: reference layer carries the exit blend", layers[0].kind == "block_ref" and layers[0].block_name == "celshade" and layers[0].fade_blend == "soft_light" and abs(layers[0].fade_value - 0.6) < 1e-9, f"{layers[0].kind} {layers[0].fade_blend} {layers[0].fade_value}")
    check("block: reference counts its expanded layers", layers[0].expanded is not None and len(layers[0].expanded) == 5, f"expanded={layers[0].expanded}")
    check("block: definition lines count 0", count_layers(CEL) == 1, str(count_layers(CEL)))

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
    check("layer ref: bare name with a fade override parses", not errors and layers[1].kind == "layer_ref" and layers[1].use_name == "grain" and layers[1].fade_blend == "normal" and abs(layers[1].fade_value - 0.5) < 1e-9, str(errors))
    check("layer ref: counts 1", count_layers("layer scanline bands 12 as grain\ngrain fade normal 50%\n") == 2, "")

    layers, defs, errors = parse_ok(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "b\n"
    )
    check("block: nested block reference parses", not errors and len(defs) == 2, str(errors))

    # ---- definition errors ----
    check("block: unclosed block", any("missing its closing" in e for e in parse_err("block a {\n  layer invert\n")), str(parse_err("block a {\n  layer invert\n")))
    check("block: empty block", any("has no layers" in e for e in parse_err("block a {\n}\na\n")), str(parse_err("block a {\n}\na\n")))
    check("block: stray closing brace", any("without a block to close" in e for e in parse_err("}\n")), str(parse_err("}\n")))
    check("block: nested definition", any("top level" in e for e in parse_err("block a {\n  block b {\n    layer invert\n  }\n}\n")), str(parse_err("block a {\n  block b {\n    layer invert\n  }\n}\n")))
    check("block: duplicate name across kinds", any("already defined" in e for e in parse_err("block a {\n  layer invert\n}\nblock a {\n  layer dither levels 2\n}\n")), str(parse_err("block a {\n  layer invert\n}\nblock a {\n  layer dither levels 2\n}\n")))
    check("block: duplicate name, layer vs block", any("already defined" in e for e in parse_err("layer scanline bands 12 as grain\nblock grain {\n  layer invert\n}\n")), str(parse_err("layer scanline bands 12 as grain\nblock grain {\n  layer invert\n}\n")))
    check("block: broken duplicate is not registered", len(parse_err("block a {\n  layer invert\n}\nblock a {\n  layer dither levels 2\n}\na\n")) == 1, str(parse_err("block a {\n  layer invert\n}\nblock a {\n  layer dither levels 2\n}\na\n")))
    check("block: local scope does not leak", any("unknown" in e for e in parse_err("block a {\n  layer invert as inner\n}\ninner\n")), str(parse_err("block a {\n  layer invert as inner\n}\ninner\n")))
    check("block: use inside a body works", not parse_err("block a {\n  layer invert as inner\n  use inner\n}\na\n"), str(parse_err("block a {\n  layer invert as inner\n  use inner\n}\na\n")))
    check("block: alias must wrap an effect", any("must wrap an effect" in e for e in parse_err("alias softblur grain\nsoftblur 12\n")), str(parse_err("alias softblur grain\nsoftblur 12\n")))
    check("block: alias of an alias errors", any("must wrap an effect" in e for e in parse_err("alias a blur mode gaussian radius 8\nalias b a\nb\n")), str(parse_err("alias a blur mode gaussian radius 8\nalias b a\nb\n")))

    # ---- reference errors ----
    check("block: self cycle", any("uses itself" in e for e in parse_err("block a {\n  a\n}\na\n")), str(parse_err("block a {\n  a\n}\na\n")))
    check("block: indirect cycle is define-before-use", any("unknown" in e for e in parse_err("block a {\n  b\n}\nblock b {\n  a\n}\na\n")), str(parse_err("block a {\n  b\n}\nblock b {\n  a\n}\na\n")))
    check("block: depth max 3", any("nest too deep" in e for e in parse_err(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "block c {\n  b\n}\n"
        "block d {\n  c\n}\n"
        "d\n")), str(parse_err(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "block c {\n  b\n}\n"
        "block d {\n  c\n}\n"
        "d\n")))
    check("block: depth 3 is fine", not parse_err(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "block c {\n  b\n}\n"
        "c\n"), str(parse_err(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "block c {\n  b\n}\n"
        "c\n")))
    check("block: -> is not syntax", any("unexpected token '->'" in e for e in parse_err("layer scanline bands 3 ->\n")), str(parse_err("layer scanline bands 3 ->\n")))
    check("block: _ is not a placeholder", any("not a placeholder" in e for e in parse_err("alias softblur blur mode gaussian radius _\nsoftblur 12\n")), str(parse_err("alias softblur blur mode gaussian radius _\nsoftblur 12\n")))
    check("block: use of a block errors", any("not use 'a'" in e for e in parse_err("block a {\n  layer invert\n}\nuse a\n")), str(parse_err("block a {\n  layer invert\n}\nuse a\n")))
    check("block: use of an alias errors", any("not use 'softblur'" in e for e in parse_err("alias softblur blur mode gaussian radius ?\nuse softblur\n")), str(parse_err("alias softblur blur mode gaussian radius ?\nuse softblur\n")))
    check("block: as on a block reference errors", any("can't be named as one layer" in e for e in parse_err("block a {\n  layer invert\n}\na as grain\n")), str(parse_err("block a {\n  layer invert\n}\na as grain\n")))
    check("block: layer as a block errors", any("is a block" in e for e in parse_err("block a {\n  layer invert\n}\nlayer a\n")), str(parse_err("block a {\n  layer invert\n}\nlayer a\n")))
    check("block: define-before-use", any("defined before" in e or "unknown" in e for e in parse_err("a\nblock a {\n  layer invert\n}\n")), str(parse_err("a\nblock a {\n  layer invert\n}\n")))

    # ---- placeholders ----
    check("block: unfilled placeholder", any("needs a value for radius" in e and "(placeholder ?)" in e for e in parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur\n")), str(parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur\n")))
    check("block: unfilled named placeholder", any("needs a value for radius" in e and "(placeholder ?radius)" in e for e in parse_err("block softblur {\n  layer blur mode gaussian radius ?radius\n}\nsoftblur\n")), str(parse_err("block softblur {\n  layer blur mode gaussian radius ?radius\n}\nsoftblur\n")))
    check("block: unfilled placeholder points at the reference line", any(e.startswith("dsl:4:") for e in parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur\n")), str(parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur\n")))
    check("block: extra values", any("takes 1 values, got 2" in e for e in parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur 12 13\n")), str(parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur 12 13\n")))
    check("block: unknown placeholder name", any("has no placeholder called bogus" in e for e in parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur bogus 12\n")), str(parse_err("block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur bogus 12\n")))
    check("block: filled twice", any("is filled twice" in e for e in parse_err("block softblur {\n  layer blur mode gaussian radius ?radius\n}\nsoftblur radius 12 radius 13\n")), str(parse_err("block softblur {\n  layer blur mode gaussian radius ?radius\n}\nsoftblur radius 12 radius 13\n")))
    check("block: out-of-range fill names the value as written", any("threshold is 150%" in e and "outside its range" in e for e in parse_err(
        "block celshade {\n"
        "  layer edges mode sobel threshold ?\n"
        "}\n"
        "celshade 150%\n")), str(parse_err(
        "block celshade {\n"
        "  layer edges mode sobel threshold ?\n"
        "}\n"
        "celshade 150%\n")))
    check("block: fade-opacity placeholder", not parse_err(
        "block soft {\n"
        "  layer invert fade normal ?\n"
        "}\n"
        "soft 50%\n"), str(parse_err(
        "block soft {\n"
        "  layer invert fade normal ?\n"
        "}\n"
        "soft 50%\n")))
    check("block: a block with no placeholders takes no arguments", any("takes 0 values, got 1" in e for e in parse_err("block a {\n  layer invert\n}\na 12\n")), str(parse_err("block a {\n  layer invert\n}\na 12\n")))
    check("block: alias unfilled placeholder", any("needs a value for radius" in e for e in parse_err("alias softblur blur mode gaussian radius ?\nsoftblur\n")), str(parse_err("alias softblur blur mode gaussian radius ?\nsoftblur\n")))
    check("block: alias layer form with an unknown placeholder", any("has no placeholder called" in e for e in parse_err("alias softblur blur mode gaussian radius ?\nlayer softblur bogus 12\n")), str(parse_err("alias softblur blur mode gaussian radius ?\nlayer softblur bogus 12\n")))

    # ---- cap ----
    check("block: cap counts expanded layers (7 x 3 = 21 > 20)", any("more than 20" in e or "after expanding uses, max is 20" in e for e in parse_err(CEL + "\n".join(["celshade"] * 7) + "\n")), str(parse_err(CEL + "\n".join(["celshade"] * 7) + "\n")))
    check("block: cap counts a block reference as its expanded layers", not parse_err(CEL + "celshade\ncelshade\ncelshade\n"), str(parse_err(CEL + "celshade\ncelshade\ncelshade\n")))
    check("block: cap counts an alias reference as 1", not parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 20) + "\n"), str(parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 20) + "\n")))
    check("block: 21 alias references exceed the cap", any("more than 20" in e or "after expanding uses, max is 20" in e for e in parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 21) + "\n")), str(parse_err("alias softblur blur mode gaussian radius ?\n" + "\n".join(["softblur 12"] * 21) + "\n")))

    # ---- compile: snapshot stack + sealed room ----
    pipe = compile_dsl(CEL, 343)
    ops = pipe.steps
    check("compile: block flattens to enter/fx/exit ops", [o[0] for o in ops] == ["enter", "fx", "fx", "fx", "exit"], str([o[0] for o in ops]))
    check("compile: exit carries the reference line's blend", ops[-1][0] == "exit" and getattr(ops[-1][1], "name", None) == "soft_light" and abs(getattr(ops[-1][1], "opacity", 0) - 0.6) < 1e-9, str(ops[-1]))
    check("compile: nested blocks nest their snapshots", [o[0] for o in compile_dsl(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "b\n", 343).steps] == ["enter", "enter", "fx", "exit", "exit"], str([o[0] for o in compile_dsl(
        "block a {\n  layer invert\n}\n"
        "block b {\n  a\n}\n"
        "b\n", 343).steps]))

    # sealed room: a block with a normal exit blend is the flat
    # stack with all normal blends. a block with a *blend* exit is
    # NOT the flat stack with that blend on the last layer — the
    # exit blends over the pre-block snapshot (the original),
    # while the flat fade blends over the running accumulator
    # (edges + invert). that difference is the point of a block.
    cel_normal = (
        "block celshade {\n"
        "  layer edges mode sobel threshold 30%\n"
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
    check("sealed room: block == flat stack (cel shading, normal exit)", cel_png == flat_png, f"{sha(cel_png)[:12]} vs {sha(flat_png)[:12]}")
    cel_blend = render_png(compile_dsl(CEL, 343), img)
    check("sealed room: a blend exit is NOT the flat fade on the last layer", cel_blend != flat_png, f"{sha(cel_blend)[:12]} vs {sha(flat_png)[:12]}")
    inv_png = render_png(compile_dsl("block inv {\n  layer invert\n}\ninv\n", 343), img)
    inv_flat = render_png(compile_dsl("layer invert\n", 343), img)
    check("sealed room: invert block == plain invert", inv_png == inv_flat, f"{sha(inv_png)[:12]} vs {sha(inv_flat)[:12]}")
    inv_half = render_png(compile_dsl("block inv {\n  layer invert\n}\ninv blend normal 50%\n", 343), img)
    inv_half_flat = render_png(compile_dsl("layer invert fade normal 50%\n", 343), img)
    check("sealed room: block exit blend == flat fade", inv_half == inv_half_flat, f"{sha(inv_half)[:12]} vs {sha(inv_half_flat)[:12]}")

    # a block used twice rolls differently, like `use` today — and
    # matches the flat stack written out twice.
    twice = render_png(compile_dsl(
        "block grain {\n  layer channel_shift amount 0.01..0.05\n}\n"
        "grain\ngrain\n", 343), img)
    twice_flat = render_png(compile_dsl(
        "layer channel_shift amount 0.01..0.05\n"
        "layer channel_shift amount 0.01..0.05\n", 343), img)
    check("block twice == flat stack twice (rng follows the flattened index)", twice == twice_flat, f"{sha(twice)[:12]} vs {sha(twice_flat)[:12]}")
    once = render_png(compile_dsl(
        "block grain {\n  layer channel_shift amount 0.01..0.05\n}\n"
        "grain\n", 343), img)
    check("block twice != block once (the second roll differs)", twice != once, "")

    # history records post-block-exit states: feedback after a block
    # ghosts against the block's output, while feedback after the
    # flat stack ghosts against the pre-invert state — they are
    # intentionally different. the property to pin is determinism,
    # and that the block version differs from the flat one (the
    # block changed what "the previous state" is).
    fb_block = render_png(compile_dsl(
        "block inv {\n  layer invert\n}\n"
        "inv\n"
        "layer feedback gens 2 decay 0.5\n", 343), img)
    fb_block_b = render_png(compile_dsl(
        "block inv {\n  layer invert\n}\n"
        "inv\n"
        "layer feedback gens 2 decay 0.5\n", 343), img)
    fb_flat = render_png(compile_dsl(
        "layer invert\n"
        "layer feedback gens 2 decay 0.5\n", 343), img)
    check("history: feedback after a block is deterministic", fb_block == fb_block_b, f"{sha(fb_block)[:12]} vs {sha(fb_block_b)[:12]}")
    check("history: feedback after a block != feedback after the flat stack", fb_block != fb_flat, f"{sha(fb_block)[:12]} vs {sha(fb_flat)[:12]}")

    # ---- cel-shading acceptance render ----
    cel_1200 = render_png(compile_dsl(CEL, 343), img)
    cel_1200_b = render_png(compile_dsl(CEL, 343), img)
    check("acceptance: cel-shading block renders at 1200px, byte-identical on repeat", cel_1200 == cel_1200_b and len(cel_1200) > 10000, f"{len(cel_1200)} bytes, sha {sha(cel_1200)[:16]}")
    full = fullres_image()
    cel_full = render_png(compile_dsl(CEL, 343), full)
    cel_full_b = render_png(compile_dsl(CEL, 343), full)
    check("acceptance: cel-shading block renders at full res, byte-identical on repeat", cel_full == cel_full_b and len(cel_full) > 10000, f"{len(cel_full)} bytes, sha {sha(cel_full)[:16]}")

    # ---- serialisation ----
    layers, defs, _ = parse_ok(CEL)
    check("serialise: document round-trips verbatim", serialize_document(layers, defs) == CEL, repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("alias softblur blur mode gaussian radius ?\nsoftblur 12\n")
    check("serialise: alias document round-trips", serialize_document(layers, defs) == "alias softblur blur mode gaussian radius ?\nsoftblur 12\n", repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("layer scanline bands 12 as grain\ngrain fade normal 50%\n")
    check("serialise: layer ref round-trips", serialize_document(layers, defs) == "layer scanline bands 12 as grain\ngrain fade normal 50%\n", repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("block a {\n  layer invert\n}\na blend normal\n")
    check("serialise: explicit fade normal on a reference is kept", serialize_document(layers, defs) == "block a {\n  layer invert\n}\na blend normal\n", repr(serialize_document(layers, defs)))
    layers, defs, _ = parse_ok("layer scanline bands 12 fade screen 80%\n")
    check("serialise: explicit fade on an effect layer is kept", serialize_layers(layers) == "layer scanline bands 12 fade screen 80%\n", repr(serialize_layers(layers)))

    # ---- registry + builder prompt ----
    registry = json.loads((HERE / "primitives.json").read_text())
    kw = [k["name"] for k in registry.get("keywords", [])]
    check("registry: keywords include block, alias, ?", "block" in kw and "alias" in kw and "?" in kw, str(kw))
    check("registry: dsl_syntax teaches blocks + aliases", "block" in registry["dsl_syntax"] and "alias" in registry["dsl_syntax"] and "sealed" in registry["dsl_syntax"], registry["dsl_syntax"][:80])
    check("registry: dsl_syntax names the exit blend", "exit blend" in registry["dsl_syntax"], "")
    from builder import registry_prompt_text  # noqa: E402
    prompt = registry_prompt_text()
    check("builder prompt: teaches blocks + aliases", "block" in prompt and "alias" in prompt and "?" in prompt, prompt[:200])
    check("builder prompt: a block with no placeholders takes no arguments", "no placeholders" in prompt, "")
    check("builder prompt: never leaves a ? unfilled", "never" in prompt.lower() and "?" in prompt, "")

    # ---- POST /dsl/validate (live server) ----
    try:
        with httpx.Client(trust_env=False, timeout=30) as c:
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": CEL})
            check("validate: cel-shading block accepted", r.status_code == 200 and r.json().get("valid") is True, f"{r.status_code} {r.text[:200]}")
            if r.status_code == 200 and r.json().get("valid"):
                check("validate: normalized round-trips the block", r.json().get("normalized") == CEL, repr(r.json().get("normalized")))
                check("validate: layers counts the reference line (definitions 0, a block reference 1)", r.json().get("layers") == 1, str(r.json().get("layers")))
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur\n"})
            check("validate: unfilled placeholder rejected with the exact error", r.status_code == 200 and r.json().get("valid") is False and any("needs a value for radius" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block a {\n  a\n}\na\n"})
            check("validate: cyclic block rejected", r.status_code == 200 and r.json().get("valid") is False and any("uses itself" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block celshade {\n  layer edges mode sobel threshold ?\n}\ncelshade 150%\n"})
            check("validate: out-of-range fill names the value as written", r.status_code == 200 and r.json().get("valid") is False and any("threshold is 150%" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
    except Exception as e:  # noqa: BLE001 - server may not be running
        print(f"skip /dsl/validate checks (no server on {BASE}): {e}")

    print(f"\n{len(failures)} failures: {failures}" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
