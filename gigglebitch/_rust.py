"""the rust engine core, behind the GIGGLE_RUST_CORE flag (default off).

the shim owns the pyo3 boundary and nothing else: it converts a
compiled Pipeline's steps into plain data, calls
gigglebitch_core.render, and converts the returned u8 pixels back
into a Pillow image exactly as core.py does. decode stays in
python (Pillow — notably WEBP), PNG encode stays in python
(Pillow, same encoder), and the DSL stays python — the rust core
never sees DSL text, preset names, or the store.

flag: GIGGLE_RUST_CORE=1 routes renders through rust. the default
stays python; cutover is oz's call, not a code change. the flag is
read at call time (not import time) so tests and the live service
can flip it without a restart of the python process — the systemd
service still needs a restart to pick up a changed .env, as usual.

per-step seeds are derived inside rust from (seed, index,
effect_name) via a stable hash — python's hash() and
PYTHONHASHSEED=0 disappear from the rust path entirely.

the ascii `bg` parameter is NOT passed across the boundary: it is
not a registry parameter (it lives only in the python
constructor's signature, always the default black in every preset
and in the DSL), and the rust ascii canvas is always black.
"""

import inspect
import os

try:
    import gigglebitch_core as _core

    _CORE_AVAILABLE = True
except ImportError:  # the extension is not built (yet)
    _core = None
    _CORE_AVAILABLE = False


def rust_core_available() -> bool:
    """is the compiled rust extension importable?"""
    return _CORE_AVAILABLE


def rust_core_enabled() -> bool:
    """is the rust path switched on right now? default off."""
    return _CORE_AVAILABLE and os.environ.get("GIGGLE_RUST_CORE", "") == "1"


# parameters that are not part of the effect's registry surface
# and never cross the boundary. `bg` is the only one: the ascii
# canvas background, always the default black (see the module
# docstring).
_SKIP_PARAMS = frozenset({"bg"})


def effect_params(fx) -> dict:
    """the resolved parameters of one compiled effect step, as
    plain JSON-able values. ranges are already rolled by dsl.py;
    palette characters are already substituted by server.py (the
    `palette_chars` / `palette_default_mode` attributes the api
    sets on ascii steps ride along as extra keys — the rust core
    receives a character string, never a palette name)."""
    params = {}
    try:
        sig = inspect.signature(type(fx).__init__)
    except (TypeError, ValueError):
        sig = None
    names = list(sig.parameters) if sig is not None else []
    for name in names:
        if name in ("self",) or name in _SKIP_PARAMS:
            continue
        # *args / **kwargs are not real parameters: a class with
        # no __init__ of its own inherits object.__init__, whose
        # signature is (self, /, *args, **kwargs) — without this
        # skip, "args" and "kwargs" cross the boundary as bogus
        # params and the rust core rejects them (grayscale hit
        # this on first render; invert defines __init__(self)
        # explicitly and never did).
        kind = sig.parameters[name].kind
        if kind in (inspect.Parameter.VAR_POSITIONAL,
                    inspect.Parameter.VAR_KEYWORD):
            continue
        value = getattr(fx, name, None)
        params[name] = _to_plain(value, fx.name, name)
    # palette resolution extras (ascii / ghost_ascii only).
    if hasattr(fx, "palette"):
        if getattr(fx, "palette_chars", None) is not None:
            params["palette_chars"] = fx.palette_chars
        if getattr(fx, "palette_default_mode", None) is not None:
            params["palette_default_mode"] = fx.palette_default_mode
    return params


def _to_plain(value, effect, name):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise ValueError(
        f"{effect} parameter {name!r} has an unserializable value {value!r} "
        f"— it cannot cross the rust boundary"
    )


def pipeline_to_steps(pipeline) -> list:
    """a compiled Pipeline's steps as plain data. enter/exit ops
    consume no fx index, exactly like the python pipeline — a
    block used twice rolls differently, like `use` today."""
    steps = []
    fx_index = 0
    for op in pipeline.steps:
        tag = op[0]
        if tag == "enter":
            steps.append({"op": "enter"})
        elif tag == "exit":
            _tag, blend = op
            steps.append({
                "op": "exit",
                "blend": blend.name,
                "opacity": float(blend.opacity),
            })
        else:
            _tag, fx, blend = op
            steps.append({
                "op": "effect",
                "effect": fx.name,
                "params": effect_params(fx),
                "blend": blend.name,
                "opacity": float(blend.opacity),
                "index": fx_index,
            })
            fx_index += 1
    return steps


def render_pipeline(pipeline, img):
    """render a compiled Pipeline through the rust core. returns a
    Pillow RGB image, like Pipeline.run. raises ValueError with
    the effect name and step index attached on a rust error."""
    from PIL import Image

    rgb = img.convert("RGB")
    w, h = rgb.size
    steps = pipeline_to_steps(pipeline)
    try:
        pixels, warnings = _core.render(
            rgb.tobytes(), w, h, steps, int(pipeline.seed), None
        )
    except Exception as e:
        raise ValueError(f"rust render failed: {e}") from e
    _stash_warnings(pipeline, warnings)
    return Image.frombytes("RGB", (w, h), pixels)


def _stash_warnings(pipeline, warnings):
    """surface the rust render's warnings the way the python
    engine records them: on the ascii steps'
    `last_palette_warnings`, so collect_dsl_warnings picks them up
    for the X-Giggle-Warnings header. the warnings only ever arise
    from ascii steps, so there is always one to stash them on."""
    if not warnings:
        return
    for _tag, fx, _blend in pipeline.fx_steps():
        if hasattr(fx, "last_palette_warnings"):
            fx.last_palette_warnings = list(warnings)
            return


def run_pipeline(pipeline, img):
    """the one dispatch point: rust when the flag is on and the
    extension is available, else the python engine. validate_dsl's
    dry run and /render both go through here, so the builder's
    dry-run and the bot's renders follow the same flag."""
    if rust_core_enabled():
        return render_pipeline(pipeline, img)
    return pipeline.run(img)
