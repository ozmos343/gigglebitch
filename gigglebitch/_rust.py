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

sidecar: GIGGLE_RENDERER_URL (e.g. http://127.0.0.1:18081)
routes renders through the standalone rust renderer instead — a
separate process that owns the engine core, so the python API's
~150 MB baseline no longer sits inside the render peak. the
sidecar is opt-in and separate from the flag: when the URL is
set, renders try the sidecar first and fall back to the
in-process extension and then the python engine on fast failures
(unreachable, bad response); a sidecar timeout raises instead of
falling back — the API's 60s clock is already spent, a second
render would be cut off anyway. no auth on localhost (same
posture as the harness tunnel); the sidecar holds no secrets.

per-step seeds are derived inside rust from (seed, index,
effect_name) via a stable hash — python's hash() and
PYTHONHASHSEED=0 disappear from the rust path entirely.

the ascii `bg` parameter is NOT passed across the boundary: it is
not a registry parameter (it lives only in the python
constructor's signature, always the default black in every preset
and in the DSL), and the rust ascii canvas is always black.
"""

import inspect
import json
import logging
import os

import httpx

logger = logging.getLogger("gigglebitch._rust")

# the sidecar's own render timeout is 60s; the client allows a
# little margin so the sidecar's 504 arrives instead of a local
# read timeout.
SIDECAR_TIMEOUT_S = 65.0
# a sidecar probe (for /health) must never stall the endpoint.
SIDECAR_PROBE_TIMEOUT_S = 1.0


class SidecarUnavailable(RuntimeError):
    """the sidecar could not serve this render — the caller falls
    back to the next engine in the chain (in-process rust, then
    python). raised for fast failures only: unreachable, bad
    response, a 400 (which also means the two step parsers
    diverged — logged loudly when it happens). a timeout is a
    ValueError instead: the API's 60s clock is already spent."""


def sidecar_url() -> str | None:
    """the configured sidecar URL, or None (sidecar off)."""
    url = os.environ.get("GIGGLE_RENDERER_URL", "").strip()
    return url or None


def sidecar_available(timeout: float = SIDECAR_PROBE_TIMEOUT_S) -> bool:
    """is the configured sidecar answering /health right now?
    False when no sidecar is configured."""
    url = sidecar_url()
    if not url:
        return False
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            r = client.get(url.rstrip("/") + "/health")
            return r.status_code == 200
    except Exception:
        return False


def renderer_mode() -> str:
    """which engine renders are taking right now: rust-sidecar /
    rust-in-process / python. the sidecar wins when configured
    and reachable; the flag decides in-process rust; else python."""
    if sidecar_url() and sidecar_available():
        return "rust-sidecar"
    if rust_core_enabled():
        return "rust-in-process"
    return "python"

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


def render_sidecar(pipeline, img):
    """one render through the standalone sidecar. returns a Pillow
    RGB image, like render_pipeline. raises SidecarUnavailable
    for fast failures (the caller falls back) and ValueError on a
    timeout (the caller does not fall back — see the module
    docstring). the request is multipart: the raw RGB bytes as the
    "image" part, the width/height/seed/steps as JSON in the "meta"
    part — no base64, no JSON body (the old transport added a +33%
    copy and an encode/decode round trip for nothing). the steps
    JSON is the same shape pipeline_to_steps builds for the pyo3
    boundary, so the sidecar parses them with the same validation
    (Step::from_json). the response is requested streamed
    (?stream=1): the sidecar sends the same raw RGB pixels
    chunked, and they are read incrementally into one bytearray
    and then into a Pillow image with frombytes. honest limit:
    streaming saves no peak memory — Pillow cannot share memory
    for RGB (frombuffer copies for RGB), so the bytes plus the
    image are both held either way. the mode is plumbing for a
    future progressive mode, not a memory win by itself."""
    from PIL import Image

    url = sidecar_url()
    rgb = img.convert("RGB")
    w, h = rgb.size
    meta = {
        "width": w,
        "height": h,
        "steps": pipeline_to_steps(pipeline),
        "seed": int(pipeline.seed),
    }
    files = {
        "image": ("image.rgb", rgb.tobytes(), "application/octet-stream"),
        "meta": (None, json.dumps(meta), "application/json"),
    }
    try:
        with httpx.Client(timeout=SIDECAR_TIMEOUT_S, trust_env=False) as client:
            with client.stream(
                "POST", url.rstrip("/") + "/render?stream=1", files=files
            ) as r:
                if r.status_code == 504:
                    raise ValueError("sidecar render timed out (over 60s)")
                if r.status_code != 200:
                    try:
                        detail = r.read().decode("utf-8", "replace")[:200]
                        try:
                            detail = json.loads(detail).get("error", detail)
                        except Exception:
                            pass
                    except Exception:
                        detail = f"HTTP {r.status_code}"
                    if r.status_code == 400:
                        logger.error(
                            "sidecar rejected valid steps (%s) — the two step "
                            "parsers have diverged: %s",
                            r.status_code,
                            detail,
                        )
                    raise SidecarUnavailable(
                        f"sidecar render failed ({r.status_code}): {detail}"
                    )
                warnings = []
                raw = r.headers.get("x-giggle-warnings", "")
                if raw:
                    try:
                        warnings = json.loads(raw)
                    except Exception:
                        warnings = []
                _stash_warnings(pipeline, warnings)
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf.extend(chunk)
    except httpx.ConnectTimeout as e:
        raise SidecarUnavailable(f"sidecar connect timed out: {e}") from e
    except httpx.ConnectError as e:
        raise SidecarUnavailable(f"sidecar unreachable: {e}") from e
    except httpx.InvalidURL as e:
        raise SidecarUnavailable(f"bad sidecar URL {url!r}: {e}") from e
    except httpx.TimeoutException as e:
        # a read timeout: the render itself ran past the clock.
        raise ValueError(f"sidecar render timed out: {e}") from e
    except httpx.HTTPError as e:
        raise SidecarUnavailable(f"sidecar transport error: {e}") from e
    return Image.frombytes("RGB", (w, h), buf)


def run_pipeline(pipeline, img):
    """the one dispatch point: sidecar when GIGGLE_RENDERER_URL
    is set (fall back on fast failures), rust when the flag is on
    and the extension is available, else the python engine.
    validate_dsl's dry run and /render both go through here, so
    the builder's dry-run and the bot's renders follow the same
    dispatch."""
    if sidecar_url():
        try:
            return render_sidecar(pipeline, img)
        except SidecarUnavailable as e:
            logger.warning(
                "sidecar %s unavailable, falling back: %s", sidecar_url(), e
            )
        except ValueError:
            raise
    if rust_core_enabled():
        return render_pipeline(pipeline, img)
    return pipeline.run(img)
