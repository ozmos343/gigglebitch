# gigglebitch/filters/ascii.py
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from gigglebitch.core import Effect, register, EFFECTS, fit_array, DETECTORS
import gigglebitch.detectors # ensure registered

PALETTES = {
    "dense":  " .:-=+*#%@",
    "sparse": "  ..::##@@",
    "brutal": " .#",
    "matrix": " .01",
    "baroque": " .·:;!|/\\(){}[]~@",
    "wet_socks": "  ~",
    "liturgical":   " .:;coO0@",
    "meat_printer": " ░▒▓█",
    "aphasia":      "  ..??!!",
    "low_tide":     "  ,.~≈≋@",
    "braille_fog":  " ⠁⠃⠇⠧⠷⠿",
    "debt":         "  .i1$€£",
    "static_litany":"  .:lILX#",
    "moth_ball":    "  .oO0@",
    "phoneme_soup": "  əɪʊæɔŋʃ",
    "wet_socks_2":  "   ~~~≈≈≋Ω",
}

# palette reading modes. ramp is today's behaviour: characters in
# written order, darkest to brightest. density measures each glyph's
# ink and sorts the set by it, so an alphabet orders itself. second
# lets a second detector field pick within a band of 3 characters
# around the brightness index. bag turns brightness into odds over
# the whole set and draws from that distribution.
PALETTE_MODES = ("ramp", "density", "second", "bag")
SECOND_DETECTORS = ("saturation", "edges")
JITTER_DISTS = ("uniform", "normal", "triangular")
# bag mode: brightness-weighted gaussian over the palette, sigma
# fixed at 0.2 of the palette length for v1 (see the set-palettes spec).
BAG_SIGMA = 0.2
# second mode: the brightness band is 3 characters wide, fixed for v1.
SECOND_BAND = 3

# --- ink measurement for density mode -------------------------------------
# render each glyph once at 64px with the render font and count how
# much ink it covers. cached per (font, character) in-process, so the
# measurement happens once per unique character per process lifetime.
_MEASURE_FONT = None
_MEASURE_FONT_KEY = None
_INK_CACHE = {}


def _measure_font():
    global _MEASURE_FONT, _MEASURE_FONT_KEY
    if _MEASURE_FONT is None:
        try:
            _MEASURE_FONT = ImageFont.truetype("Menlo", 64)
            _MEASURE_FONT_KEY = "menlo"
        except Exception:
            _MEASURE_FONT = ImageFont.load_default()
            _MEASURE_FONT_KEY = "default"
    return _MEASURE_FONT, _MEASURE_FONT_KEY


def ink_coverage(ch):
    """fraction of a 64x64 bitmap the glyph covers, 0.0 to 1.0.
    a glyph the font lacks renders blank and measures 0.0."""
    font, key = _measure_font()
    ck = (key, ch)
    if ck in _INK_CACHE:
        return _INK_CACHE[ck]
    img = Image.new("L", (64, 64), 255)
    d = ImageDraw.Draw(img)
    d.text((0, 0), ch, fill=0, font=font)
    cov = float((np.asarray(img) < 250).mean())
    _INK_CACHE[ck] = cov
    return cov


def density_order(chars):
    """sort a palette string by measured ink, ascending. returns
    (ordered_chars, dropped_chars). space always stays first — it
    means 'draw nothing' and is the legitimate darkest character.
    duplicates collapse (the same glyph measured twice sorts to the
    same place). ties break by original string order. non-space
    characters measuring zero ink are dropped: the font cannot draw
    them, so keeping them would eat a slice of the brightness range
    with blank glyphs."""
    seen = []
    for ch in chars:
        if ch not in seen:
            seen.append(ch)
    ordered = [" "] if " " in seen else []
    rest = [ch for ch in seen if ch != " "]
    scored = [(ink_coverage(ch), i, ch) for i, ch in enumerate(rest)]
    dropped = [ch for cov, _i, ch in scored if cov <= 0.0]
    kept = [(cov, i, ch) for cov, i, ch in scored if cov > 0.0]
    kept.sort(key=lambda t: (t[0], t[1]))
    ordered += [ch for _cov, _i, ch in kept]
    return "".join(ordered), dropped


def _dist_sample(np_rng, dist, scale):
    """one draw in [-scale, +scale] with the given shape. uniform is
    bounded by construction; triangular is bounded with a centre
    bias; normal is sigma scale/2, clipped to the bound, so the
    maximum displacement stays a guarantee rather than a hope."""
    if scale == 0:
        return 0.0
    if dist == "triangular":
        return float(np_rng.triangular(-scale, 0.0, scale))
    if dist == "normal":
        return float(np.clip(np_rng.normal(0.0, scale / 2.0), -scale, scale))
    return float(np_rng.uniform(-scale, scale))


@register(EFFECTS)
class Ascii(Effect):
    name = "ascii"
    def __init__(self, palette="dense", detector="lightness", cell=10,
                 font_size=None, color=True, bg=(0, 0, 0), stochastic=False,
                 jitter=0.0, jitter_dist="uniform", rotation=0.0,
                 palette_mode=None, second_detector="saturation"):
        if jitter_dist not in JITTER_DISTS:
            raise ValueError(
                f"unknown jitter_dist {jitter_dist!r} — expected one of {', '.join(JITTER_DISTS)}")
        if palette_mode is not None and palette_mode not in PALETTE_MODES:
            raise ValueError(
                f"unknown palette_mode {palette_mode!r} — expected one of {', '.join(PALETTE_MODES)}")
        if second_detector not in SECOND_DETECTORS:
            raise ValueError(
                f"unknown second_detector {second_detector!r} — expected one of {', '.join(SECOND_DETECTORS)}")
        try:
            jitter = float(jitter)
        except (TypeError, ValueError):
            raise ValueError(f"jitter must be a number, got {jitter!r}")
        if jitter < 0:
            raise ValueError(f"jitter must be 0 or more, got {jitter}")
        try:
            rotation = float(rotation)
        except (TypeError, ValueError):
            raise ValueError(f"rotation must be a number, got {rotation!r}")
        if rotation < 0:
            raise ValueError(f"rotation must be 0 or more, got {rotation}")
        self.palette = palette
        self.detector = detector
        self.cell = cell
        self.font_size = font_size
        self.color = color
        self.bg = bg
        self.stochastic = stochastic
        self.jitter = jitter
        self.jitter_dist = jitter_dist
        self.rotation = rotation
        # None means "no mode on the line" — the api fills in the
        # palette's saved default mode (palette_default_mode) when it
        # resolves the palette, else ramp.
        self.palette_mode = palette_mode
        self.second_detector = second_detector
        self.last_palette_name = None
        self.last_palette_chars = None
        self.last_palette_mode = None
        self.last_palette_warnings = []
        # explicit characters for this render, set by a caller that
        # already resolved the palette name itself. the api does this:
        # it looks the name up in the store (user > server > global)
        # and hands the saved characters here, so a render never
        # touches the PALETTES dict. palette stays the name.
        self.palette_chars = None
        # default reading mode for the palette, set by the api from
        # the palette's saved default_mode. the call's palette_mode
        # overrides it; with neither, the mode is ramp.
        self.palette_default_mode = None

    def _effective_mode(self):
        mode = self.palette_mode
        if mode is None:
            mode = getattr(self, "palette_default_mode", None) or "ramp"
        if mode not in PALETTE_MODES:
            raise ValueError(
                f"unknown palette_mode {mode!r} — expected one of {', '.join(PALETTE_MODES)}")
        return mode

    def resolve_palette(self, rng):
        self.last_palette_warnings = []
        name = self.palette
        if self.palette_chars is not None:
            # resolved characters, passed explicitly — used exactly
            # as given, darkest first. the name is only a label now.
            chars = self.palette_chars
            self.last_palette_name = name
        elif name == "random":
            name = rng.choice(list(PALETTES.keys()))
            chars = PALETTES[name]
            self.last_palette_name = name
        else:
            chars = PALETTES.get(name, PALETTES["dense"])
            self.last_palette_name = name
        mode = self._effective_mode()
        self.last_palette_mode = mode
        if mode == "density":
            chars, dropped = density_order(chars)
            if dropped:
                self.last_palette_warnings.append(
                    "density mode dropped "
                    + ("character" if len(dropped) == 1 else "characters")
                    + " the render font cannot draw: "
                    + " ".join(dropped)
                    + " — they would draw blank")
        elif mode == "bag" and self.stochastic:
            self.last_palette_warnings.append(
                "palette_mode=bag ignores stochastic=true — bag already "
                "draws each glyph from a brightness-weighted distribution")
        self.last_palette_chars = chars
        return chars

    def _pick_index(self, v, u, chars, np_rng):
        """glyph index for one cell, by palette mode. v is the
        brightness value 0..1, u is the second-field value 0..1
        (second mode only). returns an index into chars."""
        n = len(chars)
        if n == 1:
            return 0
        mode = self.last_palette_mode or "ramp"
        if mode == "bag":
            # brightness-weighted gaussian over the palette; any
            # character can appear, odds set by brightness.
            pos = np.arange(n) / (n - 1)
            w = np.exp(-((pos - v) ** 2) / (2 * BAG_SIGMA ** 2))
            w = w / w.sum()
            return int(np.searchsorted(np.cumsum(w), np_rng.random(), side="right")) % n
        if mode == "second":
            if self.stochastic:
                centre = int(np.clip(np_rng.normal(v * (n - 1), 1.2), 0, n - 1))
            else:
                centre = min(int(v * (n - 1) + 0.5), n - 1)
            half = SECOND_BAND // 2
            lo = max(0, centre - half)
            hi = min(n - 1, centre + half)
            band = list(range(lo, hi + 1))
            if u < 1 / 3:
                return band[0]
            if u > 2 / 3:
                return band[-1]
            return band[len(band) // 2]
        if self.stochastic:
            return int(np.clip(np_rng.normal(v * (n - 1), 1.2), 0, n - 1))
        return min(int(v * (n - 1) + 0.5), n - 1)

    def _draw_glyph(self, draw, out, ch, col, font, x, y, angle, fs):
        """draw one glyph at (x, y). angle 0 is the fast path — text
        straight onto the canvas, exactly as the grid path always
        did. a nonzero angle renders the glyph onto a tile, rotates
        it about its own centre, and pastes it back."""
        if not angle:
            draw.text((x, y), ch, fill=col, font=font)
            return
        ts = fs * 3
        tile = Image.new("RGBA", (ts, ts), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        td.text((fs, fs), ch, fill=col + (255,), font=font)
        tile = tile.rotate(angle, resample=Image.BICUBIC, expand=False)
        out.paste(tile, (int(round(x - fs)), int(round(y - fs))), tile)

    def render_glyphs(self, arr, rng):
        h, w = arr.shape[:2]
        detector_cls = DETECTORS.get(self.detector)
        if not detector_cls:
            # Fallback — float64 mean, see detectors.py: the mean of
            # 3 float32 values is exact in float64, bit-identical
            # across SIMD paths.
            field = arr.mean(axis=2, dtype=np.float64)
        else:
            field = detector_cls().measure(arr)

        chars = self.resolve_palette(rng)
        mode = self.last_palette_mode or "ramp"
        fs = self.font_size or int(self.cell * 1.4)
        try:
            font = ImageFont.truetype("Menlo", fs)
        except Exception:
            font = ImageFont.load_default()

        # second mode needs a second measurement over the same cells.
        field2 = None
        if mode == "second":
            second_cls = DETECTORS.get(self.second_detector)
            if second_cls is not None:
                field2 = second_cls().measure(arr)

        cols, rows = max(1, w // self.cell), max(1, h // self.cell)
        out = Image.new("RGB", (cols * self.cell, rows * self.cell), self.bg)
        draw = ImageDraw.Draw(out)
        np_rng = np.random.default_rng(rng.randrange(2**31))
        # jitter draws come from a dedicated stream, separate from
        # stochastic's, so enabling jitter never changes which glyphs
        # are picked. draws happen for every cell, including spaces,
        # so changing the palette cannot reshuffle positions.
        j_rng = np.random.default_rng(rng.randrange(2**31))
        jitter_on = self.jitter > 0 or self.rotation > 0
        jscale = self.jitter * self.cell

        for r in range(rows):
            for c in range(cols):
                cell_slice = field[r*self.cell:(r+1)*self.cell, c*self.cell:(c+1)*self.cell]
                if cell_slice.size == 0:
                    continue
                v = cell_slice.mean()
                u = 0.0
                if field2 is not None:
                    u = float(np.clip(field2[r*self.cell:(r+1)*self.cell,
                                             c*self.cell:(c+1)*self.cell].mean(), 0.0, 1.0))
                idx = self._pick_index(v, u, chars, np_rng)
                ch = chars[idx]
                dx = dy = ang = 0.0
                if jitter_on:
                    dx = _dist_sample(j_rng, self.jitter_dist, jscale)
                    dy = _dist_sample(j_rng, self.jitter_dist, jscale)
                    ang = _dist_sample(j_rng, self.jitter_dist, self.rotation)
                if ch == " ":
                    continue
                if self.color:
                    px = arr[r*self.cell:(r+1)*self.cell, c*self.cell:(c+1)*self.cell]
                    if px.size == 0:
                        col = (255, 255, 255)
                    else:
                        col = tuple(int(x) for x in (px.mean(axis=(0, 1), dtype=np.float64) * 255))
                else:
                    col = (230, 230, 230)
                self._draw_glyph(draw, out, ch, col, font,
                                 c * self.cell + dx, r * self.cell + dy, ang, fs)
        return out

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        out = self.render_glyphs(arr, rng)
        return np.asarray(out.resize((w, h), Image.NEAREST), dtype=np.float32) / 255

@register(EFFECTS)
class GhostAscii(Ascii):
    name = "ghost_ascii"
    def __init__(self, palette="random", detector="lightness", cell=10,
                 font_size=None, dim=0.35, glyph_opacity=1.0, stochastic=False,
                 jitter=0.0, jitter_dist="uniform", rotation=0.0,
                 palette_mode=None, second_detector="saturation"):
        super().__init__(palette, detector, cell, font_size, color=True, stochastic=stochastic,
                         jitter=jitter, jitter_dist=jitter_dist, rotation=rotation,
                         palette_mode=palette_mode, second_detector=second_detector)
        self.dim = dim
        self.glyph_opacity = glyph_opacity

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        glyphs_img = self.render_glyphs(arr, rng)
        glyphs = np.asarray(glyphs_img.resize((w, h), Image.NEAREST), dtype=np.float32) / 255
        base = arr * self.dim
        mask = (glyphs.sum(axis=2, keepdims=True) > 0.02).astype(np.float32) * self.glyph_opacity
        return base * (1 - mask) + glyphs * mask
