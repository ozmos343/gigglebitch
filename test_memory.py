"""verify the Dec 5, 2026 memory build for gigglebitch: float32
throughout, lazy history, the feedback previous-state fix, the
automata default 0.05, and the /health auth reporting (the health
behaviour checks live in test_api.py, which runs against a server).

checks (in-process, no server):
  - float32: every effect's apply() on a float32 input returns
    float32, every blend's apply() and __call__ on float32 inputs
    return float32, and no "dtype=float" / "astype(float)" literal
    survives anywhere in the engine (comments excepted)
  - lazy history: a pipeline with no history-using effect keeps no
    history at all (needs_history False, a probe effect sees []);
    a pipeline with one keeps exactly two entries — the current
    state and the one before it — and a probe sees both
  - feedback: with two marker layers before it, feedback's ghost
    source is the state before the previous layer (history[-2]),
    not its own input; on the first step it falls back to its input
  - automata: the engine default density is 0.05, the registry
    default agrees, and every registry default agrees with the
    engine constructor default for the same parameter
  - simd determinism: renders are identical whether numpy dispatches
    AVX512 kernels or not (stable sorts + float64 sort keys/means —
    quicksort tie order and float32 reductions differ across SIMD
    paths, and a VM host move on Dec 5, 2026 changed 28/77 renders)

usage:  PYTHONHASHSEED=0 .venv/bin/python test_memory.py
exit 0 on all pass, 1 on any failure.
"""

import inspect
import json
import os
import random
import re
import sys
from pathlib import Path

if os.environ.get("PYTHONHASHSEED") != "0":
    os.environ["PYTHONHASHSEED"] = "0"
    os.execve(sys.executable, [sys.executable, *sys.argv], os.environ)

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gigglebitch.blend import BLENDS  # noqa: E402
from gigglebitch.core import Effect, Pipeline  # noqa: E402
from gigglebitch.filters.glitch import CellularErosion, FeedbackDecay  # noqa: E402
from gigglebitch.dsl import compile_dsl  # noqa: E402
from gigglebitch.core import EFFECTS  # noqa: E402
from gigglebitch.blend import Normal  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


class Solid(Effect):
    """test-only effect: replaces the image with a constant value."""
    name = "solid_test"

    def __init__(self, value=0.5):
        self.value = value

    def apply(self, arr, rng, history=None):
        return np.full_like(arr, self.value)


class Probe(Effect):
    """test-only effect: records the history it is handed."""
    name = "probe_test"
    uses_history = False

    def __init__(self):
        self.seen = None

    def apply(self, arr, rng, history=None):
        self.seen = list(history) if history is not None else None
        return arr


class ProbeHist(Effect):
    """test-only effect: records history, and counts as history-using
    so the pipeline keeps history for the stack it is in."""
    name = "probe_hist_test"
    uses_history = True

    def __init__(self):
        self.seen = None

    def apply(self, arr, rng, history=None):
        self.seen = list(history) if history is not None else None
        return arr


def main():
    rng = random.Random(343)
    img = np.random.default_rng(343).random((48, 64, 3)).astype(np.float32)

    # ---- float32: every effect returns float32 ----
    bad_dtype = []
    for name, cls in sorted(EFFECTS.items()):
        if name in ("solid_test", "probe_test", "probe_hist_test"):
            continue
        try:
            fx = cls()
        except TypeError:
            continue
        try:
            out = fx.apply(img.copy(), random.Random(343),
                           history=[img.copy(), img.copy()])
        except Exception as e:  # noqa: BLE001 - collecting names
            # the glitché-parity effects are rust-only by design
            # (Dec 5, 2026): their python stubs raise a clean
            # rust-only error instead of rendering. they are not
            # python-engine effects, so the float32 check does not
            # apply to them — the rust side has its own dtype
            # coverage in cargo test.
            if "rust core only" in str(e):
                continue
            bad_dtype.append(f"{name}: raised {e}")
            continue
        if not isinstance(out, np.ndarray) or out.dtype != np.float32:
            bad_dtype.append(f"{name}: dtype {getattr(out, 'dtype', type(out))}")
    check("float32: every effect returns float32", not bad_dtype, str(bad_dtype))

    # ---- float32: every blend returns float32 ----
    b = np.full((8, 8, 3), 0.3, dtype=np.float32)
    s = np.full((8, 8, 3), 0.8, dtype=np.float32)
    bad_blend = []
    for name, cls in sorted(BLENDS.items()):
        try:
            a = cls().apply(b, s)
            c = cls()(b, s)
        except Exception as e:  # noqa: BLE001
            bad_blend.append(f"{name}: raised {e}")
            continue
        if a.dtype != np.float32:
            bad_blend.append(f"{name}: apply dtype {a.dtype}")
        if c.dtype != np.float32:
            bad_blend.append(f"{name}: __call__ dtype {c.dtype}")
    check("float32: every blend returns float32", not bad_blend, str(bad_blend))

    # ---- float32: no float64 literal survives in the engine ----
    leftovers = []
    for path in sorted((HERE / "gigglebitch").rglob("*.py")):
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if "dtype=float" in code or "astype(float)" in code:
                leftovers.append(f"{path.relative_to(HERE)}:{i}: {line.strip()}")
    check("float32: no dtype=float / astype(float) in the engine",
          not leftovers, str(leftovers))

    # ---- lazy history: no history-using effect -> no history ----
    probe = Probe()
    pipe = Pipeline([("fx", Solid(0.2), Normal()), ("fx", Solid(0.8), Normal()),
                     ("fx", probe, Normal())], seed=343)
    check("lazy history: needs_history False with no history-using effect",
          pipe.needs_history is False, "")
    start = np.full((48, 64, 3), 0.5, dtype=np.float32)
    from PIL import Image  # noqa: E402
    pipe.run(Image.fromarray((start * 255).astype(np.uint8)))
    check("lazy history: probe sees an empty history",
          probe.seen == [], str(probe.seen))

    # ---- lazy history: one history-using effect -> two entries ----
    probe_h = ProbeHist()
    pipe = Pipeline([("fx", Solid(0.2), Normal()), ("fx", Solid(0.8), Normal()),
                     ("fx", probe_h, Normal())], seed=343)
    check("lazy history: needs_history True with a history-using effect",
          pipe.needs_history is True, "")
    pipe.run(Image.fromarray((start * 255).astype(np.uint8)))
    seen = probe_h.seen or []
    ok = (len(seen) == 2 and abs(float(seen[-2].mean()) - 0.2) < 1e-6
          and abs(float(seen[-1].mean()) - 0.8) < 1e-6)
    check("lazy history: probe sees [previous, current], nothing older",
          ok, f"len {len(seen)} means {[float(x.mean()) for x in seen]}")

    # ---- history depth: default 2, smaller clamps to 2 ----
    check("history depth: Pipeline default is 2",
          Pipeline([], seed=343).history_depth == 2, "")
    check("history depth: 1 clamps to 2 (feedback needs one previous state)",
          Pipeline([], seed=343, history_depth=1).history_depth == 2, "")
    check("history depth: larger depths are honoured",
          Pipeline([], seed=343, history_depth=3).history_depth == 3, "")
    check("history depth: compile_dsl default is 2",
          compile_dsl("layer scanline bands 12 fade normal\n", 343).history_depth == 2, "")

    # ---- feedback: ghost source is the previous state ----
    # solid 0.2, then solid 0.8, then feedback with shift 0, one
    # generation, decay 1: output = 0.5 * 0.8 + 0.5 * src. the fix
    # makes src the 0.2 image (mean 0.5); the old self-ghost made
    # src the 0.8 input (mean 0.8). tolerance is half a uint8 step:
    # the pipeline output is uint8, so 0.5 reads back as 127/255.
    from PIL import Image
    fb = FeedbackDecay(gens=1, decay=1.0, shift=0)
    pipe = Pipeline([("fx", Solid(0.2), Normal()), ("fx", Solid(0.8), Normal()),
                     ("fx", fb, Normal())], seed=343)
    out = pipe.run(Image.fromarray((start * 255).astype(np.uint8)))
    mean = float(np.asarray(out, dtype=np.float32).mean() / 255)
    check("feedback: ghost source is the previous state (mean ~0.5, not ~0.8)",
          abs(mean - 0.5) < 0.005, f"mean {mean:.4f}")

    # ---- feedback: first step falls back to its own input ----
    fb0 = FeedbackDecay(gens=1, decay=1.0, shift=0)
    pipe = Pipeline([("fx", fb0, Normal())], seed=343)
    img08 = Image.fromarray((np.full((48, 64, 3), 0.8, dtype=np.float32) * 255).astype(np.uint8))
    out = pipe.run(img08)
    mean = float(np.asarray(out, dtype=np.float32).mean() / 255)
    check("feedback: first step falls back to its input (mean ~0.8)",
          abs(mean - 0.8) < 0.005, f"mean {mean:.4f}")

    # ---- automata default 0.05: engine + registry agree ----
    check("automata: engine default density is 0.05",
          CellularErosion().density == 0.05, str(CellularErosion().density))
    reg = json.loads((HERE / "primitives.json").read_text(encoding="utf-8"))
    reg_auto = next(fx for fx in reg["effects"] if fx["name"] == "automata")
    reg_density = next(p for p in reg_auto["params"] if p["name"] == "density")
    check("automata: registry default density is 0.05",
          reg_density.get("default") == 0.05, str(reg_density.get("default")))
    check("automata: default density renders like explicit density 0.05",
          _default_matches_explicit(), "")

    # ---- SIMD-dispatch determinism: renders must not depend on
    # which numpy SIMD kernels the host CPU exposes. Dec 5, 2026
    # the VM moved to a host with AVX512 and 28/77 renders changed:
    # numpy's quicksort orders tied luminance values differently
    # under AVX512 vs AVX2, and float32 means differ in the last
    # ulp. the fixes are stable sorts + float64 sort keys/means.
    # a second host move the same day (AVX512 host -> AVX2-only
    # host) drifted one more preset by 6 pixels: np.convolve's
    # float32 kernel is vectorized per dispatch, so channel_smear
    # mean mode now uses a float64 prefix-sum sliding mean instead
    # (see _sliding_mean_same_2d in filters/glitch.py).
    # this check renders four sensitive presets in-process, then
    # in a subprocess with AVX512 disabled, and requires identical
    # hashes — if the engine is dispatch-dependent, this fails.
    check("simd: renders identical with AVX512 on and off",
          _simd_stable(), "")

    # ---- defaults: registry agrees with engine constructors ----
    # compared only where both sides state a value: the registry
    # also documents EFFECTIVE defaults as prose ("random 80-180 if
    # omitted") and palette_mode's effective fallback "ramp", while
    # the engine default for those is None (meaning "roll at render
    # time" / "defer to the palette's saved default, else ramp").
    # those are intentional divergences in form, not value — they
    # are listed, not failed.
    mismatches, registry_only, skipped_prose = [], [], []
    for fx in reg["effects"]:
        cls = EFFECTS.get(fx["name"])
        if cls is None:
            continue
        try:
            sig = inspect.signature(cls.__init__).parameters
        except (TypeError, ValueError):
            continue
        for p in fx.get("params", []):
            if "default" not in p or p["name"] not in sig:
                if p["name"] not in sig:
                    registry_only.append((fx["name"], p["name"]))
                continue
            eng = sig[p["name"]].default
            got = p["default"]
            if isinstance(got, str) and not isinstance(eng, str):
                skipped_prose.append((fx["name"], p["name"], got))
                continue
            if isinstance(got, float) and isinstance(eng, (int, float)):
                ok = abs(float(got) - float(eng)) < 1e-9
            else:
                ok = got == eng
            if not ok:
                mismatches.append((fx["name"], p["name"], got, eng))
    check("registry: defaults agree with engine constructors",
          not mismatches, str(mismatches))
    if registry_only:
        print(f"    note  registry-only params (no engine default to compare): {registry_only}")
    if skipped_prose:
        print(f"    note  prose defaults skipped (engine default is None): {skipped_prose}")


def _simd_stable():
    """render four dispatch-sensitive presets in-process, then in a
    subprocess with AVX512 disabled (NPY_DISABLE_CPU_FEATURES), and
    require byte-identical hashes. the presets cover the four
    mechanisms that differed across dispatch: pixel_sort (argsort
    ties), hist_kidnap (argsort ties + float32 mean), ascii (detector
    mean), channel_smear mean mode (np.convolve's float32 kernel is
    vectorized differently per dispatch — replaced Dec 5, 2026 by
    a float64 prefix-sum sliding mean; six_psalms drifted by 6
    pixels on a host move before the fix). returns True when all
    four match."""
    import hashlib
    import io
    import subprocess
    import tempfile
    from PIL import Image
    from gigglebitch.presets import PRESETS
    names = ["concrete_psalm", "the_bureaucrat_of_broken_glass", "mildew_sonata",
             "six_psalms_for_broken_halftone"]
    src = Image.open(HERE.parent / "vercel-apps" / "gigglebitch" / "assets" / "demo-tower.webp").convert("RGB")
    src.thumbnail((1200, 800))

    def _png(t):
        out = compile_dsl(t, 343).run(src.copy())
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()

    local = {}
    for name in names:
        text = PRESETS.get(name)
        if text is None:
            text = (HERE / "data" / "presets" / f"{name}.glitch").read_text()
        local[name] = hashlib.sha256(_png(text)).hexdigest()
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["NPY_DISABLE_CPU_FEATURES"] = "AVX512F AVX512CD AVX512_SKX AVX512_CLX AVX512_CNL AVX512_ICL"
    with tempfile.TemporaryDirectory() as td:
        out_path = str(Path(td) / "hashes.json")
        r = subprocess.run(
            [sys.executable, str(HERE / "capture_baseline.py"), "1200", "800", out_path, ",".join(names)],
            cwd=str(HERE), env=env, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(f"    simd subprocess failed: {r.stderr[-500:]}")
            return False
        other = json.loads(Path(out_path).read_text())
    diff = [n for n in names if other.get(n, {}).get("sha256") != local[n]]
    if diff:
        print(f"    simd differs for: {diff}")
        return False
    return True


def _default_matches_explicit():
    """petri_elegy relies on the automata default; render it and the
    same text with an explicit density 0.05 — the two must be
    byte-identical, proving the default is what the engine uses."""
    import io
    from PIL import Image
    from gigglebitch.presets import PRESETS
    src = Image.open(HERE.parent / "vercel-apps" / "gigglebitch" / "assets" / "demo-tower.webp").convert("RGB")
    src.thumbnail((480, 320))
    text = PRESETS["petri_elegy"]
    explicit = text.replace("layer automata iterations 4..12 thresh 0.4..0.6",
                            "layer automata iterations 4..12 thresh 0.4..0.6 density 0.05")
    if explicit == text:
        return False
    def _png(t):
        out = compile_dsl(t, 343).run(src.copy())
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()
    return _png(text) == _png(explicit)


if __name__ == "__main__":
    main()
    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all checks passed")
