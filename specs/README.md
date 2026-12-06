# gigglebitch specs

design specs — discussion documents, not implementation. no code has been written
against any spec in this directory. each spec leads with a tl;dr, grounds every
claim about the current engine in the code it cites (file paths, actual behaviour,
no invented params), and ends with open questions for oz.

## the specs

- [`ascii-locational-jitter.md`](ascii-locational-jitter.md) — locational jitter
  for `ascii` / `ghost_ascii`. stochastic today is *value* jitter (it wobbles which
  glyph a cell picks); positions are still perfectly on grid. this spec adds a
  `jitter` param (float, `0.0`–`1.0`, default `0.0`, in cell units) that offsets
  each glyph's draw position, drawn from a dedicated random stream so enabling
  jitter never changes which glyphs are picked and `0.0` is byte-identical to today.
- [`set-palettes-density-ordered.md`](set-palettes-density-ordered.md) — set-palettes
  / density-ordered palettes. today a palette is an ordered ramp string and
  brightness indexes into it by position. this spec adds modes for *reading* that
  string — `ramp` (today, default), `density` (the engine measures each glyph's
  ink and sorts the set by it, so an alphabet orders itself), `second` (a second
  detector field picks within a brightness band), `bag` (brightness sets the odds,
  any character can appear). the mode lives on the effect call, not on the saved
  palette. ship `density` first.
- blends: the Photoshop cheap batch is in (20 blends, `blend` preferred,
  `fade` a synonym). deferred: the color-space four (hue, saturation,
  color, luminosity) and dissolve — see `gigglebitch-dsl-v2.md` §1.4.
- [`gigglebitch-dsl-v2.md`](gigglebitch-dsl-v2.md) — DSL v2: a readability +
  editing-environment upgrade, not a new engine. keyword-led grammar, named
  layers, numbers with units / fractions / percentages preserved as written —
  but the centre is the IDE: a web DSL studio with registry-fed autocomplete,
  spinners and arrow-key nudging (percent points for `%`, the playbook
  `DslNumberSpan` precedent), live `file:line:col` validation, hover docs,
  go-to-definition, compile-and-preview, one model two views with the
- [`param-range-audit.md`](param-range-audit.md) — parameter range audit, not a
  spec: every param on all 18 effects, physical vs arbitrary bounds, with
  benchmarks and a shipped-preset compatibility check. oz's principle: if
  something accepts % it accepts 0–1, period. recommends 24 range changes
  (the nine %-params to 0–1, plus widenings elsewhere), finds 13 of 27
  ranges already violated by the shipped presets, and flags that plain
  floats are unchecked while % is checked. proposal only — nothing applied.
  graphical controls. v1 stays forever; v2 presets carry a `version 2`
  first line; conversion is explicit and one-way.
- [`render-session-token.md`](render-session-token.md) — render session
  token: the web ide sends a per-tab session id with each render, and
  the sidecar abandons the in-flight render (and drops the queued one)
  when a new render arrives from the same session — latest wins per
  session. no server-side debounce and no similarity check, both
  discussed and rejected (oz, Dec 5, 2026 18:35 CST). design only,
  **accepted by oz Dec 5, 2026 18:48 CST** — all 5 open questions
  answered (per-tab; token on both `/render` and `/preview/stream`;
  queued-job replacement for both; cancelled renders not visible
  in the ide; single-slow-layer limit fine as is, evaluate later).
  build starts on his word to queue it.
- [`paren-form-layer-optional.md`](paren-form-layer-optional.md) —
  the `layer` keyword becomes optional and filters can be written
  in a parenthesised, programmatic form (`blur(radius: 8) normal
  50%`). both decided by oz Dec 5, 2026 (layer optional 18:49 CST;
  braced form shape 15:18 CST, `as` clarified 18:53 CST, multi-line
  allowed 18:54 CST, commas optional and worth it 19:18 CST).
  the form was braces first and became parens Dec 5, 2026 20:28
  CST — parens disambiguate a filter arg list from a sub
  definition, `{` stays sub-only; pairs are separated by a
  comma, a newline, or both, never neither. the blend comes after
  the closing paren, and the serialiser preserves whichever form
  a line was written in. the mirror becomes span-based for paren
  layers. design only, open questions decided Dec 5, 2026 20:18
  CST (new layers without `layer`; builder flat-short /
  paren-long; bot answers both `parens` and `(`; no bare values
  inside parens — parens are for key-value pairing that scans
  vertically; serialiser probably never normalises).

## how they relate

the two specs are different axes of the same two effects: jitter is about *where*
a glyph is drawn, set-palettes are about *which* glyph is chosen. they compose —
a density-ordered palette can be rendered on a jittered grid — and neither depends
on the other. both are written against the same current engine
(`gigglebitch/filters/ascii.py`, `gigglebitch/dsl.py`, `gigglebitch/core.py`,
`gigglebitch/detectors.py`, `primitives.json`) and the same current wording
(`DSL-CHEAT-SHEET.md`: the fade is the blend, palettes darkest-to-brightest).

the v2 spec sits above both: it is the grammar + IDE the jitter param and the
set-palette modes would be written in, once they are built. its syntax must be
able to express a mode word on a palette (`palette alphabet mode density`) and
a `jitter` value, whatever shape those land in — so v2 must not lock the palette
syntax before the set-palettes spec is settled, and the jitter spec's `jitter`
param is a v2 grammar question as much as an engine one.

## shared context the specs assume

- determinism: same seed + same DSL = same image, via the per-step rng in
  `Pipeline.run` (`gigglebitch/core.py`) — which depends on `PYTHONHASHSEED=0`,
  as it does for every other seeded behaviour.
- validation today is compile plus a 128px dry-run render (`server.py`,
  `validate_dsl`); the engine constructors do not enforce the ranges in
  `primitives.json`. any new range that is meant to be a hard limit needs
  enforcing at the API/builder layer.
- percentages are shipped in v1 (2026-12-05): a `%` after a number means /100
  on the 10 float parameters whose scale is a fraction, plus blend opacity,
  range-checked after conversion against the documented range — enforced in
  the parser (`gigglebitch/dsl.py`, `PERCENT_PARAMS`), not in the engine
  constructors. v2 keeps `%` and preserves the written form.
- [`harness-accounting-design.md`](harness-accounting-design.md) — per-model +
  per-caller accounting for the 343-harness, design only, for oz to build.
  `/usage` gains `by_model` (requested → served pairs, with a substitution
  count) and `by_caller` (keyed by user). corrects three wrong assumptions:
  the sqlite ledger already exists with client/user columns; the OpenAI
  `user` body field is silently dropped today (headers `x-harness-client` /
  `x-harness-user` are the mechanism that already works); the `model`
  column records the intended model, the served model is discarded by the
  adapters. cost prices off the served model's advertised pricing.
- [`subs-args-design.md`](subs-args-design.md) — subs + aliases
  for the DSL (oz approved writing it Dec 5, 2026 21:13 CST).
  supersedes `blocks-aliases-design.md` (the block +
  `?`-placeholder design, built Dec 5, 2026 — replaced, not
  extended; the old spec is in git history only). a sub is a
  named, parametrized group of filters — a subroutine: it
  declares its arguments in a signature (`name` optional,
  `name: <default>` defaulted, `name!` required), references
  them in its body with `$`, and is called positionally like
  any other filter. it renders against a snapshot of the
  canvas as it was before the sub started, inner lines
  serially, blending back with the sub's own blend; a sub is
  sealed — inner lines only ever see the previous layer's
  output, never the base. an alias is a parametrized single
  effect — a lambda: its arguments are the `?` holes in its
  one effect line, filled positionally left to right, optional
  by default (unfilled omits the parameter). `?` is
  alias-only; `block` is removed (a `block` line errors with
  a pointer to `sub`); `as` on a sub reference is unnecessary
  — the identifier is the subname. worked example is cel
  shading (edges + invert + gaussian blur). grammar, snapshot
  semantics (separate stack from history), alias scope (local
  to the preset file), builder-prompt teaching, IDE needs,
  ordered implementation steps (including retiring
  `test_blocks.py` for `test_subs.py`).
- [`rust-engine-core-design.md`](rust-engine-core-design.md) — rewrite
  the memory-intensive pixel loop in Rust (one crate, `gigglebitch-core`,
  PyO3 bindings); the API, DSL, store, builder, bot, and frontend stay
  Python. **no compatibility contract with the Python engine** (oz,
  Dec 5, 2026): the Python engine is a behavioural/vibes reference, not
  a compat target — verification is behavioural/structural, never hash
  equality. covers the crate layout, the exact PyO3 boundary, the
  buffer model (two f32 frame buffers ping-pong, lazy history depth 1,
  sub snapshot stack; ~60–130 MB peak at 1920×1280 vs ~381 MB today),
  f32 + Rust-side determinism, per-effect porting notes, the
  verification plan, a flagged rollout, the Glitché-parity effects that
  land in the Rust core's first build (grayscale, pixelate, rotate,
  mirror, lcd, polygon, noise, emoji-ascii; the 3D luminance family,
  liquify, and the six name-only presets deferred or blocked on oz),
  and sub semantics (snapshot stack, sealed-room). depends on
  `specs/subs-args-design.md`, which has now landed. **status,
  Dec 5, 2026: built** — the crate lives in
  `rust/gigglebitch-core/`, behind `GIGGLE_RUST_CORE=1` (default
  python; cutover is oz's call). all 21 ported effects + the 8
  parity effects are in; `scan` was built as an effect (not left
  partial), and the `vhs` + `glitch` composite presets ship as files
  under `rust/gigglebitch-core/presets/` to seed at cutover. the
  design's ~60–90 MB typical memory target is NOT met as a pyo3
  extension inside the python host process — measured on the demo
  tower, the rust path is 10–31% cheaper than the python float32
  build (e.g. bureaucrat full-res 390 → 277 MB), not 2–4×. see
  `rust-core-samples/` for the triage table and glyph samples.
- custom palettes are already built: named palettes saved like presets in sqlite,
  layers user > server > global, validated 2–16 characters in
  `server.py` (`validate_palette_chars`), injected into the engine's `PALETTES`
  dict for the duration of a render. the set-palettes spec proposes raising that
  cap to 64 and needs no schema change.

## open questions across both specs (each spec has its own list too)

- distribution shape for jitter (uniform recommended) and whether jitter should
  also wobble size or rotation (no, not in v1).
- which set-palette mode ships first (density recommended) and whether the mode
  lives on the call or on the saved palette (on the call recommended).
- whether density is measured at render time (recommended, cached in-process)
  or at save time.
