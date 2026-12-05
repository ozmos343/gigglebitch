# gigglebitch/core.py
import random
import hashlib
import numpy as np
from PIL import Image
from gigglebitch.blend import BLENDS

EFFECTS = {}
DETECTORS = {}

def register(table):
    def deco(cls):
        table[cls.name] = cls
        return cls
    return deco

class Effect:
    name = "base"
    uses_history = False
    def apply(self, arr, rng, history=None):
        return arr

def fit_array(arr, shape):
    if arr.shape[:2] == shape:
        return arr
    im = Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8))
    return np.asarray(im.resize((shape[1], shape[0])), dtype=np.float32) / 255

class Pipeline:
    # the pipeline runs float32 throughout (Dec 5, 2026): a 1920px
    # frame is ~30 MB as float32, ~59 MB as float64, and the pipeline
    # holds several at once — float32 halves every array. every
    # render hash changes; the baseline was re-captured, not chased.
    #
    # history is lazy: it is only kept at all when the compiled stack
    # contains a history-using effect (today only feedback). it holds
    # at most two entries — the current state and the one before it —
    # because that is all feedback reads: history[-2] is the state
    # before the previous layer, history[-1] is the current input.
    # (a cap of 1 would make history[-2] unreachable and the feedback
    # fix impossible; "depth 1 of look-back" is two entries in the
    # list.) with no history-using effect, history stays empty and no
    # snapshot is ever taken.
    def __init__(self, steps, seed=0, history_depth=2):
        self.steps = steps
        self.seed = seed
        self.history_depth = max(2, history_depth)
        self.needs_history = any(fx.uses_history for fx, _ in steps)

    def run(self, img):
        acc = np.asarray(img.convert("RGB"), dtype=np.float32) / 255
        history = [acc] if self.needs_history else []
        for i, (fx, blend) in enumerate(self.steps):
            # Compute a stable seed for this step
            rng = random.Random(hash((self.seed, i, fx.name)) & 0xffffffff)
            new = fx.apply(acc, rng, history=history)
            new = fit_array(np.clip(new, 0, 1), acc.shape[:2])
            acc = blend(acc, new)
            if self.needs_history:
                history.append(acc)
                if len(history) > self.history_depth:
                    history.pop(0)
        return Image.fromarray((np.clip(acc, 0, 1) * 255).astype(np.uint8))

def seed_from(name, salt):
    return int(hashlib.sha256(f"{name}:{salt}".encode()).hexdigest()[:8], 16)
