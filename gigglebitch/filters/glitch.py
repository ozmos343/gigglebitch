# gigglebitch/filters/glitch.py
import io
import math
import numpy as np
from PIL import Image, ImageFilter
from gigglebitch.core import Effect, register, EFFECTS, fit_array

@register(EFFECTS)
class ChannelShift(Effect):
    name = "channel_shift"
    def __init__(self, amount=0.02):
        self.amount = amount

    def apply(self, arr, rng, history=None):
        out = arr.copy()
        h, w = arr.shape[:2]
        for c in range(3):
            dx = int(rng.uniform(-self.amount, self.amount) * w)
            dy = int(rng.uniform(-self.amount, self.amount) * h * 0.3)
            out[..., c] = np.roll(arr[..., c], (dy, dx), axis=(0, 1))
        return out

@register(EFFECTS)
class ScanlineShift(Effect):
    name = "scanline"
    def __init__(self, bands=12):
        self.bands = bands

    def apply(self, arr, rng, history=None):
        out = arr.copy()
        h, w = arr.shape[:2]
        for _ in range(self.bands):
            y = rng.randrange(h)
            bh = rng.randrange(1, max(2, h // 30))
            out[y:y+bh] = np.roll(out[y:y+bh], int(rng.uniform(-0.15, 0.15) * w), axis=1)
        return out

@register(EFFECTS)
class PixelSort(Effect):
    name = "pixel_sort"
    def __init__(self, thresh=None, axis="col"):
        self.thresh = thresh
        self.axis = axis

    def apply(self, arr, rng, history=None):
        out = (np.clip(arr, 0, 1) * 255).astype(np.uint8)
        h, w = out.shape[:2]
        lum = out.mean(axis=2)
        t = self.thresh if self.thresh is not None else rng.uniform(80, 180)
        step = rng.randrange(1, 4)
        if self.axis == "col":
            for x in range(0, w, step):
                idx = np.where(lum[:, x] > t)[0]
                if len(idx) > 8:
                    # stable sort: luminance is heavily tied (only ~600
                    # distinct values in a 1200px image), and numpy's
                    # default quicksort orders ties differently under
                    # AVX512 vs AVX2 dispatch — renders differed across
                    # CPUs. stable resolves ties by index, which is
                    # dispatch-independent.
                    out[idx, x] = out[idx[np.argsort(lum[idx, x], kind="stable")], x]
        else:
            for y in range(0, h, step):
                idx = np.where(lum[y] > t)[0]
                if len(idx) > 8:
                    out[y, idx] = out[y, idx[np.argsort(lum[y, idx], kind="stable")]]
        return out.astype(np.float32) / 255

@register(EFFECTS)
class BlockDisplace(Effect):
    name = "block_displace"
    def __init__(self, blocks=8):
        self.blocks = blocks

    def apply(self, arr, rng, history=None):
        out = arr.copy()
        h, w = arr.shape[:2]
        for _ in range(self.blocks):
            bw = rng.randrange(max(2, w//20), max(3, w//4))
            bh = rng.randrange(max(2, h//40), max(3, h//8))
            x, y = rng.randrange(0, w-bw), rng.randrange(0, h-bh)
            nx, ny = rng.randrange(0, w-bw), rng.randrange(0, h-bh)
            out[ny:ny+bh, nx:nx+bw] = out[y:y+bh, x:x+bw].copy()
        return out

@register(EFFECTS)
class JpegCorrupt(Effect):
    name = "jpeg_corrupt"
    def __init__(self, hits=12):
        self.hits = hits

    def apply(self, arr, rng, history=None):
        img = Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
        data = bytearray(buf.getvalue())
        for _ in range(self.hits * rng.randrange(1, 4)):
            data[rng.randrange(400, len(data) - 300)] = rng.randrange(256)
        try:
            res = Image.open(io.BytesIO(bytes(data))).convert("RGB")
            res.load()
            return fit_array(np.asarray(res, dtype=np.float32) / 255, arr.shape[:2])
        except Exception:
            return arr

def _sliding_mean_same_2d(a, w):
    """uniform-kernel row mean with np.convolve mode="same"
    semantics: output[i] = mean of line[i+s-w+1 .. i+s],
    s=(w-1)//2, zero-padded at the edges. computed from float64
    prefix sums (a sequential scan — numpy's cumsum does not
    dispatch on SIMD width, so this is bit-identical on every
    host), one float64 divide per element, cast to float32.
    replaces np.convolve, whose float32 kernel is vectorized
    differently under AVX512 vs AVX2: on Dec 5, 2026 the VM moved
    hosts and one preset (six_psalms_for_broken_halftone) drifted
    by 6 pixels — convolve disagrees with a sequential float32
    accumulation on ~40% of elements by up to 2 ulps, and the
    difference is invisible in truncated pixels until a later
    layer's int() truncation amplifies it. for w > n this returns
    n elements (truncated); np.convolve 'same' returns w, which
    crashed the old assignment — truncation is strictly better,
    and matches the rust core's sliding sum."""
    n = a.shape[1]
    w = max(2, w)
    s = (w - 1) // 2
    cs = np.zeros((a.shape[0], n + 1), dtype=np.float64)
    np.cumsum(a.astype(np.float64), axis=1, out=cs[:, 1:])
    idx = np.arange(n)
    lo = np.clip(idx + s - w + 1, 0, n)
    hi = np.clip(idx + s + 1, 0, n)
    return ((cs[:, hi] - cs[:, lo]) / w).astype(np.float32)


@register(EFFECTS)
class ChannelSmear(Effect):
    name = "channel_smear"
    def __init__(self, window=40, mode="max", channel=None, axis="row"):
        self.window = window
        self.mode = mode
        self.channel = channel
        self.axis = axis

    def apply(self, arr, rng, history=None):
        out = arr.copy()
        c = self.channel if self.channel is not None else rng.randrange(3)
        ch = arr[..., c]
        if self.axis == "col":
            ch = ch.T
        w = max(2, self.window)
        if self.mode == "mean":
            sm = _sliding_mean_same_2d(ch, w)
        else:
            sm = ch.copy()
            for k in range(1, w):
                sm = np.maximum(sm, np.roll(ch, k, axis=1))
        if self.axis == "col":
            sm = sm.T
        out[..., c] = sm
        return out

@register(EFFECTS)
class ThresholdDither(Effect):
    name = "dither"
    def __init__(self, levels=4, per_channel=True):
        self.levels = levels
        self.per_channel = per_channel

    BAYER = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) / 16.0).astype(np.float32)

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        L = max(2, self.levels)
        out = np.empty_like(arr)
        for c in range(3):
            b = np.roll(self.BAYER, rng.randrange(4) if self.per_channel else 0, axis=0)
            t = np.tile(b, (h // 4 + 1, w // 4 + 1))[:h, :w]
            out[..., c] = np.floor(arr[..., c] * (L - 1) + (t - 0.5)) / (L - 1)
        return np.clip(out, 0, 1)

@register(EFFECTS)
class RowEcho(Effect):
    name = "row_echo"
    def __init__(self, echoes=6, max_gap=60):
        self.echoes = echoes
        self.max_gap = max_gap

    def apply(self, arr, rng, history=None):
        out = arr.copy()
        h = arr.shape[0]
        for _ in range(self.echoes):
            y = rng.randrange(h)
            k = rng.randrange(1, self.max_gap + 1)
            n = rng.randrange(1, 4)
            for j in range(1, n + 1):
                if y + j * k < h:
                    out[y + j * k] = out[y]
        return out

@register(EFFECTS)
class VoronoiShatter(Effect):
    name = "voronoi_shatter"
    def __init__(self, cells=12, max_shift=0.06):
        self.cells = cells
        self.max_shift = max_shift

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        np_rng = np.random.default_rng(rng.randrange(2**31))
        pts = (np_rng.random((self.cells, 2)) * [h, w]).astype(np.float32)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        d2 = (yy[..., None] - pts[:, 0]) ** 2 + (xx[..., None] - pts[:, 1]) ** 2
        lab = d2.argmin(axis=2)
        out = np.zeros_like(arr)
        for i in range(self.cells):
            dy = int(rng.uniform(-self.max_shift, self.max_shift) * h)
            dx = int(rng.uniform(-self.max_shift, self.max_shift) * w)
            src = np.roll(np.roll(arr, dy, axis=0), dx, axis=1)
            m = lab == i
            out[m] = src[m]
        return out

@register(EFFECTS)
class MoireWeave(Effect):
    name = "moire"
    def __init__(self, freq=None, amp=0.25, angle=None):
        self.freq = freq
        self.amp = amp
        self.angle = angle

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        f = self.freq or rng.uniform(0.35, 0.75)
        a = self.angle if self.angle is not None else rng.uniform(0, np.pi)
        yy, xx = np.mgrid[0:h, 0:w]
        g = ((np.sin(2 * np.pi * f * (xx * np.cos(a) + yy * np.sin(a))) + 1) / 2).astype(np.float32)
        # float64 mean, rounded back to float32: the exact mean is
        # path-independent, and the rest of the arithmetic stays in
        # float32 exactly as the baseline captured it.
        lum = arr.mean(axis=2, keepdims=True, dtype=np.float64).astype(np.float32)
        return arr + self.amp * (g[..., None] - 0.5) * (0.3 + lum)

@register(EFFECTS)
class BitPlaneSlice(Effect):
    name = "bit_plane"
    def __init__(self, plane=None):
        self.plane = plane

    def apply(self, arr, rng, history=None):
        k = self.plane if self.plane is not None else rng.randrange(1, 7)
        u = (np.clip(arr, 0, 1) * 255).astype(np.uint8)
        plane = ((u >> k) & 1).astype(np.float32)
        return plane

@register(EFFECTS)
class ChromaQuantizeDrift(Effect):
    name = "chroma_drift"
    def __init__(self, buckets=6, drift=0.5):
        self.buckets = buckets
        self.drift = drift

    def apply(self, arr, rng, history=None):
        u = (np.clip(arr, 0, 1) * 255).astype(np.uint8)
        im = Image.fromarray(u).convert("HSV")
        hsv = np.asarray(im).astype(np.float32) / 255
        hch = hsv[..., 0]
        bucket = (hch * self.buckets).astype(int) % self.buckets
        offsets = np.array([rng.uniform(-self.drift, self.drift) for _ in range(self.buckets)])
        hsv[..., 0] = (hch + offsets[bucket]) % 1.0
        out = Image.fromarray((hsv * 255).astype(np.uint8), "HSV").convert("RGB")
        return np.asarray(out, dtype=np.float32) / 255

@register(EFFECTS)
class FeedbackDecay(Effect):
    name = "feedback"
    uses_history = True
    def __init__(self, gens=3, decay=0.6, shift=4):
        self.gens = gens
        self.decay = decay
        self.shift = shift

    def apply(self, arr, rng, history=None):
        # the ghost source is the PREVIOUS state, not the current one:
        # at apply time history[-1] is the input itself (the pipeline
        # appends the new state only after the effect runs), so the
        # state before the previous layer is history[-2]. on the
        # first step there is no earlier state and the input is the
        # only honest fallback. (Dec 5, 2026: feedback used to read
        # history[-1] and self-ghost.)
        src = history[-2] if history and len(history) >= 2 else arr
        acc = arr.copy()
        op = 1.0
        dx = rng.randrange(-self.shift, self.shift + 1)
        dy = rng.randrange(-self.shift, self.shift + 1)
        ghost = fit_array(src, arr.shape[:2])
        for _ in range(self.gens):
            ghost = np.roll(ghost, (dy, dx), axis=(0, 1))
            acc = acc * (1 - op * 0.5) + ghost * (op * 0.5)
            op *= self.decay
        return acc

@register(EFFECTS)
class SineWarp(Effect):
    name = "sine_warp"
    def __init__(self, amp=0.02, wavelength=None):
        self.amp = amp
        self.wavelength = wavelength

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        lam = self.wavelength or rng.uniform(0.05, 0.3) * h
        phi = rng.uniform(0, 2 * np.pi)
        a = self.amp * w
        disp = (a * np.sin(2 * np.pi * np.arange(h) / lam + phi)).astype(int)
        out = np.empty_like(arr)
        for y in range(h):
            out[y] = np.roll(arr[y], disp[y], axis=0)
        return out

@register(EFFECTS)
class HistogramKidnap(Effect):
    name = "hist_kidnap"
    def __init__(self, target="ramp"):
        self.target = target

    def apply(self, arr, rng, history=None):
        # luminance in float64: the mean of 3 float32 values is exact
        # in float64, so the sort key is bit-identical whatever SIMD
        # path numpy dispatches. a float32 mean differs in the last
        # ulp between AVX512 and AVX2, and argsort amplifies that:
        # tied blocks get shuffled and pixels take wildly different
        # histogram slots. stable sort so true ties resolve by index.
        lum = arr.mean(axis=2, dtype=np.float64)
        flat = np.sort(lum.ravel())
        n = len(flat)
        if self.target == "flat":
            ref = np.linspace(0, 1, n)
        elif self.target == "bimodal":
            half = n // 2
            ref = np.concatenate([np.linspace(0, 0.35, half), np.linspace(0.65, 1, n - half)])
        else:
            ref = np.linspace(0, 1, n)[::-1] if rng.random() < 0.5 else np.linspace(0, 1, n)
        ref = ref.astype(np.float32)
        mapped = np.empty_like(lum)
        order = np.argsort(lum.ravel(), kind="stable")
        mapped.ravel()[order] = ref
        # scale back in float32: the multiply stays in the same
        # arithmetic the baseline was captured with.
        scale = (mapped / np.maximum(lum, 1e-4)).astype(np.float32)
        return np.clip(arr * scale[..., None], 0, 1)

@register(EFFECTS)
class Blur(Effect):
    """parametric blur: one effect, the mode picks the type.
    gaussian is the everyday soft focus, box is the cheap flat one,
    motion smears along an angle, radial zooms out from the centre.
    no RNG anywhere — the same input and parameters give the same
    output, whatever the seed. radius is pixels; angle is degrees
    (motion only); radial has no centre param in v1 and works from
    the image centre."""
    name = "blur"
    def __init__(self, mode="gaussian", radius=8, angle=0):
        self.mode = mode
        self.radius = radius
        self.angle = angle

    def apply(self, arr, rng, history=None):
        r = max(0.0, float(self.radius))
        if r == 0:
            return arr
        u = (np.clip(arr, 0, 1) * 255).astype(np.uint8)
        img = Image.fromarray(u)
        if self.mode == "gaussian":
            out = img.filter(ImageFilter.GaussianBlur(r))
        elif self.mode == "box":
            out = img.filter(ImageFilter.BoxBlur(r))
        elif self.mode == "motion":
            return self._motion(arr, r)
        elif self.mode == "radial":
            return self._radial(img, r)
        else:
            return arr
        return np.asarray(out, dtype=np.float32) / 255

    def _motion(self, arr, r):
        """smear along a line at self.angle degrees: average 2k+1
        copies of the image shifted along the line, k = round(radius).
        shift-and-add, not rotate-and-blur — the memory stays flat
        (one padded copy + one accumulator, float32) whatever the
        radius, which matters on the 1GB box: the rotate version
        peaked at 1.7 GB for radius 200 at full res. time grows
        linearly with the radius instead (~6 s at radius 200, full
        res; previews at 800px are ~4x cheaper). taps that round to
        the same offset just weigh it more; the kernel stays symmetric
        so the direction is exact. edge-replicated, never wrapped."""
        h, w = arr.shape[:2]
        k = int(round(r))
        if k <= 0:
            return arr
        th = math.radians(float(self.angle))
        dx, dy = math.cos(th), math.sin(th)
        pad = k + 2
        padded = np.pad(arr, ((pad, pad), (pad, pad), (0, 0)),
                        mode="edge").astype(np.float32)
        acc = np.zeros((h, w, 3), dtype=np.float32)
        n = 0
        for t in range(-k, k + 1):
            ox = int(round(t * dx))
            oy = int(round(t * dy))
            acc += padded[pad + oy:pad + oy + h, pad + ox:pad + ox + w]
            n += 1
        return np.clip(acc / n, 0, 1)

    def _radial(self, img, r):
        """zoom blur: average K copies scaled up from the centre.
        radius is the farthest a corner pixel moves, in px, so the
        top scale is 1 + r / (centre-to-corner distance)."""
        w, h = img.size
        maxd = (w * w + h * h) ** 0.5 / 2.0
        top = 1.0 + r / maxd
        k = 10
        acc = np.zeros((h, w, 3), dtype=np.float32)
        for i in range(k):
            s = 1.0 + (top - 1.0) * (i / (k - 1) if k > 1 else 0)
            if s <= 1.0:
                acc += np.asarray(img, dtype=np.float32)
                continue
            big = img.resize((round(w * s), round(h * s)), Image.BICUBIC)
            bw, bh = big.size
            x0, y0 = (bw - w) // 2, (bh - h) // 2
            acc += np.asarray(big.crop((x0, y0, x0 + w, y0 + h)), dtype=np.float32)
        return np.clip(acc / k, 0, 255) / 255


@register(EFFECTS)
class EdgeDetect(Effect):
    """edge detection: a grayscale edge map as a layer, so it blends
    like anything else. modes are the classic single-convolution
    detectors (canny is a later, multi-stage step and is NOT here):
    sobel is the standard 3x3 gradient, scharr its sharper
    rotationally-tuned cousin, prewitt the uniform-weight sobel,
    roberts the 2x2 diagonal (thin, noisy, vintage), laplacian the
    second derivative (thin zero-crossing lines, no direction).
    magnitudes are normalised by each kernel's theoretical max, so
    threshold 0-1 means the same thing in every mode; pixels below
    the threshold are cut to black. invert flips the map."""
    name = "edges"
    # gx, gy kernels, and the max |gradient magnitude| for [0,1] input.
    KERNELS = {
        "sobel": ([[-1, 0, 1], [-2, 0, 2], [-1, 0, 1]],
                  [[-1, -2, -1], [0, 0, 0], [1, 2, 1]], (32 ** 0.5)),
        "scharr": ([[-3, 0, 3], [-10, 0, 10], [-3, 0, 3]],
                   [[-3, -10, -3], [0, 0, 0], [3, 10, 3]], (512 ** 0.5)),
        "prewitt": ([[-1, 0, 1], [-1, 0, 1], [-1, 0, 1]],
                    [[-1, -1, -1], [0, 0, 0], [1, 1, 1]], (18 ** 0.5)),
        "roberts": ([[1, 0], [0, -1]], [[0, 1], [-1, 0]], (2 ** 0.5)),
        "laplacian": ([[0, 1, 0], [1, -4, 1], [0, 1, 0]], None, 4.0),
    }

    def __init__(self, mode="sobel", threshold=0.1, invert=False):
        self.mode = mode
        self.threshold = threshold
        self.invert = invert

    @staticmethod
    def _conv(gray, kernel):
        """convolve a 2D array with a small kernel by shift-and-add,
        edge-replicated so borders do not wrap."""
        kh, kw = len(kernel), len(kernel[0])
        ph, pw = kh // 2, kw // 2
        padded = np.pad(gray, ((ph, ph), (pw, pw)), mode="edge")
        h, w = gray.shape
        out = np.zeros_like(gray)
        for dy in range(kh):
            for dx in range(kw):
                k = kernel[dy][dx]
                if k:
                    out += k * padded[dy:dy + h, dx:dx + w]
        return out

    def apply(self, arr, rng, history=None):
        # float64 mean, rounded back to float32: exact mean, and the
        # convolution stays in float32 as the baseline captured it.
        lum = arr.mean(axis=2, dtype=np.float64).astype(np.float32)
        gx_k, gy_k, gmax = self.KERNELS[self.mode]
        if gy_k is None:
            mag = np.abs(self._conv(lum, gx_k)) / gmax
        else:
            gx = self._conv(lum, gx_k)
            gy = self._conv(lum, gy_k)
            mag = np.sqrt(gx * gx + gy * gy) / gmax
        mag = np.clip(mag, 0, 1)
        mag = np.where(mag >= self.threshold, mag, 0.0)
        if self.invert:
            mag = 1.0 - mag
        return np.repeat(mag[..., None], 3, axis=2)


@register(EFFECTS)
class Invert(Effect):
    """colour inversion: 255 minus the value on every channel.
    no parameters — a partial inversion is the blend opacity."""
    name = "invert"
    def __init__(self):
        pass

    def apply(self, arr, rng, history=None):
        return 1.0 - arr


@register(EFFECTS)
class CellularErosion(Effect):
    name = "automata"
    def __init__(self, iterations=6, thresh=0.5, density=0.05, mode="erode"):
        self.iterations = iterations
        self.thresh = thresh
        self.density = density
        self.mode = mode

    def apply(self, arr, rng, history=None):
        h, w = arr.shape[:2]
        # float64 mean: the grid threshold is a comparison, and a
        # last-ulp difference flips cells that then cascade through
        # the erosion iterations. the exact mean is path-independent.
        lum = arr.mean(axis=2, dtype=np.float64)
        grid = lum > self.thresh
        np_rng = np.random.default_rng(rng.randrange(2**31))
        # density is a true probability: 0.05 flips 5% of the cells.
        # the default is 0.05, not 0.5, because the old code multiplied
        # density by 0.1 internally — so the old default of 0.5 behaved
        # like 0.05, and this default keeps that look for presets that
        # rely on it. presets that set density explicitly keep the new
        # true-probability look (Dec 5, 2026, oz: "just do it").
        grid ^= np_rng.random((h, w)) < self.density
        def neighbors(g):
            n = np.zeros_like(g, dtype=int)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dy or dx:
                        n += np.roll(g, (dy, dx), axis=(0, 1))
            return n
        g = grid
        for _ in range(self.iterations):
            n = neighbors(g)
            g = (g & ((n == 2) | (n == 3))) | (~g & (n == 3))
        mask = g.astype(np.float32)[..., None]
        if self.mode == "grow":
            return np.clip(arr + mask * (1 - arr) * 0.8, 0, 1)
        return arr * (1 - mask * 0.85)
