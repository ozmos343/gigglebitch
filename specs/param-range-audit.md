# gigglebitch DSL parameter range audit

**status: APPLIED Dec 5, 2026** (oz: "range audit fine", Dec 4). all 24
recommended range changes are live in `primitives.json` + `gigglebitch/dsl.py`
(`PARAM_RANGES`, plain floats and `%` both checked against the same table),
and the docs (`DSL-CHEAT-SHEET.md`, `README.md`) carry the new ranges.
**date:** Dec 4, 2026 (proposal). **principle (oz):** if something accepts % values it needs to
accept 0–1, period. any effect with an arbitrary range gets reevaluated.

## what was applied, and the deviations

- **everything widened in one pass**, as proposed (24 ranges). re-verified
  after the change: all 77 shipped presets still parse and render (post-v2
  values); `test_api.py`, `test_dsl_v2.py`, `test_builder.py` all green.
- **open question 1 — resolved yes:** plain floats ARE checked against the
  same table now. a plain float outside its range is a clean 400 naming the
  param, same as `%`. `decay 90%` and `decay 0.9` now share a fate (both render).
- **voronoi cells cap kept at 20**, as proposed (the memory guard earns it).
- **ascii cell floor 4**, as proposed (admits the shipped cell=5).
- **pixel_sort thresh does NOT take %** — still open, undecided (percent-of-255
  question). no change made.
- **font_size added to the registry — deviation:** the audit proposed adding it
  at 6–64; it was in fact already in the registry at 4–64 by the time the
  apply ran, and 4–64 was kept (4px/5px fonts render fine; the audit's 6 was
  a guess, not a physical floor).
- **automata density — deviation in count, not in fix:** the audit said 10
  shipped presets use automata; the actual count is 23 (every file with a
  `layer automata` line). the fix itself is as oz decided: density is now a
  true flip probability (`grid ^= random < density`, the `* 0.1` is gone,
  default stays 0.5). measured against the v1 baseline (`test_v1_baseline.json`,
  seed 343): 54/77 presets byte-identical, 23 differ, all automata;
  `mildew_sonata` still matches because its automaton converges either way.
  the other 22 change look — deliberate, no legacy preservation, per oz.
- **% rule, unchanged:** `%` values are checked against the registry range
  after conversion; plain floats now are too.

## tl;dr

- 18 effects, 41 addressable parameters (37 in `primitives.json` + `font_size` on
  ascii/ghost_ascii, which exists in code but is missing from the registry), plus
  blend opacity. 27 of them carry a documented range.
- **13 of those 27 ranges are already violated by the 69 shipped presets.**
  the registry ranges are documentation, not enforcement — plain floats are never
  range-checked, only `%` values are. so the shipped presets prove the current
  ranges are too narrow, not that the presets are wrong.
- **recommend changing 24 ranges** (10 %-accepting params to 0–1, 14 more widened
  or corrected). 3 ranges are already correct and stay: `automata density` 0–1,
  `channel_smear channel` 0–2, blend opacity 0–1.
- **no shipped preset breaks** under any proposal here: every recommendation is a
  widening, and every shipped value falls inside the proposed new range (verified
  per param, §5). the one apparent narrowing — `moire freq` — is not narrowed;
  see §3.
- the two genuine performance guards are `ascii`/`ghost_ascii cell` (per-glyph
  Python loop, cost ∝ 1/cell²) and `voronoi_shatter cells` (an h×w×cells float64
  distance array — 60 cells at 1920×1280 is ~1.2 GB). every other int cap is
  arbitrary; the benchmarks in §4 show flat cost.
- the biggest single correction is not a range at all: `bit_plane plane` is
  documented 1–6, but an 8-bit image has planes 0–7, and shipped presets already
  use 7. the current range excludes both extremes of a physically exact range.
- **the inconsistency to resolve:** `%` is range-checked, plain floats are not,
  so `decay=90%` is a 400 while `decay=0.9` renders. once the ranges are honest,
  plain floats can be checked against the same ranges without breaking a single
  shipped preset — recommend doing that (§6, open question 1).

## method

read `gigglebitch/dsl.py` (parser, `PERCENT_PARAMS`, the % rule), `gigglebitch/filters/
glitch.py` + `gigglebitch/filters/ascii.py` (every `__init__` and what each param
does in `apply`), `gigglebitch/core.py` (pipeline clips every layer output to 0–1),
`gigglebitch/blend.py` (opacity mixes `base*(1-op) + mixed*op`), `gigglebitch/detectors.py`,
and `primitives.json` (the registry the builder model and the cheat sheet are
generated from). scanned all 69 shipped `.glitch` files in `data/presets/` for
every value actually used, including range endpoints (`a..b`). benchmarked the
expensive int caps at 1200px on the demo tower (seed 343) — §4.

a bound counts as **physical** when the code itself breaks, wraps, or saturates
past it (a count below 1, an opacity above 1, a bit plane outside 0–7, a
wavelength of 0). a bound counts as **arbitrary** when it is a design choice
with no such cliff — usually a guess at "a sensible amount" made when the
registry was written. widening an arbitrary bound changes nothing about existing
renders; it only admits renders that were already possible in plain floats.

## 1. %-accepting parameters — the principle applied

all ten %-accepting params, plus blend opacity. for each: what the code does
with it, what the extremes render, and the recommendation.

| effect · param | now | physical behaviour (code) | extremes | verdict | proposed |
|---|---|---|---|---|---|
| channel_shift · amount | 0.005–0.06 | `dx = uniform(-amount, amount) * w`, `dy = … * h * 0.3`, `np.roll` per channel (`glitch.py`, ChannelShift) | 0% = no shift, a no-op. 100% = channels roll up to a full width sideways — total scramble, renders fine. above 100% is redundant: `np.roll` wraps mod width, so 150% is just a re-roll of the 0–100% behaviour | both bounds arbitrary; the true physical max is 1 (roll wraps past it) | **0–1** |
| ghost_ascii · dim | 0.2–0.6 | `base = arr * dim` (`ascii.py`, GhostAscii) | 0% = black base, glyphs only. 100% = full-brightness base under the glyphs. above 100% is pointless: the pipeline clips layer output to 0–1 anyway | both bounds arbitrary; 0–1 is the physical range of a multiplier on 0–1 pixel data | **0–1** |
| ghost_ascii · glyph_opacity | 0.3–1.0 | `mask = (glyphs > 0.02) * glyph_opacity`; `base*(1-mask) + glyphs*mask` | 0% = glyphs invisible, renders as just the dimmed image. 100% = full glyphs. above 100% overshoots the mix and gets clipped by the pipeline | lower bound arbitrary; upper bound is already the physical max | **0–1** |
| feedback · decay | 0.4–0.8 | each generation `op *= decay`, blended 50/50 with the shifted ghost (`glitch.py`, FeedbackDecay) | 0% = after the first generation `op` is 0, echoes stop — one effective generation. 100% = echoes never fade, the image converges toward the ghost. above 100% `op` grows past 1 and `acc*(1-op*0.5)` goes negative, then clips — divergent, meaningless | both bounds arbitrary; 0–1 is the physical range of a per-generation multiplier | **0–1** |
| sine_warp · amp | 0.005–0.05 | `a = amp * w`, rows rolled by `a*sin(…)` | 0% = no warp. 100% = rows roll up to a full width — wild, renders fine. above 100% redundant, `np.roll` wraps | both bounds arbitrary; physical max 1 | **0–1** |
| moire · amp | 0.1–0.5 | `arr + amp*(g-0.5)*(0.3+lum)` | 0% = no pattern. 100% = adds up to ±0.65, heavily clipped to black/white — harsh but renders. above 100% is mostly clipping; the information is already gone at 100% | both bounds arbitrary; 1 is where clipping saturates, the honest max | **0–1** |
| voronoi_shatter · max_shift | 0.02–0.1 | `dy/dx = uniform(-max_shift, max_shift) * h/w`, `np.roll` per shard | 0% = shards don't move (cracks visible, nothing displaced). 100% = shards roll up to a full image — total scramble. above 100% redundant, `np.roll` wraps | both bounds arbitrary; physical max 1 | **0–1** |
| automata · thresh | 0.3–0.7 | `grid = lum > thresh`, thresh is a brightness threshold on 0–1 luminance | 0% = nearly every pixel alive (lum > 0). 100% = nothing alive (lum > 1 never true) — erode returns the image unchanged, grow returns it unchanged. both render | both bounds arbitrary; 0–1 is the physical range of a brightness threshold | **0–1** |
| automata · density | 0–1 | `grid ^= random < (density * 0.1)` — density flips at most 10% of cells even at 1.0 | 0% = no noise seeded. 100% = 10% of cells flipped. already 0–1 | already correct — **but note the oddity:** density=100% only flips 10% of cells. the param is not itself a probability; 0–1 is still the honest range, but the `* 0.1` deserves a comment in the registry, not a range change | **keep 0–1** |
| chroma_drift · drift | 0.2–0.8 | per-bucket hue offsets `uniform(-drift, drift)`, hue taken mod 1 | 0% = no drift. 100% = offsets over the full wheel, hue fully randomised per bucket. above 100% redundant, hue wraps mod 1 | both bounds arbitrary; physical max 1 | **0–1** |
| blend opacity | 0–1 | `base*(1-op) + mixed*op` (`blend.py`) | 0% = layer has no effect. 100% = full layer. already 0–1 | already satisfies the principle | **keep 0–1** |

notes on the table:

- **every %-accepting param has 0 as a meaningful value** (a no-op or a degenerate
  but valid render), so the lower bound goes to 0 in all nine cases, not just the
  upper bound to 1. the current lower bounds (0.005, 0.2, 0.4, …) are the most
  arbitrary numbers in the registry — they forbid the mildest settings.
- **above 1.0 is redundant or destructive for all of them**, never a new look:
  `np.roll` wraps (channel_shift, sine_warp, voronoi), hue wraps mod 1
  (chroma_drift), the pipeline clips to 0–1 (dim, glyph_opacity, moire, decay).
  so 0–1 is not a compromise — it is the full range of distinct behaviour.
- **the shipped presets already exceed the current %-ranges in plain floats**
  (§5): channel_shift amount to 0.07, moire amp to 0.55 and down to 0.05,
  sine_warp amp to 0.06 and down to 0.004. the presets were written by someone
  who wanted values outside the registry and got them, because plain floats are
  unchecked. widening to 0–1 legalises what is already shipping.

## 2. float parameters that do not accept %

| effect · param | now | physical behaviour | verdict | proposed |
|---|---|---|---|---|
| sine_warp · wavelength | 20–500 px | `lam` is the sine wavelength in pixels; `disp = a*sin(2π*y/lam + φ)`. default when omitted is `uniform(0.05, 0.3) * h` — at 1200px tall that is 60–360px, at 4096px export up to ~1200px, i.e. **the engine's own default range already exceeds the registry max of 500** | lower bound: `lam = 0` divides by zero (breaks the render) — a real physical floor just above 0. upper bound arbitrary: 2000px renders fine (nearly straight rows), measured 0.04s. not a fraction of anything, so it stays non-% | **5–2000** (px) |
| moire · freq | 0.1–1.0 cycles/px | `g = (sin(2π*f*(x·cos a + y·sin a)) + 1) / 2`, sampled once per pixel | the Nyquist limit is 0.5 cycles/px — above that the pattern aliases and renders as a *lower* apparent frequency, not a finer one. that is a look, not an error, and shipped presets already use up to 0.75. lower bound: 0 is a no-op (g constant, pattern vanishes), harmless. not a fraction of anything, stays non-% | **0–1.0** (widen the low end to 0; keep the top — aliasing above 0.5 is a feature the presets already use, not a bug) |
| moire · angle | 0–3.14 rad | direction of the pattern, `cos a` / `sin a` | the pattern is periodic in 2π, not π: `a + π` negates the argument and inverts the pattern, so 0–π covers only half the distinct patterns. shipped presets never set angle (always random) | **0–6.28** (0–2π, the full physical period) |
| pixel_sort · thresh | 0–255 int | `lum > t` on 0–255 luminance; default random 80–180 when omitted | 0–255 is the physical luminance scale — the one range in the registry that is exactly right. not a fraction, stays non-% as-is. **option:** % could mean percent-of-255 (50% = 127.5), but that is a semantic change, not a range fix — see open question 3 | **keep 0–255** |

## 3. int parameters — caps

benchmarks at 1200px on the demo tower, seed 343 (§4). unless noted, cost is
flat in the parameter and the cap is arbitrary.

| effect · param | now | cost at cap → at proposed cap | verdict | proposed |
|---|---|---|---|---|
| scanline · bands | 4–30 | 0.08s at 30 → 0.07s at 100 | arbitrary. each band is one cheap roll; duplicates are harmless | **1–100** |
| jpeg_corrupt · hits | 2–20 | 0.09s at 20 → 0.06s at 60 | arbitrary. failure mode at high values: too many flips and the JPEG won't decode — the effect returns the image unchanged, not an error. shipped presets already use 25 | **1–100** |
| block_displace · blocks | 2–14 | 0.04s at 14 → 0.04s at 40 | arbitrary. shipped presets already use 16 | **1–50** |
| channel_smear · window | 10–80 px | 0.40s at 80 → 0.70s at 200 | arbitrary, but cost scales with window × image size (the max-mode loop runs `window` rolls; mean mode convolves). 200px at 1920×1280 is ~1.5–2s — acceptable, and the 60s render timeout is the backstop. shipped presets already use 100 | **1–200** |
| channel_smear · channel | 0–2 | — | physical: the three RGB channels. correct | **keep 0–2** |
| dither · levels | 2–8 | 0.07s at 8 → 0.07s at 16 | arbitrary. note the code clamps anyway: `L = max(2, levels)`, so levels=1 already behaves as 2. levels=16+ is just a finer posterisation, approaching a no-op | **2–16** |
| feedback · gens | 2–4 | 0.08s at 4 → 0.17s at 12 | arbitrary. shipped presets already use 6. gens=1 is a single echo, a real look | **1–12** |
| feedback · shift | 1–12 px | flat | arbitrary. 0 is meaningful (echoes blend with no displacement). shipped max 10 | **0–32** |
| voronoi_shatter · cells | 4–20 | 1.64s at 20 → 2.77s at 40 → 4.65s at 60 (1200px) | **a genuine guard, keep it.** the cost is not just time: `d2` is an h×w×cells float64 array — 60 cells at 1920×1280 is ~1.2 GB, more than the t3.micro's 1 GB RAM. 20 cells at 1920×1280 is ~390 MB. the cap is memory, not taste | **keep 4–20** (lower bound 4 is arbitrary — cells=1 is a uniform whole-image shift and renders — but there is no shipped demand for it, so leave the floor alone) |
| automata · iterations | 3–12 | 0.25s at 12 → 0.60s at 30 → 1.08s at 60 | arbitrary, cost linear and small. shipped presets already use 16. past ~20 generations Life mostly stabilises — diminishing returns, not an error. 1–2 generations are real looks (barely-eaten image) | **1–30** |
| chroma_drift · buckets | 3–8 | 0.14s at 8 → 0.16s at 16 | arbitrary. buckets=1 is a real look (whole image shifts hue uniformly). shipped presets already use 10 | **1–16** |
| bit_plane · plane | 1–6 | flat | **wrong, not just arbitrary.** an 8-bit channel has planes 0–7. plane=0 is the LSB (noisiest, most detailed), plane=7 the MSB (chunky shapes). the current range excludes both extremes, and shipped presets already use 7. the code's own random default is `randrange(1, 7)` — 1–6 — which is also wrong for the same reason | **0–7** |
| row_echo · echoes | 2–10 | 0.05s at 10 → 0.05s at 30 | arbitrary. shipped presets already use 30 — the worst offender in the registry, off by 3× | **1–30** |
| row_echo · max_gap | 10–80 px | flat | arbitrary. shipped presets already use 120 | **1–200** |
| ascii · cell | 6–20 px | 1.62s at 6 → 6.30s at 3 → 12.21s at 2 (1200px) | **a genuine guard, widen cautiously.** per-glyph Python loop, glyph count ∝ 1/cell². cell=2 at 4096px export would be minutes, not seconds. but the floor is wrong in the other direction: shipped presets already use cell=5, below the registry minimum of 6. cell=4 at 1200px is ~3.6s by the same scaling, acceptable; the 60s render timeout is the backstop | **4–20** (min 4 admits the shipped cell=5; the top stays — large cells are chunky and cheap) |
| ghost_ascii · cell | 6–20 px | same cost as ascii (shares `render_glyphs`) | same as ascii | **4–20** |

enum/bool parameters (palette, detector, mode, axis, target, color, stochastic,
per_channel) have no range and need none. two registry gaps, not ranges:

- **`font_size` is missing from the registry entirely.** it exists on
  `ascii`/`ghost_ascii` (`font_size=None` → `cell * 1.4`), so it is
  addressable from DSL today and invisible to the builder model, the cheat
  sheet, and autocomplete. recommend adding it: int, px, range 6–64
  (a size of 0 would fail in `ImageFont.truetype` — the floor is physical).
- **`bg` is missing too** (`bg=(0,0,0)` on ascii), but it is a tuple, not a
  scalar — the DSL parser has no tuple syntax, so it is not addressable from
  DSL at all. not a range question; flag it for the v2 grammar spec, not here.

## 4. benchmarks

1200px demo tower, seed 343, single layer, `PYTHONHASHSEED=0`. the point of
these numbers is which caps are load-bearing and which are not.

| case | time |
|---|---|
| voronoi cells=20 / 40 / 60 | 1.64s / 2.77s / 4.65s |
| automata iterations=12 / 30 / 60 | 0.25s / 0.60s / 1.08s |
| scanline bands=30 / 100 | 0.08s / 0.07s |
| jpeg hits=20 / 60 | 0.09s / 0.06s |
| row_echo echoes=10 / 30 | 0.05s / 0.05s |
| channel_smear window=80 / 200 | 0.40s / 0.70s |
| block_displace blocks=14 / 40 | 0.04s / 0.04s |
| ascii cell=6 / 3 / 2 | 1.62s / 6.30s / 12.21s |
| dither levels=8 / 16 | 0.07s / 0.07s |
| chroma buckets=8 / 16 | 0.14s / 0.16s |
| feedback gens=4 / 12 | 0.08s / 0.17s |

extremes of the %-params all render without error at 0% and 100%
(channel_shift amount=1.0, moire amp=1.0, sine amp=1.0, ghost dim 0.0/1.0,
feedback decay 0.0/1.0, automata thresh 0.0/1.0, density 0.0/1.0,
chroma drift=1.0 — each 0.04–0.98s). nothing at the 0–1 extremes raises,
hangs, or takes materially longer than the default. the extremes are safe to
admit; they are not safe to *fear*.

## 5. preset compatibility — widening breaks nothing

checked every value in all 69 shipped presets (including `a..b` endpoints)
against the proposed ranges. **13 of 27 ranged params already sit outside
their current registry range** — the presets are the proof the ranges are
wrong, not the other way round:

| param | current range | shipped min–max | proposed range | inside? |
|---|---|---|---|---|
| ascii cell | 6–20 | 5–20 | 4–20 | yes |
| automata iterations | 3–12 | 2–16 | 1–30 | yes |
| bit_plane plane | 1–6 | 1–7 | 0–7 | yes |
| block_displace blocks | 2–14 | 6–16 | 1–50 | yes |
| channel_shift amount | 0.005–0.06 | 0.003–0.07 | 0–1 | yes |
| channel_smear window | 10–80 | 15–100 | 1–200 | yes |
| chroma_drift buckets | 3–8 | 3–10 | 1–16 | yes |
| feedback gens | 2–4 | 2–6 | 1–12 | yes |
| jpeg_corrupt hits | 2–20 | 2–25 | 1–100 | yes |
| moire amp | 0.1–0.5 | 0.05–0.55 | 0–1 | yes |
| row_echo echoes | 2–10 | 2–30 | 1–30 | yes |
| row_echo max_gap | 10–80 | 15–120 | 1–200 | yes |
| sine_warp amp | 0.005–0.05 | 0.004–0.06 | 0–1 | yes |

every other ranged param's shipped values already sit inside both the current
and the proposed range (automata thresh 0.35–0.7, chroma drift 0.2–0.7,
dither levels 2–8, feedback decay 0.5–0.75, feedback shift 2–10,
ghost_ascii cell 8–15, dim 0.25–0.6, glyph_opacity 0.35–0.8, moire freq
0.2–0.75, pixel_sort thresh 40–180, scanline bands 5–30, sine wavelength
30–140, voronoi cells 5–20, max_shift 0.02–0.1; blend opacity 0.15–0.9).
**no proposal here narrows anything, so no shipped preset — and no user
preset that renders today inside the widened ranges — can break.** the only
values that would newly fail are values outside even the widened ranges
(e.g. `amount=2.0`, `bands=200`), which is the point of having ranges at all.

## 6. the plain-float inconsistency

the current rule, confirmed by oz Dec 4: `%` values are range-checked after
conversion, plain floats are not. so today `decay=90%` is a 400 and
`decay=0.9` renders — two spellings of the same value, two behaviours.
that was defensible when the ranges were aspirational and the presets
violated them: checking plain floats would have broken shipped presets.
it stops being defensible once the ranges are honest. after the widening in
§1–§3, **checking plain floats against the new ranges breaks zero shipped
presets** (verified in §5), and it makes `%` and plain floats behave
identically — which is what oz's principle actually demands, since 60% and
0.6 are the same value and should not have different fates. recommend:
check both, against the same table, in the same place (`_scalar` in
`gigglebitch/dsl.py` already has the range — it just needs applying to the
plain-float path too). the behaviour change is confined to user presets using
values outside even the widened ranges; those currently render by accident,
and failing them with a named error is the honest outcome. see open question 1.

implementation note for whoever applies this: the range lives in **two**
places — `primitives.json` (the registry the model prompt, cheat sheet, and
autocomplete read) and the `PERCENT_PARAMS` table in `gigglebitch/dsl.py`
(the enforcement). they must change together, and the builder prompt
(`builder.py` renders `%` acceptance from the registry) follows
automatically. a test should assert the two tables agree — the % build
already has that check for the `%` markers; extend it to the ranges.

## proposed primitives.json diff

as a proposal, **not applied**. `old → new`, per parameter. ranges only;
`percent` flags unchanged (the ten %-params keep theirs, nothing gains or
loses one in this pass — see open question 3 for pixel_sort).

```
channel_shift  amount        0.005 to 0.06  →  0 to 1
ghost_ascii    dim           0.2 to 0.6     →  0 to 1
ghost_ascii    glyph_opacity 0.3 to 1.0     →  0 to 1
feedback       decay         0.4 to 0.8     →  0 to 1
sine_warp      amp           0.005 to 0.05  →  0 to 1
moire          amp           0.1 to 0.5     →  0 to 1
voronoi_shatter max_shift    0.02 to 0.1    →  0 to 1
automata       thresh        0.3 to 0.7     →  0 to 1
automata       density       0 to 1         →  (unchanged)
chroma_drift   drift         0.2 to 0.8     →  0 to 1
blend opacity  (not a registry param; enforced 0–1 in dsl.py) → (unchanged)

sine_warp      wavelength    20 to 500      →  5 to 2000
moire          freq          0.1 to 1.0     →  0 to 1.0
moire          angle         0 to 3.14      →  0 to 6.28
pixel_sort     thresh        0 to 255       →  (unchanged)

scanline       bands         4 to 30        →  1 to 100
jpeg_corrupt   hits          2 to 20        →  1 to 100
block_displace blocks        2 to 14        →  1 to 50
channel_smear  window        10 to 80       →  1 to 200
channel_smear  channel       0 to 2         →  (unchanged)
dither         levels        2 to 8         →  2 to 16
feedback       gens          2 to 4         →  1 to 12
feedback       shift         1 to 12        →  0 to 32
voronoi_shatter cells        4 to 20        →  (unchanged — memory guard)
automata       iterations    3 to 12        →  1 to 30
chroma_drift   buckets       3 to 8         →  1 to 16
bit_plane      plane         1 to 6         →  0 to 7
row_echo       echoes        2 to 10        →  1 to 30
row_echo       max_gap       10 to 80       →  1 to 200
ascii          cell          6 to 20        →  4 to 20
ghost_ascii    cell          6 to 20        →  4 to 20
ascii          font_size     (not in registry) → add, int, 6 to 64
ghost_ascii    font_size     (not in registry) → add, int, 6 to 64
```

count: **24 ranges changed** (9 %-params to 0–1, 3 non-% floats widened,
12 int ranges widened or corrected), 3 unchanged (density, channel, blend
opacity), 1 kept deliberately (voronoi cells — the memory guard), plus 2
registry additions (font_size ×2).

## most surprising arbitrary limits

- **row_echo echoes, 2–10, shipped up to 30.** the registry is off by 3× on a
  parameter whose cost is 0.05s flat. the cap was a guess, and the presets
  ignored it.
- **bit_plane plane, 1–6.** an 8-bit image has planes 0–7; the registry
  excludes both extremes, and shipped presets already use 7. this one is not
  arbitrary — it is wrong.
- **ascii cell, min 6, shipped 5.** the floor is violated by the project's own
  presets, and the ceiling is the only performance-sensitive bound in the
  table (12s at cell=2, 1200px).
- **sine_warp wavelength, max 500.** the engine's own random default
  (0.05–0.3 × height) reaches ~1200px at export size — the code disagrees
  with its own registry.
- **voronoi cells is the only int cap earning its keep** — 60 cells at
  1920×1280 needs ~1.2 GB for one float64 array, more than the live box has.
  everything else in the int table is a guess with flat cost behind it.

## open questions for oz — resolutions, Dec 5, 2026

1. **check plain floats too, once the ranges are honest?** → **yes, done.**
   plain floats are checked against the same table as `%`.
2. **widen the non-% floats and the int caps in the same pass?** → **yes, done.**
   one pass, all 24 ranges.
3. **should pixel_sort thresh accept % as percent-of-255?** → **still open.**
   no change made; thresh stays non-%.
4. **voronoi cells: keep the cap at 20, or raise it with a warning?**
   → **kept at 20**, as recommended.
5. **ascii cell floor: 4, or lower?** → **4**, as recommended.
6. **font_size: add it to the registry?** → **done, at 4–64** (not the
   recommended 6–64 — it was already in the registry at 4–64, and 4px/5px
   fonts render fine).

## update — block_displace cap removed, Dec 5, 2026

- **block_displace blocks, 1–50 (this audit's line) → SUPERSEDED: 1 and up, no cap.**
  oz (Dec 5, 2026 00:26 CST): it shouldn't really have an upper limit, or
  if it does, a very high one. measured the same day on the demo tower
  (engine-direct, seed 343): memory flat — 176 MB at 1200px, 381 MB at
  1920px — from 50 blocks all the way to 10000, because the effect makes
  one full-array copy total and then one slice-copy per block; time linear
  and small (~0.05 ms/block at 1200px, ~0.1 ms at 1920px; 10000 blocks
  ≈ 0.5 s at 1200px, ≈ 1.8 s at 1920px, noisy). nothing breaks up to
  10000, so no cap earns its keep under oz's rule; the 60 s render
  timeout is the backstop. `blocks 0` still 400s (floor 1 kept).
