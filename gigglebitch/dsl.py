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

subs and aliases (specs/subs-args-design.md): a sub is a named
group of filters — a subroutine — defined once, `sub <name>(<arg>,
...) {` ... `}`, and referenced by its bare name. arguments are
declared in the signature (name is optional, name: <default> is
optional with a default, name! is required) and referenced in the
body with $ (threshold $edge). it renders against a snapshot of
the canvas as it was before the sub started; inner lines run
serially, each with its own blend; the group result blends back
into the snapshot with the blend on the reference line. a sub is
sealed: inner lines only ever see the previous layer's output,
never the sub's base. an alias is a parametrized single effect —
`alias <name> <effect> <param> <value> ...` — with `?` (or
`?name`) where a value is supplied at the use site; a `?` hole is
optional — leave it out and the parameter is omitted. `?` is for
aliases only; subs use declared arguments and $. layers, subs and
aliases share one namespace per file; a name is only ever one
kind of thing. definitions count 0 toward the 20-layer cap; a sub
reference counts the layers its expansion produces. definitions
may nest inside a sub body; they register in the one global
namespace at their file position.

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

# the paren-form delimiters: ( ) , : split off wherever they
# appear, so `blur(radius: 8)` tokenizes as blur ( radius : 8 ) —
# a whitespace-only tokenizer would read `filter(` as one token
# and fail. `$` and `!` are delimiters too, in the spec's sense:
# `$edge` is one token (an argument reference in a sub body —
# keeping it whole means every value slot reads one token) and
# `edge!` splits as `edge` `!` (a required-argument marker in a
# signature). a bare `$` is its own token and never a reference.
# tokens are (text, line, col), 1-based, so a multi-line
# parenthesised layer can report the token's own line.
DELIM_RE = re.compile(r"\(|\)|,|:|\$[a-z0-9_-]*|!|[^\s(),:$!]+")


def _tokenize(raw, lineno):
    """one physical line -> [(text, line, col)]. delimiters are
    their own tokens; everything else is a whitespace-delimited
    run. `40%..80%` stays one token — `.` is not a delimiter."""
    return [(m.group(0), lineno, m.start() + 1)
            for m in DELIM_RE.finditer(raw)]


def _slice_lines(lines, sl, sc, el, ec):
    """raw text strictly between two positions: just after the
    character at (sl, sc) and just before the character at (el,
    ec). lines is a dict {lineno: raw} (or a list of (lineno,
    raw) pairs); columns are 1-based. used for a parenthesised
    layer's inner text, which the serialiser re-emits verbatim —
    newlines and indentation as written."""
    by_line = dict(lines) if not isinstance(lines, dict) else lines
    if sl == el:
        return by_line[sl][sc:ec - 1]
    parts = [by_line[sl][sc:]]
    for ln in range(sl + 1, el):
        parts.append(by_line[ln])
    parts.append(by_line[el][:ec - 1])
    return "\n".join(parts)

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
    "pixelate": {"size": (1, 64)},
    "rotate": {"turns": (0, 3)},
    "lcd": {"copies": (2, 8), "offset": (0.0, 0.2)},
    "polygon": {"segments": (3, 12)},
    "noise": {"amount": (0.0, 1.0)},
    "scan": {"band": (8, 512), "length": (0, 512), "angle": (0, 360)},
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
    "lcd": ["offset"],
    "noise": ["amount"],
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


def _single_param(effect_name):
    """the effect's only parameter name when it has exactly one,
    else None. the registry is authoritative (11 of 29 effects
    have exactly one registry param); the engine signature is
    the fallback when the registry does not know the effect. a
    bare value on a flat layer line (`mirror vertical`,
    `pixelate 12`) fills that one parameter."""
    reg = _registry()
    if reg:
        for fx in reg.get("effects", []):
            if fx["name"] == effect_name:
                ps = fx.get("params", [])
                return ps[0]["name"] if len(ps) == 1 else None
    specs = _effect_params(effect_name)
    return next(iter(specs)) if len(specs) == 1 else None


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


class Placeholder:
    """a `?` placeholder in an alias definition. name is None for
    an anonymous `?`, or the name for `?name`. index is its
    position in the definition's placeholder list (definition
    order). a placeholder is optional: an unfilled one omits the
    parameter, and extra values at the use site are dropped
    silently."""
    __slots__ = ("name", "index")

    def __init__(self, name=None, index=0):
        self.name = name
        self.index = index

    def __repr__(self):
        return f"Placeholder({self.name!r}, {self.index})"


class ArgRef:
    """a `$name` reference to a sub's declared argument, in a
    template layer's params, fade opacity or blend name. at
    expansion it resolves against the use site's bound values: a
    ParamValue is used as the parameter, an empty (None) argument
    omits the parameter (or the blend name, which falls back to
    normal)."""
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"ArgRef({self.name!r})"


class SubDef:
    """a sub definition: name, the declared arguments (ordered
    list of dicts {name, default, required} — default is the raw
    token or None, required means it must be supplied at every use
    site), the template inner layers (model Layers, some carrying
    ArgRef params or args), the argument slots (arg name -> list of
    {effect, param, spec} — every parameter slot the argument
    fills, for use-site validation), the definition line, and the
    raw definition text (header through `}`, for serialisation)."""
    __slots__ = ("name", "args", "template", "slots", "line", "text")

    def __init__(self, name, args, template, slots, line, text):
        self.name = name
        self.args = args
        self.template = template
        # slots: arg name -> [{effect, param, spec}]; a "blend
        # opacity" slot has param "blend opacity" and effect None,
        # a blend-name slot has param "blend" and a spec whose
        # values are the blend names.
        self.slots = slots
        self.line = line
        self.text = text


class AliasDef:
    """an alias definition: one real effect, its params (fixed
    ParamValues and Placeholders), the ordered placeholder
    descriptors, the definition line, and the raw line text."""
    __slots__ = ("name", "effect", "params", "placeholders", "line", "text")

    def __init__(self, name, effect, params, placeholders, line, text):
        self.name = name
        self.effect = effect
        self.params = params
        # placeholders: list of dicts {name, effect, param, spec}
        self.placeholders = placeholders
        self.line = line
        self.text = text


class Layer:
    """one layer in the model. kind is 'effect' (a real layer),
    'use' (a named-layer reference), 'use_preset' (a preset
    reference), 'sub_ref' (a sub reference), 'alias' (an
    alias use, bare or `layer` form) or 'layer_ref' (a bare
    reference to a named layer). use forms carry their expansion
    in `expanded` so compile can flatten them and the serialiser
    can still write the reference back. an expansion is a list of
    ops: ("fx", layer), ("enter",) or ("exit", blend_name,
    opacity)."""

    __slots__ = ("kind", "effect", "params", "name", "fade_blend",
                 "fade_opacity", "fade_word", "use_name", "preset_name",
                 "expanded", "sub_name", "alias_name", "args",
                 "form", "arg_fills", "fade_written",
                 "layer_keyword", "paren_text", "bare_param")

    def __init__(self, kind="effect", effect=None, params=None, name=None,
                 fade_blend="normal", fade_opacity=None, fade_word="fade",
                 use_name=None, preset_name=None, expanded=None,
                 sub_name=None, alias_name=None, args=None,
                 form=None, arg_fills=None, fade_written=False,
                 layer_keyword=True, paren_text=None, bare_param=None):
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
        self.sub_name = sub_name
        self.alias_name = alias_name
        self.args = args
        self.form = form
        # sub_ref: argument name -> ParamValue (supplied or
        # defaulted), ArgRef (passed through from an enclosing
        # sub) or None (empty — the parameter is omitted).
        # alias: placeholder index -> ParamValue, ArgRef or None.
        self.arg_fills = arg_fills
        # whether the line wrote a fade/blend at all — the
        # serialiser writes a reference line's fade only when it
        # was given (a missing fade means the referenced item's
        # own fade applies).
        self.fade_written = fade_written
        # whether the line was written with the `layer` keyword
        # (False for a bare `blur radius 8` line); the serialiser
        # writes the keyword only when it was written.
        self.layer_keyword = layer_keyword
        # for a parenthesised effect layer: the raw text inside
        # the parens, verbatim (newlines and indentation as
        # written) — the serialiser re-emits it as-is, so a
        # multi-line layout survives a round-trip. None for flat
        # layers. `form` is "paren" for these, "flat" otherwise.
        self.paren_text = paren_text
        # the parameter a bare value filled (`mirror vertical`
        # fills axis) — the serialiser writes that one bare too,
        # so the written form round-trips. None when every param
        # was written as a `name value` pair.
        self.bare_param = bare_param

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
        # the error names the value as written (150%), not the
        # converted fraction (1.5) — e.g. `celshade threshold is
        # 150%, outside its range 0.0 to 1.0`.
        lo, hi = percent_range
        if f < lo or (hi is not None and f > hi):
            hi_txt = f" to {hi}" if hi is not None else " and up"
            raise DslError(f"{what} is {tok}, outside its range "
                           f"{lo}{hi_txt}", line, col)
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


def _parse_value(tok, rng, fx_name, param, spec, line, col, display=None):
    """one parameter value token (or an a..b range) -> ParamValue.
    ranges roll from rng now, deterministically per seed. display
    overrides the name in error messages (a sub/alias reference
    names the sub, e.g. `celshade threshold ...`, while the range
    lookup still uses the real effect)."""
    what = display or f"{fx_name} {param}"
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


def _parse_fade_bare(tokens, i, lineno):
    """tokens[i] is a blend name with no fade/blend keyword before
    it — the keyword-less blend after a closing paren
    (`blur(radius: 8) normal 50%`). returns (blend,
    ParamValue|None, next_i). the opacity after the blend is
    optional (default 1.0) and may be a percent, a fraction, or a
    plain number."""
    blend, _bline, bcol = tokens[i]
    opacity = None
    j = i + 1
    if j < len(tokens) and tokens[j][0] not in ("as",):
        otok, _oline, ocol = tokens[j]
        value = _parse_number(otok, "blend opacity", lineno, ocol,
                              BLEND_OPACITY_RANGE, allow_px=False,
                              plain_range=BLEND_OPACITY_RANGE)
        if isinstance(value, str):
            raise DslError(f"invalid blend opacity: {otok!r}", lineno, ocol)
        opacity = ParamValue(otok, value)
        j += 1
    return blend, opacity, j


def _parse_fade(tokens, i, lineno):
    """tokens[i] is 'blend' or 'fade' — the two words mean exactly
    the same thing. returns (blend, ParamValue|None, next_i).
    the opacity after the blend is optional (default 1.0) and may be
    a percent, a fraction, or a plain number."""
    word, _wline, _wcol = tokens[i]
    if i + 1 >= len(tokens):
        tok, _tline, col = tokens[i]
        raise DslError(f"{word} needs a blend name after it, e.g. {word} screen 80%",
                       lineno, col)
    blend, _bline, bcol = tokens[i + 1]
    if blend not in BLENDS:
        sugg = _suggest(blend, BLENDS)
        msg = f"unknown blend {blend!r} — expected one of {', '.join(sorted(BLENDS))}"
        if sugg:
            msg += f"; did you mean `{sugg}`?"
        raise DslError(msg, lineno, bcol)
    opacity = None
    j = i + 2
    if j < len(tokens) and tokens[j][0] not in ("as",):
        otok, _oline, ocol = tokens[j]
        value = _parse_number(otok, "blend opacity", lineno, ocol,
                              BLEND_OPACITY_RANGE, allow_px=False,
                              plain_range=BLEND_OPACITY_RANGE)
        if isinstance(value, str):
            raise DslError(f"invalid blend opacity: {otok!r}", lineno, ocol)
        opacity = ParamValue(otok, value)
        j += 1
    return blend, opacity, j


_PLACEHOLDER_RE = re.compile(r"^\?([a-z0-9_-]*)$")


def _placeholder_name(tok):
    """a `?` or `?name` token -> the placeholder name (None for an
    anonymous `?`), or None if the token is not a placeholder.
    callers check tok.startswith("?") first to tell a malformed
    placeholder (`?Foo`) from a plain value."""
    m = _PLACEHOLDER_RE.match(tok)
    if m is None:
        return None
    return m.group(1) or None


def _token_plausible_for(tok, spec):
    """is tok a plausible value for a parameter with this registry
    spec? used only to tell a `name value` pair's name apart from
    a positional value on a sub/alias reference line — a token
    that cannot be a value for the next placeholder must be a
    name. never rolls rng and never raises."""
    if tok.startswith("?"):
        return True
    if ".." in tok:
        a, b = tok.split("..", 1)
        return bool(a and b and _token_plausible_for(a, spec)
                    and _token_plausible_for(b, spec))
    ptype = (spec or {}).get("type", "unknown")
    if ptype == "bool":
        return tok in ("true", "false")
    if ptype == "enum":
        values = (spec or {}).get("values") or []
        if not values:
            return True  # palette names etc. — any token fits
        return tok in values
    if ptype in ("int", "float", "unknown"):
        if tok.endswith("%"):
            return bool(NUM_RE.match(tok[:-1]))
        if tok.endswith("px"):
            return bool(NUM_RE.match(tok[:-2]))
        if FRAC_RE.match(tok):
            return True
        return bool(NUM_RE.match(tok))
    return True  # string parameters take any token


# a parameter name is an identifier: letters, digits, _ and -,
# starting with a letter or _. used by the paren scanner to tell
# a value where a name belongs (`blur(8)`) from a real name.
_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_-]*$")


def _scan_paren_pairs(tokens, i, effect, lines, allow_bare=False):
    """tokens[i] is `(`. scan `name: value` pairs to the matching
    `)`. returns (pairs, next_i, (open_line, open_col),
    (close_line, close_col)); pairs is [(name, nline, ncol, value,
    vline, vcol)] in order, with name None for a bare positional
    value (only when allow_bare — a sub call, `celshade(30%)`,
    where a bare value fills the next unfilled argument; a filter's
    parens are a named-arg map and never take bare values).
    enforces the separator rule: pairs are separated by a comma, a
    newline, or both — never neither. a single pair needs no
    separator; a trailing comma/newline before `)` is fine. raises
    DslError per §2.8 (missing colon, missing value, missing
    separator, unclosed paren). lines is the {lineno: raw} map, for
    quoting the offending text in the missing-separator error."""
    _t, open_line, open_col = tokens[i]
    pairs = []
    n = len(tokens)
    j = i + 1
    after_sep = True  # right after '(' or ',' — a pair or ')' follows
    last_line = open_line

    def _unclosed():
        raise DslError(f"{effect!r} is missing its closing ')'",
                       open_line, open_col)

    while True:
        if j >= n:
            _unclosed()
        tok, tline, tcol = tokens[j]
        if tok == ")":
            return pairs, j + 1, (open_line, open_col), (tline, tcol)
        if tok == ",":
            if after_sep:
                raise DslError(
                    "unexpected ',' in a parenthesised filter",
                    tline, tcol)
            after_sep = True
            last_line = tline
            j += 1
            continue
        if tok in ("(", ":"):
            raise DslError(
                "expected a parameter name in a parenthesised "
                f"filter, got {tok!r}", tline, tcol)
        if not after_sep and tline == last_line:
            # same line, no comma: the separator-less case. quote
            # the filter as written, up to its closing paren (or
            # the end of the line when the paren never comes).
            raw_line = lines[tline]
            close_idx = raw_line.find(")", tcol - 1)
            end_col = (close_idx + 1 if close_idx != -1
                       else len(raw_line) + 1)
            inner = _slice_lines(lines, open_line, open_col,
                                 tline, end_col)
            raise DslError(
                "pairs inside (...) need a comma or a newline "
                f"between them — '{effect}({inner})' has neither",
                tline, tcol)
        if not _IDENT_RE.match(tok):
            if allow_bare:
                # a bare positional value in a sub call.
                pairs.append((None, None, None, tok, tline, tcol))
                last_line = tline
                after_sep = False
                j += 1
                continue
            # a value where a name belongs (`blur(8)`) — the
            # missing-colon error would mislead; say what was
            # expected instead.
            raise DslError(
                "expected a parameter name in a parenthesised "
                f"filter, got {tok!r}", tline, tcol)
        # an identifier: a named pair when `:` follows, else a bare
        # positional value in a sub call (`celshade(sobel)` — the
        # value fills the next unfilled argument).
        if j + 1 >= n:
            _unclosed()
        if tokens[j + 1][0] == ":":
            # a pair: name : value
            name, nline, ncol = tok, tline, tcol
            if j + 2 >= n:
                _unclosed()
            vtok, vline, vcol = tokens[j + 2]
            if vtok in (",", ")", ":"):
                raise DslError(
                    f"parameter {name!r} needs a value after it",
                    nline, ncol)
            pairs.append((name, nline, ncol, vtok, vline, vcol))
            last_line = vline
            after_sep = False
            j += 3
            continue
        if allow_bare:
            pairs.append((None, None, None, tok, tline, tcol))
            last_line = tline
            after_sep = False
            j += 1
            continue
        raise DslError(
            f"{tok!r} needs a ':' after it in a parenthesised "
            f"filter, e.g. '{tok}: 8'", tline, tcol)


def _logical_lines(lines):
    """group physical lines into logical lines: a line with an
    unbalanced `(` joins with the following lines until the
    parens balance (or EOF). returns [(start_lineno,
    [(lineno, raw), ...])] for non-blank, non-comment lines.
    a `#` starts a comment that runs to the end of the line —
    at the start of a line or trailing after code — so the code
    part is what is grouped and tokenized, and a `#` inside a
    comment can never unbalance a paren span or be read as a
    token. blank lines (code part empty) are skipped — they carry
    no tokens, and a newline separator is read off token line
    numbers, so skipping them changes nothing. a lone `}` line
    is never joined into a paren span: it closes a sub, and the
    unclosed paren is the paren scanner's error, not a swallowed
    brace. token columns are unchanged: the comment sits after
    the code, so nothing before it moves."""
    out = []
    i = 0
    while i < len(lines):
        lineno = i + 1
        raw = lines[i].split("#", 1)[0]
        i += 1
        if not raw.strip():
            continue
        group = [(lineno, raw)]
        depth = raw.count("(") - raw.count(")")
        while depth > 0 and i < len(lines):
            if lines[i].split("#", 1)[0].strip() == "}":
                break
            lineno = i + 1
            raw = lines[i].split("#", 1)[0]
            i += 1
            if not raw.strip():
                continue
            group.append((lineno, raw))
            depth += raw.count("(") - raw.count(")")
        out.append((group[0][0], group))
    return out


class _Parser:
    """one parse of one text. keeps the rng, the named layers, the
    preset stack (cycle guard) and the error list. also the
    sub/alias namespace (self.subs, self.aliases) and the
    definition list (self.definitions, in definition order), and
    the sub body being parsed right now (self._body, None at
    the top level)."""

    def __init__(self, seed=0, preset_resolver=None):
        self.rng = random.Random(seed)
        self.preset_resolver = preset_resolver
        self.named = {}
        self.subs = {}
        self.aliases = {}
        # definitions in definition order: {"kind", "name", "line", "text"}
        self.definitions = []
        self.errors = []
        # validate warnings (not errors): a bare name that shadows
        # an effect of the same name (§1.3) — the file's own
        # definition wins, and the warning says so. surfaced by
        # compile_dsl on the pipeline, then by POST /dsl/validate.
        self.warnings = []
        self.layers = []
        self.expanded_count = 0
        # while a sub body is being parsed: {"name", "line",
        # "template", "local"} or None.
        self._body = None
        # the definition's placeholder sink (list of descriptors),
        # or None outside an alias definition. a `?` outside an
        # alias definition is an error, never a placeholder.
        self._placeholder_sink = None
        # the declared argument names of the sub whose body is
        # being parsed, or None outside a sub body. a `$name` is
        # only valid against these.
        self._sub_args = None
        # the definition being parsed (for error messages) and the
        # stack of sub names being defined, innermost last — the
        # cycle guard: a body line referencing any name on this
        # stack closes a cycle.
        self._defining_name = None
        self._defining_kind = None
        self._defining_stack = []
        # the rng definition-time rolls draw from. a range written
        # inside a definition is a template constant, not a render
        # draw: it is re-rolled at expansion (sub layers) or
        # shared as a constant (alias fixed values and args), so
        # it must not consume the shared stream — or a sub used
        # twice would roll differently from the same layers
        # written out flat. fresh per definition, seeded 0, so
        # definition-time values are deterministic constants.
        self._def_rng = None
        # while True, _check_cap is a no-op — definition bodies
        # count 0; the cap is enforced at the reference line.
        self._cap_suspended = False

    def _rng_for_values(self):
        """the rng a value roll draws from right now: the
        definition rng while a definition is being parsed (its
        ranges are template constants), the shared stream
        otherwise (top-level layers and use sites, in flattened
        order)."""
        if self._defining_name is not None and self._def_rng is not None:
            return self._def_rng
        return self.rng

    def _check_cap(self, n, lineno, col):
        if self._cap_suspended:
            return
        self.expanded_count += n
        if self.expanded_count > MAX_LAYERS:
            raise DslError(
                f"{self.expanded_count} layers after expanding uses, max is {MAX_LAYERS}",
                lineno, col)

    def _register_placeholder(self, name, effect, param, spec, lineno, col):
        """record a placeholder in the definition being parsed.
        returns its index in the sink. a named placeholder given
        twice in one definition is an error (a `name value` pair
        must fill exactly one placeholder)."""
        sink = self._placeholder_sink
        if name is not None:
            for idx, d in enumerate(sink):
                if d["name"] == name:
                    raise DslError(
                        f"placeholder ?{name} is given twice in "
                        f"{self._defining_kind} {self._defining_name}",
                        lineno, col)
        idx = len(sink)
        sink.append({"name": name, "effect": effect, "param": param,
                     "spec": spec})
        return idx

    def _placeholder_desc(self, effect, param):
        """the descriptor for a placeholder slot: effect, param and
        the registry spec, so a filled value can be validated
        against the real parameter at the use site."""
        spec = _effect_params(effect).get(param) or {}
        return {"name": None, "effect": effect, "param": param,
                "spec": spec}

    def _lookup_name(self, name):
        """a bare name -> (kind, object) from the sub-local scope
        first, then the file namespace. kind is "layer", "sub"
        or "alias". None when the name is not defined."""
        if self._body is not None:
            local = self._body["local"].get(name)
            if local is not None:
                return ("layer", local)
        if name in self.named:
            return ("layer", self.named[name])
        if name in self.subs:
            return ("sub", self.subs[name])
        if name in self.aliases:
            return ("alias", self.aliases[name])
        return None

    def _all_names(self):
        """every name the file knows, for did-you-mean."""
        names = list(self.named) + list(self.subs) + list(self.aliases)
        if self._body is not None:
            names += list(self._body["local"])
        return names

    @staticmethod
    def _tokens_of(group):
        """[(text, line, col)] for a logical line's physical lines."""
        tokens = []
        for lineno, raw in group:
            tokens.extend(_tokenize(raw, lineno))
        return tokens

    @staticmethod
    def _collect_body(entries, i):
        """collect the body of a sub definition from entries[i:]
        (a list of (lineno, group) pairs): up to the lone `}` that
        balances the header's `{`. a nested `sub ... {` header
        deepens the count, so a nested definition's `}` does not
        close the outer one. returns (body, closed, next_i). a
        lone `}` inside a paren span is part of the span, never a
        close (see _logical_lines)."""
        body = []
        depth = 1
        while i < len(entries):
            lineno, group = entries[i]
            i += 1
            toks = _Parser._tokens_of(group)
            if len(group) == 1 and group[0][1].strip() == "}":
                depth -= 1
                if depth == 0:
                    return body, True, i
                body.append((lineno, group))
                continue
            if toks and toks[0][0] == "sub" and toks[-1][0] == "{":
                depth += 1
            body.append((lineno, group))
        return body, False, i

    def parse_text(self, text, stack=()):
        logical = _logical_lines((text or "").splitlines())
        i = 0
        while i < len(logical):
            lineno, group = logical[i]
            i += 1
            tokens = self._tokens_of(group)
            if not tokens:
                continue
            if tokens[0][0] == "sub" and self._body is None:
                # a sub definition: collect the body logical lines
                # up to the lone `}` that balances the header's
                # `{` (nested sub headers deepen the count), then
                # parse the whole definition.
                body, closed, i = self._collect_body(logical, i)
                self._parse_sub(tokens, lineno, group[0][1], body,
                                closed, stack)
                continue
            if tokens[0][0] == "block":
                # `block` is removed, not deprecated (§1.1) — the
                # error says what to write instead.
                name = tokens[1][0] if len(tokens) > 1 else None
                if name and NAME_RE.match(name):
                    self.errors.append(DslError(
                        "'block' is now 'sub' — rename the definition "
                        f"to sub {name}(...) {{", lineno, tokens[1][2]))
                else:
                    self.errors.append(DslError(
                        "'block' is now 'sub' — rename the definition "
                        "to sub <name>(...) {", lineno, tokens[0][2]))
                # consume the would-be body (when the header has
                # its `{`) so its lines do not come back as stray
                # braces or unknown lines.
                if tokens[-1][0] == "{":
                    _b, _c, i = self._collect_body(logical, i)
                continue
            if tokens[0][0] == "alias" and self._body is None:
                self._parse_alias(tokens, lineno,
                                  "\n".join(raw for _n, raw in group),
                                  lines=dict(group))
                continue
            try:
                layer = self._parse_line(tokens, lineno, stack,
                                         lines=dict(group))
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

    def _parse_sub(self, tokens, lineno, raw_header, body, closed, stack):
        """tokens is the `sub <name>[(<arg>, ...)] {` header line;
        body is the list of (lineno, [(lineno, raw), ...]) logical
        lines inside, closed whether the balancing `}` was found.
        registers the SubDef, or records errors and registers
        nothing. nested `sub` / `alias` lines inside the body are
        definitions in their own right — they register globally
        at their file position, not in this template."""
        # ---- the signature ----
        if len(tokens) < 2:
            self.errors.append(DslError(
                "sub needs a name and { after it, e.g. sub celshade {",
                lineno, tokens[0][2]))
            return
        name, _nline, ncol = tokens[1]
        if not NAME_RE.match(name):
            self.errors.append(DslError(
                f"sub name {name!r} must be lowercase letters/digits/_/-, "
                f"start with a letter or digit, max 64 chars",
                lineno, ncol))
            return
        args = []
        j = 2
        if j < len(tokens) and tokens[j][0] == "(":
            # the signature parens: `name`, `name: default`,
            # `name!` — comma-separated, trailing comma fine.
            j += 1
            seen = set()
            expect_arg = True  # just after '(' or ',' — an arg or ')' follows
            while True:
                if j >= len(tokens):
                    self.errors.append(DslError(
                        f"sub {name} is missing its closing ')'",
                        lineno, ncol))
                    return
                tok, tline, tcol = tokens[j]
                if tok == ")":
                    j += 1
                    break
                if tok == ",":
                    if expect_arg:
                        self.errors.append(DslError(
                            "unexpected ',' in a sub signature",
                            tline, tcol))
                        return
                    expect_arg = True
                    j += 1
                    continue
                if not expect_arg:
                    self.errors.append(DslError(
                        "arguments in a sub signature are separated by "
                        f"commas — {tok!r} needs a ',' before it",
                        tline, tcol))
                    return
                if not NAME_RE.match(tok):
                    self.errors.append(DslError(
                        f"argument {tok!r} in sub {name} must be "
                        f"lowercase letters/digits/_/-, start with a "
                        f"letter or digit, max 64 chars", tline, tcol))
                    return
                arg_name = tok
                if arg_name in seen:
                    self.errors.append(DslError(
                        f"argument {arg_name} is given twice in sub {name}",
                        tline, tcol))
                    return
                seen.add(arg_name)
                j += 1
                required = False
                default = None
                if j < len(tokens) and tokens[j][0] == "!":
                    required = True
                    j += 1
                if j < len(tokens) and tokens[j][0] == ":":
                    if required:
                        self.errors.append(DslError(
                            f"argument {arg_name} of {name} is required — "
                            f"it can't have a default", tline, tcol))
                        return
                    j += 1
                    if j >= len(tokens) or tokens[j][0] in (",", ")"):
                        self.errors.append(DslError(
                            f"argument {arg_name} of {name} needs a "
                            f"default value after ':'", tline, tcol))
                        return
                    default = tokens[j][0]
                    j += 1
                args.append({"name": arg_name, "default": default,
                             "required": required})
                expect_arg = False
        if j >= len(tokens) or tokens[j][0] != "{":
            self.errors.append(DslError(
                f"sub {name} needs {{ after its signature, e.g. "
                f"sub {name}(...) {{", lineno, ncol))
            return
        if j + 1 < len(tokens):
            self.errors.append(DslError(
                f"unexpected text after sub {name} {{: {tokens[j + 1][0]!r}",
                lineno, tokens[j + 1][2]))
            return
        if (name in self.named or name in self.subs
                or name in self.aliases):
            self.errors.append(DslError(
                f"name {name!r} is already defined", lineno, ncol))
            return
        if not closed:
            self.errors.append(DslError(
                f"sub {name} is missing its closing }}", lineno, ncol))
            return
        if not body:
            self.errors.append(DslError(
                f"sub {name} has no layers", lineno, ncol))
            return
        # ---- the body ----
        # parse the body lines into the template. names defined
        # here are scoped to the sub; the cap is suspended
        # (definitions count 0, enforced at the reference line);
        # value rolls inside the body draw from the definition rng
        # (template constants, not shared-stream draws). the
        # enclosing definition's state is saved and restored, so
        # a nested definition parses with its own.
        prev = (self._body, self._placeholder_sink, self._sub_args,
                self._defining_name, self._defining_kind,
                self._def_rng, self._cap_suspended)
        before = len(self.errors)
        self._body = {"name": name, "line": lineno, "template": [],
                      "local": {}}
        self._placeholder_sink = None
        self._sub_args = [a["name"] for a in args]
        self._def_rng = random.Random(0)
        self._defining_name = name
        self._defining_kind = "sub"
        self._defining_stack = self._defining_stack + [name]
        self._cap_suspended = True
        template = self._body["template"]
        def_spans = []
        k = 0
        while k < len(body):
            blineno, bgroup = body[k]
            k += 1
            btokens = self._tokens_of(bgroup)
            if not btokens:
                continue
            if btokens[0][0] == "sub":
                # a nested definition — its own body, its own
                # parse, registered globally at its file position.
                # it is NOT part of this sub's stored text: the
                # definition list already carries it verbatim, and
                # emitting it here too would make the serialised
                # document define it twice (and fail to re-parse).
                start = k - 1
                nested, nclosed, k = self._collect_body(body, k)
                self._parse_sub(btokens, blineno, bgroup[0][1],
                                nested, nclosed, stack)
                def_spans.append((start, k))
                continue
            if btokens[0][0] == "alias":
                # same: a nested alias registers globally, so its
                # line stays out of this sub's stored text.
                def_spans.append((k - 1, k))
                self._parse_alias(btokens, blineno,
                                  "\n".join(raw for _n, raw in bgroup),
                                  lines=dict(bgroup))
                continue
            try:
                layer = self._parse_line(btokens, blineno, stack,
                                         lines=dict(bgroup))
            except DslError as e:
                self.errors.append(e)
                continue
            if layer is None:
                continue
            if layer.name:
                if (layer.name in self._body["local"]
                        or layer.name in self.named
                        or layer.name in self.subs
                        or layer.name in self.aliases):
                    self.errors.append(DslError(
                        f"name {layer.name!r} is already defined",
                        blineno, 1))
                    continue
                self._body["local"][layer.name] = layer
            template.append(layer)
        if not template and len(self.errors) == before:
            self.errors.append(DslError(
                f"sub {name} has no layers", lineno, ncol))
        # the argument slots: every parameter slot each argument
        # fills, for use-site validation. an argument that fills
        # nothing is a warning, not an error — but only when the
        # body parsed clean, or a broken sub would warn for every
        # argument it never got to check.
        slots = {}
        if len(self.errors) == before:
            slots = self._collect_arg_slots(template)
            for a in args:
                if a["name"] not in slots:
                    self.warnings.append(
                        f"argument {a['name']} of {name} is never used")
        (self._body, self._placeholder_sink, self._sub_args,
         self._defining_name, self._defining_kind,
         self._def_rng, self._cap_suspended) = prev
        self._defining_stack = self._defining_stack[:-1]
        if len(self.errors) != before:
            # the errors are already recorded; a broken sub is
            # not registered, so nothing can reference it.
            return
        header = raw_header.rstrip()
        skip = set()
        for _a, _b in def_spans:
            skip.update(range(_a, _b))
        text = "\n".join([header]
                         + [raw for _idx, (_n, grp) in enumerate(body)
                            if _idx not in skip
                            for _ln, raw in grp] + ["}"])
        self.subs[name] = SubDef(name, args, template, slots,
                                 lineno, text)
        self.definitions.append({"kind": "sub", "name": name,
                                 "line": lineno, "text": text})

    @staticmethod
    def _scan_fade(layer, add):
        """ArgRef slots in a layer's fade: a `$` opacity fills a
        blend-opacity slot, a `$` blend name fills a blend-name
        slot (whose values are the blend names)."""
        if isinstance(layer.fade_opacity, ParamValue) \
                and isinstance(layer.fade_opacity.value, ArgRef):
            add(layer.fade_opacity.value.name,
                {"effect": None, "param": "blend opacity",
                 "spec": {"type": "float"}})
        if isinstance(layer.fade_blend, str) \
                and layer.fade_blend.startswith("$"):
            add(layer.fade_blend[1:],
                {"effect": None, "param": "blend",
                 "spec": {"type": "enum",
                          "values": sorted(BLENDS)}})

    def _collect_arg_slots(self, template):
        """arg name -> [{effect, param, spec}] for a sub template:
        every parameter slot each declared argument fills. an
        argument that fills a slot of an inner sub inherits that
        inner argument's slots, so a value is validated against
        every parameter it reaches."""
        slots = {}

        def add(arg, slot):
            slots.setdefault(arg, [])
            if slot not in slots[arg]:
                slots[arg].append(slot)

        for layer in template:
            if layer.kind == "effect":
                for pname, pv in layer.params.items():
                    if isinstance(pv.value, ArgRef):
                        spec = _effect_params(layer.effect).get(pname) or {}
                        add(pv.value.name, {"effect": layer.effect,
                                            "param": pname, "spec": spec})
                self._scan_fade(layer, add)
            elif layer.kind == "alias":
                alias = self.aliases.get(layer.alias_name)
                for pname, pv in layer.params.items():
                    if isinstance(pv.value, ArgRef):
                        spec = {}
                        if alias is not None:
                            spec = _effect_params(alias.effect).get(pname) or {}
                        add(pv.value.name,
                            {"effect": alias.effect if alias else None,
                             "param": pname, "spec": spec})
                self._scan_fade(layer, add)
            elif layer.kind in ("use", "layer_ref"):
                target = layer.expanded[0][1] if layer.expanded else None
                if target is not None:
                    for pname, pv in target.params.items():
                        if isinstance(pv.value, ArgRef):
                            spec = _effect_params(target.effect).get(pname) or {}
                            add(pv.value.name, {"effect": target.effect,
                                                "param": pname, "spec": spec})
                    self._scan_fade(target, add)
                # the reference line's own fade may carry $ too.
                self._scan_fade(layer, add)
            elif layer.kind == "sub_ref":
                inner = self.subs.get(layer.sub_name)
                for inner_arg, fill in (layer.arg_fills or {}).items():
                    if isinstance(fill, ArgRef) and inner is not None:
                        for slot in inner.slots.get(inner_arg, []):
                            add(fill.name, slot)
                self._scan_fade(layer, add)
            # use_preset: concrete already, no ArgRefs.
        return slots

    def _parse_alias(self, tokens, lineno, raw, lines=None):
        """tokens[0] is 'alias'. `alias <name> <effect> <param>
        <value-or-?> ...` — one real effect, local to the file.
        the params may also be written parenthesised:
        `alias softblur blur(radius: ?, mode: gaussian)`.
        returns the AliasDef, or None (errors recorded)."""
        if len(tokens) < 3:
            self.errors.append(DslError(
                "alias needs a name and an effect after it, "
                "e.g. alias softblur blur mode gaussian radius ?",
                lineno, tokens[0][2]))
            return None
        name, _nline, ncol = tokens[1]
        if not NAME_RE.match(name):
            self.errors.append(DslError(
                f"alias name {name!r} must be lowercase letters/digits/_/-, "
                f"start with a letter or digit, max 64 chars",
                lineno, ncol))
            return None
        effect, _eline, ecol = tokens[2]
        if effect not in EFFECTS:
            sugg = _suggest(effect, EFFECTS)
            msg = f"alias {name} must wrap an effect, got {effect!r}"
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            self.errors.append(DslError(msg, lineno, ecol))
            return None
        if (name in self.named or name in self.subs
                or name in self.aliases):
            self.errors.append(DslError(
                f"name {name!r} is already defined", lineno, ncol))
            return None
        if lines is None:
            lines = {lineno + k: ln
                     for k, ln in enumerate(raw.split("\n"))}
        specs = _effect_params(effect)
        params = {}
        sink = []
        # an alias defined inside a sub body parses with its own
        # definition state; the enclosing sub's is restored after.
        prev = (self._placeholder_sink, self._defining_name,
                self._defining_kind, self._def_rng)
        self._placeholder_sink = sink
        self._def_rng = random.Random(0)
        self._defining_name = name
        self._defining_kind = "alias"
        before = len(self.errors)
        i = 3
        try:
            if i < len(tokens) and tokens[i][0] == "(":
                # parenthesised params: `alias softblur
                # blur(radius: ?, mode: gaussian)`
                pairs, i, _open, _close = _scan_paren_pairs(
                    tokens, i, effect, lines)
                for tok, pline, pcol, vtok, vline, vcol in pairs:
                    if tok == "mode" and "palette" in params:
                        # `palette <name> mode <mode>` — the mode
                        # belongs to the palette just read.
                        if "palette_mode" in params:
                            raise DslError(
                                "palette mode given twice in alias "
                                f"{name}", pline, pcol)
                        params["palette_mode"] = \
                            self._parse_palette_mode_value(
                                vtok, vline, vcol, effect)
                        continue
                    if tok not in specs:
                        sugg = _suggest(tok, specs)
                        msg = (f"unknown parameter {tok!r} on {effect} "
                               f"— expected one of "
                               f"{', '.join(sorted(specs))}")
                        if sugg:
                            msg += f"; did you mean `{sugg}`?"
                        raise DslError(msg, pline, pcol)
                    if tok in params:
                        raise DslError(
                            f"parameter {tok!r} appears twice in "
                            f"alias {name}", pline, pcol)
                    params[tok] = self._parse_param_value(
                        effect, tok, vtok, vline, vcol, specs[tok])
                if i < len(tokens):
                    tok, tline, tcol = tokens[i]
                    raise DslError(
                        f"unexpected {tok!r} in an alias definition — "
                        f"an alias is one effect with its parameters",
                        tline, tcol)
            else:
                while i < len(tokens):
                    tok, _tline, col = tokens[i]
                    if tok in ("fade", "blend", "as"):
                        raise DslError(
                            f"unexpected {tok!r} in an alias definition — "
                            f"an alias is one effect with its parameters",
                            lineno, col)
                    if tok not in specs:
                        sugg = _suggest(tok, specs)
                        msg = (f"unknown parameter {tok!r} on {effect} — "
                               f"expected one of {', '.join(sorted(specs))}")
                        if sugg:
                            msg += f"; did you mean `{sugg}`?"
                        raise DslError(msg, lineno, col)
                    if tok in params:
                        raise DslError(
                            f"parameter {tok!r} appears twice in alias {name}",
                            lineno, col)
                    if i + 1 >= len(tokens):
                        raise DslError(
                            f"parameter {tok!r} needs a value after it",
                            lineno, col)
                    vtok, _vline, vcol = tokens[i + 1]
                    params[tok] = self._parse_param_value(
                        effect, tok, vtok, lineno, vcol, specs[tok])
                    i += 2
                    # `palette <name> mode <mode>` — the mode word
                    # belongs to the palette just read.
                    if tok == "palette" and i < len(tokens) \
                            and tokens[i][0] == "mode":
                        if i + 1 >= len(tokens):
                            raise DslError(
                                "mode needs a palette mode after it: "
                                "ramp, density, second or bag",
                                lineno, tokens[i][2])
                        mtok, _mline, mcol = tokens[i + 1]
                        if "palette_mode" in params:
                            raise DslError(
                                "palette mode given twice in alias "
                                f"{name}", lineno, tokens[i][2])
                        params["palette_mode"] = \
                            self._parse_palette_mode_value(
                                mtok, lineno, mcol, effect)
                        i += 2
        except DslError as e:
            self.errors.append(e)
        (self._placeholder_sink, self._defining_name,
         self._defining_kind, self._def_rng) = prev
        if len(self.errors) != before:
            return None
        alias = AliasDef(name, effect, params, sink, lineno, raw)
        self.aliases[name] = alias
        self.definitions.append({"kind": "alias", "name": name,
                                 "line": lineno, "text": raw})
        return alias

    def _parse_dollar(self, tok, lineno, col):
        """a `$name` value token -> ParamValue(ArgRef). valid only
        in a value slot inside a sub body; a `$name` that is not a
        declared argument of that sub, or a `$` anywhere else, is
        an error. a bare `$` (or `$` + an invalid name) is never a
        reference: `unexpected token '$'`."""
        if tok == "$" or not NAME_RE.match(tok[1:]):
            raise DslError("unexpected token '$'", lineno, col)
        name = tok[1:]
        if self._defining_kind != "sub" or self._sub_args is None:
            raise DslError(
                f"${name} is not valid here — $ arguments only exist "
                f"inside a sub", lineno, col)
        if name not in self._sub_args:
            raise DslError(
                f"${name} is not an argument of {self._defining_name} — "
                f"declare it in the signature", lineno, col)
        return ParamValue(tok, ArgRef(name))

    def _parse_opacity_token(self, otok, oline, ocol):
        """one blend-opacity token -> ParamValue. `$name` is an
        argument reference (sub bodies only), `?` a placeholder
        (alias definitions only), anything else a number 0–1."""
        if otok.startswith("$"):
            return self._parse_dollar(otok, oline, ocol)
        if otok.startswith("?"):
            if self._placeholder_sink is None:
                if self._sub_args is not None:
                    raise DslError(
                        "'?' is for aliases — in a sub, declare the "
                        "argument in the signature and use $name",
                        oline, ocol)
                raise DslError(
                    f"{otok!r} is a placeholder — it can only appear "
                    f"inside an alias definition",
                    oline, ocol)
            ph = _placeholder_name(otok)
            if ph is None and otok != "?":
                raise DslError(
                    f"invalid placeholder {otok!r} — a placeholder "
                    f"is `?` or `?name`, lowercase letters/digits/_/-",
                    oline, ocol)
            idx = self._register_placeholder(
                ph, None, "blend opacity", {"type": "float"},
                oline, ocol)
            return ParamValue(otok, Placeholder(ph, idx))
        value = _parse_number(otok, "blend opacity", oline, ocol,
                              BLEND_OPACITY_RANGE, allow_px=False,
                              plain_range=BLEND_OPACITY_RANGE)
        if isinstance(value, str):
            raise DslError(f"invalid blend opacity: {otok!r}", oline, ocol)
        return ParamValue(otok, value)

    def _parse_blend_name(self, btok, bline, bcol):
        """one blend name token -> the name. `$name` is an argument
        reference (sub bodies only — validated here, resolved at
        expansion); a plain name must be a known blend."""
        if btok.startswith("$"):
            self._parse_dollar(btok, bline, bcol)
            return btok
        if btok not in BLENDS:
            sugg = _suggest(btok, BLENDS)
            msg = (f"unknown blend {btok!r} — expected one of "
                   f"{', '.join(sorted(BLENDS))}")
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            raise DslError(msg, bline, bcol)
        return btok

    def _parse_fade_ctx(self, tokens, i, lineno):
        """_parse_fade, plus `$` / `?` in the blend name and
        opacity slots inside a definition (spec §1.3). returns
        (blend, ParamValue|None, next_i) — the blend is the literal
        name, or `$name` for an argument reference (resolved at
        expansion)."""
        if i + 1 >= len(tokens):
            return _parse_fade(tokens, i, lineno)
        blend = self._parse_blend_name(tokens[i + 1][0],
                                       tokens[i + 1][1], tokens[i + 1][2])
        j = i + 2
        opacity = None
        if j < len(tokens) and tokens[j][0] not in ("as",):
            opacity = self._parse_opacity_token(tokens[j][0],
                                                tokens[j][1], tokens[j][2])
            j += 1
        return blend, opacity, j

    def _parse_fade_bare_ctx(self, tokens, i, lineno):
        """_parse_fade_bare, plus `$` / `?` in the blend name and
        opacity slots inside a definition (spec §1.3)."""
        blend = self._parse_blend_name(tokens[i][0], tokens[i][1],
                                       tokens[i][2])
        j = i + 1
        opacity = None
        if j < len(tokens) and tokens[j][0] not in ("as",):
            opacity = self._parse_opacity_token(tokens[j][0],
                                                tokens[j][1], tokens[j][2])
            j += 1
        return blend, opacity, j

    def _parse_param_value(self, effect, param, vtok, vline, vcol, spec):
        """validate one parameter value token -> ParamValue.
        handles `_` (error), `$` argument references (sub bodies
        only — a `$name` outside a sub body is the "not valid
        here" error), `?` placeholders (alias definitions only —
        a `?` in a sub body is the alias-only error), enum
        values, and numeric values via _parse_value. raises
        DslError."""
        if vtok in (",", ":"):
            raise DslError(
                f"{vtok!r} has no meaning outside a parenthesised "
                f"filter", vline, vcol)
        if vtok == "_":
            raise DslError("'_' is not a placeholder — use '?'",
                           vline, vcol)
        if vtok.startswith("$"):
            return self._parse_dollar(vtok, vline, vcol)
        if vtok.startswith("?"):
            if self._placeholder_sink is not None:
                ph = _placeholder_name(vtok)
                if ph is None and vtok != "?":
                    raise DslError(
                        f"invalid placeholder {vtok!r} — a placeholder "
                        f"is `?` or `?name`, lowercase letters/digits/_/-",
                        vline, vcol)
                idx = self._register_placeholder(ph, effect, param, spec,
                                                 vline, vcol)
                return ParamValue(vtok, Placeholder(ph, idx))
            if self._sub_args is not None:
                raise DslError(
                    "'?' is for aliases — in a sub, declare the "
                    "argument in the signature and use $name",
                    vline, vcol)
            raise DslError(
                f"{vtok!r} is a placeholder — it can only appear "
                f"inside an alias definition",
                vline, vcol)
        ptype = spec.get("type", "unknown")
        if ptype == "enum" and param != "palette":
            values = spec.get("values") or []
            if values and vtok not in values:
                sugg = _suggest(vtok, values)
                msg = (f"{effect} {param} must be one of "
                       f"{', '.join(values)}, got {vtok!r}")
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, vline, vcol)
        return _parse_value(vtok, self._rng_for_values(), effect, param,
                            spec, vline, vcol)

    def _parse_palette_mode_value(self, mtok, mline, mcol, effect):
        """a palette mode value token -> ParamValue. `$` is an
        argument reference (sub bodies only); `?` registers a
        placeholder of the enclosing alias definition; otherwise
        the mode must be one of ramp/density/second/bag."""
        modes = ["ramp", "density", "second", "bag"]
        if mtok.startswith("$"):
            return self._parse_dollar(mtok, mline, mcol)
        if mtok.startswith("?"):
            if self._placeholder_sink is None:
                if self._sub_args is not None:
                    raise DslError(
                        "'?' is for aliases — in a sub, declare the "
                        "argument in the signature and use $name",
                        mline, mcol)
                raise DslError(
                    f"{mtok!r} is a placeholder — it can only "
                    f"appear inside an alias definition",
                    mline, mcol)
            ph = _placeholder_name(mtok)
            if ph is None and mtok != "?":
                raise DslError(
                    f"invalid placeholder {mtok!r} — a placeholder "
                    f"is `?` or `?name`, lowercase letters/digits/_/-",
                    mline, mcol)
            idx = self._register_placeholder(
                ph, effect, "palette_mode",
                {"type": "enum", "values": modes}, mline, mcol)
            return ParamValue(mtok, Placeholder(ph, idx))
        if mtok not in modes:
            sugg = _suggest(mtok, modes)
            msg = (f"palette mode must be one of {', '.join(modes)}, "
                   f"got {mtok!r}")
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            raise DslError(msg, mline, mcol)
        return ParamValue(mtok, mtok)

    def _resolve_fill(self, desc, tok, lineno, col, owner):
        """validate one filled value against the placeholder's
        parameter (effect/param/spec from the descriptor) and
        return its ParamValue. ranges roll from the shared rng.
        owner is the sub/alias name, so errors read e.g.
        `celshade threshold is 150%, outside its range 0.0 to 1.0`.
        a `$name` value is an argument reference of the enclosing
        sub (passed through, not validated here — the outer use
        site validates it against this slot)."""
        if tok.startswith("$"):
            return self._parse_dollar(tok, lineno, col)
        if tok in (",", ":"):
            raise DslError(
                f"{tok!r} has no meaning outside a parenthesised "
                f"filter", lineno, col)
        param = desc["param"]
        if param == "blend opacity":
            value = _parse_number(tok, f"{owner} blend opacity", lineno,
                                  col, BLEND_OPACITY_RANGE,
                                  allow_px=False,
                                  plain_range=BLEND_OPACITY_RANGE)
            if isinstance(value, str):
                raise DslError(f"invalid blend opacity: {tok!r}",
                               lineno, col)
            return ParamValue(tok, value)
        spec = desc["spec"]
        ptype = (spec or {}).get("type", "unknown")
        if ptype == "enum" and param != "palette":
            values = (spec or {}).get("values") or []
            if values and tok not in values:
                sugg = _suggest(tok, values)
                msg = (f"{owner} {param} must be one of "
                       f"{', '.join(values)}, got {tok!r}")
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, col)
        return _parse_value(tok, self._rng_for_values(), desc["effect"], param, spec,
                            lineno, col, display=f"{owner} {param}")

    @staticmethod
    def _flat_items(args, by_name):
        """raw (token, col) args on a flat reference line ->
        structured items: ("pos", tok, col) or ("name", name, ncol,
        tok, col). a token matching a declared name (and followed
        by another token) is a `name value` pair; anything else is
        positional. the binder decides, from the next unfilled
        slot, whether a positional token that cannot be a value
        must be an unknown name."""
        items = []
        i = 0
        while i < len(args):
            tok, col = args[i]
            if tok in by_name and i + 1 < len(args):
                items.append(("name", tok, col, args[i + 1][0],
                              args[i + 1][1]))
                i += 2
            else:
                items.append(("pos", tok, col))
                i += 1
        return items

    def _check_value_token(self, tok, lineno, col):
        """a value token that is never a value: `->` is not syntax,
        and `?` is for alias definitions, not use sites."""
        if tok == "->":
            raise DslError("unexpected token '->'", lineno, col)
        if tok.startswith("?"):
            if self._sub_args is not None:
                raise DslError(
                    "'?' is for aliases — in a sub, declare the "
                    "argument in the signature and use $name",
                    lineno, col)
            raise DslError(
                f"{tok!r} is a placeholder — it can only appear "
                f"inside an alias definition",
                lineno, col)

    def _value_plausible(self, subdef, arg_name, tok):
        """is tok a plausible value for this argument? a word where
        a number belongs is a name, not a value — the binder treats
        it as an unknown argument name instead of miscounting the
        args. an argument with no slots (unused) accepts anything."""
        slots = subdef.slots.get(arg_name) or []
        if not slots:
            return True
        return _token_plausible_for(tok, slots[0]["spec"])

    def _resolve_arg_value(self, subdef, arg_name, tok, lineno, col):
        """validate one value token against every parameter slot an
        argument fills, and return its ParamValue. an argument with
        no slots (unused) takes the token as written — there is
        nothing to check it against, and it is never rendered."""
        slots = subdef.slots.get(arg_name) or []
        if not slots:
            return ParamValue(tok, tok)
        validated = None
        for slot in slots:
            pv = self._resolve_fill(slot, tok, lineno, col, subdef.name)
            if validated is None:
                validated = pv
        return validated

    def _bind_one_value(self, subdef, arg_name, tok, lineno, col):
        """one supplied value token for one sub argument ->
        ParamValue (validated against every slot the argument
        fills) or ArgRef (a `$name` pass-through from an enclosing
        sub)."""
        self._check_value_token(tok, lineno, col)
        if tok.startswith("$"):
            return self._parse_dollar(tok, lineno, col)
        return self._resolve_arg_value(subdef, arg_name, tok,
                                       lineno, col)

    def _bind_sub_args(self, subdef, items, lineno, name_col):
        """bind the use-site items of a sub reference to its
        declared arguments. items is [("pos", tok, col) |
        ("name", name, ncol, tok, col)]. returns {arg name:
        ParamValue | ArgRef | None} — a supplied or defaulted value
        (validated against every slot the argument fills), an
        ArgRef pass-through from an enclosing sub, or None for an
        empty optional argument (the parameter is omitted).
        raises DslError per §1.2: unknown argument name, double
        fill, extra values, a required argument left out."""
        total = len(items)
        n_args = len(subdef.args)
        arg_names = [a["name"] for a in subdef.args]
        filled = {}  # arg name -> ParamValue | ArgRef
        pos = 0  # next unfilled argument index, in signature order
        for item in items:
            if item[0] == "name":
                _, aname, _ncol, tok, col = item
                if aname not in arg_names:
                    sugg = _suggest(aname, arg_names)
                    msg = f"{subdef.name} has no argument called {aname}"
                    if sugg:
                        msg += f"; did you mean `{sugg}`?"
                    raise DslError(msg, lineno, col)
                if aname in filled:
                    raise DslError(
                        f"argument {aname} of {subdef.name} is filled twice",
                        lineno, col)
                filled[aname] = self._bind_one_value(
                    subdef, aname, tok, lineno, col)
                continue
            _, tok, col = item
            self._check_value_token(tok, lineno, col)
            while pos < n_args and subdef.args[pos]["name"] in filled:
                pos += 1
            if pos >= n_args:
                raise DslError(
                    f"{subdef.name} takes at most {n_args} values, "
                    f"got {total}", lineno, name_col)
            aname = subdef.args[pos]["name"]
            if not tok.startswith("$") \
                    and not self._value_plausible(subdef, aname, tok):
                sugg = _suggest(tok, arg_names)
                msg = f"{subdef.name} has no argument called {tok}"
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, col)
            filled[aname] = self._bind_one_value(
                subdef, aname, tok, lineno, col)
            pos += 1
        bound = {}
        for a in subdef.args:
            aname = a["name"]
            if aname in filled:
                bound[aname] = filled[aname]
            elif a["required"]:
                raise DslError(
                    f"{subdef.name} needs a value for {aname} "
                    f"(required argument {aname})", lineno, name_col)
            elif a["default"] is not None:
                bound[aname] = self._resolve_arg_value(
                    subdef, aname, a["default"], lineno, name_col)
            else:
                bound[aname] = None
        return bound

    def _bind_alias_one(self, alias, idx, tok, lineno, col):
        """one supplied value token for one alias hole ->
        ParamValue (validated against the hole's parameter) or
        ArgRef (a `$name` pass-through from an enclosing sub)."""
        self._check_value_token(tok, lineno, col)
        if tok.startswith("$"):
            return self._parse_dollar(tok, lineno, col)
        desc = alias.placeholders[idx]
        return self._resolve_fill(desc, tok, lineno, col, alias.name)

    def _bind_alias_args(self, alias, items, lineno, name_col):
        """bind the use-site items of an alias reference to its `?`
        holes. items is [("pos", tok, col) | ("name", name, ncol,
        tok, col)]. returns {placeholder index: ParamValue | ArgRef
        | None} — a filled hole, an ArgRef pass-through from an
        enclosing sub, or None for an unfilled hole (the parameter
        is omitted, §3.2). too many values are dropped silently;
        too few leave the holes out. raises DslError for an unknown
        hole name or a double fill."""
        placeholders = alias.placeholders
        by_name = {}
        ambiguous = set()
        for idx, d in enumerate(placeholders):
            cands = ([d["name"]] if d["name"] is not None else []) \
                + [d["param"]]
            for cand in cands:
                if cand in by_name and by_name[cand] != idx:
                    ambiguous.add(cand)
                by_name.setdefault(cand, idx)
        filled = {}
        pos = 0
        for item in items:
            if item[0] == "name":
                _, aname, _ncol, tok, col = item
                if aname not in by_name:
                    sugg = _suggest(aname, list(by_name))
                    msg = f"{alias.name} has no placeholder called {aname}"
                    if sugg:
                        msg += f"; did you mean `{sugg}`?"
                    raise DslError(msg, lineno, col)
                if aname in ambiguous:
                    raise DslError(
                        f"placeholder {aname!r} of {alias.name} is "
                        f"ambiguous — it fills more than one value",
                        lineno, col)
                idx = by_name[aname]
                if idx in filled:
                    pname = placeholders[idx]["name"]
                    shown = (f"?{pname}" if pname
                             else f"? for {placeholders[idx]['param']}")
                    raise DslError(
                        f"placeholder {shown} of {alias.name} is filled twice",
                        lineno, col)
                filled[idx] = self._bind_alias_one(
                    alias, idx, tok, lineno, col)
                continue
            _, tok, col = item
            self._check_value_token(tok, lineno, col)
            while pos < len(placeholders) and pos in filled:
                pos += 1
            if pos >= len(placeholders):
                # too many: dropped silently (§3.2).
                continue
            if not tok.startswith("$") and not _token_plausible_for(
                    tok, placeholders[pos]["spec"]):
                sugg = _suggest(tok, list(by_name))
                msg = f"{alias.name} has no placeholder called {tok}"
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, col)
            filled[pos] = self._bind_alias_one(
                alias, pos, tok, lineno, col)
            pos += 1
        return {idx: filled.get(idx)
                for idx in range(len(placeholders))}

    @staticmethod
    def _resolve_blend_name(blend, fills):
        """a template layer's blend name with a `$` argument
        reference resolved against fills (arg name -> ParamValue |
        None). an empty argument falls back to normal."""
        if isinstance(blend, str) and blend.startswith("$"):
            bound = fills.get(blend[1:])
            if bound is None:
                return "normal"
            return bound.value
        return blend

    def _substitute_layer(self, layer, fills, lineno, col):
        """a copy of a template effect layer with its argument
        references resolved from fills (arg name -> ParamValue, or
        None for an empty argument — the parameter is omitted) and
        its ranges re-rolled from the shared rng, so a sub used
        twice rolls differently. the copy is unnamed — a template
        layer's name is only for use inside its own sub."""
        params = {}
        for name, pv in layer.params.items():
            if isinstance(pv.value, ArgRef):
                bound = fills.get(pv.value.name)
                if bound is None:
                    continue  # empty: the parameter is omitted
                params[name] = bound
            elif ".." in pv.raw:
                # a range re-rolls at each expansion, in flattened
                # order — the value the definition rolled is only a
                # stand-in for the range.
                spec = _effect_params(layer.effect).get(name) or {}
                params[name] = _parse_value(
                    pv.raw, self.rng, layer.effect, name, spec,
                    lineno, col)
            else:
                params[name] = pv
        fade_opacity = layer.fade_opacity
        if isinstance(fade_opacity, ParamValue) \
                and isinstance(fade_opacity.value, ArgRef):
            fade_opacity = fills.get(fade_opacity.value.name)
        fade_blend = self._resolve_blend_name(layer.fade_blend, fills)
        return Layer(kind="effect", effect=layer.effect, params=params,
                     name=None, fade_blend=fade_blend,
                     fade_opacity=fade_opacity,
                     fade_word=layer.fade_word)

    def _expand_template_layer(self, layer, fills, lineno, col,
                               depth, expanding):
        """expand one template layer (from a sub body) into its
        ops, filling argument references from fills. lineno/col are
        the reference line that triggered this expansion — errors
        point at the use site."""
        if layer.kind == "effect":
            return [("fx", self._substitute_layer(layer, fills,
                                                   lineno, col))]
        if layer.kind == "use":
            target = layer.expanded[0][1]
            return [("fx", self._substitute_layer(target, fills,
                                                   lineno, col))]
        if layer.kind == "use_preset":
            # concrete ops already (the sub-parser expanded them);
            # a template's use-preset is shared across expansions.
            return list(layer.expanded)
        if layer.kind == "layer_ref":
            target = layer.expanded[0][1]
            copy = self._substitute_layer(target, fills, lineno, col)
            if layer.fade_written:
                copy.fade_blend = self._resolve_blend_name(
                    layer.fade_blend, fills)
                copy.fade_opacity = layer.fade_opacity
                copy.fade_word = layer.fade_word
                if isinstance(copy.fade_opacity, ParamValue) \
                        and isinstance(copy.fade_opacity.value, ArgRef):
                    copy.fade_opacity = fills.get(
                        copy.fade_opacity.value.name)
            return [("fx", copy)]
        if layer.kind == "alias":
            alias = self.aliases[layer.alias_name]
            concrete = self._concrete_alias(alias, layer.arg_fills,
                                            fills, lineno, col)
            if layer.fade_written:
                concrete.fade_blend = self._resolve_blend_name(
                    layer.fade_blend, fills)
                concrete.fade_opacity = layer.fade_opacity
                concrete.fade_word = layer.fade_word
                if isinstance(concrete.fade_opacity, ParamValue) \
                        and isinstance(concrete.fade_opacity.value,
                                      ArgRef):
                    concrete.fade_opacity = fills.get(
                        concrete.fade_opacity.value.name)
            return [("fx", concrete)]
        if layer.kind == "sub_ref":
            inner = self.subs[layer.sub_name]
            inner_fills = {}
            for inner_arg, fill in (layer.arg_fills or {}).items():
                if isinstance(fill, ArgRef):
                    inner_fills[inner_arg] = fills.get(fill.name)
                else:
                    # a literal already validated at definition
                    # time, or None for an empty argument.
                    inner_fills[inner_arg] = fill
            fade_opacity = layer.fade_opacity
            if isinstance(fade_opacity, ParamValue) \
                    and isinstance(fade_opacity.value, ArgRef):
                fade_opacity = fills.get(fade_opacity.value.name)
            return self._expand_sub(
                inner, inner_fills, lineno, col, depth + 1, expanding,
                self._resolve_blend_name(layer.fade_blend, fills),
                fade_opacity.value if fade_opacity is not None else 1.0)
        return []

    def _concrete_alias(self, alias, arg_fills, fills, lineno, col):
        """the concrete effect layer for an alias use. arg_fills
        maps the alias's placeholder index -> ParamValue, ArgRef
        or None; fills maps the enclosing sub's argument name ->
        ParamValue or None (empty at the top level). an unfilled
        hole omits the parameter (§3.2); an ArgRef resolves
        against the enclosing sub's fills."""
        params = {}
        for name, pv in alias.params.items():
            if isinstance(pv.value, Placeholder):
                idx = pv.value.index
                v = (arg_fills or {}).get(idx)
                if isinstance(v, ArgRef):
                    v = fills.get(v.name)
                if v is None:
                    continue  # unfilled hole: parameter omitted
                params[name] = v
            else:
                params[name] = pv
        return Layer(kind="effect", effect=alias.effect, params=params,
                     name=None)

    def _expand_sub(self, subdef, fills, lineno, col, depth,
                    expanding, fade_blend, fade_opacity_value):
        """expand a sub reference into its ops: ("enter",), the
        inner layers in definition order, then ("exit", blend,
        opacity). depth is the nesting depth of sub references
        (a top-level reference is 1, max 3); expanding is the
        tuple of sub names on the current expansion chain (a
        cycle guard — define-before-use makes a cycle impossible
        except by self-reference, which is caught at definition
        time, but the guard stands)."""
        if subdef.name in expanding:
            raise DslError(
                f"sub {subdef.name} uses itself, directly or "
                f"through other subs", lineno, col)
        if depth > MAX_PRESET_DEPTH:
            raise DslError(
                f"sub references nest too deep (max {MAX_PRESET_DEPTH})",
                lineno, col)
        ops = [("enter",)]
        for layer in subdef.template:
            ops.extend(self._expand_template_layer(
                layer, fills, lineno, col, depth,
                expanding + (subdef.name,)))
        ops.append(("exit", fade_blend, fade_opacity_value))
        return ops

    def _parse_reference(self, tokens, lineno, resolved, stack,
                         lines=None):
        """a bare-name reference line: `celshade`, `celshade 30%`,
        `celshade(edge: 30%)`, `celshade threshold 30% fade screen
        50%`, `softblur radius 8`, `grain fade overlay 40%`,
        `grain as copy`. resolved is the (kind, object) from
        _lookup_name. inside a sub body the reference is validated
        but not expanded (the template keeps it, with its bound
        args); at the top level it expands now. a sub or alias call
        may be parenthesised, with named and positional arguments
        (§1.2); the blend follows the `)` with the keyword optional."""
        kind, target = resolved
        name, _nline, ncol = tokens[0]
        form = "flat"
        paren_text = None
        raw_args = []
        items = []
        i = 1
        if i < len(tokens) and tokens[i][0] == "(" \
                and kind in ("sub", "alias"):
            # a parenthesised call: `celshade(edge: 30%)` — named
            # pairs and bare positional values, separated by a
            # comma, a newline, or both.
            form = "paren"
            pairs, i, (ol, oc), (cl, cc) = _scan_paren_pairs(
                tokens, i, name, lines or {}, allow_bare=True)
            if lines is not None:
                paren_text = _slice_lines(lines, ol, oc, cl, cc)
            else:
                paren_text = ", ".join(
                    (f"{n}: {v}" if n is not None else v)
                    for n, _nl, _nc, v, _vl, _vc in pairs)
            raw_args = [t for t, _l, _c in tokens[2:i - 1]]
            for pname, _nl, _nc, vtok, vline, vcol in pairs:
                if pname is None:
                    items.append(("pos", vtok, vcol))
                else:
                    items.append(("name", pname, _nc, vtok, vcol))
        else:
            args = []
            while i < len(tokens):
                tok, _tline, col = tokens[i]
                if tok in ("fade", "blend", "as"):
                    break
                if tok == "->":
                    raise DslError("unexpected token '->'", lineno, col)
                args.append((tok, col))
                i += 1
            raw_args = [t for t, _ in args]
            if kind == "sub":
                by_name = {a["name"]: k
                           for k, a in enumerate(target.args)}
            elif kind == "alias":
                by_name = {}
                for idx, d in enumerate(target.placeholders):
                    cands = ([d["name"]] if d["name"] is not None else []) \
                        + [d["param"]]
                    for cand in cands:
                        by_name.setdefault(cand, idx)
            else:
                by_name = {}
            items = self._flat_items(args, by_name)
        fade_blend = "normal"
        fade_opacity = None
        fade_word = "fade"
        fade_written = False
        if i < len(tokens) and tokens[i][0] in ("fade", "blend"):
            fade_word = tokens[i][0]
            fade_blend, fade_opacity, i = self._parse_fade_ctx(
                tokens, i, lineno)
            fade_written = True
        elif form == "paren" and i < len(tokens) \
                and tokens[i][0] in BLENDS:
            # the blend keyword is optional after a closing paren:
            # `celshade(edge: 30%) soft_light 60%`. fade_word is
            # "" — no keyword was written — so the serialiser
            # writes the blend bare too.
            fade_word = ""
            fade_blend, fade_opacity, i = self._parse_fade_bare_ctx(
                tokens, i, lineno)
            fade_written = True
        as_name = None
        if i < len(tokens) and tokens[i][0] == "as":
            if i + 1 >= len(tokens):
                raise DslError("as needs a layer name after it, "
                               "e.g. as grain", lineno, tokens[i][2])
            as_name = tokens[i + 1][0]
            if as_name.startswith("$"):
                raise DslError(
                    f"$ arguments are values, not names — {as_name!r} "
                    f"can't name a layer", lineno, tokens[i + 1][2])
            if not NAME_RE.match(as_name):
                raise DslError(
                    f"layer name {as_name!r} must be lowercase "
                    f"letters/digits/_/-, start with a letter or digit, "
                    f"max 64 chars", lineno, tokens[i + 1][2])
            i += 2
        if i < len(tokens):
            raise DslError(
                f"unexpected text after {name!r}: {tokens[i][0]!r}",
                lineno, tokens[i][2])
        if kind == "sub":
            if as_name is not None:
                raise DslError(
                    f"sub {name} expands to many layers — it can't be "
                    f"named as one layer with as {as_name}",
                    lineno, ncol)
            bound = self._bind_sub_args(target, items, lineno, ncol)
            if self._body is not None:
                # inside a definition: the template keeps the
                # reference with its bound args (literals validated
                # now, `$` pass-throughs as ArgRefs, empty as None).
                return Layer(kind="sub_ref", sub_name=name,
                             args=raw_args,
                             fade_blend=fade_blend,
                             fade_opacity=fade_opacity,
                             fade_word=fade_word,
                             arg_fills=bound,
                             fade_written=fade_written,
                             form=form, paren_text=paren_text)
            # top level: expand now.
            ops = self._expand_sub(
                target, bound, lineno, ncol, 1, (),
                fade_blend,
                fade_opacity.value if fade_opacity is not None else 1.0)
            n = sum(1 for op in ops if op[0] == "fx")
            self._check_cap(n, lineno, ncol)
            return Layer(kind="sub_ref", sub_name=name,
                         args=raw_args,
                         fade_blend=fade_blend,
                         fade_opacity=fade_opacity,
                         fade_word=fade_word,
                         arg_fills=bound,
                         expanded=ops, fade_written=fade_written,
                         form=form, paren_text=paren_text)
        if kind == "alias":
            bound = self._bind_alias_args(target, items, lineno, ncol)
            filled = {}
            for idx, pv in bound.items():
                if pv is None:
                    continue  # unfilled hole: parameter omitted
                desc = target.placeholders[idx]
                filled[desc["param"]] = pv
            if self._body is not None:
                return Layer(kind="alias", alias_name=name,
                             args=raw_args,
                             form="paren" if form == "paren" else "bare",
                             params=filled, fade_blend=fade_blend,
                             fade_opacity=fade_opacity,
                             fade_word=fade_word, arg_fills=bound,
                             fade_written=fade_written,
                             paren_text=paren_text)
            concrete = self._concrete_alias(target, bound, {},
                                            lineno, ncol)
            concrete.fade_blend = fade_blend
            concrete.fade_opacity = fade_opacity
            concrete.fade_word = fade_word
            self._check_cap(1, lineno, ncol)
            return Layer(kind="alias", alias_name=name,
                         args=raw_args,
                         form="paren" if form == "paren" else "bare",
                         params=filled, fade_blend=fade_blend,
                         fade_opacity=fade_opacity,
                         fade_word=fade_word, arg_fills=bound,
                         expanded=[("fx", concrete)],
                         fade_written=fade_written,
                         paren_text=paren_text)
        # a bare reference to a named layer: a copy, with the
        # reference line's fade replacing the layer's own fade
        # when one was written on the reference line. a layer has
        # no arguments — extra tokens are an error.
        if items:
            raise DslError(
                f"{name} is a layer — it takes no arguments",
                lineno, ncol)
        target_layer = target
        if self._body is not None:
            return Layer(kind="layer_ref", use_name=name,
                         fade_blend=fade_blend,
                         fade_opacity=fade_opacity,
                         fade_word=fade_word,
                         expanded=[("fx", target_layer)],
                         fade_written=fade_written, name=as_name)
        copy = Layer(kind="effect", effect=target_layer.effect,
                     params=dict(target_layer.params), name=None,
                     fade_blend=target_layer.fade_blend,
                     fade_opacity=target_layer.fade_opacity,
                     fade_word=target_layer.fade_word)
        if fade_written:
            copy.fade_blend = fade_blend
            copy.fade_opacity = fade_opacity
            copy.fade_word = fade_word
        self._check_cap(1, lineno, ncol)
        return Layer(kind="layer_ref", use_name=name,
                     fade_blend=fade_blend,
                     fade_opacity=fade_opacity,
                     fade_word=fade_word,
                     expanded=[("fx", copy)],
                     fade_written=fade_written, name=as_name)

    def _parse_use(self, tokens, lineno, stack):
        """tokens[0] is 'use'. returns a Layer of kind use/use_preset."""
        if len(tokens) < 2:
            raise DslError("use needs a layer name after it, e.g. use grain",
                           lineno, tokens[0][2])
        if tokens[1][0] == "preset":
            if len(tokens) < 3:
                raise DslError("use preset needs a preset name after it, "
                               "e.g. use preset vhs_ghost", lineno, tokens[1][2])
            name, _nline, col = tokens[2]
            if len(tokens) > 3:
                raise DslError(f"unexpected text after use preset {name!r}: "
                               f"{tokens[3][0]!r}", lineno, tokens[3][2])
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
            # the whole preset stays deterministic per seed. the
            # cap suspension propagates: a preset inlined inside a
            # sub body is part of the definition, not a layer.
            sub.rng = self._rng_for_values()
            sub.named = {}
            sub._cap_suspended = self._cap_suspended
            sub.parse_text(text, stack + (name,))
            if sub.errors:
                raise sub.errors[0]
            expanded = []
            for l in sub.layers:
                expanded.extend(_flatten_layer(l))
            # inlined layers lose their names: the names were only
            # for use inside the preset, already resolved.
            for op in expanded:
                if op[0] == "fx":
                    op[1].name = None
            n = sum(1 for op in expanded if op[0] == "fx")
            self._check_cap(n, lineno, col)
            return Layer(kind="use_preset", preset_name=name, expanded=expanded)
        name, _nline, col = tokens[1]
        if len(tokens) > 2:
            raise DslError(f"unexpected text after use {name!r}: {tokens[2][0]!r}",
                           lineno, tokens[2][2])
        resolved = self._lookup_name(name)
        if resolved is None:
            sugg = _suggest(name, self._all_names())
            msg = f"unknown layer {name!r} — define it first with as {name}"
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            raise DslError(msg, lineno, col)
        kind, target = resolved
        if kind == "sub":
            raise DslError(
                f"{name} is a sub — write '{name} ...' not 'use {name}'",
                lineno, col)
        if kind == "alias":
            raise DslError(
                f"{name} is an alias — write '{name} ...' not 'use {name}'",
                lineno, col)
        self._check_cap(1, lineno, col)
        return Layer(kind="use", use_name=name,
                     expanded=_flatten_layer(target))

    def _parse_alias_layer(self, rest, i, alias_name, as_name, lineno,
                           stack):
        """`layer <alias> <param> <value> ... [fade ...] [as <name>]`
        — the alias layer form. the param pairs fill the alias's
        placeholders by parameter name; a parameter that is not a
        placeholder of the alias is an error. a hole left out is
        omitted (§3.2), not an error. inside a sub body the use is
        a template layer (expanded at the outer use site); at the
        top level the concrete layer is built now."""
        alias = self.aliases[alias_name]
        specs = _effect_params(alias.effect)
        ph_by_param = {}
        for idx, d in enumerate(alias.placeholders):
            ph_by_param[d["param"]] = idx
        params = {}
        arg_fills = {}
        fade_blend = "normal"
        fade_opacity = None
        fade_word = "fade"
        fade_written = False
        seen_fade = False
        name = as_name
        while i < len(rest):
            tok, _tline, col = rest[i]
            if tok in ("fade", "blend"):
                if seen_fade:
                    raise DslError("blend/fade appears twice on one layer",
                                   lineno, col)
                seen_fade = True
                fade_word = tok
                fade_blend, fade_opacity, i = self._parse_fade_ctx(
                    rest, i, lineno)
                fade_written = True
                continue
            if tok == "as":
                if i + 1 >= len(rest):
                    raise DslError("as needs a layer name after it, "
                                   "e.g. as grain", lineno, col)
                name = rest[i + 1][0]
                if name.startswith("$"):
                    raise DslError(
                        f"$ arguments are values, not names — {name!r} "
                        f"can't name a layer", lineno, rest[i + 1][2])
                if not NAME_RE.match(name):
                    raise DslError(
                        f"layer name {name!r} must be lowercase "
                        f"letters/digits/_/-, start with a letter or "
                        f"digit, max 64 chars", lineno, rest[i + 1][2])
                i += 2
                continue
            if tok not in ph_by_param:
                sugg = _suggest(tok, list(ph_by_param))
                msg = f"alias {alias_name} has no placeholder called {tok}"
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, col)
            if tok not in specs:
                sugg = _suggest(tok, specs)
                msg = (f"unknown parameter {tok!r} on {alias.effect} — "
                       f"expected one of {', '.join(sorted(specs))}")
                if sugg:
                    msg += f"; did you mean `{sugg}`?"
                raise DslError(msg, lineno, col)
            if tok in params:
                raise DslError(f"parameter {tok!r} appears twice on one "
                               f"layer", lineno, col)
            if i + 1 >= len(rest) or rest[i + 1][0] in ("fade", "blend", "as"):
                raise DslError(f"parameter {tok!r} needs a value after it",
                               lineno, col)
            vtok, _vline, vcol = rest[i + 1]
            idx = ph_by_param[tok]
            if vtok.startswith("?"):
                # a `?` is a definition-time placeholder, never a
                # use-site value — even inside a sub body, where
                # the pass-through is `$name`.
                self._check_value_token(vtok, lineno, vcol)
            desc = alias.placeholders[idx]
            pv = self._resolve_fill(desc, vtok, lineno, vcol,
                                    alias_name)
            params[tok] = pv
            arg_fills[idx] = pv
            i += 2
        if self._body is not None:
            return Layer(kind="alias", alias_name=alias_name, args=None,
                         form="layer", params=dict(params), name=name,
                         fade_blend=fade_blend,
                         fade_opacity=fade_opacity, fade_word=fade_word,
                         arg_fills=arg_fills,
                         fade_written=fade_written)
        concrete_params = {}
        for pname, pv in alias.params.items():
            if isinstance(pv.value, Placeholder):
                if pname in params:
                    concrete_params[pname] = params[pname]
                # else: an unfilled hole — the parameter is omitted.
            else:
                concrete_params[pname] = pv
        concrete = Layer(kind="effect", effect=alias.effect,
                         params=concrete_params, name=None,
                         fade_blend=fade_blend,
                         fade_opacity=fade_opacity,
                         fade_word=fade_word)
        self._check_cap(1, lineno, rest[0][1])
        return Layer(kind="alias", alias_name=alias_name, args=None,
                     form="layer", params=dict(params), name=name,
                     fade_blend=fade_blend, fade_opacity=fade_opacity,
                     fade_word=fade_word, arg_fills=arg_fills,
                     expanded=[("fx", concrete)],
                     fade_written=fade_written)

    def _parse_line(self, tokens, lineno, stack, lines=None):
        """one logical line. the `layer` keyword is optional — a
        line starting with an effect name is a layer; `layer use
        <name>`, `layer <alias> ...` and `layer <name> as <effect>
        ...` keep their keyworded forms. an effect may be written
        flat (`blur radius 8`) or parenthesised
        (`blur(radius: 8)`); a bare value on a flat line fills the
        effect's only parameter (`mirror vertical`). lines is the
        {lineno: raw} map for the logical line, for paren text.
        a bare name that is both an effect and a file-defined
        sub/alias/layer resolves to the definition, with a
        warning (§1.3) — `layer` is the escape hatch."""
        first, _fline, fcol = tokens[0]
        if first == "use":
            return self._parse_use(tokens, lineno, stack)
        if first == "block":
            # `block` is removed, not deprecated (§1.1) — reached
            # only inside a sub body (parse_text routes top-level
            # block lines to the removal error there).
            name = tokens[1][0] if len(tokens) > 1 else None
            if name and NAME_RE.match(name):
                raise DslError(
                    "'block' is now 'sub' — rename the definition "
                    f"to sub {name}(...) {{", lineno, tokens[1][2])
            raise DslError(
                "'block' is now 'sub' — rename the definition "
                "to sub <name>(...) {", lineno, fcol)
        if first == "sub":
            # reached only when a sub header appears where a layer
            # line was expected — parse_text and the sub-body loop
            # route definition headers before this point.
            raise DslError(
                "sub definitions live at the top level or inside a "
                "sub body — move this line out of here",
                lineno, fcol)
        if first == "alias":
            # same: definition lines are routed before this point.
            raise DslError(
                "alias definitions live at the top level or inside a "
                "sub body — move this line out of here",
                lineno, fcol)
        if first == "}":
            raise DslError("} without a sub to close", lineno, fcol)
        if first == "layer":
            rest = tokens[1:]
            if not rest:
                raise DslError(
                    "layer needs an effect after it, e.g. "
                    "layer scanline bands 12", lineno, fcol)
            if rest[0][0] == "use":
                # `layer use <name>` — the use form with the keyword.
                return self._parse_use(
                    [("use", rest[0][1], rest[0][2])] + rest[1:],
                    lineno, stack)
            if rest[0][0] in self.aliases \
                    and rest[0][0] not in EFFECTS:
                # the alias layer form: `layer <alias> <param>
                # <value> ...` — only when the name is not an
                # effect: with the keyword, an effect name is an
                # effect layer (the §1.3 escape hatch).
                return self._parse_alias_layer(rest, 1, rest[0][0],
                                               None, lineno, stack)
            name = None
            if (len(rest) >= 3 and rest[1][0] == "as"
                    and (rest[2][0] in EFFECTS
                         or rest[2][0] in self.aliases)):
                # name-first form: layer <name> as <effect> ...
                name = rest[0][0]
                effect = rest[2][0]
                i = 3
                if not NAME_RE.match(name):
                    raise DslError(
                        f"layer name {name!r} must be lowercase "
                        f"letters/digits/_/-, start with a letter or "
                        f"digit, max 64 chars",
                        lineno, rest[0][2])
            else:
                effect = rest[0][0]
                i = 1
                if effect not in EFFECTS:
                    if effect in self.subs:
                        raise DslError(
                            f"{effect!r} is a sub — reference it by "
                            f"its bare name, not as a layer",
                            lineno, rest[0][2])
                    sugg = _suggest(effect, EFFECTS)
                    msg = (f"unknown effect {effect!r} — expected one "
                           f"of {', '.join(sorted(EFFECTS))}")
                    if sugg:
                        msg += f"; did you mean `{sugg}`?"
                    raise DslError(msg, lineno, rest[0][2])
            if effect in self.aliases and effect not in EFFECTS:
                # name-first alias form: layer <name> as <alias> ...
                # (an effect name stays an effect layer — §1.3).
                return self._parse_alias_layer(rest, i, effect, name,
                                               lineno, stack)
            return self._parse_effect_layer(rest, i, effect, name,
                                            lineno, stack, True, lines)
        # name-first without the keyword: <name> as <effect>
        # ... — the name is not an effect, so this comes before
        # the effect check below.
        if (len(tokens) >= 3 and tokens[1][0] == "as"
                and (tokens[2][0] in EFFECTS
                     or tokens[2][0] in self.aliases)):
            name = tokens[0][0]
            effect = tokens[2][0]
            i = 3
            if not NAME_RE.match(name):
                raise DslError(
                    f"layer name {name!r} must be lowercase "
                    f"letters/digits/_/-, start with a letter or "
                    f"digit, max 64 chars",
                    lineno, tokens[0][2])
            if effect in self.aliases and effect not in EFFECTS:
                return self._parse_alias_layer(tokens, i, effect, name,
                                               lineno, stack)
            return self._parse_effect_layer(tokens, i, effect, name,
                                            lineno, stack, False, lines)
        # no keyword: a file-defined name wins over an effect of
        # the same name (shadowing, §1.3), with a warning.
        if (first in self.subs or first in self.aliases
                or first in self.named):
            resolved = self._lookup_name(first)
            if resolved is not None:
                if first in EFFECTS:
                    self.warnings.append(
                        f"line {lineno}: {first!r} is both an effect and "
                        f"a definition in this file — the definition "
                        f"wins; write `layer {first} ...` for the effect")
                return self._parse_reference(tokens, lineno, resolved,
                                             stack, lines)
        if first in EFFECTS:
            return self._parse_effect_layer(tokens, 1, first, None,
                                            lineno, stack, False, lines)
        if first in self._defining_stack:
            raise DslError(
                f"sub {self._defining_name} uses itself, directly or "
                f"through other subs", lineno, fcol)
        resolved = self._lookup_name(first)
        if resolved is not None:
            return self._parse_reference(tokens, lineno, resolved,
                                         stack, lines)
        sugg = _suggest(first, list(EFFECTS) + self._all_names()
                        + ["layer", "use", "sub", "alias"])
        if sugg in ("layer", "use", "sub", "alias"):
            raise DslError(
                f"each line starts with `layer`, `use`, `sub` or "
                f"`alias`, got {first!r}; did you mean `{sugg}`?",
                lineno, fcol)
        msg = (f"unknown {first!r} — define it first with "
               f"sub {first} {{ ... }}, alias {first} ..., or "
               f"layer ... as {first}")
        if sugg:
            msg += f"; did you mean `{sugg}`?"
        raise DslError(msg, lineno, fcol)

    def _parse_effect_layer(self, tokens, i, effect, name, lineno,
                            stack, layer_keyword, lines):
        """an effect layer's parameters onward: tokens is the token
        list (the effect name is at index i - 1), i is the first
        parameter token. flat (`blur radius 8`) or parenthesised
        (`blur(radius: 8)`); a bare value on a flat line fills the
        effect's only parameter (`mirror vertical`). returns the
        Layer, with form/layer_keyword/paren_text set so the
        serialiser re-emits the line as written."""
        specs = _effect_params(effect)
        params = {}
        fade_blend = "normal"
        fade_opacity = None
        fade_word = "fade"
        fade_written = False
        seen_fade = False
        form = "flat"
        paren_text = None
        bare_param = None
        if i < len(tokens) and tokens[i][0] == "(":
            # parenthesised: `blur(radius: 8)` — the pairs are
            # parsed by _scan_paren_pairs (separator, colon and
            # value errors per §2.8), then the tail (fade/blend/as)
            # follows the closing paren.
            form = "paren"
            pairs, i, (ol, oc), (cl, cc) = _scan_paren_pairs(
                tokens, i, effect, lines)
            if lines is not None:
                paren_text = _slice_lines(lines, ol, oc, cl, cc)
            else:
                paren_text = ", ".join(
                    f"{n}: {v}" for n, _nl, _nc, v, _vl, _vc in pairs)
            for tok, pline, pcol, vtok, vline, vcol in pairs:
                if tok == "mode" and "palette" in params:
                    # `palette <name> mode <mode>` — the mode
                    # belongs to the palette just read.
                    if "palette_mode" in params:
                        raise DslError(
                            "palette mode given twice on one layer",
                            pline, pcol)
                    params["palette_mode"] = \
                        self._parse_palette_mode_value(
                            vtok, vline, vcol, effect)
                    continue
                if tok not in specs:
                    sugg = _suggest(tok, specs)
                    msg = (f"unknown parameter {tok!r} on {effect} — "
                           f"expected one of {', '.join(sorted(specs))}")
                    if sugg:
                        msg += f"; did you mean `{sugg}`?"
                    raise DslError(msg, pline, pcol)
                if tok in params:
                    raise DslError(
                        f"parameter {tok!r} appears twice on one layer",
                        pline, pcol)
                params[tok] = self._parse_param_value(
                    effect, tok, vtok, vline, vcol, specs[tok])
        # the tail: fade/blend, as, and — flat form only — the
        # parameter pairs and bare values.
        while i < len(tokens):
            tok, tline, col = tokens[i]
            if tok in ("fade", "blend"):
                if seen_fade:
                    raise DslError(
                        "blend/fade appears twice on one layer",
                        tline, col)
                seen_fade = True
                fade_word = tok
                fade_blend, fade_opacity, i = self._parse_fade_ctx(
                    tokens, i, tline)
                fade_written = True
                continue
            if tok == "as":
                if i + 1 >= len(tokens):
                    raise DslError(
                        "as needs a layer name after it, e.g. as grain",
                        tline, col)
                name = tokens[i + 1][0]
                if name.startswith("$"):
                    raise DslError(
                        f"$ arguments are values, not names — {name!r} "
                        f"can't name a layer", tline, tokens[i + 1][2])
                if not NAME_RE.match(name):
                    raise DslError(
                        f"layer name {name!r} must be lowercase "
                        f"letters/digits/_/-, start with a letter or "
                        f"digit, max 64 chars",
                        tline, tokens[i + 1][2])
                i += 2
                continue
            if tok in (",", ":"):
                raise DslError(
                    f"{tok!r} has no meaning outside a parenthesised "
                    f"filter", tline, col)
            if tok == ")":
                raise DslError("')' without a filter to close",
                               tline, col)
            if tok == "(":
                raise DslError(
                    f"unexpected '(' on a {effect} layer — a "
                    f"parenthesised filter reads {effect}(...)",
                    tline, col)
            if form == "paren" and tok in BLENDS:
                # the blend keyword is optional after a closing
                # paren: `blur(radius: 8) normal 50%`. fade_word is
                # "" — no keyword was written — so the serialiser
                # writes the blend bare too.
                if seen_fade:
                    raise DslError(
                        "blend/fade appears twice on one layer",
                        tline, col)
                seen_fade = True
                fade_word = ""
                fade_blend, fade_opacity, i = self._parse_fade_bare_ctx(
                    tokens, i, tline)
                fade_written = True
                continue
            if form == "paren":
                raise DslError(
                    f"unexpected text after {effect}(...): {tok!r}",
                    tline, col)
            # flat form: a parameter pair, or a bare value.
            if tok == "->":
                raise DslError("unexpected token '->'", tline, col)
            if tok in specs:
                if tok in params:
                    raise DslError(
                        f"parameter {tok!r} appears twice on one layer",
                        tline, col)
                if i + 1 >= len(tokens) \
                        or tokens[i + 1][0] in ("fade", "blend", "as"):
                    raise DslError(
                        f"parameter {tok!r} needs a value after it",
                        tline, col)
                vtok, vline, vcol = tokens[i + 1]
                params[tok] = self._parse_param_value(
                    effect, tok, vtok, vline, vcol, specs[tok])
                i += 2
                # `palette <name> mode <mode>` — the mode word
                # belongs to the palette just read, not to a
                # parameter of its own.
                if tok == "palette" and i < len(tokens) \
                        and tokens[i][0] == "mode":
                    if i + 1 >= len(tokens):
                        raise DslError(
                            "mode needs a palette mode after it: "
                            "ramp, density, second or bag",
                            tline, tokens[i][2])
                    mtok, _mline, mcol = tokens[i + 1]
                    if "palette_mode" in params:
                        raise DslError(
                            "palette mode given twice on one layer",
                            tline, tokens[i][2])
                    params["palette_mode"] = \
                        self._parse_palette_mode_value(
                            mtok, tline, mcol, effect)
                    i += 2
                continue
            # a bare value: only when the effect has exactly one
            # parameter — it fills that one (`mirror vertical`,
            # `pixelate 12`). the token has to look like a value for
            # it (a number for a numeric parameter, one of the values
            # — or a close typo of one — for an enum): a typo of the
            # parameter name itself (`scanline bandz 12`) stays an
            # unknown-parameter error with a did-you-mean, and a
            # typo of an enum value (`mirror verticall`) stays a
            # bad-value error naming the value.
            single = _single_param(effect)
            if single is not None and single not in params:
                spec = specs[single]
                if _token_plausible_for(tok, spec) or (
                        spec.get("type") == "enum"
                        and _suggest(tok, spec.get("values") or [])):
                    params[single] = self._parse_param_value(
                        effect, single, tok, tline, col, spec)
                    bare_param = single
                    i += 1
                    continue
            sugg = _suggest(tok, specs)
            msg = (f"unknown parameter {tok!r} on {effect} — "
                   f"expected one of {', '.join(sorted(specs))}")
            if sugg:
                msg += f"; did you mean `{sugg}`?"
            raise DslError(msg, tline, col)
        self._check_cap(1, lineno, tokens[0][2])
        return Layer(kind="effect", effect=effect, params=params,
                     name=name, fade_blend=fade_blend,
                     fade_opacity=fade_opacity, fade_word=fade_word,
                     fade_written=fade_written,
                     layer_keyword=layer_keyword, paren_text=paren_text,
                     bare_param=bare_param, form=form)

def _flatten_layer(layer):
    """expand one model layer into the render ops it renders as.
    an op is ("fx", layer) for an effect layer, ("enter",) for a
    sub entry, ("exit", blend_name, opacity) for a sub exit.
    a use form's expanded already holds ops."""
    if layer.kind == "effect":
        return [("fx", layer)]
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


def parse_document(text, seed=0, preset_resolver=None):
    """parse dsl text into (model layers, definitions, errors).
    definitions is the ordered list of {"kind", "name", "line",
    "text"} — sub and alias definitions, in definition order.
    parse_layers is the same parse without the definitions."""
    parser = _Parser(seed=seed, preset_resolver=preset_resolver)
    layers = parser.parse_text(text or "")
    return layers, parser.definitions, parser.errors


def compile_dsl(text, seed=0, history_depth=2, preset_resolver=None):
    """compile dsl text into a Pipeline. raises DslValidationError
    (a ValueError) carrying every error found, or ValueError on an
    empty text. ranges roll deterministically from the seed."""
    if not text or not text.strip():
        raise ValueError("empty dsl: give at least one layer line")
    parser = _Parser(seed=seed, preset_resolver=preset_resolver)
    layers = parser.parse_text(text or "")
    if parser.errors:
        raise DslValidationError(parser.errors)
    ops = _flatten(layers)
    if not ops:
        raise ValueError("no layers: dsl is only blank lines / comments")
    steps = []
    for op in ops:
        if op[0] == "enter":
            steps.append(("enter",))
            continue
        if op[0] == "exit":
            _, blend_name, opacity = op
            blend_cls = BLENDS.get(blend_name or "normal")
            if blend_cls is None:
                raise ValueError(f"unknown blend {blend_name!r}")
            steps.append(("exit", blend_cls(opacity=opacity)))
            continue
        layer = op[1]
        kwargs = {k: pv.value for k, pv in layer.params.items()}
        try:
            fx = EFFECTS[layer.effect](**kwargs)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{layer.effect}: {e}") from e
        blend_cls = BLENDS.get(layer.fade_blend or "normal")
        if blend_cls is None:
            raise ValueError(f"unknown blend {layer.fade_blend!r}")
        blend = blend_cls(opacity=layer.fade_value)
        steps.append(("fx", fx, blend))
    pipeline = Pipeline(steps, seed=seed, history_depth=history_depth)
    # parse warnings (shadowing etc.) ride on the pipeline so the
    # validate endpoint and the builder can surface them.
    pipeline.warnings = list(parser.warnings)
    return pipeline


def count_layers(text):
    """how many layer lines the text has (use lines count once here;
    the parser enforces the 20 cap after expansion). sub and
    alias definitions count 0 — the header, the body lines, the
    closing brace and alias definition lines are not layers."""
    n = 0
    depth = 0
    for _start, group in _logical_lines((text or "").splitlines()):
        # the logical line's first physical line decides: a
        # multi-line parenthesised layer counts once.
        s = group[0][1].strip()
        if depth > 0:
            # inside a sub body: a nested `sub ... {` deepens the
            # count, so its `}` does not close the outer one — the
            # lines after it are still definition lines, not layers.
            if s == "}":
                depth -= 1
            elif s.startswith("sub ") and s.endswith("{"):
                depth += 1
            continue
        if s.startswith("sub ") and s.endswith("{"):
            depth = 1
            continue
        if s.startswith("alias "):
            continue
        n += 1
    return n


def serialize_layer(layer):
    """one model layer back to dsl text. values are written exactly
    as the user wrote them (50% stays 50%, 1/2 stays 1/2); a layer
    the graphical view built writes its values plainly. a reference
    line's fade is written only when it was given on the line —
    a missing fade means the referenced item's own fade applies."""
    if layer.kind == "use":
        return f"use {layer.use_name}"
    if layer.kind == "use_preset":
        return f"use preset {layer.preset_name}"
    if layer.kind == "sub_ref":
        if layer.form == "paren":
            parts = [f"{layer.sub_name}({layer.paren_text or ''})"]
        else:
            parts = [layer.sub_name]
            if layer.args:
                parts.extend(layer.args)
        if layer.fade_written:
            if layer.fade_word:
                parts.append(f"{layer.fade_word} {layer.fade_blend}")
            else:
                # a keyword-less blend after a closing paren.
                parts.append(layer.fade_blend)
            if layer.fade_opacity is not None:
                parts.append(layer.fade_opacity.raw)
        return " ".join(parts)
    if layer.kind == "alias":
        if layer.form == "paren":
            parts = [f"{layer.alias_name}({layer.paren_text or ''})"]
        elif layer.form == "bare":
            parts = [layer.alias_name]
            if layer.args:
                parts.extend(layer.args)
        else:
            parts = ["layer", layer.alias_name]
            prev_was_palette = False
            for name, pv in layer.params.items():
                if name == "palette_mode" and prev_was_palette:
                    parts.append(f"mode {pv.raw}")
                else:
                    parts.append(f"{name} {pv.raw}")
                prev_was_palette = (name == "palette")
        if layer.name:
            parts.append(f"as {layer.name}")
        if layer.fade_written:
            if layer.fade_word:
                parts.append(f"{layer.fade_word} {layer.fade_blend}")
            else:
                parts.append(layer.fade_blend)
            if layer.fade_opacity is not None:
                parts.append(layer.fade_opacity.raw)
        return " ".join(parts)
    if layer.kind == "layer_ref":
        parts = [layer.use_name]
        if layer.fade_written:
            parts.append(f"{layer.fade_word} {layer.fade_blend}")
            if layer.fade_opacity is not None:
                parts.append(layer.fade_opacity.raw)
        if layer.name:
            parts.append(f"as {layer.name}")
        return " ".join(parts)
    parts = ["layer"] if layer.layer_keyword else []
    if layer.form == "paren":
        # the parenthesised form, with the inner text verbatim
        # (newlines and indentation as written) — never converted
        # to the flat form.
        parts.append(f"{layer.effect}({layer.paren_text or ''})")
    elif getattr(layer, "bare_param", None) is not None:
        # a bare value (`mirror vertical`) stays bare.
        parts.append(layer.effect)
        parts.append(layer.params[layer.bare_param].raw)
    else:
        parts.append(layer.effect)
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
    if layer.fade_written or layer.fade_blend != "normal" \
            or layer.fade_opacity is not None:
        if layer.fade_word:
            parts.append(f"{layer.fade_word} {layer.fade_blend}")
        else:
            # a keyword-less blend after a closing paren — written
            # bare, as it was written.
            parts.append(layer.fade_blend)
        if layer.fade_opacity is not None:
            parts.append(layer.fade_opacity.raw)
    return " ".join(parts)


def serialize_layers(layers):
    """the model back to dsl text, one line per layer."""
    return "\n".join(serialize_layer(l) for l in layers) + (
        "\n" if layers else "")


def serialize_document(layers, definitions):
    """the model back to dsl text, definitions first (in
    definition order, verbatim), then the layers. a document
    that round-trips through parse_document keeps its
    definitions."""
    out = []
    for d in definitions:
        out.append(d["text"])
    for layer in layers:
        out.append(serialize_layer(layer))
    return "\n".join(out) + ("\n" if out else "")
