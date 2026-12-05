# gigglebitch/presets.py
from pathlib import Path
from gigglebitch.dsl import compile_dsl

PRESETS = {
"vhs_ghost": """
layer channel_shift amount 0.01..0.05 fade screen 0.8
layer scanline bands 8..24 fade normal
layer block_displace blocks 3..6 fade hard_light 0.35
""",
"concrete_psalm": """
layer pixel_sort axis col thresh 60..140 fade normal
layer ascii palette brutal detector edges cell 10..16 fade multiply 0.9
layer channel_shift amount 0.005..0.015 fade screen 0.6
""",
"wet_socks": """
layer scanline bands 15..30 fade difference 0.5
layer ascii palette wet_socks detector darkness cell 12 fade normal
layer jpeg_corrupt hits 4..10 fade overlay 0.7
""",
"baroque_machine": """
layer block_displace blocks 6..14 fade difference 0.4
layer pixel_sort axis row fade overlay 0.6
layer ascii palette baroque detector saturation cell 8 fade normal
""",
"matrix_funeral": """
layer ascii palette matrix detector lightness cell 10 color false fade normal
layer channel_shift amount 0.02..0.06 fade screen 0.9
""",
"petri_elegy": """
layer automata iterations 4..12 thresh 0.4..0.6 fade difference 0.5
layer moire amp 0.2..0.4 fade overlay 0.6
layer ghost_ascii palette dense detector edges cell 10 dim 0.4 fade normal
""",
"feedback_chapel": """
layer sine_warp amp 0.01..0.03 fade normal
layer feedback gens 2..4 decay 0.5..0.7 fade screen 0.8
layer dither levels 3..5 fade overlay 0.4
""",
"riso_misprint": """
layer chroma_drift buckets 4..8 drift 0.3..0.6 fade normal
layer channel_smear window 20..60 mode max fade screen 0.7
layer bit_plane plane 3..6 fade overlay 0.25
""",
}

def load_preset_dir(folder=None):
    if folder is None:
        folder = Path(__file__).parent / "presets"
    else:
        folder = Path(folder)
    if not folder.exists():
        return {}
    return {f.stem: f.read_text(encoding="utf-8") for f in folder.glob("*.glitch")}

def get_preset(name, seed, folder=None):
    text = PRESETS.get(name)
    if text is None:
        ext_presets = load_preset_dir(folder)
        text = ext_presets.get(name)
    if text is None:
        raise KeyError(f"no preset named {name!r}")
    return compile_dsl(text, seed)

