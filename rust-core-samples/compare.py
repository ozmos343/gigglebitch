"""one-off triage: render every shipped preset through the python
engine and the rust core at 1200px, rank by similarity.

metrics are TRIAGE ONLY, never a gate (design §6): PSNR, and a
uniform-window SSIM (11x11 box, per channel, averaged) — close
to skimage's SSIM in ranking, not identical in value, because
scikit-image is not installed here and the gaussian window is
approximated by a box. identical renders score PSNR inf / SSIM 1.

usage: .venv/bin/python rust-core-samples/compare.py [--save-pairs DIR]
writes rust-core-samples/triage.md (ranked table) and, with
--save-pairs, side-by-side PNGs for the worst N presets.
"""
import hashlib
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTHONHASHSEED", "0")

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import numpy as np
from PIL import Image

from gigglebitch.dsl import compile_dsl
from gigglebitch.presets import PRESETS, load_preset_dir

SAMPLES = HERE / "rust-core-samples"


def psnr(a, b):
    mse = float(((a - b) ** 2).mean())
    if mse == 0:
        return float("inf")
    return 10 * math.log10(255.0 ** 2 / mse)


def _box_mean(x, k=11):
    """uniform-window mean via cumulative sums (edge-replicated)."""
    pad = k // 2
    xp = np.pad(x, ((pad, pad), (pad, pad)), mode="edge")
    c = np.cumsum(np.cumsum(xp, axis=0), axis=1)
    c = np.pad(c, ((1, 0), (1, 0)))
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return s / (k * k)


def ssim(a, b):
    """uniform-window SSIM, per channel, averaged. a, b are
    float64 HxWx3 in [0, 255]."""
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    out = []
    for ch in range(3):
        x, y = a[..., ch], b[..., ch]
        mx, my = _box_mean(x), _box_mean(y)
        vx = _box_mean(x * x) - mx * mx
        vy = _box_mean(y * y) - my * my
        cxy = _box_mean(x * y) - mx * my
        num = (2 * mx * my + c1) * (2 * cxy + c2)
        den = (mx * mx + my * my + c1) * (vx + vy + c2)
        out.append(float((num / den).mean()))
    return sum(out) / 3


def render(dsl, img, rust):
    os.environ["GIGGLE_RUST_CORE"] = "1" if rust else "0"
    from gigglebitch._rust import run_pipeline

    return run_pipeline(compile_dsl(dsl, 343), img)


def main():
    img = Image.open(HERE / "assets" / "demo-tower.webp").convert("RGB").resize((1200, 800))
    presets = dict(load_preset_dir(HERE / "data" / "presets"))
    presets.update(PRESETS)
    rows = []
    for name in sorted(presets):
        dsl = presets[name]
        py = render(dsl, img, rust=False)
        rs = render(dsl, img, rust=True)
        a = np.asarray(py, dtype=np.float64)
        b = np.asarray(rs, dtype=np.float64)
        p = psnr(a, b)
        s = ssim(a, b)
        same = py.tobytes() == rs.tobytes()
        rows.append((name, p, s, same, hashlib.sha256(rs.tobytes()).hexdigest()[:12]))
        print(f"{name:45s} psnr={'inf' if p == float('inf') else f'{p:5.1f}'} ssim={s:.3f} {'SAME' if same else ''}")
    rows.sort(key=lambda r: (r[2], r[1]))
    lines = [
        "# rust vs python triage — all 77 shipped presets, 1200px, seed 343",
        "",
        "psnr/ssim are triage ranking only, never a gate (design §6).",
        "ssim is a uniform-window (11x11 box) approximation, per channel,",
        "averaged — close to skimage in ranking, not identical in value.",
        "identical renders score psnr inf / ssim 1.000.",
        "",
        "| preset | psnr | ssim | identical |",
        "|---|---|---|---|",
    ]
    for name, p, s, same, _ in rows:
        ps = "inf" if p == float("inf") else f"{p:.1f}"
        lines.append(f"| {name} | {ps} | {s:.3f} | {'yes' if same else 'no'} |")
    identical = sum(1 for r in rows if r[3])
    lines += [
        "",
        f"{identical}/77 byte-identical. worst ssim {rows[0][2]:.3f} ({rows[0][0]}), "
        f"best non-identical ssim {max(r[2] for r in rows if not r[3]):.3f}.",
    ]
    (SAMPLES / "triage.md").write_text("\n".join(lines) + "\n")
    print(f"\nwrote {SAMPLES / 'triage.md'} — {identical}/77 identical")
    if "--save-pairs" in sys.argv:
        d = SAMPLES / "pairs"
        d.mkdir(exist_ok=True)
        for name, _, _, _, _ in rows[:10]:
            render(presets[name], img, rust=False).save(d / f"{name}_py.png")
            render(presets[name], img, rust=True).save(d / f"{name}_rs.png")
        print(f"saved worst-10 pairs to {d}")


if __name__ == "__main__":
    main()
