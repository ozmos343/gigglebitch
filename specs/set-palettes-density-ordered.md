# set-palettes / density-ordered palettes

**status:** design spec, discussion document. no code has been written against it.
**companion spec:** `ascii-locational-jitter.md` — a different axis of the same
effects (where a glyph is *drawn*); this spec is about *which* glyph is chosen
and what constrains that choice. the two compose: a density-ordered palette can
be rendered on a jittered grid, and vice versa.

## tl;dr

today a palette is an ordered ramp string, darkest to brightest, and the detector's
brightness value indexes into it by position. this spec adds *modes* for reading
that same string: `ramp` (today's behaviour, the default), `density` (the engine
measures how much ink each glyph actually covers and sorts the set by that, so an
alphabet set orders itself — `i` dark, `m` bright — because the glyphs decide, not
the alphabet), `second` (a second detector field picks which character from a band
around the brightness value), and `bag` (brightness sets the odds, any character
can appear anywhere, generalising the existing stochastic wobble). the mode lives
on the effect call (`palette_mode=...`), not on the saved palette — a saved palette
stays just a character string, and one palette can be read several ways in different
presets. ship `density` first; `second` and `bag` are designed here but deferred.

## 1. the problem, in oz's words

today a palette is an ordered ramp string, darkest to brightest, and the detector's
brightness value indexes into it by position. oz imagined a palette that contains a
whole set of characters — the whole ascii alphabet, say — where which character goes
where is constrained by *something other than position in the string*.

the point to be blunt about: under today's model, an alphabet palette is meaningless.
the mapping is `idx = v * (len(chars) - 1)`, so `abcdefghijklmnopqrstuvwxyz` would map
brightness to alphabet order — `a` dark, `z` bright — which is arbitrary and would
look like noise. the set needs a different mapping, not a different palette. this
spec designs three mappings and says which one to ship first.

## 2. how the engine works today (verified against the code)

all references are to `~/workspace/gigglebitch-api/gigglebitch/filters/ascii.py` unless
stated otherwise.

- `PALETTES` is a dict of 16 name-to-string mappings. every string is hand-ordered
  darkest to brightest by whoever wrote it: `dense` (` .:-=+*#%@`) is a greyscale
  ramp, `brutal` (` .#`) is nearly binary, `meat_printer` (` ░▒▓█`) is block
  shading, `braille_fog` (` ⠁⠃⠇⠧⠷⠿`) is braille dots of increasing density.
- `Ascii.resolve_palette` looks the name up in `PALETTES` and falls back to `dense`
  for unknown names. the API layer (`server.py`, `resolve_custom_palettes` /
  `palette_context`) already prevents that fallback leaking through: unknown palette
  names raise a `ValueError` naming the palette, and custom palettes saved in sqlite
  are injected into the engine's `PALETTES` dict for the duration of a render.
- `render_glyphs` measures a field per cell with the chosen detector
  (`gigglebitch/detectors.py`: `lightness` = channel mean, `darkness` = inverted mean,
  `saturation` = channel max minus min, `edges` = gradient magnitude normalised by
  the image maximum), averages it over the cell to a value `v` in roughly `0..1`,
  and picks `chars[min(int(v * (len(chars) - 1) + 0.5), len(chars) - 1)]`.
- `stochastic=true` replaces the fixed index with a normal draw:
  `np.clip(np_rng.normal(v * (len(chars) - 1), 1.2), 0, len(chars) - 1)`, one draw
  per cell in row-major order from `np_rng = np.random.default_rng(rng.randrange(2**31))`.
- the font is Menlo if installed, otherwise PIL's default font, at
  `font_size or int(cell * 1.4)`. glyphs are drawn with `draw.text` at the cell
  origin. a space character draws nothing.
- custom palettes as built (already in `server.py` / `store.py`): a saved palette is
  a name plus a character string, validated by `validate_palette_chars` — 2–16
  characters, no control characters or newlines, at least one non-space character —
  stored in sqlite with layers user > server > global, the same scoping as presets.
  the 16 builtins are the global layer and cannot be overwritten or deleted; a
  custom palette whose name collides with a builtin is rejected.
- validation today (`server.py`, `validate_dsl`) is compile plus a 128x128 dry-run
  render. the engine constructors do **not** enforce the ranges in `primitives.json`.

## 3. the proposal

### 3.1 the mode lives on the effect call, not on the palette

new param on `ascii` and `ghost_ascii`:

| field | value |
|---|---|
| name | `palette_mode` |
| type | enum |
| values | `ramp`, `density`, `second`, `bag` |
| default | `ramp` |

**why on the call:** a saved palette is just a character string, and the mode is a
statement about how that string is *read*. the same saved alphabet set should be
usable as a density ramp in one preset and as a probability bag in another, without
saving two copies of the same string under two names. presets are DSL text, and the
DSL line is the unit of reuse — the mode rides on the line that uses the palette,
next to `detector=` and `cell=`, where a reader can see it. the alternative (a mode
saved with the palette, e.g. a column on the palette row) forks one palette into
two objects the moment someone wants a second reading of it, and it makes the
share/ownership story more complicated for no benefit: sharing a palette would
have to carry its mode, and a server copy could disagree with the personal original.

the honest cost of this choice: save-time validation cannot know the mode, so any
limit that depends on the mode (notably the character-count limit, §3.5) has to be
a single global limit instead of a per-mode one. that cost is accepted here and
named as an open question (§7.2) — if oz would rather have mode-on-palette, the
limit question resolves the other way.

### 3.2 mode 1 — `density` (ship first)

**the mapping.** before rendering, the engine measures each distinct character in
the palette string: render the glyph and count how much ink it covers. sort the
characters by measured ink, ascending — least ink is darkest, most ink is brightest.
the sorted order *becomes* the ramp, and the existing brightness indexing applies
unchanged. the string is a set; the glyphs decide the order.

**the measurement, concretely.** for each distinct character (duplicates in the
string collapse — see below):

1. render the character once, alone, at a fixed size — 64px, on a white bitmap
   large enough to contain it (e.g. 64x64, using the same font resolution as the
   render path: Menlo if installed, otherwise PIL's default font, at that size).
2. ink coverage = (number of non-white pixels) / (total pixels). this is a single
   number per glyph, `0.0` to `1.0`.
3. sort ascending by ink. ties are broken by **original string order** (a stable
   sort over the string as written) — deterministic, and it gives the palette
   author a lever: listing order breaks ties.
4. cache the result per `(font identity, character)` in-process, so the measurement
   happens once per unique character per process lifetime, not once per render.
   measuring 26 characters is 26 tiny renders at first use — milliseconds, unnoticeable
   against a render that draws tens of thousands of glyphs. the cache key must
   include the font: Menlo's `m` and the default font's `m` do not cover the same ink.

**what the alphabet looks like under this.** the exact order depends on the font and
is therefore something to measure, not assert — but the shape is predictable: `i`,
`l`, `'` and `.` near the dark end (little ink), `m`, `w`, `g`, `@`-ish heavy
glyphs near the bright end. the spec deliberately does not print a claimed ordering
for any font; the test plan (§6) requires measuring it rather than assuming it.

**spaces and duplicates.** a space has zero ink and is the legitimate darkest
character — it means "draw nothing" — so space is special-cased: it always stays
first in the sorted order, never dropped, never sorted by measurement. other
duplicate characters in the string are redundant under density mode (the same glyph
measured twice sorts to the same place); duplicates are collapsed to one entry
before sorting. under `ramp` mode duplicates are meaningful (they widen a brightness
band — `sparse` is `  ..::##@@` precisely because the doubled characters stretch
the dark end), so collapsing happens only under `density`.

**a glyph the font lacks.** this is the sharp edge. a missing glyph renders as
nothing (blank, or a box/tofu in some fonts — PIL's default font draws a blank for
most missing codepoints), so its measured ink is ~0 and it would sort darkest and
then draw blank everywhere it lands — dead brightness bands that look like holes.
specified behaviour: any non-space character measuring zero ink is **dropped from
the effective ramp** and reported as a warning. the warning surfaces at validation
time (`validate_dsl` in `server.py` gains a warnings channel — the dry-run render
already executes the measurement path, so the warnings can be collected there and
returned alongside the accepted DSL, the same way a font note is already returned
on palette save). dropping is preferred over keeping-with-a-warning because a kept
blank glyph silently eats a slice of the brightness range; dropping keeps the ramp
honest. the palette author still sees the warning and can remove the character.

**what happens to the 16 builtins under density mode.** they are hand-ordered by ink
already, so density mode should *mostly* agree with their hand order — that is the
point of the check, not an assumption. the spec requires a comparison, not a belief:
a script (or a test) density-sorts each builtin string and diffs the result against
the hand order. expected: `dense`, `sparse`, `brutal`, `meat_printer`, `moth_ball`
agree exactly or nearly (their characters are unambiguous ink ramps). likely
disagreements: `baroque` and `liturgical` (punctuation ink is font-dependent and
hand-ordering punctuation by eye is guesswork), `debt` (currency marks), `phoneme_soup`
(IPA glyphs, font-dependent). a disagreement is informative, not a failure — it
means the hand order was a guess and the measurement is the correction. builtins
keep their hand order under `ramp` mode regardless; `density` mode reorders them,
and that is the feature working as intended.

### 3.3 mode 2 — `second` (deferred)

**the mapping.** brightness picks *how dark* the cell is; a second field picks
*which* character from a band around that brightness. concretely: brightness `v`
gives a centre index `i = v * (n - 1)`; take a band of 3 neighbouring characters
(`i - 1, i, i + 1`, clamped to the palette ends); the second field `u` (also `0..1`,
averaged over the same cell) picks within the band — `u < 1/3` takes the darker,
`u > 2/3` the brighter, middle takes the centre. the band width is fixed at 3 for
v1 of this mode; it is a parameter only if someone asks for it.

**which second fields are actually measurable.** only what the existing detectors
in `gigglebitch/detectors.py` can produce: `saturation` (channel max minus min) and
`edges` (gradient magnitude, normalised by the image maximum) are real candidates.
`lightness` and `darkness` are not useful as a second field — they are the same
measurement as the brightness field, just possibly inverted, so the "second" choice
would just re-derive the brightness. **hue is not available**: there is no hue
detector in the engine, and adding one is a separate piece of work (an HSV
conversion plus a circular statistic — hue is an angle, not a `0..1` ramp, so it
needs its own handling). the spec does not pretend hue exists.

new param for this mode:

| field | value |
|---|---|
| name | `second_detector` |
| type | enum |
| values | `saturation`, `edges` |
| default | `saturation` |

`saturation` is the default because it is the more legible of the two: saturated
cells get the brighter character in the band, grey cells the darker one, which reads
as colour driving texture. `edges` gives detail-heavy cells the brighter character,
which reads as sharpness driving texture.

**when it does nothing.** if `palette_mode` is not `second`, `second_detector` is
ignored (accepted, no effect, no error — the same way an unused param behaves
elsewhere in the engine). if the palette has fewer than 3 characters, the band is
the whole palette and the mode degrades gracefully rather than erroring.

### 3.4 mode 3 — `bag` (deferred)

**the mapping.** the palette is a weighted bag. brightness `v` defines a probability
distribution over the characters: weight of character `i` is proportional to
`exp(-((i / (n - 1) - v) ** 2) / (2 * sigma ** 2))` with `sigma = 0.2` fixed for
v1 of this mode, and the character for the cell is drawn from that distribution
using the same `np_rng` stream stochastic uses today. any character can appear at
any brightness, but the odds are brightness-weighted — a dark cell will *usually*
draw a dark character and will *sometimes* draw a bright one. this is the existing
stochastic wobble generalised: stochastic today is a normal draw around the
brightness index with a fixed spread of 1.2 index units; `bag` is the same idea
with the spread expressed as a fraction of the palette and the palette treated as
a set rather than a ramp.

**composition with stochastic.** `bag` subsumes stochastic. if both are set,
`bag` wins and `stochastic` is ignored, with a validation warning saying so.
having two different normal draws fighting over the same choice would be a bug
factory; one draw, one distribution.

**the parameter that is deliberately not added in v1:** `sigma` (the spread) is
fixed at `0.2`. a `palette_spread` param is the obvious next step and is listed as
an open question (§7.4) — but a mode with one fixed spread is shippable and
understandable, and the spread can be tuned from experience rather than guessed
up front.

### 3.5 size limits — the 2–16 rule has to change

`validate_palette_chars` in `server.py` currently enforces 2–16 characters. that
limit was written for ramps, where a 26-character ramp is mush (each brightness
step is a tiny slice, and hand-ordering 26 characters by ink is not a job for a
human). a set-palette is different: a 26-character alphabet set, or 36 with digits,
is the entire point. specified: **raise the global cap to 64 characters** for saved
palettes, keeping the other rules (no control characters or newlines, at least one
non-space character). the engine itself imposes no length cap — `render_glyphs`
indexes `chars[...]` for any length — so this is a validation change only, in one
place. the cheat sheet should say plainly that ramps work best short (2–12
characters) and sets can be long, because the failure mode of a long ramp is a
mushy image, not an error. this is the direct consequence of §3.1's mode-on-call
decision: the save cannot know the mode, so the cap cannot be per-mode. if oz
prefers mode-on-palette instead, the cap can stay 16 for ramps and go to 64 for
sets — see §7.2.

### 3.6 how this interacts with the custom palettes build already underway

the custom palettes build (named palettes saved like presets, sqlite, layers
user > server > global, already in `server.py` / `store.py`) needs **no schema
change** for this spec. a saved palette remains a name plus a character string;
the mode is not stored, it is written on the DSL line that uses the palette. that
means:

- existing saved palettes work under all four modes with no migration.
- the 16 builtins are readable under `density` / `second` / `bag` exactly like a
  custom palette is — the mode does not care where the string came from.
- `/palette save` gains no new fields. the only change is the raised character cap
  (§3.5) and the font warning behaviour on save: a save-time note that a character
  may not render in the render font (the `FONT_NOTE` already returned on save says
  coverage cannot be checked — under density mode the render *does* measure ink,
  so the warning moves from "cannot be checked" to "checked at render, dropped
  characters will be reported", and the save response should say that).
- the builder's model prompt (built from `primitives.json`) gains the new params
  automatically once the registry entries exist; the prose needs the one-line
  distinction per mode (§5), because a model that thinks `density` reorders the
  string at save time will invent behaviour that does not exist.

## 4. DSL syntax

`palette_mode` and `second_detector` are ordinary params on `ascii` and
`ghost_ascii`; the existing `a..b` range syntax does not apply to enums.

```
# today's behaviour, unchanged — ramp is the default
ascii palette=dense cell=10

# the alphabet, ordered by measured ink. the glyphs decide.
ascii palette=alphabet cell=10 palette_mode=density

# same alphabet as a probability bag — any letter anywhere, odds by brightness
ascii palette=alphabet cell=10 palette_mode=bag

# brightness picks the band, saturation picks within it
ascii palette=dense cell=10 palette_mode=second second_detector=saturation

# density mode over the dimmed photo — ghost_ascii inherits everything
ghost_ascii palette=alphabet cell=12 palette_mode=density

# explicit ramp on a custom palette — the set is read as a hand-ordered ramp
ascii palette=my_ramp cell=10 palette_mode=ramp
```

validation: `palette_mode` must be one of `ramp | density | second | bag`;
`second_detector` must be `saturation | edges`. unknown mode → clean 400 naming
the mode (the API's `validate_dsl` path — compile + dry-run — already raises for
unknown enums the same way it raises for unknown palettes). `palette_mode=bag` with
`stochastic=true` → accepted with a warning that stochastic is ignored.

## 5. registry, cheat sheet, builder prompt

registry entries (`primitives.json`, added to the `params` of both `ascii` and
`ghost_ascii`):

```json
{
  "name": "palette_mode",
  "type": "enum",
  "default": "ramp",
  "values": ["ramp", "density", "second", "bag"],
  "description": "how the palette string is read. ramp: characters in written order, darkest to brightest (today's behaviour). density: the engine measures each glyph's ink and sorts the set by it, so an alphabet orders itself. second: brightness picks a band of 3 characters, a second detector picks within it. bag: brightness sets the odds and any character can appear."
}
```

```json
{
  "name": "second_detector",
  "type": "enum",
  "default": "saturation",
  "values": ["saturation", "edges"],
  "description": "only used with palette_mode=second: which field picks the character inside the brightness band. saturation picks by how colourful the cell is, edges by how much detail it has."
}
```

and the existing `palette` param description on both effects should gain one
sentence: "a palette is a character string; how it is read depends on
palette_mode — as a hand-ordered ramp, or as a set."

cheat-sheet wording (for `DSL-CHEAT-SHEET.md`, replacing the current palette
introduction, which says only that characters are darkest to brightest): keep the
existing table of the 16 builtins exactly as it is, and add a section after it —
"a palette is a set of characters, and `palette_mode` decides how the set is read.
`ramp` (default) reads them in written order, darkest to brightest.
`density` measures each glyph's ink and sorts the set by it — an alphabet orders
itself. `second` lets a second measurement pick within a brightness band.
`bag` turns brightness into odds. the mode is written on the layer that uses the
palette, not saved with the palette."

builder prompt implications: the model prompt gets the new params from the registry,
but the prompt prose must state the one fact a model will otherwise get wrong —
that `density` measures at *render* time with the *render* font, so the ordering
is font-dependent and must not be asserted in advance. a model that claims "under
density mode the alphabet orders as ..." without measuring is inventing. the turn
validation (compile + dry-run render) covers bad modes the same way it covers any
bad param, and the warnings channel (§3.2) is how dropped glyphs reach the user.

## 6. test plan

1. **density ordering matches hand-computed ink order:** pick a known set (e.g.
   `" .:-=+*#%@"` and `"abcdefghijklmnopqrstuvwxyz"`), measure each glyph's ink
   independently with a small script (same 64px method, same font), and assert the
   engine's sorted order equals the hand-computed order.
2. **determinism:** same seed + same DSL with `palette_mode=density` renders
   byte-identical twice, and byte-identical across a process restart
   (`PYTHONHASHSEED=0`).
3. **builtins unchanged under ramp:** all 16 builtins render byte-identical with
   `palette_mode=ramp` (and with no mode at all) to today's output.
4. **set-palette differs from ramp of the same string:** `palette=alphabet
   palette_mode=density` differs from `palette=alphabet palette_mode=ramp` on the
   same seed — proving the mode, not the string, did the work.
5. **builtin density check:** density-sort each of the 16 builtins and record the
   diff against the hand order (§3.2). no assertion that they agree — the test
   records the diff, and a human reads it.
6. **font-missing glyph handling:** a palette containing a character the render
   font lacks (e.g. a rare symbol under the default font) renders without error,
   the glyph is dropped from the effective ramp, and a warning names it.
7. **space survives density mode:** a density palette containing spaces still draws
   nothing in its darkest cells.
8. **second mode:** `palette_mode=second` renders; `second_detector=edges` and
   `second_detector=saturation` give different outputs on a colourful, detailed
   image; a 2-character palette does not error.
9. **bag mode:** renders; differs from `ramp` on the same string and seed;
   `stochastic=true` with `bag` renders and produces a warning that stochastic is
   ignored; different seeds give different draws.
10. **validation:** unknown `palette_mode` → 400 naming the mode; unknown
    `second_detector` → 400; a 26-character palette saves (cap raised to 64);
    a 65-character palette is rejected; a saved palette works under all four modes
    with no re-save.

## 7. open questions for oz

1. **which mode ships first, if only one?** recommended: `density` alone. it is
   the only mode that directly answers the alphabet idea, it adds no new randomness
   (deterministic per seed, like everything else), and it needs no new params beyond
   `palette_mode` itself. `second` and `bag` are designed here so they can follow
   without rethinking the shape.
2. **mode on the call, or mode saved with the palette?** DECIDED (oz, Dec 4, 2026):
   both — the mode lives on the call, but each palette carries a default mode.
   a palette can be devised for a specific mode (an alphabet set declares
   itself a density set once), and the call overrides it when the user wants a
   different reading. a palette with no default set reads as `ramp`.
3. **density measurement at save time or render time?** recommended: render time,
   cached in-process (§3.2). the font on the render box is the one that matters,
   and a save-time measurement made on a different machine (or a different font)
   would be wrong. the cost is a few milliseconds on first use of each new glyph.
   the alternative — measure at save and store the order — is faster per render
   but bakes in the saver's font.
4. **alphabet-set size limits?** recommended: raise the global cap to 64 (§3.5).
   26 letters, 36 with digits, room for punctuation. a 64-character set is the
   largest thing that still makes sense as a palette; beyond that the per-character
   brightness slices get too thin to matter.
5. **should `bag` get a spread param (`palette_spread`)?** recommended: no, not in
   v1 — fixed `sigma = 0.2` (§3.4). if the bag feels too tight (all dark cells
   drawing dark letters) or too loose (noise), the spread is the knob, but it is
   better tuned from looking at renders than guessed now.
6. **band width for `second` mode — fixed at 3?** recommended: fixed at 3 for v1.
   a wider band makes the second field matter more and the brightness matter less;
   3 is the smallest band where "pick within it" is a real choice.
