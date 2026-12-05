"""gigglebitch dsl — the dsl. one line = one layer.

syntax:
  layer <effect> <param> <value> ... [as <name>] [blend <blend> [<opacity>]]
  layer <name> as <effect> <param> <value> ... [blend <blend> [<opacity>]]
  use <name>                  — re-use a named layer (flat copy)
  use preset <name>           — inline another preset's layers
  # comments and blank lines are ignored.

numbers carry their meaning: 35% is a percent (/100), 1/2 is a
fraction, 10px is pixels (only on pixel parameters: cell,
wavelength, window, shift, max_gap), bare numbers are counts or
plain fractions. ranges keep the .. form, each end may carry %
or be a fraction: decay 40%..80%, amount 2%..5%. a range rolls
deterministically from the seed.

the blend is how a layer fades into the one below it: `blend screen
80%` is a screen blend at 80% — the blend picks HOW the layer and
what's underneath combine, the opacity picks HOW MUCH of the layer
shows, its transparency relative to the original image. `fade` is
accepted as a synonym for `blend` and means exactly the same thing.
omitting the blend means normal at 1.0. max 20 layers — a `use`
counts as the layers it expands to.

a percentage is checked after conversion against the parameter's
documented range (the ranges in primitives.json), and so is every
plain number — bare, fraction, or px — against the same table.
60% and 0.6 are the same value and share the same fate: outside
the range is a 400 naming the parameter, either way. only the
float parameters whose natural scale is a fraction accept % — they
are listed in PERCENT_PARAMS below, and the registry carries the
same `"percent": true` marker (test_builder.py checks the two
agree, and that PARAM_RANGES agrees with the registry too).
% is not accepted on int, enum, bool, pixel, frequency or angle
parameters, or with a space (50 % is an error: the lone % token is
a malformed value, not a percentage).

the ranges are honest now (Dec 4, 2026 range audit): the ten
%-params take 0–1, the other float and int ranges were widened to
what the code actually does, and the two genuine guards kept are
voronoi cells (4–20, memory) and ascii cell (floor 4, per-glyph
loop cost). jitter and rotation have no cap — anything that does
not break the render is allowed. blur radius has no cap either
(measured Dec 5, 2026: nothing breaks up to 500; motion is the
slow one, ~2 s at radius 200 full res, ~5.5 s at 500, previews
cheap).

named layers: `as <name>` names the layer where it is defined
(names are lowercase [a-z0-9-_], same rules as preset names).
`use <name>` re-uses it verbatim at the point it appears — a copy,
not an alias: editing the named layer later does not retroactively
change earlier uses. a named layer must be defined before it is
used. `use preset <name>` inlines another preset (resolved
user > server > global by the caller, through preset_resolver);
a preset's own named layers are resolved inside itself and do not
leak out.

errors are dsl:line:col: message, with a "did you mean" suggestion
where the registry can offer one. parsing is tolerant per line:
parse_layers returns every error it found, so the ide can show
them all at once; compile_dsl raises DslValidationError carrying
the list (a ValueError subclass, so existing `except ValueError`
handling still works, with str() as the first error).
"""

import difflib
import json
import re
import random
from pathlib import Path

from gigglebitch.core import EFFECTS, Pipeline
from gigglebitch.blend import BLENDS

MAX_LAYERS = 20
MAX_PRESET_DEPTH = 3
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TOKEN_RE = re.compile(r"\S+")
FRAC_RE = re.compile(r"^(-?\d+)/(\d+)$")
NUM_RE = re.compile(r"^-?(\d+\.?\d*|\.\d+)$")

# parameters that take a px unit (lengths in pixels). a px suffix on
# any other parameter is an error, e.g. bands 12px.
PX_PARAMS = {"cell", "wavelength", "window", "shift", "max_gap", "radius"}

# every parameter with a documented range, primitives.json.
# the parser checks every plain number (bare, fraction, px) and
# every % value against this table. a hi of None means no cap —
# jitter, rotation and block_displace blocks have none (oz's rule:
# let the user do whatever they want as long as it doesn't break
# anything); a % is still checked to be >= 0. the two deliberate
# guards are voronoi cells (4–20, memory: a 60-cell float32 distance
# array at 1920x1280 is ~0.6 GB) and ascii cell (floor 4, per-glyph loop).
# blocks measured Dec 5, 2026: one slice-copy per block, memory flat
# (176 MB at 1200px, 381 MB at 1920px) and time linear and small
# (~0.05 ms/block at 1200px) up to 10000 blocks, so no cap earns
# its keep there; the 60 s render timeout is the backstop.
# test_builder.py asserts this table agrees with the registry.
PARAM_RANGES = {
    "channel_shift": {"amount": (0.0, 1.0)},
    "scanline": {"bands": (1, 100)},
    "jpeg_corrupt": {"hits": (1, 100)},
    "ascii": {"cell": (4, 20), "jitter": (0.0, None),
              "rotation": (0.0, None), "font_size": (4, 64)},
    "ghost_ascii": {"cell": (4, 20), "dim": (0.0, 1.0),
                    "glyph_opacity": (0.0, 1.0), "jitter": (0.0, None),
                    "rotation": (0.0, None), "font_size": (4, 64)},
    "pixel_sort": {"thresh": (0, 255)},
    "block_displace": {"blocks": (1, None)},
    "channel_smear": {"window": (1, 200), "channel": (0, 2)},
    "dither": {"levels": (2, 16)},
    "feedback": {"gens": (1, 12), "decay": (0.0, 1.0), "shift": (0, 32)},
    "sine_warp": {"amp": (0.0, 1.0), "wavelength": (5, 2000)},
    "moire": {"amp": (0.0, 1.0), "freq": (0.0, 1.0), "angle": (0.0, 6.28)},
    "voronoi_shatter": {"cells": (4, 20), "max_shift": (0.0, 1.0)},
    "automata": {"iterations": (1, 30), "thresh": (0.0, 1.0),
                 "density": (0.0, 1.0)},
    "chroma_drift": {"buckets": (1, 16), "drift": (0.0, 1.0)},
    "bit_plane": {"plane": (0, 7)},
    "row_echo": {"echoes": (1, 30), "max_gap": (1, 200)},
    "blur": {"radius": (0.0, None), "angle": (0, 360)},
    "edges": {"threshold": (0.0, 1.0)},
}

# % acceptance: effect -> {param: (lo, hi or None for no cap)}.
# derived from PARAM_RANGES above, so the % table and the plain
# table can never disagree with each other — and both are checked
# against primitives.json by test_builder.py. only the float
# parameters whose natural scale is a fraction accept %.
_PERCENT_ACCEPTING = {
    "channel_shift": ["amount"],
    "ghost_ascii": ["dim", "glyph_opacity", "jitter"],
    "feedback": ["decay"],
    "sine_warp": ["amp"],
    "moire": ["amp"],
    "voronoi_shatter": ["max_shift"],
    "automata": ["thresh", "density"],
    "chroma_drift": ["drift"],
    "ascii": ["jitter"],
    "edges": ["threshold"],
}
PERCENT_PARAMS = {
    fx: {p: PARAM_RANGES[fx][p] for p in ps}
    for fx, ps in _PERCENT_ACCEPTING.items()
}
BLEND_OPACITY_RANGE = (0.0, 1.0)

_REGISTRY = None


def _registry():
    """primitives.json, cached. None when the file cannot be found —
    the parser then validates names against the engine signatures
    only, and skips enum-value checks."""
    global _REGISTRY
    if _REGISTRY is None:
        try:
            path = Path(__file__).resolve().parent.parent / "primitives.json"
            _REGISTRY = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            _REGISTRY = False
    return _REGISTRY or None


def _effect_params(effect_name):
    """{param name: spec dict} for an effect, from the registry when
    available, else from the engine constructor signature. the union
    matters: the engine accepts parameters the registry does not
    document (font_size), and the registry documents parameters the
    engine has — a name is valid if either source knows it."""
    import inspect
    specs = {}
    reg = _registry()
    if reg:
        for fx in reg.get("effects", []):
            if fx["name"] == effect_name:
                for p in fx.get("params", []):
                    specs[p["name"]] = p
    cls = EFFECTS.get(effect_name)
    if cls is not None:
        try:
            for p in inspect.signature(cls.__init__).parameters.values():
                if p.name in ("self",):
                    continue
                specs.setdefault(p.name, {"name": p.name, "type": "unknown"})
        except (TypeError, ValueError):
            pass
    return specs


def _suggest(word, candidates):
    """closest valid name, or None. one best match within edit
    distance — the same rule the bot's /dsl query resolution uses."""
    if not word or not candidates:
        return None
    close = difflib.get_close_matches(word, sorted(candidates), n=1, cutoff=0.6)
    return close[0] if close else None


class DslError(ValueError):
    """one parse error, with its position. format() is the
    file:line:col form the ide and the bot print."""

    def __init__(self, message, line, col=1):
        super().__init__(message)
        self.message = message
        self.line = line
        self.col = col

    def format(self):
        return f"dsl:{self.line}:{self.col}: {self.message}"


class DslValidationError(ValueError):
    """the whole parse failed. carries every error found, so the
    ide can show them all; str() is the first one."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__(errors[0].format() if errors else "invalid dsl")

    def format_all(self):
        return [e.format() for e in self.errors]


class ParamValue:
    """one parameter as written and as resolved. raw is the exact
    token(s) the user wrote (50%, 1/2, 40%..80%) — the serialiser
    writes raw back, so switching views never rewrites the text.
    value is the resolved number / string / bool (ranges already
    rolled from the seed)."""

    __slots__ = ("raw", "value")

    def __init__(self, raw, value):
        self.raw = raw
        self.value = value


class Layer:
    """one layer in the model. kind is 'effect' (a real layer),
    'use' (a named-layer reference) or 'use_preset' (a preset
    reference). use forms carry their expansion in `expanded` so
    compile can flatten them and the serialiser can still write
    the reference back."""

    __slots__ = ("kind", "effect", "params", "name", "fade_blend",
                 "fade_opacity", "fade_word", "use_name", "preset_name",
                 "expanded")

    def __init__(self, kind="effect", effect=None, params=None, name=None,
                 fade_blend="normal", fade_opacity=None, fade_word="fade",
                 use_name=None, preset_name=None, expanded=None):
        self.kind = kind
        self.effect = effect
        self.params = params or {}
        self.name = name
        self.fade_blend = fade_blend
        self.fade_opacity = fade_opacity  # ParamValue or None (None = 1.0)
        # the word the line used for the blend — "blend" or "fade".
        # the serialiser writes it back, so a line keeps its keyword.
        self.fade_word = fade_word
        self.use_name = use_name
        self.preset_name = preset_name
        self.expanded = expanded or []

    @property
    def fade_value(self):
        return self.fade_opacity.value if self.fade_opacity is not None else 1.0


def _check_range(f, what, line, col, rng):
    """a resolved number against its documented range. hi None
    means no cap. raises DslError naming the parameter."""
    lo, hi = rng
    if f < lo or (hi is not None and f > hi):
        hi_txt = f" to {hi}" if hi is not None else " and up"
        raise DslError(f"{what} is {f:g}, outside its range {lo}{hi_txt}",
                       line, col)


def _parse_number(tok, what, line, col, percent_range=None, allow_px=False,
                  plain_range=None):
    """one numeric token -> a number. tok may be a percent (50%),
    a fraction (1/2), a pixel value (10px, only when allow_px), or
    a bare number. a % is checked against percent_range; every
    other spelling is checked against plain_range (the same table
    — 60% and 0.6 share a fate). raises DslError naming the problem."""
    if tok.endswith("%"):
        if percent_range is None:
            raise DslError(f"{what} does not accept percentages: {tok!r} "
                           f"(only float parameters marked as accepting % do)",
                           line, col)
        try:
            f = float(tok[:-1]) / 100.0
        except ValueError:
            raise DslError(f"invalid percentage for {what}: {tok!r}", line, col)
        _check_range(f, f"{what}={tok}", line, col, percent_range)
        return f
    if tok.endswith("px"):
        if not allow_px:
            raise DslError(f"{what} does not take px: {tok!r} — px is only "
                           f"for pixel parameters (cell, wavelength, window, shift, max_gap, radius)",
                           line, col)
        num = tok[:-2]
        if not NUM_RE.match(num):
            raise DslError(f"invalid pixel value for {what}: {tok!r}", line, col)
        f = float(num)
        if plain_range is not None:
            _check_range(f, what, line, col, plain_range)
        return int(f) if f.is_integer() else f
    m = FRAC_RE.match(tok)
    if m:
        num, den = int(m.group(1)), int(m.group(2))
        if den == 0:
            raise DslError(f"invalid fraction for {what}: {tok!r}", line, col)
        f = num / den
        if plain_range is not None:
            _check_range(f, what, line, col, plain_range)
        return f
    if not NUM_RE.match(tok):
        raise DslError(f"invalid number for {what}: {tok!r}", line, col)
    f = float(tok)
    if plain_range is not None:
        _check_range(f, what, line, col, plain_range)
    return int(f) if f.is_integer() else f


def _parse_value(tok, rng, fx_name, param, spec, line, col):
    """one parameter value token (or an a..b range) -> ParamValue.
    ranges roll from rng now, deterministically per seed."""
    what = f"{fx_name} {param}"
    percent_range = PERCENT_PARAMS.get(fx_name, {}).get(param)
    plain_range = PARAM_RANGES.get(fx_name, {}).get(param)
    allow_px = param in PX_PARAMS
    ptype = (spec or {}).get("type", "unknown")
    if ".." in tok:
        a, b = tok.split("..", 1)
        if not a or not b:
            raise DslError(f"invalid range for {what}: {tok!r}", line, col)
        if ptype in ("int", "float", "unknown"):
            fa = _parse_number(a, what, line, col, percent_range, allow_px,
                               plain_range)
            fb = _parse_number(b, what, line, col, percent_range, allow_px,
                               plain_range)
            if isinstance(fa, str) or isinstance(fb, str):
                raise DslError(f"invalid range for {what}: {tok!r}", line, col)
            pct = a.endswith("%") or b.endswith("%")
            if pct or not (float(fa).is_integer() and float(fb).is_integer()):
                value = rng.uniform(fa, fb)
            else:
                value = rng.randrange(int(fa), int(fb) + 1)
            if ptype == "int" and isinstance(value, float):
                value = int(round(value))
            return ParamValue(tok, value)
        # a range over non-numeric values: pick an endpoint
        return ParamValue(tok, rng.choice([a, b]))
    if ptype == "bool":
        if tok not in ("true", "false"):
            raise DslError(f"{what} must be true or false, got {tok!r}", line, col)
        return ParamValue(tok, tok == "true")
    if ptype in ("int", "float", "unknown"):
        value = _parse_number(tok, what, line, col, percent_range, allow_px,
                              plain_range)
        if ptype == "int":
            if isinstance(value, float) and not value.is_integer():
                raise DslError(f"{what} must be a whole number, got {tok!r}", line, col)
            value = int(value)
        return ParamValue(tok, value)
    # enum / string value: validated by the caller against the
    # registry values when known (palette names are exempt — custom
    # palettes resolve through the store, not the registry).
    return ParamValue(tok, tok)


def _parse_fade(tokens, i, lineno):
    """tokens[i] is 'blend' or 'fade' — the two words mean exactly
    the same thing. returns (blend, ParamValue|None, next_i).
    the opacity after the blend is optional (default 1.0) and may be
    a percent, a fraction, or a plain number."""
    word, _wcol = tokens[i]
    if i + 1 >= len(tokens):
        tok, col = tokens[i]
        raise DslError(f"{word} needs a blend name after it, e.g. {word} screen 80%",
                       lineno, col)
    blend, bcol = tokens[i + 1]
    if blend not in BLENDS:
        sugg = _suggest(blend, BLENDS)
        msg = f"unknown blend {blend!r} — expected one of {', '.join(sorted(BLENDS))}"
        if sugg:
            msg += f"; did you mean `{sugg}`?"
        raise DslError(msg, lineno, bcol)
    opacity = None
    j = i + 2
    if j < len(tokens) and tokens[j][0] not in ("as",):
        otok, ocol = tokens[j]
        value = _parse_number(otok, "blend opacity", lineno, ocol,
                              BLEND_OPACITY_RANGE, allow_px=False,
                              plain_range=BLEND_OPACITY_RANGE)
        if isinstance(value, str):
            raise DslError(f"invalid blend opacity: {otok!r}", lineno, ocol)
        opacity = ParamValue(otok, value)
        j += 1
    return blend, opacity, j


class _Parser:
    """one parse of one text. keeps the rng, the named layers, the
    preset stack (cycle guard) and the error list."""

    def __init__(self, seed=0, preset_resolver=None):
        self.rng = random.Random(seed)
        self.preset_resolver = preset_resolver
        self.named = {}
        self.errors = []
        self.layers = []
        self.expanded_count = 0

    def _check_cap(self, n, lineno, col):
        self.expanded_count += n
        if self.expanded_count > MAX_LAYERS:
            raise DslError(
                f"{self.expanded_count} layers after expanding uses, max is {MAX_LAYERS}",
                lineno, col)

    def parse_text(self, text, stack=()):
        for lineno, raw in enumerate(text.splitlines(), 1):
            if not raw.strip() or raw.strip().startswith("#"):
                continue
            tokens = [(m.group(0), m.start() + 1)
                      for m in TOKEN_RE.finditer(raw)]
            if not tokens:
                continue
            try:
                layer = self._parse_line(tokens, lineno, stack)
            except DslError as e:
                self.errors.append(e)
                continue
            if layer is None:
                continue
            if layer.name:
                if layer.name in self.named:
                    self.errors.append(DslError(
                        f"layer name {layer.name!r} is already defined",
                        lineno, 1))
                    continue
                self.named[layer.name] = layer
            self.layers.append(layer)
        return self.layers

    def _parse_use(self, tokens, lineno, stack):
        """tokens[0] is 'use'. returns a Layer of kind use/use_preset."""
        if len(tokens) < 2:
            raise DslError("use needs a layer name after it, e.g. use grain",
                           lineno, tokens[0][1])
        if tokens[1][0] == "preset":
            if len(tokens) < 3:
                raise DslError("use preset needs a preset name after it, "
                               "e.g. use preset vhs_ghost", lineno, tokens[1][1])
            name, col = tokens[2]
            if len(tokens) > 3:
                raise DslError(f"unexpected text after use preset {name!r}: "
                               f"{tokens[3][0]!r}", lineno, tokens[3][1])
            if self.preset_resolver is None:
                raise DslError(f"cannot resolve preset {name!r} here — "
                               f"preset references need the api", lineno, col)
            if name in stack:
                raise DslError(f"preset {name!r} uses itself, directly or "
                               f"through other presets", lineno, col)
            if len(stack) >= MAX_PRESET_DEPTH:
                raise DslError(f"preset references nest too deep (max "
                               f"{MAX_PRESET_DEPTH})", lineno, col)
            text = self.preset_resolver(name)
            if text is None:
                sugg = None
                raise DslError(f"unknown preset {name!r}", lineno, col)
            sub = _Parser(seed=0, preset_resolver=self.preset_resolver)
            # the nested preset resolves its own named layers in its
            # own namespace; its ranges roll from the same stream so
            # the whole preset stays deterministic per seed.
            sub.rng = self.rng
            sub.named = {}
            sub.parse_text(text, stack + (name,))
            if sub.errors:
                raise sub.errors[0]
            expanded = []
            for l in sub.layers:
                expanded.extend(_flatten_layer(l))
            # inlined layers lose their names: the names were only
            # for use inside the preset, already resolved.
            for l in expanded:
                l.name = None
            self._check_cap(len(expanded), lineno, col)
            return Layer(kind="use_preset", preset_name=name, expanded=expanded)
        name, col = tokens[1]
        if len(tokens) > 2:
            raise DslError(f"unexpected text after use {name!r}: {tokens[2][0]!r}",
                           lineno, tokens[2][1])
        target = self.named.get(name)
        if target is None:
            sugg = _suggest(name, self.named)
            msg = f"unknown layer {name!r} — define it first with as {name}"
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            raise DslError(msg, lineno, col)
        self._check_cap(1, lineno, col)
        return Layer(kind="use", use_name=name, expanded=[target])

    def _parse_line(self, tokens, lineno, stack):
        first, fcol = tokens[0]
        if first == "use":
            return self._parse_use(tokens, lineno, stack)
        if first != "layer":
            # a bare effect name gets a pointer at the right shape,
            # not just a rejection — the most common mistake is
            # forgetting the `layer` word.
            if first in EFFECTS:
                raise DslError(
                    f"{first!r} is an effect — a layer line reads "
                    f"`layer {first} <param> <value> ...`",
                    lineno, fcol)
            sugg = _suggest(first, list(EFFECTS) + ["layer", "use"])
            msg = f"each line starts with `layer` or `use`, got {first!r}"
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            raise DslError(msg, lineno, fcol)
        rest = tokens[1:]
        if not rest:
            raise DslError("layer needs an effect after it, e.g. layer scanline bands 12",
                           lineno, fcol)
        if rest[0][0] == "use":
            # `layer use <name>` — the use form with the keyword.
            return self._parse_use([("use", rest[0][1])] + rest[1:], lineno, stack)
        name = None
        if (len(rest) >= 3 and rest[1][0] == "as"
                and rest[2][0] in EFFECTS):
            # name-first form: layer <name> as <effect> ...
            name = rest[0][0]
            effect = rest[2][0]
            i = 3
            if not NAME_RE.match(name):
                raise DslError(
                    f"layer name {name!r} must be lowercase letters/digits/_/-, "
                    f"start with a letter or digit, max 64 chars",
                    lineno, rest[0][1])
        else:
            effect = rest[0][0]
            i = 1
            if effect not in EFFECTS:
                sugg = _suggest(effect, EFFECTS)
                msg = f"unknown effect {effect!r} — expected one of {', '.join(sorted(EFFECTS))}"
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, rest[0][1])
        specs = _effect_params(effect)
        params = {}
        fade_blend = "normal"
        fade_opacity = None
        fade_word = "fade"
        seen_fade = False
        while i < len(rest):
            tok, col = rest[i]
            if tok in ("fade", "blend"):
                if seen_fade:
                    raise DslError("blend/fade appears twice on one layer", lineno, col)
                seen_fade = True
                fade_word = tok
                fade_blend, fade_opacity, i = _parse_fade(rest, i, lineno)
                continue
            if tok == "as":
                if i + 1 >= len(rest):
                    raise DslError("as needs a layer name after it, e.g. as grain",
                                   lineno, col)
                name = rest[i + 1][0]
                if not NAME_RE.match(name):
                    raise DslError(
                        f"layer name {name!r} must be lowercase letters/digits/_/-, "
                        f"start with a letter or digit, max 64 chars",
                        lineno, rest[i + 1][1])
                i += 2
                continue
            # a parameter: <name> <value>
            if tok not in specs:
                sugg = _suggest(tok, specs)
                msg = f"unknown parameter {tok!r} on {effect} — expected one of " \
                      f"{', '.join(sorted(specs))}"
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, col)
            if tok in params:
                raise DslError(f"parameter {tok!r} appears twice on one layer",
                               lineno, col)
            if i + 1 >= len(rest) or rest[i + 1][0] in ("fade", "blend", "as"):
                raise DslError(f"parameter {tok!r} needs a value after it",
                               lineno, col)
            vtok, vcol = rest[i + 1]
            spec = specs[tok]
            ptype = spec.get("type", "unknown")
            if ptype == "enum" and tok != "palette":
                values = spec.get("values") or []
                if values and vtok not in values:
                    sugg = _suggest(vtok, values)
                    msg = (f"{effect} {tok} must be one of {', '.join(values)}, "
                           f"got {vtok!r}")
                    if sugg:
                        msg += f"; did you mean `{sugg}`?"
                    raise DslError(msg, lineno, vcol)
            params[tok] = _parse_value(vtok, self.rng, effect, tok, spec,
                                       lineno, vcol)
            i += 2
            # `palette <name> mode <mode>` — the mode word belongs to
            # the palette just read, not to a parameter of its own.
            if tok == "palette" and i < len(rest) and rest[i][0] == "mode":
                if i + 1 >= len(rest):
                    raise DslError("mode needs a palette mode after it: "
                                   "ramp, density, second or bag",
                                   lineno, rest[i][1])
                mtok, mcol = rest[i + 1]
                modes = ["ramp", "density", "second", "bag"]
                if mtok not in modes:
                    sugg = _suggest(mtok, modes)
                    msg = (f"palette mode must be one of {', '.join(modes)}, "
                           f"got {mtok!r}")
                    if sugg:
                        msg += f"; did you mean `{sugg}`?"
                    raise DslError(msg, lineno, mcol)
                if "palette_mode" in params:
                    raise DslError("palette mode given twice on one layer",
                                   lineno, rest[i][1])
                params["palette_mode"] = ParamValue(mtok, mtok)
                i += 2
        self._check_cap(1, lineno, fcol)
        return Layer(kind="effect", effect=effect, params=params, name=name,
                     fade_blend=fade_blend, fade_opacity=fade_opacity,
                     fade_word=fade_word)


def _flatten_layer(layer):
    """expand one model layer into the effect layers it renders as."""
    if layer.kind == "effect":
        return [layer]
    return list(layer.expanded)


def _flatten(layers):
    out = []
    for layer in layers:
        out.extend(_flatten_layer(layer))
    return out


def parse_layers(text, seed=0, preset_resolver=None):
    """parse dsl text into (model layers, errors). tolerant per line:
    every bad line is reported, good lines still parse. an empty
    text is not an error here — compile_dsl rejects it."""
    parser = _Parser(seed=seed, preset_resolver=preset_resolver)
    layers = parser.parse_text(text or "")
    return layers, parser.errors


def compile_dsl(text, seed=0, history_depth=2, preset_resolver=None):
    """compile dsl text into a Pipeline. raises DslValidationError
    (a ValueError) carrying every error found, or ValueError on an
    empty text. ranges roll deterministically from the seed."""
    if not text or not text.strip():
        raise ValueError("empty dsl: give at least one layer line")
    layers, errors = parse_layers(text, seed, preset_resolver)
    if errors:
        raise DslValidationError(errors)
    flat = _flatten(layers)
    if not flat:
        raise ValueError("no layers: dsl is only blank lines / comments")
    steps = []
    for layer in flat:
        kwargs = {k: pv.value for k, pv in layer.params.items()}
        try:
            fx = EFFECTS[layer.effect](**kwargs)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{layer.effect}: {e}") from e
        blend_cls = BLENDS.get(layer.fade_blend or "normal")
        if blend_cls is None:
            raise ValueError(f"unknown blend {layer.fade_blend!r}")
        blend = blend_cls(opacity=layer.fade_value)
        steps.append((fx, blend))
    return Pipeline(steps, seed=seed, history_depth=history_depth)


def count_layers(text):
    """how many layer lines the text has (use lines count once here;
    the parser enforces the 20 cap after expansion)."""
    n = 0
    for line in (text or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            n += 1
    return n


def serialize_layer(layer):
    """one model layer back to dsl text. values are written exactly
    as the user wrote them (50% stays 50%, 1/2 stays 1/2); a layer
    the graphical view built writes its values plainly."""
    if layer.kind == "use":
        return f"use {layer.use_name}"
    if layer.kind == "use_preset":
        return f"use preset {layer.preset_name}"
    parts = ["layer", layer.effect]
    prev_was_palette = False
    for name, pv in layer.params.items():
        if name == "palette_mode" and prev_was_palette:
            # the mode word belongs to the palette just written.
            parts.append(f"mode {pv.raw}")
        else:
            parts.append(f"{name} {pv.raw}")
        prev_was_palette = (name == "palette")
    if layer.name:
        parts.append(f"as {layer.name}")
    if layer.fade_blend != "normal" or layer.fade_opacity is not None:
        parts.append(f"{layer.fade_word} {layer.fade_blend}")
        if layer.fade_opacity is not None:
            parts.append(layer.fade_opacity.raw)
    return " ".join(parts)


def serialize_layers(layers):
    """the model back to dsl text, one line per layer."""
    return "\n".join(serialize_layer(l) for l in layers) + (
        "\n" if layers else "")
