# gigglebitch/__init__.py
from gigglebitch.core import Pipeline, EFFECTS, DETECTORS, register, seed_from
from gigglebitch.blend import BLENDS
import gigglebitch.detectors
import gigglebitch.filters.glitch
import gigglebitch.filters.ascii
import gigglebitch.filters.parity  # rust-only effect stubs (names + params, apply raises)
