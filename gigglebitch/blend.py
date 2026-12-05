# gigglebitch/blend.py
import numpy as np

class Blend:
    name = "base"
    def __init__(self, opacity=1.0):
        self.opacity = opacity

    def apply(self, base, new):
        return base

    def __call__(self, base, new):
        # the pipeline runs float32 throughout: cast here so a blend
        # never silently upcasts the accumulator to float64. apply()
        # itself stays dtype-preserving (the known-vector tests call
        # it directly with float64 scalars and expect exact answers).
        base = np.asarray(base, dtype=np.float32)
        new = np.asarray(new, dtype=np.float32)
        mixed = np.asarray(np.clip(self.apply(base, new), 0, 1), dtype=np.float32)
        return base * (1 - self.opacity) + mixed * self.opacity

class Normal(Blend):
    name = "normal"
    def apply(self, b, n):
        return n

class Multiply(Blend):
    name = "multiply"
    def apply(self, b, n):
        return b * n

class Screen(Blend):
    name = "screen"
    def apply(self, b, n):
        return 1 - (1 - b) * (1 - n)

class Overlay(Blend):
    name = "overlay"
    def apply(self, b, n):
        return np.where(b < 0.5, 2 * b * n, 1 - 2 * (1 - b) * (1 - n))

class Difference(Blend):
    name = "difference"
    def apply(self, b, n):
        return np.abs(b - n)

class Add(Blend):
    name = "add"
    def apply(self, b, n):
        return b + n

class HardLight(Blend):
    name = "hard_light"
    def apply(self, b, n):
        return np.where(n < 0.5, 2 * b * n, 1 - 2 * (1 - b) * (1 - n))

def _color_dodge(b, n):
    """b / (1 - n); n == 1 gives 1, n == 0 gives b."""
    return np.where(n >= 1.0, 1.0, b / np.where(n >= 1.0, 1.0, 1.0 - n))

def _color_burn(b, n):
    """1 - (1 - b) / n; n == 0 gives 0, n == 1 gives b."""
    return np.where(n <= 0.0, 0.0, 1.0 - (1.0 - b) / np.where(n <= 0.0, 1.0, n))

def _vivid_light(b, n):
    """color burn with 2n below 0.5, color dodge with 2n-1 at/above."""
    return np.where(n < 0.5, _color_burn(b, 2 * n), _color_dodge(b, 2 * n - 1))

class Darken(Blend):
    name = "darken"
    def apply(self, b, n):
        return np.minimum(b, n)

class Lighten(Blend):
    name = "lighten"
    def apply(self, b, n):
        return np.maximum(b, n)

class ColorDodge(Blend):
    name = "color_dodge"
    def apply(self, b, n):
        return _color_dodge(b, n)

class ColorBurn(Blend):
    name = "color_burn"
    def apply(self, b, n):
        return _color_burn(b, n)

class LinearBurn(Blend):
    name = "linear_burn"
    def apply(self, b, n):
        return b + n - 1.0

class SoftLight(Blend):
    name = "soft_light"
    def apply(self, b, n):
        d = np.where(b <= 0.25, ((16 * b - 12) * b + 4) * b,
                     np.sqrt(np.clip(b, 0, None)))
        return np.where(n <= 0.5, b - (1 - 2 * n) * b * (1 - b),
                        b + (2 * n - 1) * (d - b))

class VividLight(Blend):
    name = "vivid_light"
    def apply(self, b, n):
        return _vivid_light(b, n)

class LinearLight(Blend):
    name = "linear_light"
    def apply(self, b, n):
        return b + 2 * n - 1.0

class PinLight(Blend):
    name = "pin_light"
    def apply(self, b, n):
        return np.where(n < 0.5, np.minimum(b, 2 * n), np.maximum(b, 2 * n - 1))

class HardMix(Blend):
    name = "hard_mix"
    def apply(self, b, n):
        # vivid light, then thresholded to 0 or 1. the threshold
        # values are float32 literals: np.where with two python
        # floats would return float64 and upcast the accumulator.
        return np.where(_vivid_light(b, n) < 0.5, np.float32(0.0), np.float32(1.0))

class Exclusion(Blend):
    name = "exclusion"
    def apply(self, b, n):
        return b + n - 2 * b * n

class Subtract(Blend):
    name = "subtract"
    def apply(self, b, n):
        return b - n

class Divide(Blend):
    name = "divide"
    def apply(self, b, n):
        # b / n; dividing by zero gives 1 (photoshop's rule), so
        # 0/0 is 1 too — never NaN, never inf.
        return np.where(n == 0.0, 1.0, b / np.where(n == 0.0, 1.0, n))

BLENDS = {
    "normal": Normal,
    "multiply": Multiply,
    "screen": Screen,
    "overlay": Overlay,
    "difference": Difference,
    "add": Add,
    "hard_light": HardLight,
    "darken": Darken,
    "lighten": Lighten,
    "color_dodge": ColorDodge,
    "color_burn": ColorBurn,
    "linear_burn": LinearBurn,
    "soft_light": SoftLight,
    "vivid_light": VividLight,
    "linear_light": LinearLight,
    "pin_light": PinLight,
    "hard_mix": HardMix,
    "exclusion": Exclusion,
    "subtract": Subtract,
    "divide": Divide,
}
