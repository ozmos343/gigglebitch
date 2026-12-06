# gigglebitch DSL — spec

built 2026-12-05 (oz approved "build v2 + the IDE now", Dec 4,
2026). this file was written as a v2 discussion document before
the build; the decisions that changed during the build are recorded
in place below, marked DECIDED. there is no v1 any more: the DSL
described here is simply the DSL. there is no version marker, no
opt-in, no v1 parser, no v1 section in any doc — see §4.

## tl;dr

the DSL is a readability + editing-environment upgrade, not a new
engine. the grammar is keyword-led, in the spirit of the kinesys
playbook DSL — named layers you can reference, numbers with units,
fractions, and percentages preserved exactly as written. the centre
is the IDE: a web DSL studio with registry-fed autocomplete,
spinners and arrow-key nudging, live `dsl:line:col` validation,
docs for the token under the caret, and compile-and-preview — one
model, two views, with the graphical controls the web frontend
already has. the 77 shipped presets and every stored user preset
were migrated to the DSL by a one-shot converter at build time.

## what the DSL is not

the playbook DSL is an animation language — strategies built from
prims, sequenced into playbooks over a song. a gigglebitch preset is
a still-image filter stack: one layer after another, no time in it.
the DSL takes the playbook DSL's *surface* — readable keywords, units,
named things, good errors, and above all its editing environment —
not its animation model. nothing in this spec is about sequencing,
timing, or triggering. the engine does not change: the DSL compiles
down to the same layers the engine has always built.

## grounding — where things stand

- **grammar** (`gigglebitch/dsl.py`): one line = one layer,
  `layer <effect> <param> <value> ... [as <name>] [fade <blend> [<opacity>]]`.
  blank lines and `#` comments ignored. `a..b` rolls
  deterministically from the seed. blend + opacity optional, default
  `normal 1.0`. max 20 layers. every name must come from the registry
  (`primitives.json`) — unknown effect / param / blend is an error.
  validation in the api (`server.py: validate_dsl`) is compile plus
  a 128px dry-run render; errors surface as `dsl:line:col` strings.
- **percentages** (shipped 2026-12-05): a `%` after a number
  means /100 on the float parameters whose natural scale is a
  fraction, plus blend opacity, range-checked after conversion
  against the documented range. `60%` is `0.6`. the DSL preserves
  the written form — `50%` stays `50%` when the preset is
  re-serialised, it is not normalised to `0.5`.
- **the fade is the blend** (settled 2026-12-04): the blend name is
  the fade type, the opacity is the fade amount. the DSL keeps
  that reading, not reintroduce a separate fade concept.
- **palettes**: 16 shipped palettes (darkest to brightest), plus
  custom palettes saved like presets (named, sqlite, layers
  user > server > global). the palette modes landed with the DSL:
  `palette <name> mode <mode>`, §1.4.
- **playbook DSL precedent** (`~/workspace/vercel-apps/kinesys/src/dsl.ts`):
  wordy readable syntax, keywords, named prims, `use "name"` with
  an optional version pin, numbers with units (`s`, `ms`, `px`,
  `deg`, `%`), fractions (`1/2`), percentages carried as exact
  rationals and serialised back in the form they were written in
  (`50%` stays `50%`). editor support is a real layer in that file,
  not an afterthought: a grammar-driven autocomplete engine (a
  position analyser over a tolerant token scan — at any caret it
  works out which grammar slot the caret sits in and offers *only*
  the tokens valid in that slot), "did you mean" corrections by
  edit distance, a workspace name registry, and number-span lookup
  for caret-based stepping (`DslNumberSpan`: stepping follows the
  written form — a `50%` literal steps 50 → 51 in percentage
  points, `0.35` steps by 0.01, `1/8` steps by 1/8).
- **prims playground IDE precedent** (`~/workspace/vercel-apps/kinesys/src/App.tsx`):
  a "DSL studio" tab (`DslStudioPanel`) — an editor over whichever
  file is loaded, with the visual editor holding a tab per strategy
  just like the studio. parse errors surface in `file:line:col`
  form (`DslError.format()` → `dsl:line:col: message`), and there is
  a compile & preview action. simple / advanced modes are one
  model, two views: the mode toggle only hides and shows controls,
  the same tabs and model, nothing lost switching.
- **gigglebitch web frontend today** (`~/workspace/vercel-apps/gigglebitch/index.html`):
  switched to the API Dec 4, 2026 (preview renders through
  `POST /render`, full-res on export). it already has graphical
  controls per parameter — slider + number input + chips per layer —
  so the "graphical view" of the one-model-two-views pair already
  exists in shape; the studio (Dec 5, 2026) adds the text view over
  the same stack, with its own parser that round-trips the text.
- **`POST /dsl/validate` exists** (built Dec 5, 2026, §3): compile
  + 128px dry-run, no image in or out, always 200.

## 1. the grammar

goals, in order: (1) a preset reads like what it does; (2) a layer
can be named and referenced; (3) numbers say what unit they are in;
(4) everything the old grammar could say, this one can say, and the
converter (§4) proves it.

### 1.1 a layer

```
layer channel_shift amount 0.03 fade screen 80%
layer scanline bands 12
layer ghost_ascii palette wet_socks detector edges cell 10 dim 35% fade overlay 60%
```

notes on that shape:

- the leading keyword is `layer`. every line is still one layer,
  and the line is still the unit the 20-layer cap counts.
- the effect name is still the effect name (`channel_shift`,
  `scanline`, `ghost_ascii`) — the DSL does not rename the effects,
  it rewords the glue around them. renaming effects would break the
  registry, the cheat sheet, the bot, and every preset at once, for
  no readability gain: `channel_shift` already says what it is.
- parameters stay `name value` pairs, but the `=` goes away and
  values carry their meaning: `dim 35%` instead of `dim=0.35`,
  `cell 10` (pixels, the default unit for a cell size),
  `bands 12` (a count, unitless).
- the fade reads as words: `fade screen 80%` instead of
  `| screen 0.8`. the pipe is gone — it was the least readable
  character in the old grammar, doing two jobs (separator + "here
  comes the fade") with no word attached. `fade` is the keyword
  because the fade *is* the blend (§0): `fade screen 80%` is a
  screen fade at 80%. omitting the fade still means `normal 1.0`.
  a fade written in the file stays written on re-serialisation —
  `fade normal` is kept, not dropped — while a layer built with
  the sliders writes no fade until the blend or fade control is
  touched.
- ranges keep the `..` form, and keep `%` on either end:
  `decay 40%..80%`, `amount 2%..5%`. fractions are allowed where a
  plain number is: `dim 1/2` is `0.5`, and the serialiser writes it
  back as `1/2`.

### 1.2 named layers

a layer can be given a name, and a later layer — or another preset —
can reference it:

```
layer dither levels 4 as grain
layer grain as feedback decay 60% shift 4
use grain
use preset vhs_ghost
```

- `as <name>` names the layer where it is defined, either trailing
  (`layer ... as grain`) or name-first (`layer grain as <effect>
  ...`). names are lowercase `[a-z0-9-_]`, same rules as preset
  names.
- `use <name>` re-uses a named layer verbatim, at the point it
  appears. it is a copy, not an alias: editing the named layer later
  does not retroactively change earlier uses — the preset is still a
  flat list of layers when it renders. DECIDED (oz, Dec 4, 2026):
  flat copy, not live. a name must be defined before it is used.
- `use preset <name>` inlines another preset's layers, resolved
  user > server > global, max depth 3, no cycles. presets stay the
  unit of reuse across files; named layers are reuse *within* a
  preset. this keeps the resolution rules the ones that already
  exist (user > server > global, §4).

### 1.3 numbers with units

numbers carry a unit where the unit is meaningful, and the
serialiser preserves the written form (playbook precedent):

| written | value | serialised back as |
|---|---|---|
| `0.35` | 0.35 | `0.35` |
| `35%` | 0.35 | `35%` |
| `1/2` | 0.5 | `1/2` |
| `10px` | 10 | `10px` |
| `10` | 10 | `10` |

units that exist: `%` (a fraction, /100), `px` (pixels —
`cell`, `wavelength`, `window`, `shift`, `max_gap`), and bare
numbers (counts and unitless fractions). no other units: there is no
time in a still-image stack, so `s` / `ms` do not exist. angles:
`moire angle` takes a bare radian value; ascii `rotation` is in
degrees ("0.0 and up, in degrees (no cap)"). a unit on a parameter
that does not take one is an error with the parameter's name in it,
e.g. `bands 12px` is a 400 — bands is a count, not a length.

### 1.4 palettes, detectors, blends

- palettes: `palette wet_socks`, same names, same resolution
  (custom palettes included — a custom name resolves user > server
  > global exactly as before). the palette mode reads as a mode word
  on the palette: `palette alphabet mode density`. the four modes
  are `ramp` (written order), `density` (sorted by measured ink),
  `second` (a second detector picks within a band of 3),
  `bag` (brightness sets the odds). a palette also carries a
  default mode; with neither, the mode is `ramp`.
- detectors: `detector edges`, unchanged.
- blends: the `blend` keyword (§1.1), all 20 blends, opacity as `%` or
  plain fraction. `fade` is accepted as a synonym for `blend` and means
  exactly the same thing; `blend` is the preferred word. the 20 are the
  Photoshop cheap batch: normal, screen, multiply, overlay, difference,
  add, hard_light, darken, lighten, color_dodge, color_burn, linear_burn,
  soft_light, vivid_light, linear_light, pin_light, hard_mix, exclusion,
  subtract, divide.
- deferred blends (not in this batch, oz wants them eventually): the
  color-space four — hue, saturation, color, luminosity — which need
  color-space work, not per-channel math; and dissolve, which is
  stochastic and may not fit the deterministic-seed story.
- deferred effects (live Dec 5, 2026, first pass only): `edges`
  ships the five single-convolution detectors (sobel, scharr,
  prewitt, roberts, laplacian). canny is step two, not built:
  multi-stage — gaussian smoothing, gradients, non-maximum
  suppression, double threshold + hysteresis — and needs its own
  design pass before implementation.
- glitché-parity effects (live Dec 5, 2026, rust core only):
  `grayscale`, `pixelate`, `rotate`, `mirror`, `lcd`, `polygon`,
  `noise`, `scan` — implemented in the rust core, with python-side
  stubs that raise a clean rust-only error. they render only with
  `GIGGLE_RUST_CORE=1` until cutover. composite presets `vhs` and
  `glitch` live in `rust/gigglebitch-core/presets/` and seed into
  the global store at cutover. the 3D luminance family, liquify,
  and the six name-only presets (burn, fill, gradient, purple,
  color, blocks) are still deferred — the six are blocked on oz's
  screen recording, do not guess them.

### 1.5 errors

errors are `dsl:line:col: message`, and the api returns them in the
`errors` list of `POST /dsl/validate` (and of render 400s) so the
bot and the IDE consume them the same way. an error names the thing
that is wrong — the effect, the parameter, the value — and, where
the registry can, the closest valid name ("did you mean
`scanline`?"). the tolerant token scan behind autocomplete (§2) is
what makes "did you mean" possible in the IDE: the editor can offer
a correction without a full re-parse.

### 1.6 subs + aliases

subs and aliases are the grouping layer on top of §1.1–§1.3.
the full design is `specs/subs-args-design.md` — this section
is the pointer, not the spec. it supersedes the old
blocks-aliases design (built Dec 5, 2026; `block` removed, `?`
no longer the sub mechanism).

- a **sub** is a named group of filters — a subroutine:
  `sub <name>(<arg>, ...) {` … `}` at the top level,
  referenced by its bare name. it declares its arguments in
  the signature (`name` optional, `name: <default>` defaulted,
  `name!` required) and references them in its body with `$`.
  it renders against a snapshot of the canvas as it was before
  the sub; inner lines run serially in definition order, each
  with its own blend; then the group result blends back into
  the snapshot with the blend on the reference line — the
  reference line's blend is the sub's exit blend. a sub is
  sealed: inner lines only ever see the previous layer's
  output, never the sub's base. subs nest by reference (max
  depth 3). a sub is called positionally, like any other
  filter (`celshade 30%`); a paren-form call takes named and
  positional arguments (`celshade(edge: 30%)`,
  `celshade(30%)` fills the next unfilled argument left to
  right).
- an **alias** is a parametrized single effect — a lambda:
  `alias <name> <effect> <param> <value-or-?> ...`, one real
  effect only, local to the preset file. values marked `?` (or
  `?name`) are holes, filled at the use site — by bare name
  (`softblur 12`) or as a layer line
  (`layer softblur radius 12`). a hole is optional by default:
  leave it out and the parameter is omitted. `?` is for
  aliases only.
- a bare name on its own line references whatever the name is — a
  layer, an alias, or a sub. a fade on a reference line replaces
  the referenced item's fade. `use <name>` stays layer-only, and
  `as` is allowed on a single-layer reference but not on a sub
  reference — the identifier is the subname. one shared
  namespace per file; definitions may nest, into the one
  global namespace, in file order — there are no locals and
  no namespacing. `->` is not syntax; `_` is not a placeholder
  — use `?` (aliases only).
- the cap counts definitions as 0, a sub reference as its
  expanded layers, an alias or layer reference as 1. the first
  use case is cel shading — `edges` + `invert` + gaussian `blur`,
  exit blend `soft_light 60%` — which renders as a sub at
  1200px and full res, byte-identical on repeat.
- the IDE (§2) treats subs and aliases as first-class: the
  autocomplete offers their names, the docs strip describes the
  token under the caret, go-to-definition / find-all-uses / rename
  work across them, a sub reference renders as a reference row
  with its exit blend editable, an alias use renders as a normal
  layer row with its use-site args editable, and the definitions
  live in a separate collapsible section above the stack,
  read-only in v1. the mirror never rewrites definition text.
- the Rust core port is `specs/rust-engine-core-design.md` §9,
  re-checked Dec 5, 2026 against the landed spec and the live
  Python implementation.

## 2. the IDE — the centre

the IDE is a DSL studio in the web frontend, after the frontend
switched to the API. it is one model, two views, the prims
playground pattern: the graphical controls (sliders + number inputs,
which the frontend already has per parameter) and the DSL text are
two views of the same preset. editing either updates the other;
switching views loses nothing. the studio is *not* a separate tool
from the preset builder — the builder's threads stay the
conversational front end, and the studio is where a preset gets
finished by hand.

### 2.1 autocomplete

- fed by the live registry, never a hardcoded list: the editor
  fetches `GET /builder/primitives` (the same `primitives.json` the
  cheat sheet and the builder model read) and caches it briefly.
  effect names, parameter names, palette names (including the
  caller's custom palettes — `GET /builder/primitives?user_id=&guild_id=`
  already extends the palette values), blend names, detector names,
  and enum values all come from that one fetch. if the api is
  unreachable the editor says so; it never completes from a stale
  or invented list.
- slot-aware, the playbook precedent (`dsl.ts` editor support): at
  any caret the editor works out which grammar slot the caret sits
  in and offers only the tokens valid there. after `layer` it offers
  effect names; after an effect name it offers that effect's
  parameters; after `palette` it offers palette names; after `fade`
  it offers blend names. an empty valid set means no popup, ever —
  a blend name can never be offered where a palette name belongs.
- composite inserts carry placeholders: accepting an effect name
  inserts the effect with its first parameter filled in from the
  registry default, the value selected so typing replaces it;
  accepting a parameter name inserts `param <default>` the same
  way. DECIDED during the build: no `"commonly set"` marker was
  added to the registry — the first parameter with a non-null
  default is the one inserted, the rest are offered on demand.
- "did you mean": a name that is not in the registry but is within
  edit distance 1–2 of one valid name, with a unique best match,
  is offered as a correction, not just an error. `scnaline`
  suggests `scanline`. this is the same rule the bot's `/dsl`
  query resolution already uses. the api parser reports the
  suggestion in the error text; inline did-you-mean in the editor
  is a later item (§2.5).

### 2.2 spinners and nudging

- every numeric value in the text view has a spinner: the graphical
  view already renders slider + number input per parameter; the text
  view gets the same affordance inline — a value under the caret can
  be stepped with the arrow keys (up / down) or `+` / `-`.
- the nudge step is fixed by kind, not by how the literal is written
  (changed Dec 5, 2026 — the earlier "step follows the written form"
  rule is superseded for decimals):
  - `50%` steps by 1 percentage point: 50 → 51. it does *not* step
    by 0.01 in fraction terms and re-render as `51%` by accident —
    percent points are the unit the user sees, so they are the unit
    that moves.
  - decimals step by a fixed 0.01 whatever the written precision:
    `0.35` → 0.36, `2.4` → 2.41 (output keeps at least 2 decimal
    places so the step shows). integers / px step by 1.
  - fractions step the numerator ±1 and reduce to lowest terms:
    `2/4` nudged up is `3/4`, nudged back down is `1/2`.
  - a modifier key (shift, DECIDED) multiplies the step by 10:
  shift-up on `50%` goes 50 → 60; shift-up on `0.35` goes 0.35 →
  0.45.
- nudging respects the parameter's range: a nudge that would take
  the value outside its documented range stops at the boundary
  (and the editor says so) rather than writing an invalid value and
  failing validation after the fact. for `%` values the range check
  is the same one the parser does (§0): after conversion, against
  the documented range.
- nudging is live: every step re-validates and re-renders the
  preview (debounced, same 1200px preview the builder uses), so
  holding an arrow key scrubs the value and the image follows. the
  preview is the same endpoint the builder uses
  (`GET /builder/sessions/{id}/preview` for a session, or a render
  for a standalone preset) — the IDE does not invent a second
  render path.

### 2.3 live validation, hover docs, go-to-definition

- **live validation:** the editor validates on every edit
  (debounced, ~350ms) and shows errors inline in
  `dsl:line:col` form, with the offending line underlined. the
  check is the api's real validation, not a re-implementation in
  the browser: the IDE posts the text to `POST /dsl/validate` (§3)
  and renders what comes back; when the api is unreachable it falls
  back to the frontend's own parser, and says so. a file that does
  not parse still shows its last good preview, marked stale — it
  never shows a broken image or a blank stage.
- **docs for the token under the caret:** the token the caret sits
  on (or just after) shows its registry description, default and
  range in a strip under the editor — the same text the cheat sheet
  and the bot's `/dsl` answers use. one source (`primitives.json`),
  three surfaces. DECIDED during the build: the docs follow the
  caret rather than the mouse, because the highlight layer sits
  under a transparent textarea and mouse hover cannot reach the
  tokens; the completion popup also carries each item's
  description.
- **go-to-definition:** `use <name>` and `use preset <name>` are
  jumpable: activating one opens the named layer's definition in
  the same file, or the referenced preset (resolved user > server >
  global, fetched from the api) in a new tab. the reverse —
  "find all uses of this layer" — is listed as a later item, not a
  first ship (§2.5). NOT BUILT in the first ship — see §2.5.

### 2.4 one model, two views — the sync rules

- the preset is one model: an ordered list of layers, each with an
  effect, parameters, an optional name, and a fade. the graphical
  view and the text view are both editors over it.
- edits in either view update the model, and the other view
  re-renders from the model. the text view is the serialised form
  of the model — the serialiser writes values back in the form they
  were written in (`50%` stays `50%`, `1/2` stays `1/2`), so
  switching views does not rewrite the user's text under them.
- text that does not parse has no model: the graphical view greys
  out (or shows its last good state) while the text is broken, and
  comes back the moment the text parses again. the text view is
  never blocked by the graphical view.
- unsaved state is explicit: the studio marks the preset dirty the
  moment the text differs from the stack, with a badge ("●
  modified — apply to update the stack") beside the apply button;
  applying rebuilds the stack from the text. text that does not
  parse has no model: applying reports the errors and leaves the
  graphical view on its last good stack.

### 2.5 what shipped first vs later

shipped Dec 5, 2026 (with the web API switch already done Dec 4):

1. the studio: the preset panel's text box is an editor with
   highlighting, live validation, and compile-and-preview.
2. autocomplete for effect / param / palette / blend / detector /
   keyword / preset names, slot-aware, registry-fed, with composite
   inserts.
3. spinners + arrow-key nudging with the step rules in §2.2,
   live preview.
4. docs for the token under the caret, from the registry.

later, in order:

5. go-to-definition for named layers and presets (needs named
   layers to exist first, and the preset-fetch path).
6. "did you mean" corrections inline in the editor (the bot
   already has the matching logic to copy; the api parser already
   reports suggestions in error text).
7. find-all-uses, rename-a-layer (rename must rewrite uses in the
   same file — needs the workspace name registry the playbook DSL
   already has).
8. a VS Code extension for `.glitch` files, the playbook
   precedent (`kinesys-dsl-0.1.0.vsix` gives highlighting for
   `.strat` / `.play`): highlighting for DSL keywords, effect and
   blend names, numbers with units. highlighting shapes, it does
   not parse — the api is the authority, same as the playbook rule.

## 3. the API side the IDE needs

- `GET /builder/primitives` already is the single source for
  autocomplete and docs. it needs the caller's custom palettes in
  it (already true with `user_id` / `guild_id`).
- `POST /dsl/validate` (BUILT Dec 5, 2026): takes `{dsl, seed?,
  user_id?, guild_id?}`, always returns 200 — `{valid, layers,
  errors, warnings, normalized}`. errors are `dsl:line:col`
  strings; `normalized` is the model serialised back as DSL text
  (values exactly as written). compile + the 128px dry-run the api
  already does for validation, without the image upload. public,
  like the other reads — no token needed.
- preview for the IDE is the existing render path (`POST /render`,
  1200px preview cap, same as the builder), debounced on the
  client. no new render endpoint.

## 4. migration — there is no v1

- DECIDED (oz, Dec 4, 2026): there are no current renders and no one has used
  this, so nothing is canonical and no legacy needs preserving. the
  DSL replaces the old grammar outright — no permanent old parser,
  no version marker, no opt-in, no v1 section in any doc. a
  `version 2` first line exists only to distinguish from v1, and
  there is nothing to distinguish from, so there is no marker at
  all. the same no-legacy principle applies across the DSL work:
  automata density gets its true-probability semantics with the
  default left at 0.5, and the range widenings need no
  compatibility check against shipped values.
- **converter:** a one-shot migration tool (`gigglebitch/convert_v1.py`)
  converted the 77 shipped presets and, at startup, any stored
  user/server preset still written in the old grammar. it is a
  migration tool, not a documented feature — it gets no section in
  the docs and no mention in the cheat sheet. conversion is
  mechanical (drop `=`, drop the `|`, spell `layer` and `fade`;
  values carried verbatim) and provable: converting a preset and
  rendering both at the same seed gives byte-identical output
  wherever the semantics are identical. 54 of 77 render
  byte-identical; the 23 that differ all contain automata, whose
  density semantics deliberately changed (density is now a true
  probability — `density * 0.1` removed, default still 0.5, so it
  now flips 50% of cells instead of 5%).
- **the registry is shared.** `primitives.json` gained the DSL
  keywords (`layer`, `use`, `as`, `fade`, `mode`) and the `dsl_syntax`
  text, but effect names, parameter names, ranges, blends, palettes
  and detectors are the same list. `font_size` was added to ascii
  and ghost_ascii (int, 4–64, default null = cell × 1.4). the cheat
  sheet was rewritten for the DSL as simply "the DSL" — no old
  section, no mapping.
- **the 20-layer cap** stays. named layers + `use` do not change
  the cap: a `use` expands to its layers when counting.

## 5. the builder and the DSL

- the builder model prompt is generated from the registry, so the
  DSL reaches the model through `dsl_syntax`, and the registry's
  `keywords` list is what the bot's `/dsl` answers and the builder
  threads' `help <name>` read. DECIDED (oz, Dec 4, 2026): there is
  one DSL — no opt-in per session, no dialect switching, no
  "v2 when the session opted in" anywhere. the prompt describes
  the DSL as simply "the DSL".
- the builder's validation (compile + dry-run render) parses the
  DSL and the error messages are `dsl:line:col` with "did you
  mean" suggestions.

## 6. open questions

each with a recommended default. argue with the defaults. the
ones marked DECIDED were settled during the build.

1. **version marker shape** — DECIDED (oz, Dec 4, 2026): none.
   a `version 2` first line exists only to distinguish from v1,
   and there is nothing to distinguish from.
2. **are named layers backported?** — moot: there is one DSL.
3. **is `use` a flat copy or live?** DECIDED (oz, Dec 4, 2026):
   flat copy (§1.2). live references make the render model depend
   on edit order and make "what does this preset render" harder to
   answer from the text alone.
4. **does the IDE ship with the web API switch, or after?**
   DECIDED by events: the switch landed Dec 4, the IDE Dec 5, as
   the next step.
5. **does the DSL keep the 20-layer cap?** DECIDED: yes. nothing
   needs more layers, and the cap is a real guard against runaway
   presets (render time grows with layers).
6. **nudge modifier key** — DECIDED: shift ×10.
7. **composite insert contents** — DECIDED during the build: the
   first parameter with a non-null registry default, value
   selected; no `"commonly set"` marker in the registry (§2.1).
8. **does the studio get the builder's chat panel?** the web chat
   panel for the preset builder was agreed as "after the web API
   switch", same as the IDE. recommended: the studio and the chat
   panel land as one web step — the studio is where a builder
   session's DSL gets finished by hand — but that bundles two
   builds, so it is a real question, not a foregone conclusion.

## non-goals

- no new engine, no new effects, no new blends. the DSL is syntax +
  editing environment.
- no sequencing, timing, triggering, or any animation model.
- no second render path: the IDE previews through the existing
  render path, and validates through `POST /dsl/validate` (§3),
  which reuses the validation the api already does.
