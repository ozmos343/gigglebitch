# locational jitter for `ascii` / `ghost_ascii`

**status:** design spec, discussion document. no code has been written against it.
**companion spec:** `set-palettes-density-ordered.md` — a different axis of the same
effects (how a character is *chosen*); this spec is about *where* the chosen character
is drawn. the two compose: a jittered render can use a ramp palette, a density-ordered
set palette, or any other palette mode.

## tl;dr

today `stochastic=true` wobbles *which* glyph a cell gets; every glyph is still drawn
exactly on the grid. this spec adds a `jitter` param (float, `0.0` to `1.0`, default
`0.0`, in cell units) that offsets each glyph's draw position by a random amount up
to `jitter` cells in x and y, drawn from a dedicated random stream so enabling jitter
never changes which glyphs are picked and never changes existing renders. `0.0` is
byte-identical to today. past about `0.5` glyphs start overlapping their neighbours;
that is the aesthetic, not a bug, and PIL clips anything that runs off the canvas edge.

## 1. the problem, in oz's words

stochastic today is *value* jitter: it wobbles which character a cell picks, a normal
distribution around the brightness value. positions are still perfectly on grid — every
glyph is drawn at exactly `cell * column, cell * row`. locational jitter is a different
axis: each glyph drawn at its cell origin plus a random offset, so the grid dissolves.

## 2. how the engine works today (verified against the code)

all references are to `~/workspace/gigglebitch-api/gigglebitch/filters/ascii.py` unless
stated otherwise.

- `Ascii.__init__` takes `palette="dense", detector="lightness", cell=10,
  font_size=None, color=True, bg=(0, 0, 0), stochastic=False`. `GhostAscii` subclasses
  it and adds `dim=0.35, glyph_opacity=1.0`; it inherits `render_glyphs` wholesale.
  any param added to `Ascii` therefore lands on both effects for free.
- `render_glyphs` builds the output canvas at exactly `cols * cell` by `rows * cell`,
  where `cols = w // cell`, `rows = h // cell`. any leftover strip (`w % cell`,
  `h % cell`) is dropped when the canvas is resized back to `(w, h)` with
  `Image.NEAREST` in `apply`.
- the font size is `font_size or int(cell * 1.4)`, drawn with Menlo if installed,
  otherwise PIL's default font.
- the cell loop is row-major (`for r ... for c ...`). for each cell it averages the
  detector field over the cell, then picks the glyph index:
  - deterministic: `idx = min(int(v * (len(chars) - 1) + 0.5), len(chars) - 1)`
  - stochastic: `idx = int(np.clip(np_rng.normal(v * (len(chars) - 1), 1.2), 0, len(chars) - 1))`
- a space character is skipped (`if ch == " ": continue`) — nothing is drawn.
- the glyph is drawn at exactly `(c * self.cell, r * self.cell)` with
  `draw.text(..., font=font)`. there is no offset anywhere in the current code.
- the random stream: `np_rng = np.random.default_rng(rng.randrange(2**31))`, where
  `rng` is the per-step `random.Random` derived in `Pipeline.run`
  (`gigglebitch/core.py`): `random.Random(hash((self.seed, i, fx.name)) & 0xffffffff)`.
  that derivation is why `PYTHONHASHSEED=0` is load-bearing — tuple `hash()` is
  salted per process. stochastic draws one `np_rng.normal` per cell, in row-major
  order, so the sequence of glyph choices is fully determined by the seed.
- `GhostAscii.apply` calls the same `render_glyphs`, then composites the glyphs
  over a dimmed copy of the input: `base = arr * self.dim`, with a mask from the
  glyph layer times `glyph_opacity`. jittered glyphs therefore jitter over the dimmed
  base exactly as unjittered ones do; no separate ghost path is needed.
- validation today (`server.py`, `validate_dsl`) is compile via `gigglebitch/dsl.py`
  plus a 128x128 dry-run render. the engine constructors themselves do **not**
  enforce the ranges in `primitives.json` — an out-of-range float is accepted unless
  the render fails. any range on a new param needs enforcing at the API/builder
  layer if it is meant to be a hard limit, not just documentation.

## 3. the proposal

### 3.1 the param

| field | value |
|---|---|
| name | `jitter` |
| type | float |
| range | `0.0` to `1.0` |
| default | `0.0` |
| unit | cell units — a fraction of `cell`, not pixels |
| effects | `ascii` and `ghost_ascii` (inherited; one implementation in `Ascii`) |

semantics: for each drawn glyph, draw at `(c * cell + dx, r * cell + dy)` where
`dx` and `dy` are each drawn uniformly from `[-jitter * cell, +jitter * cell]`.
so `jitter=0.25` lets a glyph wander a quarter of a cell in any direction,
`jitter=0.5` lets it reach the edge of its own cell, `jitter=1.0` lets it land
anywhere in a neighbouring cell.

**why cell units, not pixels:** every other spatial quantity in these effects is
already cell-relative (`cell` itself, `font_size` defaults to `1.4 * cell`), and
a pixel value would have to be retuned every time `cell` changes. a fraction of
the cell means `jitter=0.5` means the same thing at `cell=6` and `cell=20`. the
counter-argument is that pixel jitter is easier to reason about in absolute terms
("wobble by 3px"), but it couples the param to a second param, which is exactly
the kind of thing that makes presets fragile when `cell` is changed later.

**why a single scalar, not per-axis:** one number is the whole point of the param —
"how off-grid is this". per-axis (`jitter_x` / `jitter_y`) doubles the surface for
a distinction almost nobody will use: horizontal-only scatter is a real look
(loose typesetting drifts sideways more than vertically), but it can be added later
as two params that default to `jitter` when unset. v1 ships the scalar.

**why uniform, not normal:** stochastic already uses a normal distribution for
glyph *choice*, and its failure mode is unbounded tails — clipped at the palette
ends, which is harmless there. for *position*, an unbounded tail means a glyph
occasionally lands two cells away, which reads as a mistake rather than a texture.
uniform bounds the scatter to exactly the neighbourhood the user asked for, and
the maximum displacement is a guarantee, not a hope. if a softer falloff is wanted
later, a triangular distribution (sum of two uniforms) keeps the same bound with a
centre bias — but v1 does not need it.

### 3.2 randomness, seeding, determinism

this is the part that has to be exactly right, because the whole engine's promise
is "same seed + same DSL = same image".

- jitter draws come from a **dedicated stream**, separate from the stochastic stream.
  concretely: in `render_glyphs`, alongside the existing
  `np_rng = np.random.default_rng(rng.randrange(2**31))`, derive a second generator
  `j_rng = np.random.default_rng(rng.randrange(2**31))` from the same per-step `rng`.
  two consecutive `randrange` calls on one `random.Random` are deterministic, so the
  two streams are independent but both fully seed-determined.
- **why separate streams:** if jitter drew from the same `np_rng` as stochastic,
  turning jitter on would shift every subsequent stochastic draw and change *which*
  glyphs appear. with separate streams, enabling jitter changes only positions, and
  enabling stochastic changes only glyph choices. the two axes stay orthogonal, which
  is the entire premise of the spec.
- **draw order:** one `dx` and one `dy` per cell, in the existing row-major loop
  order, drawn for **every** cell — including cells whose character is a space and
  therefore draws nothing. drawing for space cells too keeps the stream position
  independent of palette content: changing the palette (and therefore which cells
  are blank) must not reshuffle the positions of the glyphs that do draw. this is
  the same reason stochastic draws once per cell unconditionally today.
- **draws only happen when `jitter > 0`.** when `jitter == 0.0` (the default) no
  jitter draws are consumed at all, and no offset is applied. combined with the
  separate stream, this is what makes `jitter=0.0` byte-identical to today's output:
  the stochastic stream is untouched, the draw coordinates are untouched.
- a different seed gives different scatter, because both streams ultimately derive
  from the per-step `rng`, which derives from `(seed, step index, effect name)` in
  `Pipeline.run`. note the existing caveat, unchanged by this spec: that derivation
  uses `hash()` on a tuple, so determinism across processes still depends on
  `PYTHONHASHSEED=0`, as it does for every other seeded behaviour in the engine.

### 3.3 interaction with the rest of the effect

- **stochastic:** orthogonal by construction (§3.2). `stochastic=true jitter=0.5`
  scrambles both *which* glyph and *where* it sits; either alone is a subtler effect.
  the builder's model prompt must describe them as two different words for two
  different things (see §5) — today the registry describes stochastic as "random
  jitter to which glyph is picked", and that wording is now actively confusing next
  to a param literally called `jitter`. the stochastic description should be
  reworded to "random wobble in glyph choice" when `jitter` lands.
- **cell size:** the offset scales with `cell`, so small cells give fine scatter and
  large cells give chunky scatter at the same `jitter` value. the glyph *size* does
  not change — `font_size` is untouched — so at large `cell` with high `jitter` the
  glyphs are small marks wandering in big cells, which is a distinct look from
  small cells with high jitter (dense, colliding text).
- **font_size:** independent. a large `font_size` with high `jitter` is where
  overlaps get heavy, because the glyphs are bigger than their wander radius.
- **ghost_ascii (`dim`, `glyph_opacity`):** inherited behaviour, no special case.
  the mask in `GhostAscii.apply` is computed from the jittered glyph layer, so the
  dimmed base shows through exactly where jittered glyphs are *not*. at high
  jitter the mask gets ragged edges, which suits the ghost look.
- **colour:** unchanged — the colour is sampled from the cell the glyph *belongs*
  to, not the position it lands on. a glyph that wanders into its neighbour keeps
  its own cell's colour. that is the correct behaviour (the colour is a property
  of the source cell), but it is worth stating, because the alternative — sampling
  colour at the landing position — would be a different, noisier effect.

### 3.4 past 0.5: overlap, collision, clipping

- at `jitter <= 0.5` glyphs stay within (or just touching) their own cell's bounds.
  the grid is still faintly visible as an alignment, just loosened.
- past `0.5`, glyphs overlap neighbours and collide. glyphs are drawn in row-major
  order, so later cells paint over earlier ones where they overlap. that ordering
  is deterministic per seed, and it is part of the look — but it means the *last*
  drawn glyph wins a collision, which biases the bottom-right of any clump. worth
  knowing, not worth fixing in v1.
- **clipping:** PIL's `draw.text` clips at the canvas edge, so a glyph that wanders
  off the canvas is partially drawn or not drawn at all, with no error. glyphs near
  the right and bottom edges can wander into the dropped strip (`w % cell`,
  `h % cell`) and vanish in the `NEAREST` resize back to `(w, h)` — a real but tiny
  effect (at most one cell wide). no extra clipping or wrapping is specified: glyphs
  do not wrap to the opposite edge, and the canvas is not enlarged to contain them.
- **readability:** past ~0.7 the image stops reading as text-art and starts reading
  as scattered marks. that is a legitimate endpoint, not a failure — but the
  cheat sheet should say so, so people don't file it as a bug.

## 4. DSL syntax

one line, same as every other layer. `jitter` is a float param on `ascii` and
`ghost_ascii`; the existing `a..b` range syntax works for it (it rolls from the
same per-step rng at parse time in `gigglebitch/dsl.py`, `parse_value`).

```
# grid as today — byte-identical output
ascii palette=dense cell=10

# loosened grid, glyph choice still deterministic
ascii palette=dense cell=10 jitter=0.25

# half a cell of wander, noisy glyph choice too
ascii palette=dense cell=10 stochastic=true jitter=0.5

# full scatter over the dimmed photo — the grid is gone
ghost_ascii palette=wet_socks dim=0.35 jitter=1.0
```

validation: `jitter` must be a float in `0.0..1.0`. note the standing gap (§2):
the engine does not enforce registry ranges, so a value like `jitter=2.0` would
currently be accepted by the constructor and would simply scatter further. the
API layer (`validate_dsl` in `server.py`, compile + 128px dry-run) is the place to
reject it, if rejection is wanted at all — see the open question on the max range.

## 5. registry, cheat sheet, builder prompt

registry entry (`primitives.json`, added to the `params` of both `ascii` and
`ghost_ascii`, same shape as the existing params):

```json
{
  "name": "jitter",
  "type": "float",
  "default": 0.0,
  "range": "0.0 to 1.0",
  "description": "how far each glyph wanders from its grid position, in cell units. 0 is the grid as it is now, 0.5 lets a glyph reach the edge of its cell, 1.0 lets it land in a neighbouring cell. past 0.5 glyphs overlap and collide. this moves glyphs; stochastic changes which glyph is picked."
}
```

and the existing `stochastic` description on both effects should be reworded from
"true adds random jitter to which glyph is picked" to "true adds a random wobble
to which glyph is picked, so the text looks noisier and less uniform" — the word
"jitter" must mean one thing.

cheat-sheet wording (for `DSL-CHEAT-SHEET.md`, in the `ascii` / `ghost_ascii`
sections and a short note under the palette table): "`jitter=0.0..1.0` moves each
glyph off its grid position by up to that many cells. `0` is the grid. `0.5` is
loosened. `1.0` is scattered. it is position only — `stochastic` is the one that
changes which glyph appears."

builder prompt implications: the model prompt (built from `primitives.json` in
`builder.py`) gets the new param automatically once the registry entry exists, but
the prompt's prose must keep the two concepts apart — "jitter moves glyphs,
stochastic picks glyphs" — because a model that conflates them will reach for
`stochastic` when the user asks for an off-grid look, and vice versa. the turn
validation (compile + dry-run render) already covers a bad `jitter` value the same
way it covers any bad param.

## 6. test plan

1. **determinism:** same seed + same DSL with `jitter=0.5` renders byte-identical
   twice, and byte-identical across a process restart (`PYTHONHASHSEED=0`).
2. **jitter 0 is today:** `ascii palette=dense jitter=0.0` renders byte-identical
   to `ascii palette=dense` on the demo tower, at 1200px and at full res.
3. **jitter changes output:** `jitter=0.5` and `jitter=1.0` both differ from
   `jitter=0.0`, and differ from each other, on the same seed.
4. **orthogonality:** `stochastic=true jitter=0.0` vs `stochastic=true jitter=0.5`
   pick the same glyphs — verifiable by rendering with `jitter=0.5` and checking
   the multiset of drawn glyphs matches the `jitter=0.0` render (positions differ,
   glyph counts do not).
5. **different seed, different scatter:** same DSL, seed 343 vs seed 344, renders differ.
6. **range validation:** `jitter=1.5` and `jitter=-0.1` rejected at the API layer
   (or accepted-and-documented, per the open question — the test must match the
   decision, not assume it).
7. **ghost_ascii + jitter:** renders, glyphs jitter over the dimmed base, mask
   follows the jittered glyphs, no error at `jitter=1.0`.
8. **range syntax:** `jitter=0.2..0.6` rolls deterministically from the seed.
9. **registry:** `primitives.json` carries the entry on both effects; the builder
   prompt includes it.

## 7. open questions for oz

1. **distribution — uniform or normal?** DECIDED (oz, Dec 4, 2026): do not force
   one — offer them as options. a distribution parameter (e.g.
   `jitter_dist=uniform|normal|triangular`) picks the shape per call; uniform
   is the default (bounded scatter, a glyph can only wander as far as you said),
   normal matches stochastic's flavour with unbounded tails, triangular is the
   middle ground.
2. **should jitter also wobble cell size or rotation?** DECIDED (oz, Dec 4, 2026):
   rotation, yes — it is a cool axis to have, ship it as part of jitter (each
   glyph tilted a few degrees; needs per-glyph image rotation, not just an
   offset). size wobble stays out of v1 unless asked for.
3. **max range — hard cap at 1.0, or allow more?** DECIDED (oz, Dec 4, 2026): no
   hard cap — let the user do whatever they want as long as it doesn't break
   anything (oz's standing philosophy). only limits that prevent a break
   (a crash, an explosion in time/memory) earn a cap; `jitter=2.0` and beyond
   are valid looks.
4. **ascii only, or any other effect that draws on a grid?** recommended: ascii
   family only for v1. the other grid-ish effects already have their own displacement
   (`block_displace` moves blocks, `voronoi_shatter` moves shards, `feedback`
   shifts echoes) — jitter as a concept belongs to glyph placement, and bolting it
   onto `dither` or `pixel_sort` would be a different feature wearing the same name.
5. **per-axis jitter (`jitter_x` / `jitter_y`)?** recommended: not in v1; revisit if
   horizontal-only drift turns out to be a look you keep reaching for.
