# rust engine core for gigglebitch — design

**status:** design only. no code has been written against this spec. no Rust
code, no engine changes, no deploys.

**tl;dr:** rewrite the memory-intensive pixel loop in Rust (one crate,
`gigglebitch-core`, PyO3 bindings) and keep everything else in Python:
the API, the DSL parser, the store, the builder, the bot, the frontend.
the Rust core takes a decoded image and a flat, already-compiled step
list and returns pixels. buffers are f32, reused across layers (two
frame buffers ping-pong, not one allocation per effect), history is a
single optional snapshot, block bases live on a snapshot stack. expected
peak at 1920×1280 is ~60–130 MB against today's ~381 MB. renders will
not be byte-identical to the Python engine and do not have to be —
see §0.

**scope correction (oz, Dec 5, 2026 01:13 CST): the Rust core does NOT
need to maintain compatibility with the current Python engine.**
nobody else has used the Python engine; there is no notion of what any
of this is "supposed" to look like other than oz's vibes. the Python
engine is a behavioural reference and a vibes reference, not a
compatibility contract. the Rust core is free to diverge where it
makes sense — different rounding, different font rasterization, cleaner
effect implementations. verification is behavioural/structural (same
look, same params, same DSL surface), never hash equality. what still
must match vs what may diverge is spelled out in §0 and §6.

## 0. ground rules

### what the Python engine is, and what happens to it

the engine today is `gigglebitch/` (~1,800 lines: `core.py` Pipeline,
`filters/glitch.py`, `filters/ascii.py`, `blend.py`, `dsl.py`,
`detectors.py`). it runs on a t3.micro with 1 GB; a 1920×1280 render
peaks ~381 MB because the pipeline holds ~6 float64 arrays at once
(accumulator + up to 3 history snapshots + effect output + blend output
+ per-effect temporaries).

three changes are queued ahead of any Rust build and are already
decided — the Rust design must take them as requirements, not
re-decide them:

1. **float32 everywhere** (halves every array; all render hashes
   change; the baseline gets re-captured).
2. **lazy history** — only snapshot when the stack contains a
   history-using effect, depth 1, because only `feedback` reads
   history and only the latest entry (`gigglebitch/filters/glitch.py`,
   `FeedbackDecay.uses_history = True`).
3. **the `feedback` fix** — it currently reads `history[-1]`, which
   at apply time equals its own input (self-ghost). it must read the
   previous state (`history[-2]`, falling back to its own input when
   no earlier state exists). only `feedback` reads history at all.

those three are the **last Python-engine work**. after them the Python
engine is frozen: no new effects land in Python. the Rust core is
where new effects land from here on (§8).

### the contract: what must match

the Rust core must preserve the **surface**, not the pixels:

- **DSL syntax and semantics** — the DSL stays Python
  (`gigglebitch/dsl.py`), so the grammar, `layer`/`use`/`use preset`,
  `blend`/`fade` synonyms, `%`/fraction/`px` handling, `dsl:line:col`
  errors, the 20-layer cap, and `use`-expansion all stay exactly as
  they are. the Rust core receives a flat step list the Python
  compiler already produced; it never parses DSL.
- **effect, parameter, and blend names** — every effect and parameter
  in `primitives.json`, with the same names, defaults, and ranges.
  the registry is the contract surface. the Rust core must implement
  everything the registry documents.
- **blend formulas** — the 20 blends are Photoshop's suite, defined
  by formula (W3C compositing / Photoshop definitions), not by
  Python behaviour. port the formulas (`gigglebitch/blend.py` is the
  reference implementation, `test_blends.py` already holds 41
  known-answer vectors — reuse them as Rust acceptance vectors).
- **preset semantics** — a preset is a list of layers; the same seed
  renders the same Rust image every time; every shipped preset
  renders without error.
- **palette semantics** — resolved character strings, darkest to
  brightest, modes `ramp` / `density` / `second` / `bag`, the
  `second`-mode band of 3, the bag sigma of 0.2.
- **the cel-shading stack works** — `edges` + `invert` + gaussian
  `blur`, layered with a blend (§9's acceptance example).

### what may diverge

- **exact pixel values and render hashes.** f32 rounding, Rust math
  vs numpy, different RNG draws, different font rasterization, a
  different JPEG encoder — all of these change pixels. none of them
  is a failure. there is no hash gate anywhere in this design.
- **font rasterization.** the Rust core may rasterize glyphs with a
  Rust font crate and a bundled font instead of Pillow's font
  lookup (§4.3).
- **JPEG bytes.** `jpeg_corrupt`'s behaviour (corrupt N random bytes,
  decode-or-fall-back) must match; the encoded bytes need not.
- **internal precision choices.** f32 throughout is the rule, but
  where an intermediate is kept in f64 or u8 for a good reason, that
  is the implementer's call, documented at the port.
- **performance characteristics.** faster is expected; slower in a
  specific effect is a finding, not a blocker, unless it breaks the
  60 s render timeout.

### how to read the rest of this doc

every per-effect note in §5 says what the Rust implementation must
do and where it is free to differ from the Python one. where the doc
says "port exactly", it means the behaviour (the formula, the rule,
the edge case), not the bits.

## 1. crate layout

one crate, `gigglebitch-core`, a workspace member of the API repo
(e.g. `rust/gigglebitch-core/`). one crate, not one per effect: the
effects share the frame type, the RNG, and the buffer discipline, and
splitting them would buy nothing.

```
rust/gigglebitch-core/
  Cargo.toml
  src/
    lib.rs          — PyO3 module definition, the render() entry point
    pipeline.rs     — Pipeline::run: the step loop, seed handling,
                      history, block snapshot stack
    frame.rs        — Frame: an f32 RGB buffer + dimensions; u8<->f32
                      conversion (truncating, like numpy astype), resize
    rng.rs          — deterministic per-step RNG (see §4.2)
    effects.rs      — the Effect trait + registry (name -> constructor)
    effects/
      mod.rs
      glitch.rs     — channel_shift, scanline, pixel_sort,
                      block_displace, jpeg_corrupt, channel_smear,
                      dither, feedback, sine_warp, moire,
                      voronoi_shatter, automata, chroma_drift,
                      bit_plane, hist_kidnap, row_echo
      ascii.rs      — ascii, ghost_ascii (glyph compositing from a
                      rasterized atlas or a native font — §4.3)
      detectors.rs  — lightness, darkness, saturation, edges
      blur.rs       — blur (gaussian/box/motion/radial)
      edges.rs      — edges (sobel/scharr/prewitt/roberts/laplacian)
      invert.rs     — invert
      parity.rs     — the Glitché-parity effects (§8): grayscale,
                      pixelate, rotate, mirror, lcd, polygon, noise
    blend.rs        — the 20 blends + opacity compositing
    jpeg.rs         — JPEG encode/decode for jpeg_corrupt
    palette.rs      — palette resolution helpers: density ordering
                      (ink measurement), bag/second index math
```

### what stays Python

- `server.py` — HTTP, validation, the store, the library, palette
  resolution, timeouts. it calls the Rust core the way it calls
  `pipeline.run(img)` today.
- `gigglebitch/dsl.py` — parsing, `%`/fraction/`px` handling,
  ranges, `use`/`use preset` expansion, serialisation, named layers.
  the compiler produces the flat step list; the Rust core never sees
  DSL text.
- `store.py`, `builder.py`, `bot.py`, `primitives.json`,
  `gigglebitch/presets.py` — unchanged in shape. the builder's
  128px dry-run render goes through whatever `validate_dsl` calls,
  which during the transition is the Python engine and after cutover
  is the Rust core (§7, open question §10).
- the Python engine itself (`gigglebitch/core.py`,
  `gigglebitch/filters/`, `gigglebitch/blend.py`) — stays as the
  reference implementation and the fallback behind the feature flag
  until removal (§7).

### what moves to Rust

the pixel loop only: `Pipeline.run`, every effect's `apply`, blend
compositing, palette reading modes, the detectors, JPEG
encode/decode for `jpeg_corrupt`, glyph rasterization/compositing
for `ascii`/`ghost_ascii`. nothing that touches the network, the
database, the DSL, or Discord moves.

### the shim

a thin Python module, e.g. `gigglebitch/_rust.py`, owns the boundary:

- imports the compiled extension (built with maturin or
  setuptools-rust — decide at build time; maturin is the usual
  choice) and falls back to the Python engine when the extension is
  unavailable or the flag is off;
- converts a compiled `Pipeline`'s steps into plain data (effect
  name, JSON-able params, blend name, opacity, step index, seed) —
  the same data the boundary in §2 describes;
- calls `render(...)` and converts the returned u8 pixels back into
  a Pillow image exactly as `core.py` does today.

the shim is the only new Python file. no other Python file learns
about Rust.

## 2. the PyO3 boundary, exactly

### the call

one function, one render per call, no per-pixel callbacks — the whole
pipeline runs in Rust per render:

```python
png_pixels: bytes = gigglebitch_core.render(
    image_u8: bytes,        # RGB, width*height*3, row-major, u8
    width: int,
    height: int,
    steps: list[Step],      # flat, already compiled by dsl.py
    seed: int,
    glyph_atlas: Atlas | None,  # only when an ascii/ghost_ascii step
                                # is present; None otherwise (§4.3)
)
```

`Step` is plain data, built by the shim from a compiled `Pipeline`:

```python
Step = {
    "effect": "channel_shift",     # name, from the registry
    "params": {"amount": 0.02},    # resolved values only — ranges
                                   # already rolled by dsl.py, palette
                                   # chars already substituted by
                                   # server.py (substitute_palette_chars)
    "blend": "screen",             # blend name
    "opacity": 0.8,                # float 0..1
    "index": 0,                    # step position (for seed derivation)
    "op": "effect",                # or "block_push" / "block_pop"
                                   # once blocks land (§9)
}
```

the seed is passed once; per-step seeds are derived inside Rust
from `(seed, index, effect_name)` (§4.2). the Python side never
computes a per-step seed and never calls Python's `hash()` on the
Rust path — that removes the `PYTHONHASHSEED=0` fragility entirely
for Rust renders. (the Python engine keeps its own scheme for its
own renders; the two engines' draws differ, which is allowed.)

### what crosses the boundary

- **in:** the image as u8 RGB bytes. the API already decodes uploads
  with Pillow (`server.py`, `image_bytes_to_rgb`: PNG/JPEG/WEBP/BMP/
  GIF, 10 MB cap, 4096px max dimension) and hands the pipeline a
  Pillow RGB image — the shim converts that to bytes. decode stays
  in Python: Pillow's format support (notably WEBP — the demo tower
  is a `.webp`) is broader than the Rust `image` crate's, and decode
  is not the memory problem. do not move decode to Rust.
- **in:** the step list as above. params are plain JSON values
  (numbers, strings, bools). palette characters arrive already
  resolved (the same substitution `server.py` does today), so the
  Rust core receives a character string, never a palette name — it
  never touches the store or `primitives.json`.
- **in (only when needed):** the glyph atlas (§4.3) — a small
  pre-rasterized bitmap set, one input per render, not a callback.
- **out:** u8 RGB bytes, `width*height*3`. the Rust core converts
  f32 → u8 with truncation toward zero
  (`(x.clamp(0.0, 1.0) * 255.0) as u8`), which matches numpy's
  `astype(np.uint8)` truncation — the one place where matching the
  Python conversion exactly is free, so do it. **the shim then
  encodes PNG with Pillow exactly as today** (`out_img.save(buf,
  format="PNG")`). the Rust core must not encode the PNG: PNG bytes
  differ between encoders, and keeping Pillow as the encoder keeps
  the output path identical.

### what never crosses it

- no per-pixel or per-effect Python callbacks. no Python code runs
  inside the render loop.
- no numpy arrays via the `numpy` crate are required by this design:
  plain `bytes` in/out is simpler, has no numpy-version coupling
  (the box runs numpy 2.2.2 / Python 3.12), and the copy cost is one
  u8 frame each way (~7.4 MB at 1920×1280 — negligible against the
  render). if the port finds the copy measurable, the `numpy` crate's
  `PyArray` is the documented fallback, not a redesign.
- no DSL text, no preset names, no store handles, no tokens.
- errors cross as Rust errors converted to Python exceptions with
  the effect name and step index attached, so `server.py`'s
  "render failed" path keeps working unchanged.

### threading

the render releases the GIL (`py.allow_threads`) so concurrent
renders can run on multiple cores — FastAPI already runs renders in
a thread pool (`asyncio.to_thread`, `server.py` `/render`). note the
memory implication: N concurrent renders × ~100 MB each. the 60 s
render timeout (`RENDER_TIMEOUT_S = 60`) and any concurrency cap
belong at the API layer, not in the core. the core itself is
single-threaded per render in v1; rayon parallelism is a later
optimisation, only where the math is order-independent and the RNG
draws are pre-partitioned (§10).

## 3. the buffer / ownership model — the point of the rewrite

### the rule

**two frame buffers ping-pong; nothing else allocates per layer.**
the accumulator lives in one f32 buffer, the effect output in a
second, and the blend writes back into one of them in place. an
effect that can write in place does; an effect that needs a scratch
buffer reuses a single scratch buffer owned by the pipeline, sized
once to the frame. history is one optional f32 snapshot. block bases
live on a stack of f32 buffers, one per open block. that is the whole
model — the combinatorial explosion in the Python engine is
per-effect temporaries plus 3 history snapshots plus a fresh blend
output per layer, and this design removes all three.

### the arithmetic (1920×1280 = 2,457,600 px)

| buffer | dtype | bytes |
|---|---|---|
| one RGB frame | f32 (3 ch) | 2,457,600 × 3 × 4 = **29.5 MB** |
| one RGB frame | f64 (3 ch) | **59.0 MB** (today's unit) |
| one RGB frame | u8 (3 ch) | **7.4 MB** |
| one plane (h,w) | f32 | **9.8 MB** |
| one plane (h,w) | u8 / bool | **2.5 MB** |

steady state for a render with no feedback and no blocks:

- acc buffer (f32): 29.5 MB
- fx output buffer (f32): 29.5 MB
- worst per-effect scratch, bounded (§3.1): ~20 MB
- **pipeline peak ≈ 80 MB**

with `feedback` in the stack (lazy history, one f32 snapshot):
**≈ 110 MB**. with a block open as well (one base snapshot):
**≈ 140 MB**. add the Rust runtime + PyO3 + the two u8
boundary copies (~15 MB) and the realistic process peak is
**~100–160 MB worst case, ~60–90 MB typical** — against today's
~381 MB, and against ~150–190 MB for the queued Python float32
build. the two f32 frame buffers (59 MB) are the floor for any
implementation that holds a current frame and a next frame in
float; going below that would mean a u8 accumulator, which changes
the math and is out of scope for v1.

### 3.1 the worst case, and how it is bounded

the worst single effect in the Python engine is `voronoi_shatter`:
it materialises a `(h, w, cells)` float64 distance tensor —
**~393 MB at cells=20, 1920×1280** (2,457,600 × 20 × 8), which is
why `cells` is capped at 20 in the first place (`dsl.py`:
"a 60-cell distance array at 1920x1280 is ~1.2 GB"). the Rust port
must never build that tensor: implement voronoi as a streaming
nearest-cell pass — for each pixel, loop over the ≤20 cell points
and keep the argmin — holding only the label plane (u8, 2.5 MB)
and the best-distance plane (f32, 9.8 MB). memory is O(h·w),
independent of `cells`; the cost moves to compute, which is the
trade oz already accepted. the `cells` cap can then be revisited
on evidence, not on the tensor.

the other heavy scratch users, and their bounds:

- `hist_kidnap`: Python holds a sorted flat copy, an argsort
  permutation, a mapped copy, and a scale plane (~80 MB of f64
  temporaries). Rust: one u32 permutation (9.8 MB) + one f32 plane
  (9.8 MB), built in a single pass.
- `channel_smear` (max mode): Python loops `k = 1..window-1`
  (up to 199) allocating a rolled plane copy per iteration. Rust:
  a single pass with a sliding-window maximum (deque), O(h·w)
  time, no per-iteration allocation.
- `moire`: Python builds two int64 coordinate grids (39 MB) plus
  a float64 sinusoid plane. Rust: compute the sinusoid per pixel
  on the fly from `(x, y)` — no coordinate arrays at all.
- `blur` motion: Python already uses a float32 padded copy + a
  float32 accumulator (~47 MB at radius 200, and the abandoned
  rotate version peaked at 1.7 GB — see the comment in
  `gigglebitch/filters/glitch.py`, `Blur._motion`). Rust: same
  shift-and-add shape, one padded f32 copy + one f32 accumulator,
  reused scratch.
- `blur` radial: 10 rescaled copies, accumulated. Rust: one f32
  accumulator + one resized scratch frame, reused per tap.
- `automata`: Python's `neighbors()` rolls the boolean grid 8
  times (8 transient copies). Rust: one pass over a padded grid
  counting neighbours in place; the grid itself is a bool plane
  (2.5 MB).
- `sine_warp`: Python rolls row by row in a Python loop (1280
  iterations at full res). Rust: a single pass writing into the
  output buffer with modular indexing.
- `jpeg_corrupt`: a JPEG encode (~200–500 KB of bytes) + a decoded
  u8 frame (7.4 MB). bounded by the image size, not the effect.
- `ascii` / `ghost_ascii`: the glyph canvas is a u8 frame
  (≤7.4 MB) + the atlas (§4.3). the per-cell Python loop is the
  time cost in Python, not a memory cost; Rust parallelises it.

### 3.2 ownership

frames are owned by the pipeline (`Vec<f32>` in a `Frame` struct
with width/height). effects borrow `&Frame` and write into a
`&mut Frame` the pipeline hands them — no effect owns a frame, no
effect returns a freshly allocated frame. the snapshot stack
(`Vec<Frame>`) owns the block bases and the history snapshot; a
snapshot is a clone of the accumulator at push time (one 29.5 MB
copy per open block — the honest cost of a block, and the reason
nesting depth is the bound). when a block closes, its base is
popped, blended into, and dropped — the memory is freed, not
leaked into the next layer.

## 4. dtype + determinism

### 4.1 f32 throughout

the pipeline, every effect, and every blend operate on f32 in
[0, 1]. the u8 → f32 conversion on entry and the f32 → u8
truncating conversion on exit are the only precision boundaries.
this is the already-decided float32 change, carried into Rust.
intermediates may be f64 or u8 where an effect genuinely needs
it (e.g. a histogram accumulation), but the choice must be
documented at the port — the default is f32.

### 4.2 determinism — same seed, same Rust render

determinism is required **within the Rust engine**: the same seed
+ the same DSL must produce the same Rust render every time, in
every process. it is **not** required across engines: the Rust
render need not equal the Python render, pixel for pixel or hash
for hash. that frees the RNG design completely — there is no need
to replicate CPython's Mersenne Twister, numpy's PCG64, or
Python's `hash()` seed derivation. do not build any of those.

the Rust scheme, to be fixed in the implementation and documented
there:

- per-step seed: `seed64 = xxhash64("seed | step_index |
  effect_name")` with a fixed hasher seed (xxhash is stable across
  processes and platforms; SHA-256 truncated to 64 bits is the
  fallback if a dependency-free choice is preferred). the exact
  string format is the implementer's call — what matters is that
  it is written down and never changes without a baseline note.
- per-step RNG: a ChaCha8 (or Pcg64) RNG seeded from `seed64`.
  one stream per step, consumed in a fixed order by the effect.
- secondary streams: effects that today draw from a second
  `np.random.default_rng` (voronoi, automata, ascii's stochastic /
  jitter streams) get a second Rust RNG seeded from
  `xxhash64(step_seed || "aux")`. the rule is: the secondary seed
  is a pure function of the step seed, never of a draw — so the
  streams are independent and reproducible.
- range rolls (e.g. `bands 8..24`) are rolled by the Python parser
  before the boundary and arrive as resolved numbers; the Rust
  core never rolls a range.

verify determinism with a test: render the same preset twice in
separate processes with the same seed and compare bytes — they
must be identical. that is a Rust-engine property, not a
cross-engine one.

### 4.3 font rasterization — the highest-risk divergence, and the recommendation

`ascii` and `ghost_ascii` rasterize glyphs with a font. today that
is Pillow: `ImageFont.truetype("Menlo", fs)`, falling back to
`ImageFont.load_default()` — and Menlo is not on the Linux box
(verified Dec 5, 2026: `truetype("Menlo")` raises `OSError` on
this VM, so live renders already use Pillow's default bitmap
font, while a Mac would use Menlo — the look is not even stable
across machines today). density mode measures each glyph's ink
by rendering it at 64px with the same font, so the font choice
also decides the density ordering.

**recommendation: rasterize natively in Rust, with a font file
bundled in the repo.** use a Rust font crate (`fontdue` is the
usual choice — small, no-std-friendly, fast; `ab_glyph` is the
alternative) and ship a monospace TTF in the crate (e.g. DejaVu
Sans Mono, OFL-licensed — pick at build time, record the choice).
the bundled font makes the glyphs identical on every machine,
which is strictly better than today's Menlo-here-default-there
split, and it keeps the hot loop entirely in Rust with no
boundary traffic. ink measurement for density mode is done by
the same rasterizer, so density ordering stays self-consistent.

the cost, stated plainly: glyphs will look different from
today's Pillow-default renders. that is allowed — the Python
engine is a vibes reference, not a compatibility contract — but
the difference must be reviewed side by side (§6) and the font
choice is a taste decision oz should see, not an implementation
detail to bury. if the review finds the bundled font wrong, the
font file is a one-line change.

the alternative, considered and **not** recommended: keep glyph
rasterization in Python (Pillow renders a glyph atlas per render,
the atlas crosses the boundary, Rust composites from it). it
preserves today's glyphs exactly and keeps density measurement
identical — but it puts a Pillow call back on the render path,
adds boundary traffic per render, and preserves a look that is
already machine-dependent. revisit it only if the native-font
review fails.

rotation (`rotation` param) renders each glyph onto a tile and
rotates it with bicubic resampling in Python; in Rust, rotate
the rasterized glyph bitmap with bilinear/bicubic sampling from
the same rasterizer. the exact resample kernel need not match
Pillow's.

## 5. per-effect porting notes

one line per effect: what it maps to in Rust, and the gotcha.
all of these are behaviours to port, not bits to reproduce.
params are as in `primitives.json` at design time (Dec 5, 2026)
— re-verify against the final registry at port time.

| effect | Rust shape | gotcha |
|---|---|---|
| `channel_shift` | per-channel roll (memmove per row) | rolls are toroidal in Python (`np.roll` wraps); keep the wrap — it is the look. `dx`/`dy` draws come from the step RNG. |
| `scanline` | row-band roll, `bands` iterations | same wrap rule; band height draws from the RNG. |
| `jpeg_corrupt` | JPEG encode → corrupt N random bytes in `[400, len-300)` → decode, fall back to the input on decode failure | the encoder is Pillow/libjpeg-turbo today and will be the Rust `image`-crate codec (or `jpeg-encoder`/`zune-jpeg`) in Rust — the bytes differ, so corruption offsets land in different places. behaviour must match (hits × 1–3 random bytes, same window rule), bytes need not. the fallback (return the input unchanged) must be exact. |
| `ascii` | glyph compositing from the rasterizer (§4.3); per-cell detector field, palette index math, jitter/rotation from the secondary RNG stream | the per-cell Python loop becomes a tight Rust loop — the main speed win in the crate. `palette_mode` math (ramp/density/second/bag, §palette.rs) ports exactly as rules. density ink is measured by the Rust rasterizer. |
| `ghost_ascii` | ascii canvas + `dim`/`glyph_opacity` mask composite | mask is `(glyph luminance sum > 0.02) * glyph_opacity` — port the threshold, not the float. |
| `pixel_sort` | per-column/row sort of u8 luminance runs | Python converts to u8 first and sorts u8; replicate the u8 conversion so the ordering matches in character. numpy's `argsort` is unstable (quicksort) — Rust's sort need not reproduce tie order. |
| `block_displace` | slice copies, `blocks` iterations, no cap | the measured effect: one slice-copy per block, memory flat to 10,000 blocks. Rust is the same shape; the no-cap decision stands. |
| `channel_smear` | sliding-window maximum (max mode) or box mean (mean mode) along a row/col | Python's max mode loops `k = 1..window-1` with a roll per step — replace with a deque sliding maximum (§3.1). the `channel` param defaults to a random channel when unset. |
| `dither` | Bayer 4×4 ordered dither, per-channel roll of the matrix by 0–3 | the Bayer matrix is a constant; port it verbatim. |
| `feedback` | ghost = previous state, rolled, blended back over `gens` generations with decaying weight | **the decided fix (§0):** read the previous state (`history[-2]` in Python terms — the state before the previous layer), falling back to the input when no earlier state exists. in Rust the history snapshot *is* the previous state by construction (the pipeline snapshots the accumulator before each step when, and only when, the stack contains a history-using effect). do not reproduce the self-ghost. |
| `sine_warp` | per-row horizontal roll by a sine displacement | single pass with modular indexing (§3.1); `wavelength` may be drawn from the RNG when unset. |
| `moire` | per-pixel sinusoid over `(x, y)`, added at `amp` | compute the sinusoid on the fly — no coordinate grids (§3.1). `freq`/`angle` drawn from the RNG when unset. |
| `voronoi_shatter` | streaming nearest-cell pass (§3.1) | **the memory hog.** never build the `(h, w, cells)` distance tensor. cell points come from the secondary RNG stream. the `cells` cap (4–20) exists because of the tensor; revisit it on evidence after the port. |
| `automata` | boolean grid + Game-of-Life step (`B3/S23`), `iterations` passes, density flip first | neighbour counting in one pass over a padded grid. `density` is a true flip probability (the `* 0.1` is gone). the flip mask comes from the secondary RNG stream. |
| `chroma_drift` | RGB → HSV, shift hue per bucket by a random offset, HSV → RGB | Python goes through u8-quantized HSV (Pillow converts to HSV in u8, so hue has 256 steps). Rust may do the conversion in f32 — smoother, and allowed. document the choice; the bucket/offset rule is what must match. |
| `bit_plane` | per-pixel bit extraction, u8 | trivial; `plane` defaults to a random 1–6 when unset. |
| `hist_kidnap` | rank-map the luminance onto a target distribution (`ramp`/`flat`/`bimodal`), scale the colour by the mapped/luminance ratio | one u32 permutation + one f32 plane (§3.1). the `ramp` target randomly reverses (a coin flip from the step RNG) — port the coin flip. |
| `row_echo` | copy row `y` down to `y + j*k` for `j = 1..n` | trivial slice copies; `n` (1–3) and `k` drawn from the RNG. |
| `blur` | gaussian: separable kernel or the `image`-crate blur; box: box blur; motion: shift-and-add along the angle (the Python implementation already uses f32 — port its shape, including the edge-replicated padding); radial: average K rescaled copies from the centre | motion time grows linearly with radius; radial cost is flat at K=10 taps. radius has no cap (measured: nothing breaks up to 500). angle is motion-only, 0–360. no RNG anywhere in blur — it is fully deterministic given params. |
| `edges` | shift-and-add convolution with the 3×3 kernels (sobel/scharr/prewitt), 2×2 (roberts), or the laplacian; magnitude normalised by each kernel's theoretical max; threshold cut; optional invert | kernels and normalisation constants are in `gigglebitch/filters/glitch.py`, `EdgeDetect.KERNELS` — port them verbatim as data. edge-replicated padding (no wrap). canny is **not** here — it is a later multi-stage step (§10). |
| `invert` | `1.0 - x` per channel | no params. double invert is identity. |

detectors (`lightness`, `darkness`, `saturation`, `edges`) are
per-pixel field measurements over the frame; the `edges` detector
is a forward difference with edge replication
(`np.diff(..., prepend=...)`) — port the rule, including the
prepend, which is what keeps the first row/column defined.

blends (§1, `blend.rs`): all 20, per-channel elementwise f32,
with the exact guards from `gigglebitch/blend.py` — color dodge
`n >= 1 → 1`, color burn `n <= 0 → 0`, divide `n == 0 → 1`
(0/0 is 1 too), soft light's `D(b)` branch at 0.25, hard mix
thresholded at 0.5. opacity composes as
`base * (1 - op) + mixed * op`, clipped to [0, 1]. blends are
the one place where the formulas are a spec, so port them
exactly — the known-answer vectors in `test_blends.py` (41
vectors) are the acceptance test.

## 6. verification plan — behavioural, not hash equality

there is no hash gate in this plan. the Python engine is the
reference for what an effect should *look like* and *do*, not for
what bytes it should produce. a Rust effect is green when its
contract checks pass and its vibes check passes.

### 6.1 gates that must pass (the contract)

- **determinism:** the same preset + seed rendered twice in
  separate processes produces byte-identical Rust output.
  (Rust-engine property; see §4.2.)
- **blend vectors:** the 41 known-answer vectors from
  `test_blends.py` reproduce in Rust to within f32 rounding
  (max per-pixel delta ≤ 1 u8 level after the truncating
  conversion). blends are formulas, so they get a numeric gate.
- **registry conformance:** every effect/param in
  `primitives.json` is implemented with the same name, default,
  and range; unknown effect/param names are rejected, not
  silently ignored.
- **preset suite renders:** all 77 shipped presets compile and
  render in Rust at 1200px and at 1920×1280 without error and
  inside the 60 s timeout.
- **invariants (structural checks, per effect):** automata flips
  ≈ `density` fraction of cells; dither output has at most
  `levels` distinct values per channel; pixel_sort output is
  sorted within each run above threshold; voronoi produces
  exactly `cells` shards; `invert` twice is identity; blur
  radius is monotonic (larger radius = smoother, measured by
  gradient energy); `feedback` with `gens=1` is a single shifted
  ghost of the previous state. these are properties, not pixels.

### 6.2 vibes checks (the reference)

- **side-by-side review of all 77 presets:** Python render vs
  Rust render, same seed, human judgment. the question is
  "does the Rust render look like the same preset?" — same
  character, same structure, same strength of effect — not "are
  the pixels equal".
- **PSNR/SSIM as triage, not a gate:** compute per-preset
  PSNR and SSIM between the Python and Rust renders and use
  them to *rank* presets for human review (lowest first), with
  no pass/fail threshold. stochastic effects will score low
  even when correct (different RNG draws), so a low score means
  "look at this one", never "this one failed". the ascii
  renders will score low by construction (different font) and
  are reviewed on their own terms.
- **per-effect spot checks:** one render per effect at 1200px
  with a fixed seed, reviewed side by side against Python.
  the reviewer checks the effect is present, in the right
  place, and at the right strength.

### 6.3 memory and time

- peak RSS per preset, measured the same way the Python numbers
  were measured (maxrss on the render process). acceptance:
  worst preset ≤ ~150 MB at 1920×1280, typical preset ≤ ~90 MB
  (§3). report the numbers per preset, not just the max.
- render time per preset at 1200px and 1920×1280, compared
  against the Python float32 build. expectation: Rust is
  faster on the loop-heavy effects (ascii, sine_warp, automata)
  and comparable elsewhere. a slower effect is a finding to
  record, not a blocker, unless it breaks the 60 s timeout.

### 6.4 go / no-go per effect

a checklist, one row per effect: contract checks (6.1) +
vibes check (6.2) + memory/time (6.3). an effect is green only
when all three rows are ticked. the Rust core does not replace
the Python engine in production until every effect in the
shipped presets is green (§7). an effect that is not green
blocks cutover for the presets that use it — the flag stays
off for those renders, not for the whole engine.

## 7. rollout — feature-flagged, no big-bang swap

1. **crate builds, no traffic.** the crate compiles, the shim
   imports it, the Python engine remains the only renderer.
   RNG-stream and blend-vector tests run in CI (or the local
   test run — whichever the repo uses).
2. **differential testing offline.** the verification plan (§6)
   runs against the Python engine as reference. effects go
   green one at a time; nothing user-facing changes.
3. **opt-in per render.** env var `GIGGLE_RUST_CORE=1` on the
   box (and a per-render opt-in the shim honours) routes renders
   through Rust. the default stays Python. the builder's dry-run
   and the bot's renders follow the same flag.
4. **default Rust, Python fallback on error.** the flag flips:
   Rust is the default, and any Rust render error (or any
   effect not yet green) falls back to the Python engine for
   that render, logged. this is the soak period — watch memory
   (the 1 GB box), timeouts, and oz's in-Discord renders.
5. **cutover.** criteria: every effect green (§6.4), memory/time
   measured and inside §6.3, the full 77-preset suite
   re-baselined from the Rust engine (the new baseline replaces
   the Python one; the Python renders are kept as reference
   images for the vibes review, not as hashes), the builder
   dry-run green through Rust, no open P0. then the flag is
   removed and Rust is the engine.
6. **removal.** the Python engine (`gigglebitch/core.py`,
   `gigglebitch/filters/`, `gigglebitch/blend.py`, the Python
   `Pipeline`) is deleted. the DSL, the API, the store, the
   builder, and the bot never knew it was there — only the shim
   changes, and the shim goes away with it. keep the Python
   engine in git history, not in the tree.

the three queued Python changes (§0) land before step 1 — they
are the last Python-engine work, and they make the Python
reference honest (correct feedback, half the memory) for the
§6 comparisons.

## 8. Glitché parity in the Rust core

**the Rust core is where parity lands, not the Python engine.**
the reference is the classic-26 parity map
(`~/workspace/glitch-research/glitche-parity-map-2026-12-05.md`,
oz's goal Dec 5, 2026: feature parity with Glitché's filters
where possible). the map's "gigglebitch today: 18 effects" count
predates `blur`/`edges`/`invert` landing — the registry now
lists 29 (21 ported + 8 parity, Dec 5, 2026).

**status, Dec 5, 2026 — the first build is done.** the
missing-easy set below is implemented in
`rust/gigglebitch-core/src/effects/parity.rs`, registered in
`primitives.json` + `PARAM_RANGES`, with python-side stubs in
`gigglebitch/filters/parity.py` that raise a clean rust-only
error. they render only with `GIGGLE_RUST_CORE=1` until cutover.
`scan` was built (a swipe-smear effect, not left partial), and
the `vhs` + `glitch` composite presets ship as files under
`rust/gigglebitch-core/presets/` (verified through rust only,
seeded into the global store at cutover). the emoji decision from
the table landed as the Noto Emoji fallback font (§4.3) — emoji
palettes render in the cell colour, monochrome outlines, no
colour emoji. the deferred list below is unchanged: the 3D
luminance family, liquify, and the six name-only presets stay
deferred, the six still blocked on oz's screen recording.

### first build: the missing-easy ones

these are single straightforward image ops and belong in the
Rust core's first build, alongside the 21 ported effects:

| parity item | Rust effect | notes |
|---|---|---|
| `invert` | already ported (§5) | trivial, done in Python already. |
| `grayscale` | new: `grayscale` | desaturate — luminance mix. trivial. (Glitché's base option under "none".) |
| `pixlt` (pixelate) | new: `pixelate` | downsample into blocks, nearest-neighbour upsample. param: block size in px. easy. |
| `rotate` | new: `rotate` | 90° steps as an effect (distinct from ascii's `rotation` jitter axis, which tilts glyphs). param: quarter-turns (or degrees, restricted to 90° steps). trivial. |
| `mirror` | new: `mirror` | mirror fold. param: axis (`horizontal` / `vertical`). easy. |
| `lcd` | new: `lcd` | multiple offset whole-image copies with colour shifts. adjacent to `channel_shift` but distinct (whole-image copies, not channel offsets). params: copies, offset. easy. |
| `polygon` | new: `polygon` | faceted / kaleidoscope fold. easy-moderate. params: segments / folds. |
| `emoji` | not a new effect: an emoji palette on `ascii` | ascii already takes a palette string; an emoji palette is a charset. **font dependency:** the bundled font (§4.3) will not contain colour emoji glyphs — emoji palettes need either a second (emoji) font in the bundle or a documented fallback (missing glyphs draw blank, as density mode already handles). decide at build time; do not silently draw tofu. |
| `vhs` | composite preset, not an effect | scanline + chroma_drift + noise + wobble bundled. **needs a `noise`/grain effect** (trivial per-pixel random op — add it to the easy list) and a wobble, which is sine_warp's job. ship as a preset once `noise` exists. |
| `scan` (partial) | consider a swipe-smear effect | Glitché's scan smears pixels along a swipe; `row_echo` / `channel_smear` are adjacent, not the same. if the Rust port makes a swipe effect cheap, add it; otherwise leave it partial and say so. |
| `glitch` (partial) | composite preset, not an effect | block_displace + channel_shift + feedback composed. ship as a preset. |

### deferred: the hard ones

- **the 3D luminance family** (`grid` / `lines` / `scene` /
  `pxlgrid` / `glass`) — luminance-as-depth extrusion with 3D
  rotation. nothing in gigglebitch does this; it is the biggest
  lift and the most distinctive Glitché idea. deferred to a
  later build. design note only: when it lands it is one shared
  extrusion core (heightfield → extruded mesh → 3D rotation →
  rasterize) with five presentations — a natural Rust module,
  not five effects. do not design it in this doc.
- **liquify** — freeform push/warp distortion. `sine_warp` is
  adjacent, not the same. deferred; note it as a warp-field
  effect (a displacement field over the image — the same
  machinery as `sine_warp`/`motion`, generalized) when it is
  designed.

### unknown behaviour — blocked on oz, do not guess

**burn, fill, gradient, purple, color, blocks** are name-only
in every source; nobody has documented what they do. oz offered
to make a screen recording tapping through each one and
interacting briefly to demonstrate what it does (no date set —
he does not remember much about them, so the video is discovery,
not recall). **the Rust core must not include any of these
until oz describes them.** do not invent behaviour from the
names. `purple` / `color` / `gradient` / `fill` are probably
tint/grade presets (likely trivial once described); `blocks`
reportedly shows no discernible variation (possibly a no-op or
near-no-op, lowest priority).

name collision, flag it now: Glitché's preset named **blocks**
is unrelated to gigglebitch's **blocks** (the DSL feature, §9).
never use the bare word "blocks" for the Glitché preset in code
or docs without qualifying which one.

### out of scope for stills

**datamosh (video)** — motion corruption across frames.
gigglebitch has no video path; `jpeg_corrupt` is the stills
equivalent. out of scope.

### the rule going forward

new effects land in the Rust core, not in Python. the parity
map is the backlog for that: easy ones in the first build,
hard ones designed separately, unknown ones blocked on oz.

## 9. blocks in the Rust core

blocks are built. oz approved the blocks + aliases spec and
build Dec 5, 2026 01:13 CST; the spec
(`specs/blocks-aliases-design.md`) landed, and the Python
implementation is live (Dec 5, 2026) — the re-check this section
asked for is done, and the findings are below. what follows is
the settled design as recorded in MEMORY.md (Dec 4–5, 2026),
which the Rust port must implement.

### the semantics to port

- a block is a named, parametrized group of filters. a preset
  can be a block of blocks/layers/etc. blocks nest and are
  recursive.
- a block renders against a **snapshot of the canvas as it was
  before the block started**. inner lines render serially in
  definition order, each with its own blend enforced. then the
  group result blends back into the original snapshot with the
  block's blend.
- an inner line can be anything the parser recognizes as a
  valid filter line — an effect name, an alias, a full layer
  line, even a reference to another block.
- a line with no fade is default normal at full strength.
- **sealed-room (oz, Dec 5, 2026 01:04 CST): a block is sealed
  — inner layers only ever see the previous layer's output,
  never the block's base.** future exploration (noted, not
  built): allow effects inside a block to reference the
  block's base, e.g. feedback ghosting against the pre-block
  image. the Rust core must not implement that exploration —
  but the snapshot stack (§9.1) is the structure that would
  support it later, so do not design it away.
- first use case (oz, Dec 5, 2026 00:32 CST): **cel shading —
  edge detection + color inversion + gaussian blur, layered
  with a blend.** this is the acceptance example for blocks
  in the Rust core: a block containing `edges` + `invert` +
  gaussian `blur` with a blend must render as a block.

### 9.1 the snapshot stack

the Rust core implements blocks with the snapshot stack from
§3.2, driven by two pseudo-ops in the flat step list the
Python compiler emits:

- `block_push` — clone the current accumulator onto the
  snapshot stack (one f32 frame, 29.5 MB at 1920×1280). the
  cost of a block is one snapshot per open block; nesting
  depth is the bound, and in practice that is 1–3.
- `block_pop { blend, opacity }` — pop the base, blend the
  accumulated group result into it with the block's blend
  and opacity, and make that the new accumulator. the popped
  base is dropped — the memory is freed, not leaked into the
  next layer.

the Python compiler owns the grammar and the expansion:
aliases expand to layer lines before compilation (the Rust
core never sees an alias — it sees resolved effect steps),
`use` references expand the same way, and the compiler emits
`block_push` / `block_pop` around a block's inner steps. the
Rust core's job is only the stack discipline: push on entry,
pop-and-blend on exit, and never let a snapshot outlive its
block.

### 9.2 history inside a block

history is the serial history of the **current scope**. the
lazy-history snapshot (§0, §3) is taken from the accumulator
before each step, whether or not that step is inside a block.
the sealed-room rule means the block base is **never** pushed
onto history — `feedback` inside a block reads the previous
layer's output *within* the block, never the pre-block image.
if the future-exploration note (effects referencing the block
base) is ever built, it arrives as a new, explicit mechanism —
not by widening history.

### 9.3 what the re-check found (Dec 5, 2026)

the spec landed and the Python implementation is live, so the
grammar, the alias placeholder rules (`?` / `_`), and the
expansion order are settled — they are the blocks spec's job,
and this doc defers to it. the findings:

- **aliases expand before the snapshot push.** the Python
  compiler resolves an alias to a concrete effect layer at
  expansion time, so the Rust core never sees an alias — it
  sees resolved effect steps. the step-list shape in §2 stands.
- **the pseudo-op names are `enter` / `exit` in Python, not
  `block_push` / `block_pop`.** same shape, different names:
  `("enter",)` pushes the snapshot, `("exit", blend_name,
  opacity)` pops the base and blends the group result back
  with the reference line's blend. the Rust core may keep
  `block_push` / `block_pop` as its own names — the mapping is
  one-to-one — but the Python op names are `enter` / `exit`.
- **history records the post-block-exit state.** the Python
  pipeline records the accumulator after every effect step
  **and** after every block exit, so `feedback` after a block
  ghosts against the block's output, not the pre-block state.
  §9.2's rule still holds inside a block (the base is never
  pushed onto history; feedback inside a block reads the
  previous layer's output within the block). the Rust core must
  record the post-block-exit state the same way, or feedback
  after a block will diverge from Python.
- **the acceptance example renders in Python** (cel shading:
  `edges` + `invert` + gaussian `blur`, exit blend
  `soft_light 60%`, byte-identical on repeat at 1200px and
  full res). the Rust port's acceptance is the same stack
  rendering as a block — behavioural, not hash-equal, under
  the no-compat rule.
- **a block with a blend exit is not the flat stack with that
  blend on the last layer.** the exit blends over the
  pre-block snapshot (the original); the flat fade blends over
  the running accumulator. the difference is the point of a
  block, and the Rust port must preserve it — do not
  "simplify" a block into a flat stack.

## 10. open questions

- **JPEG encoder choice.** the `image` crate's JPEG codec vs
  `jpeg-encoder` / `zune-jpeg` — which one, and does its
  quality=92 output keep the corruption window
  (`[400, len-300)`) meaningful for the shipped presets that
  use `jpeg_corrupt`? behaviour must match; bytes need not.
  verify by rendering the 7 presets that use `jpeg_corrupt`
  and reviewing them (§6.2).
- **`fit_array`'s resample.** Python's `fit_array` resizes
  through Pillow with no explicit resample argument — determine
  which filter that actually is and pick the Rust equivalent
  (the `image` crate's `FilterType::CatmullRom` ≈ bicubic is
  the likely match). no compat requirement, but the choice
  should be deliberate, not accidental.
- **dry-run through Rust?** the builder's 128px dry-run render
  (`validate_dsl`, `server.py`) exercises the pipeline on a
  128×128 image. during the transition, should it run through
  Rust, through Python, or through both? recommendation: Rust
  once the core is the renderer (the dry run is just a render),
  with Python as the fallback while the flag is off — but
  decide it when the flag lands, and record the decision.
- **emoji font.** the bundled font (§4.3) will not contain
  colour emoji glyphs. for the `emoji` ascii palette (§8),
  either bundle a second (emoji) font, accept blank glyphs
  with a documented fallback, or defer emoji palettes. decide
  at build time; do not silently draw tofu.
- **rayon parallelism.** start single-threaded per render
  (§2). parallelising per-row/per-effect work with rayon is a
  later optimisation — only where the math is order-independent
  and the RNG draws are pre-partitioned. do not add it to v1.
- **the `~` prefix on some model ids** (from the harness
  accounting design) — unrelated to this crate, listed here
  only so it is not mistaken for an engine question. ignore.
- **blocks spec dependency.** `specs/blocks-aliases-design.md`
  had not landed when this doc was written (§9.3). the block
  port must re-check §9 against it.
- **canny edge detection.** a later multi-stage step
  (gaussian → gradients → non-maximum suppression → double
  threshold + hysteresis), explicitly step two after the five
  single-convolution modes in `edges`. not part of this design
  beyond noting that its gaussian stage reuses `blur`.
- **colour blends (hue, saturation, color, luminosity) and
  dissolve.** deferred in the DSL spec (§1.4) — colour-space
  work and a stochastic blend respectively. if they land in
  the Rust core, they are new `blend.rs` entries, not a
  redesign.
