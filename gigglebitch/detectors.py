# gigglebitch/detectors.py
import numpy as np
from gigglebitch.core import register, DETECTORS

@register(DETECTORS)
class Lightness:
    name = "lightness"
    def measure(self, arr):
        # mean in float64: the mean of 3 float32 values is exact in
        # float64, so the field is bit-identical whatever SIMD path
        # numpy dispatches (AVX512 vs AVX2 float32 reductions differ
        # in the last ulp, which flips palette picks at boundaries).
        return arr.mean(axis=2, dtype=np.float64)

@register(DETECTORS)
class Darkness:
    name = "darkness"
    def measure(self, arr):
        return 1 - arr.mean(axis=2, dtype=np.float64)

@register(DETECTORS)
class Saturation:
    name = "saturation"
    def measure(self, arr):
        return arr.max(axis=2) - arr.min(axis=2)

@register(DETECTORS)
class Edges:
    name = "edges"
    def measure(self, arr):
        g = arr.mean(axis=2, dtype=np.float64)
        gx = np.abs(np.diff(g, axis=1, prepend=g[:, :1]))
        gy = np.abs(np.diff(g, axis=0, prepend=g[:1]))
        e = gx + gy
        return e / max(float(e.max()), 1e-6)
