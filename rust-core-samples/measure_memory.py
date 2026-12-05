"""peak-RSS comparison: python engine vs rust core, demo tower.

method (same as the Dec 5 memory build): each render runs in a
fresh child process; the parent reads ru_maxrss
(RUSAGE_CHILDREN) after it exits, so the number is the whole
interpreter + render peak, not a single allocation. run one
preset at a time — back-to-back renders in one process would
hide the per-render peak behind the allocator's high-water mark.

usage: .venv/bin/python rust-core-samples/measure_memory.py
"""
import os
import resource
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent

PRESETS = ["the_bureaucrat_of_broken_glass", "vhs_ghost", "wet_socks"]
SIZES = [(1200, 800), (1920, 1280)]


def _render_child(preset, w, h, rust):
    """spawn one render in a child process and return its peak
    RSS in MB. RUSAGE_CHILDREN is the max over all waited-for
    children of THIS process, so the caller must be a fresh
    process per measurement (see _worker) — otherwise an earlier
    heavier child would mask a later lighter one."""
    code = (
        "import os\n"
        f"os.environ['GIGGLE_RUST_CORE'] = '{'1' if rust else '0'}'\n"
        "from PIL import Image\n"
        "from gigglebitch.dsl import compile_dsl\n"
        "from gigglebitch.presets import load_preset_dir, PRESETS\n"
        f"img = Image.open({str(HERE / 'assets' / 'demo-tower.webp')!r}).convert('RGB').resize(({w}, {h}))\n"
        f"presets = dict(load_preset_dir({str(HERE / 'data' / 'presets')!r})); presets.update(PRESETS)\n"
        f"p = compile_dsl(presets[{preset!r}], 343)\n"
        "from gigglebitch._rust import run_pipeline\n"
        "run_pipeline(p, img)\n"
    )
    env = dict(os.environ, PYTHONHASHSEED="0")
    r = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        env=env, cwd=str(HERE), timeout=300,
    )
    if r.returncode != 0:
        return None, r.stderr[-300:]
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024.0, ""


def _worker(preset, w, h, rust):
    """one measurement in a fresh process (so RUSAGE_CHILDREN
    holds exactly one child — the render). prints the MB peak."""
    mb, err = _render_child(preset, w, h, rust)
    if mb is None:
        print(f"FAILED {err}", file=sys.stderr)
        sys.exit(1)
    print(f"{mb:.1f}")


def measure(preset, w, h, rust):
    """run _worker in a fresh process so its RUSAGE_CHILDREN is
    exactly the one render child."""
    r = subprocess.run(
        [sys.executable, __file__, "--worker", preset, str(w), str(h),
         "1" if rust else "0"],
        capture_output=True, text=True, cwd=str(HERE), timeout=300,
    )
    if r.returncode != 0:
        return None, (r.stderr or r.stdout)[-300:]
    return float(r.stdout.strip()), ""


def main():
    print(f"{'preset':38s} {'size':11s} {'python MB':>10s} {'rust MB':>9s} {'change':>8s}")
    for preset in PRESETS:
        for w, h in SIZES:
            py, err_py = measure(preset, w, h, rust=False)
            rs, err_rs = measure(preset, w, h, rust=True)
            if py is None or rs is None:
                print(f"{preset:38s} {w}x{h:<6d} FAILED py={err_py} rs={err_rs}")
                continue
            chg = (rs - py) / py * 100
            print(f"{preset:38s} {w}x{h:<6d} {py:10.1f} {rs:9.1f} {chg:+7.1f}%")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        _worker(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5] == "1")
    else:
        main()
