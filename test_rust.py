"""verify the gigglebitch rust engine core (pyo3) behind the
GIGGLE_RUST_CORE flag.

checks (in-process, no server — the api-level checks live in
test_api.py, which runs against a server):
  - boundary: the compiled extension imports; effect_names /
    blend_names agree with the python registry (29 effects, 20
    blends); the flag reads GIGGLE_RUST_CORE=1 at call time
  - blends: every blend, rendered through rust as
    `layer invert blend <name> 50%`, is byte-identical to the
    python render of the same stack — invert is engine-identical,
    so this tests the rust blend path alone (the 41 known-answer
    vectors live in test_blends.py for python and in blend.rs for
    rust)
  - determinism within rust: same seed twice gives identical bytes
    in-process, and identical bytes in a separate process (the
    cross-process check is also the cpu-independence check — rust
    has no numpy simd dispatch to differ across hosts; there is no
    NPY_DISABLE_CPU_FEATURES analogue to set)
  - all 77 shipped presets render through rust at 1200px and are
    deterministic in-process
  - per-effect invariants through rust: double-invert == python
    double-invert; automata flips ≈ density; voronoi renders and
    differs from its input; channel_shift amount 0 renders (the
    zero-width uniform draw used to panic — rng.rs guard)
  - parity effects: all 8 render through rust; the python path
    raises a clean rust-only error for them
  - subs: the cel-shading sub renders through rust and is
    deterministic; the flat cel stack renders too
  - registry conformance: EFFECTS == primitives.json effects (29),
    every registry effect renders one layer through rust

the rust core is NOT hash-compatible with python by design
(no-compat rule, oz Dec 5, 2026) — nothing here compares a rust
hash to a python hash, except the blend check above, where the
effect (invert) is engine-identical by construction.

usage:  .venv/bin/python test_rust.py
requires the extension built: `maturin develop --release` from
rust/gigglebitch-core (the test fails loudly if it is missing).
exit 0 on all pass, 1 on any failure.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

if os.environ.get("PYTHONHASHSEED") != "0":
    os.environ["PYTHONHASHSEED"] = "0"
    os.execve(sys.executable, [sys.executable, *sys.argv], os.environ)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np
from PIL import Image

from gigglebitch._rust import (
    run_pipeline,
    rust_core_available,
    rust_core_enabled,
)
from gigglebitch.blend import BLENDS
from gigglebitch.core import EFFECTS
from gigglebitch.dsl import compile_dsl
from gigglebitch.presets import PRESETS, load_preset_dir

FAILURES = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def _sha(img):
    return hashlib.sha256(img.tobytes()).hexdigest()


def _tower(w=1200, h=800):
    img = Image.open(HERE / "assets" / "demo-tower.webp").convert("RGB")
    return img.resize((w, h)) if (w, h) != img.size else img


def _render_rust(dsl, img, seed=343):
    os.environ["GIGGLE_RUST_CORE"] = "1"
    p = compile_dsl(dsl, seed)
    return run_pipeline(p, img)


def _render_python(dsl, img, seed=343):
    os.environ["GIGGLE_RUST_CORE"] = "0"
    p = compile_dsl(dsl, seed)
    return run_pipeline(p, img)


def _subprocess_hash(dsl, w=1200, h=800, seed=343):
    """render `dsl` in a fresh process through the rust flag and
    return its sha256. the snippet re-imports the shim, so this
    exercises the real boundary, not an in-process cache."""
    code = (
        "import os; os.environ['GIGGLE_RUST_CORE']='1'\n"
        "import hashlib\n"
        "from PIL import Image\n"
        "from gigglebitch.dsl import compile_dsl\n"
        "from gigglebitch._rust import run_pipeline\n"
        f"img = Image.open({str(HERE / 'assets' / 'demo-tower.webp')!r}).convert('RGB').resize(({w}, {h}))\n"
        f"p = compile_dsl({dsl!r}, {seed})\n"
        "print(hashlib.sha256(run_pipeline(p, img).tobytes()).hexdigest())\n"
    )
    env = dict(os.environ, PYTHONHASHSEED="0", GIGGLE_RUST_CORE="1")
    r = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        env=env, cwd=str(HERE), timeout=120,
    )
    if r.returncode != 0:
        return None, r.stderr[-500:]
    return r.stdout.strip(), ""


def main():
    img = _tower()
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))

    # ---- boundary ----
    check("extension importable", rust_core_available())
    if not rust_core_available():
        print("rust extension not built — run `maturin develop --release` "
              "from rust/gigglebitch-core, then re-run this test")
        return 1
    import gigglebitch_core as core

    check("flag off by default", not rust_core_enabled() or os.environ.get("GIGGLE_RUST_CORE") == "1")
    os.environ["GIGGLE_RUST_CORE"] = "1"
    check("flag on with GIGGLE_RUST_CORE=1", rust_core_enabled())
    check("rust effect_names == python EFFECTS (29)",
          set(core.effect_names()) == set(EFFECTS) and len(EFFECTS) == 29,
          f"rust {len(core.effect_names())}, python {len(EFFECTS)}")
    check("rust blend_names == python BLENDS (20)",
          set(core.blend_names()) == set(BLENDS) and len(BLENDS) == 20,
          f"rust {len(core.blend_names())}, python {len(BLENDS)}")
    check("registry effects == engine effects (29)",
          {e["name"] for e in reg["effects"]} == set(EFFECTS),
          f"missing {set(EFFECTS) - {e['name'] for e in reg['effects']}}")

    # ---- blends, through the boundary ----
    # invert is engine-identical, so rust-vs-python here tests the
    # rust blend path alone.
    bad_blends = []
    for name in sorted(BLENDS):
        dsl = f"layer invert blend {name} 50%"
        try:
            r = _render_rust(dsl, img)
            p = _render_python(dsl, img)
            if r.tobytes() != p.tobytes():
                bad_blends.append(name)
        except Exception as e:  # noqa: BLE001
            bad_blends.append(f"{name} ({e})")
    check("all 20 blends byte-identical rust vs python (invert, 50%)",
          not bad_blends, ", ".join(bad_blends))

    # ---- determinism ----
    cel = ("layer edges mode sobel\n"
           "layer invert blend screen 50%\n"
           "layer blur mode gaussian radius 8")
    a = _render_rust(cel, img)
    b = _render_rust(cel, img)
    check("cel stack deterministic in-process", a.tobytes() == b.tobytes())
    h1 = _sha(a)
    h2, err = _subprocess_hash(cel)
    check("cel stack deterministic across processes", h1 == h2, err or f"{h1} vs {h2}")
    h3, err = _subprocess_hash("layer channel_shift amount 0.02\nlayer ascii palette dense cell 10")
    h3b = _sha(_render_rust("layer channel_shift amount 0.02\nlayer ascii palette dense cell 10", img))
    check("ascii stack deterministic across processes", h3 == h3b, err or f"{h3} vs {h3b}")

    # ---- all 77 presets render through rust, deterministic ----
    presets = dict(load_preset_dir(HERE / "data" / "presets"))
    presets.update(PRESETS)
    check("77 shipped presets found", len(presets) == 77, f"got {len(presets)}")
    failed = []
    for name in sorted(presets):
        try:
            r1 = _render_rust(presets[name], img)
            r2 = _render_rust(presets[name], img)
            if r1.tobytes() != r2.tobytes():
                failed.append(f"{name} (nondeterministic)")
        except Exception as e:  # noqa: BLE001
            failed.append(f"{name} ({type(e).__name__}: {e})")
    check("all 77 presets render through rust, deterministic",
          not failed, "; ".join(failed[:5]))

    # ---- per-effect invariants ----
    p = compile_dsl("layer invert\nlayer invert", 343)
    os.environ["GIGGLE_RUST_CORE"] = "1"
    rr = run_pipeline(p, img)
    os.environ["GIGGLE_RUST_CORE"] = "0"
    pp = run_pipeline(p, img)
    check("double invert rust == python", rr.tobytes() == pp.tobytes())

    # automata flips ≈ density: mid-grey field, thresh 0.5,
    # density 0.5, one iteration — the flipped fraction lands
    # near the GoL survival rate, far from 0 and far from 1.
    grey = Image.new("RGB", (120, 120), (128, 128, 128))
    r = _render_rust("layer automata iterations 1 thresh 0.5 density 0.5 mode erode", grey)
    arr = np.asarray(r, dtype=np.float64)
    changed = float((np.abs(arr - 128) > 1).mean())
    check("automata flips a plausible fraction at density 0.5",
          0.05 < changed < 0.95, f"changed fraction {changed:.3f}")

    # voronoi renders and changes the image.
    r = _render_rust("layer voronoi_shatter cells 6 max_shift 0.05", img)
    check("voronoi renders and differs from input",
          r.tobytes() != img.tobytes())

    # zero-width uniform draw (channel_shift amount 0) must not panic.
    try:
        _render_rust("layer channel_shift amount 0", img)
        check("channel_shift amount 0 renders (no empty-range panic)", True)
    except Exception as e:  # noqa: BLE001
        check("channel_shift amount 0 renders (no empty-range panic)", False, str(e))

    # ---- parity effects ----
    parity = [
        "layer grayscale",
        "layer pixelate size 8",
        "layer rotate turns 1",
        "layer mirror axis horizontal",
        "layer lcd copies 3 offset 0.02",
        "layer polygon segments 6",
        "layer noise amount 0.2",
        "layer scan band 48 length 120 angle 0",
    ]
    failed = []
    for dsl in parity:
        try:
            _render_rust(dsl, img)
        except Exception as e:  # noqa: BLE001
            failed.append(f"{dsl} ({e})")
    check("all 8 parity effects render through rust", not failed, "; ".join(failed))
    os.environ["GIGGLE_RUST_CORE"] = "0"
    try:
        p = compile_dsl("layer grayscale", 343)
        run_pipeline(p, img)
        check("python path raises cleanly for a parity effect", False, "no error raised")
    except RuntimeError as e:
        check("python path raises cleanly for a parity effect",
              "rust core only" in str(e), str(e)[:120])

    # ---- subs ----
    blk = ("sub celshade(edge: 30%) {\n"
           "  layer edges mode sobel threshold $edge\n"
           "  layer invert\n"
           "  layer blur mode gaussian radius 8\n"
           "}\n"
           "celshade blend soft_light 60%")
    a = _render_rust(blk, img)
    b = _render_rust(blk, img)
    check("cel-shading sub renders through rust, deterministic",
          a.size == (1200, 800) and a.tobytes() == b.tobytes())

    # ---- registry conformance: one layer per effect through rust ----
    failed = []
    for e in reg["effects"]:
        name = e["name"]
        # minimal DSL per effect: defaults, with a required param
        # filled where the registry gives no default-free path.
        minimal = {
            "channel_shift": "layer channel_shift",
            "scanline": "layer scanline",
            "jpeg_corrupt": "layer jpeg_corrupt",
            "ascii": "layer ascii",
            "ghost_ascii": "layer ghost_ascii",
            "pixel_sort": "layer pixel_sort",
            "block_displace": "layer block_displace",
            "channel_smear": "layer channel_smear",
            "dither": "layer dither",
            "feedback": "layer feedback",
            "sine_warp": "layer sine_warp",
            "moire": "layer moire",
            "voronoi_shatter": "layer voronoi_shatter",
            "automata": "layer automata",
            "chroma_drift": "layer chroma_drift",
            "bit_plane": "layer bit_plane",
            "hist_kidnap": "layer hist_kidnap",
            "row_echo": "layer row_echo",
            "blur": "layer blur",
            "edges": "layer edges",
            "invert": "layer invert",
            "grayscale": "layer grayscale",
            "pixelate": "layer pixelate",
            "rotate": "layer rotate",
            "mirror": "layer mirror",
            "lcd": "layer lcd",
            "polygon": "layer polygon",
            "noise": "layer noise",
            "scan": "layer scan",
        }.get(name)
        if minimal is None:
            failed.append(f"{name} (no minimal DSL)")
            continue
        try:
            _render_rust(minimal, img)
        except Exception as ex:  # noqa: BLE001
            failed.append(f"{name} ({ex})")
    check("every registry effect renders one layer through rust",
          not failed, "; ".join(failed[:5]))

    print(f"\n{len(FAILURES)} failures" if FAILURES else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
