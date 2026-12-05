# gigglebitch/filters/parity.py
#
# the glitché-parity effects (design §8 of
# specs/rust-engine-core-design.md, map at
# ~/workspace/glitch-research/glitche-parity-map-2026-12-05.md).
# these eight are implemented in the RUST core only — the python
# engine is frozen, new effects land in rust only (oz, Dec 5,
# 2026). these classes exist so the DSL can compile them: the
# names are in EFFECTS, the params are validated against
# PARAM_RANGES and primitives.json exactly like any other effect,
# and the shim serialises them across the pyo3 boundary. on the
# python path, apply() raises instead of rendering — the render
# only works with GIGGLE_RUST_CORE=1. that is the documented
# transition state until cutover; it is not a bug.
#
# the real implementations live in
# rust/gigglebitch-core/src/effects/parity.rs — read there for the
# behaviour, not here.

from gigglebitch.core import Effect, register, EFFECTS

_RUST_ONLY = (
    "is implemented in the rust core only — set GIGGLE_RUST_CORE=1 "
    "to render it (the python engine is frozen; new effects land in "
    "rust only)"
)


@register(EFFECTS)
class Grayscale(Effect):
    """rec.709 luminance in all three channels. no params."""
    name = "grayscale"

    def __init__(self):
        pass

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"grayscale {_RUST_ONLY}")


@register(EFFECTS)
class Pixelate(Effect):
    """one pixel per size×size block, nearest upsample."""
    name = "pixelate"

    def __init__(self, size=8):
        self.size = size

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"pixelate {_RUST_ONLY}")


@register(EFFECTS)
class Rotate(Effect):
    """quarter-turns clockwise; non-square images rotate then
    resize back to the original dims."""
    name = "rotate"

    def __init__(self, turns=1):
        self.turns = turns

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"rotate {_RUST_ONLY}")


@register(EFFECTS)
class Mirror(Effect):
    """a mirror fold: horizontal folds left onto right, vertical
    folds top onto bottom."""
    name = "mirror"

    def __init__(self, axis="horizontal"):
        self.axis = axis

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"mirror {_RUST_ONLY}")


@register(EFFECTS)
class Lcd(Effect):
    """lcd ghosting: copies of the image, each rolled sideways and
    channel-rotated, averaged."""
    name = "lcd"

    def __init__(self, copies=3, offset=0.02):
        self.copies = copies
        self.offset = offset

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"lcd {_RUST_ONLY}")


@register(EFFECTS)
class Polygon(Effect):
    """kaleidoscope fold around the image centre into `segments`
    wedges."""
    name = "polygon"

    def __init__(self, segments=6):
        self.segments = segments

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"polygon {_RUST_ONLY}")


@register(EFFECTS)
class Noise(Effect):
    """uniform per-pixel, per-channel noise in [-amount, +amount]."""
    name = "noise"

    def __init__(self, amount=0.2):
        self.amount = amount

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"noise {_RUST_ONLY}")


@register(EFFECTS)
class Scan(Effect):
    """a swipe: a random horizontal band smeared along `angle` by
    `length` px, the rest of the image untouched."""
    name = "scan"

    def __init__(self, band=48, length=120, angle=0):
        self.band = band
        self.length = length
        self.angle = angle

    def apply(self, arr, rng, history=None):
        raise RuntimeError(f"scan {_RUST_ONLY}")
