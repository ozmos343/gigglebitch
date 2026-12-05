# blocks + aliases — design spec

oz approved writing this spec Dec 5, 2026 01:13 CST ("sure write the
spec, just want it to be implemented"). design only — no code has
been written against it. it is grounded in the DSL as it ships
today (`gigglebitch/dsl.py`, `gigglebitch/core.py`,
`primitives.json`, `builder.py:72` registry prompt) and in the
settled decisions in §0. every decision that goes beyond what oz
settled is marked **DECISION** — argue with those. the open
questions are in §8.

## tl;dr

a **block** is a named, parametrized group of filters. a **alias**
is a parametrized single effect — a block is the group version of
the same idea. both are defined once, at the top of a preset file,
and referenced by bare name. a block renders against a snapshot of
the canvas as it was before the block started; its inner lines run
serially, each with its own blend; the group result blends back
into the snapshot with the block's own blend. a block is a sealed
room: inner layers only ever see the previous layer's output, never
the block's base.

## the worked example — cel shading

this is the first real use case (oz, Dec 5, 2026 00:32 CST):
edge detection + color inversion + gaussian blur, layered with a
blend. the whole thing is one block, and the preset that uses it
is three lines:

```
# cel shading: edges + invert + gaussian blur, blended back
block celshade {
  layer edges mode sobel threshold 30%
  layer invert
  layer blur mode gaussian radius 8
}

layer scanline bands 12
celshade blend soft_light 60%
```

what happens, step by step:

1. `layer scanline bands 12` renders onto the canvas as usual.
2. `celshade blend soft_light 60%` is a block reference. the
   pipeline snapshots the canvas — this snapshot is the block's
   base.
3. inside the block, the first line (`edges`) takes the base as
   its input and blends its output back at normal 1.0 (no fade
   written, so default normal at full strength). `invert` takes
   that result, `blur` takes that result. serial, one thing at
   a time, exactly like top-level layers.
4. at block exit, the block's accumulated result blends back into
   the base with the reference line's blend — `soft_light 60%` —
   and that becomes the canvas.

the parametrized version, same block, with the two values the
user actually tunes left as placeholders:

```
block celshade {
  layer edges mode sobel threshold ?
  layer invert
  layer blur mode gaussian radius ?
}

celshade 30% 8 blend soft_light 60%
```

the `?` placeholders are filled at the use site, positionally, in
definition order: `30%` fills `threshold`, `8` fills `radius`.
a use site that leaves one unfilled is a validate error.

## 0. settled decisions (oz, Dec 4–5, 2026 — do not re-decide)

- a block is a named, parametrized group of filters. a preset can
  be a block of blocks/layers/etc. (Dec 4, 2026 23:37 CST.)
- block semantics: renders against a snapshot of the canvas as it
  was before the block started; inner lines render serially in
  definition order, each with its own blend enforced; then the
  group result blends back into the original snapshot with the
  block's blend. the block's base is the pre-block image, not
  transparency. (Dec 4, 2026 23:37 CST.)
- inner lines: anything the parser recognizes as a valid filter
  line — an effect name, an alias, a full layer line, even a
  reference to another block. blocks nest / are recursive. a line
  with no fade is default normal at full strength. (Dec 4, 2026
  23:41 CST.)
- aliases: a parametrized single effect (a block is the group
  version of the same idea). some values predefined, others given
  a placeholder that must be filled when used (oz compared it to
  an interface in Java). placeholder: `?` works, or `_`
  (Perl-style). using an alias without filling a placeholder is a
  validate error. aliases are local to the preset file for now;
  shared/specialized aliases later. (Dec 4, 2026 23:34 CST.)
- a preset is NOT parametrized — it is a full replication of steps
  you go in and edit. (Dec 4, 2026 23:34 CST.)
- **sealed-room decision** (Dec 5, 2026 01:04 CST): a block is
  sealed — inner layers only ever see the previous layer's output,
  never the block's base. future exploration (noted, NOT in this
  spec's build): allow effects inside a block to reference the
  block's base, e.g. feedback ghosting against the pre-block image.
- first use case: cel shading (Dec 5, 2026 00:32 CST) — §tl;dr.
- user-implementable filters: parked (needs an actual
  computational paradigm) — out of scope for this spec.
- history: only `feedback` reads history, and it is being fixed
  separately to read the previous state (`history[-2]`, falling
  back to its own input when no earlier state exists). blocks do
  not change history; block snapshots are a separate stack (depth
  = nesting depth). (Dec 5, 2026 01:04 CST.)

## 1. the grammar

### 1.1 block definitions

```
block <name> {
  <inner line>
  ...
}
```

- `block <name> {` opens a definition. the `{` is on the
  definition line; the closing `}` is alone on a line. inner
  lines are the same line grammar as top-level lines (layer
  lines, bare references, `use` lines, comments, blank lines).
  indentation is cosmetic — the tokenizer already ignores
  leading whitespace, and `}` is recognised after stripping.
- **DECISION — definitions are top-level only.** a `block` line
  inside a block body is an error: `dsl:line:col: block
  definitions live at the top level — move it out of <name>`.
  nesting in this design means *references* nest (a block
  referencing another block), not definitions inside definitions.
  this matches named layers, which are also defined at the top
  level, and it keeps name resolution one flat namespace (see
  §1.4). if oz wants nested definitions later, the scoping rule
  to add is: a block defined inside another block is visible
  only inside that block.
- **DECISION — define before use.** a block, alias, or named
  layer must be defined above the line that references it. a
  forward reference is an `unknown <name>` error at the
  reference line, with did-you-mean across the shared namespace
  (§1.4). this is the rule `use` already has; blocks follow it.
- a block definition is validated when it is defined, not lazily
  at first use: unknown names, unfilled placeholders in the
  definition itself, cycles, and duplicate names all error at
  the definition, so a preset file is either fully valid or not.
  an unused broken block still errors — that is deliberate, same
  as an unused broken layer line today.
- unclosed block at end of file: `dsl:line:col: block <name>
  is missing its closing }` at the definition line. a `}` with
  no open block: `dsl:line:col: } without a block to close`.
- a block definition counts **0** toward the 20-layer cap
  (§4.3). definitions are not layers.

### 1.2 block references (use sites)

a block is referenced by a bare name line:

```
<name> [<arg> ...] [fade|blend <blend> [<opacity>]] [as <name>]
```

- the fade on the reference line is the block's exit blend: the
  group result blends back into the base with it. omitting it
  means `normal 1.0`. the blend word follows the existing rule —
  `blend` preferred, `fade` accepted as a synonym, the serialiser
  keeps whichever word the line used.
- **DECISION — the `->` in oz's example is not syntax.** oz's
  sketch (Dec 4, 2026 23:37 CST) ended the use line with `->`:
  `abc fade normal 50% ->`. there is no terminator anywhere else
  in the DSL — every line is self-contained — so `->` is read as
  an artifact of the sketch (an arrow meaning "this is what
  happens"), not a token. a literal `->` on a reference line is
  an error: `dsl:line:col: unexpected token '->'`. if oz meant
  `->` as an apply/terminator token, say so and it can be added —
  but it needs a meaning no other line has.
- **DECISION — `as` on a block reference is an error.** a
  reference line may carry `as <name>` only when it resolves to
  a single layer (a named layer or an alias, §1.5). a block
  expands to many layers, so it cannot be named as one:
  `dsl:line:col: block <name> expands to many layers — it can't
  be named as one layer with as <name>`. if you want to reuse a
  block's result, reference the block again by name — that is
  what the name is for. (open question §8.4: named groups.)

### 1.3 block parameters — placeholders

blocks are parametrized through `?` placeholders in their inner
lines, filled at the use site. there is no parameter list in the
block header — the placeholder lives where the value is used, so
its meaning is visible at the point of use, and the mechanism is
exactly the alias mechanism (§3). the block header is just
`block <name> {`.

- a placeholder is `?` (anonymous) or `?name` (named), written
  in a value slot: `threshold ?`, `radius ?radius`.
- **DECISION — canonical placeholder is `?`; `_` is NOT
  accepted.** oz offered `?` or `_` (Perl-style). `?` is
  canonical and `_` is an error at definition time:
  `dsl:line:col: '_' is not a placeholder — use '?'`. one
  mechanism, not two spellings of it. `_` is also a legal
  character inside names, so accepting it as a placeholder would
  make `_` ambiguous in the tokenizer.
- **DECISION — use-site arguments.** on a reference line,
  arguments are bare values (positional) and `name value` pairs
  (named), and the fade keyword terminates the argument list:
  - a bare value fills the next unfilled placeholder in
    definition order, counting anonymous and named placeholders
    together.
  - a `name value` pair fills the placeholder named `name`.
    `name` must be a placeholder name of this block, else
    `dsl:line:col: <name> has no placeholder called <name>`.
  - filling the same placeholder twice (once positionally, once
    by name) is an error: `dsl:line:col: placeholder ?<name> of
    <block> is filled twice`.
  - an unfilled placeholder at the end of the reference line is
    a validate error: `dsl:line:col: <block> needs a value for
    <param> (placeholder ?<name>)`. the error points at the
    reference line, at the column of the block name.
  - extra values with no placeholder left to fill are an error:
    `dsl:line:col: <block> takes <n> values, got <m>`.
- a placeholder's supplied value is type- and range-checked at
  the use site, against the parameter it fills, with the error
  pointing at the use line (the column of the offending
  argument) and naming the parameter and the block:
  `dsl:line:col: celshade threshold is 150%, outside its range
  0.0 to 1.0`. the definition itself cannot check a placeholder
  — there is no value there to check.
- **DECISION — no placeholder defaults in v1.** every
  placeholder must be filled at every use site. if a value is
  usually fixed, write it literally in the definition instead of
  making it a placeholder. defaults (e.g. `?radius 8` meaning
  "8 unless given") are the obvious v2 addition — open question
  §8.2.
- a placeholder may sit in any value slot an inner line has:
  effect params, blend opacity on an inner line's fade
  (`fade normal ?`), palette names? no — `?` in an enum slot
  (effect mode, palette name, blend name) is allowed at
  definition; at use, the supplied value is validated against
  the enum / palette resolution, error at the use line. a `?`
  where a *name* is expected (`as ?`, a block reference name)
  is an error at definition: placeholders are values, not names.

### 1.4 names — one shared namespace

**DECISION — layers, blocks, and aliases share one namespace
per file.** a name is lowercase `[a-z0-9-_]` (the existing
`NAME_RE`, max 64 chars), and a name defined as any one kind
cannot also be a name of another kind. redefining a name in any
form is an error at the second definition:
`dsl:line:col: name <name> is already defined` (the existing
duplicate-name error, extended to all three kinds). this is what
makes bare-name references unambiguous: a bare name can only
ever be one thing.

- the namespace is per file. a preset inlined by `use preset`
  resolves its own names inside itself and they do not leak out
  (§3.3) — the existing sub-parser behaviour (`sub.named = {}`),
  extended to blocks and aliases.
- names defined *inside* a block (a layer line with `as <name>`
  in a block body) are scoped to that block: they do not leak
  out, and referencing one from outside the block is an
  `unknown <name>` error. **DECISION.** a block is a
  self-contained group; its internal names are implementation
  detail. the reverse holds too: an inner line may reference a
  name defined *before* the block at the top level — blocks
  close over the file scope at their definition point. (an inner
  line referencing a name defined *after* the block is a
  define-before-use error, §1.1.)

### 1.5 bare-name reference lines

a line starting with a bare name is a reference to whatever that
name is in the shared namespace:

```
<name> [<arg> ...] [fade|blend <blend> [<opacity>]] [as <name>]
```

- if `<name>` is a **block**: a block reference (§1.2).
  arguments fill its placeholders; the fade is the block's exit
  blend; `as` is an error (§1.2).
- if `<name>` is an **alias**: an alias use (§3.2). arguments
  fill its placeholders; the fade is the aliased layer's fade;
  `as` is allowed (it names the single expanded layer).
- if `<name>` is a **named layer**: a layer reference. no
  arguments (a layer has no placeholders — extra tokens are an
  error); the fade, when present, **replaces** the layer's own
  fade; without a fade the layer's own fade applies; `as` is
  allowed (it names the copy). **DECISION — reference-line fade
  overrides.** this is new behaviour for layers (today `use
  grain` copies the layer verbatim, fade included), and it is
  the useful half of the block semantics applied to layers:
  reuse a layer with a different blend at the use site.
- `use <name>` stays as the explicit layer-copy form and keeps
  working exactly as today (verbatim copy, layer's own fade, no
  arguments, no fade on the `use` line). **DECISION — `use` is
  layer-only.** `use <name>` where `<name>` is a block or alias
  is an error with a pointer: `dsl:line:col: <name> is a block —
  write '<name> ...' not 'use <name>'` (same shape for an
  alias). the two forms coexist because `use` predates blocks;
  the serialiser writes back whichever form the user wrote.
- a bare name that is none of the above: `unknown <name>` with
  did-you-mean across the shared namespace (block + alias +
  layer names), same `_suggest` rule as today (edit distance,
  one best match, cutoff 0.6).
- a bare *effect* name on a line (`scanline bands 12` with no
  `layer`) keeps today's error: `'<name>' is an effect — a layer
  line reads 'layer <name> <param> <value> ...'`.

## 2. snapshot semantics

### 2.1 the model

the pipeline gains a snapshot stack, separate from history.
history is the ring buffer of past accumulator states that
`feedback` reads (being fixed separately to read the previous
state). the snapshot stack holds block bases. the two never
interact: a snapshot is not a history entry and a history entry
is not a snapshot.

at compile time a preset flattens to a list of ops, in
definition order, depth-first:

- **effect step** — `(fx, blend)`, as today.
- **block enter** — push a snapshot of the current accumulator
  onto the snapshot stack.
- **block exit** — pop the snapshot (the block's base), blend
  the block's accumulated result into it with the reference
  line's blend, and make that the accumulator.

`use` and `use preset` keep flattening exactly as today (flat
copies, no ops). blocks are the first nested structure in the
model — the `Layer` model gains kind `"block"` (reference: block
name, resolved args, fade, `expanded` = the flattened inner
ops) and kind `"block_def"` is not a layer at all: definitions
live in the parser's namespace, not in the layer list, and
serialise back as the definition text.

### 2.2 the rules, precisely

1. when a block reference is reached, the snapshot is taken
   from the accumulator *as it is at that moment* — the canvas
   before the block, including every layer above the reference.
2. the first inner line takes the snapshot as its input. (the
   base is not transparency and it is not blank — it is the
   pre-block image, and the first inner effect renders onto it.)
3. inner lines render serially in definition order, each
   blending into the running result with its own blend (default
   normal 1.0 when no fade is written). the running result
   starts as the snapshot.
4. at block exit, the running result blends back into the
   snapshot with the reference line's blend, and that becomes
   the accumulator. the snapshot is popped.
5. nested blocks: each level snapshots its own base — the
   accumulator at that level's entry. the stack depth equals
   the nesting depth. a block used inside another block sees the
   outer block's running result as its base, not the outer
   block's base — the sealed-room rule (§0) holds at every
   level: each block's inner lines see only the previous layer's
   output within that block.
6. a block with zero inner lines (empty body, or only comments)
   is an error at definition: `dsl:line:col: block <name> has
   no layers`. a group that does nothing is not a group.
7. a block used twice renders its inner lines twice, from two
   different bases (the canvas at each use site). the two uses
   are independent — editing the definition changes both, but
   the renders differ because the bases differ.
8. history records the accumulator after every effect step AND
   after every block exit (the blended-back result). snapshot
   enter/exit ops do not themselves read history. `feedback`
   inside a block reads history exactly as outside one — its
   history may include states from before the block started.
   that is existing behaviour, not a block concern.

### 2.3 determinism (RNG)

per-step seeds today are `hash((seed, i, fx.name))` where `i` is
the flat step index (`core.py: Pipeline.run`). blocks flatten
in definition order, depth-first, and the flat index is what
counts — so the same block used twice rolls differently each
time, exactly like `use` today. **DECISION.** the alternative
(index within the block, so two uses roll identically) was
rejected: it would make a block's inner layers depend on the
block rather than on their position in the render, and it
breaks the rule that the flat step list is the render. the
snapshot enter/exit ops take no RNG and consume no index.
ranges inside a block (`decay 40%..80%`) roll from the same
shared `rng` stream as today, in flattened order.

### 2.4 error cases

- undefined block/alias/layer at a reference line:
  `dsl:line:col: unknown <name> — define it first with ...`
  with did-you-mean (§1.5).
- cyclic block references (direct or through other blocks):
  `dsl:line:col: block <name> uses itself, directly or through
  other blocks` at the reference line inside the definition
  that closes the cycle. detected at definition time via a
  definition stack, the same shape as the preset cycle guard
  (`stack` in `_Parser._parse_use`).
- block used before definition: define-before-use error (§1.1).
- block expansion depth: max 3, same as `use preset`
  (`MAX_PRESET_DEPTH`). a block nesting deeper than 3:
  `dsl:line:col: block references nest too deep (max 3)`.
  **DECISION** — 3 is enough for real stacks (a block of blocks
  of blocks) and it is the cap the codebase already has.
- a block whose expansion would exceed the 20-layer cap: the
  existing cap error, `dsl:line:col: <n> layers after expanding
  uses, max is 20`, at the reference line (§4.3).
- an inner line that is itself invalid (unknown effect, bad
  value): the error points at the inner line's real file line
  and column — definitions are inline in the file, so positions
  are exact. (contrast: errors inside a `use preset` inlined
  preset surface as the first sub-parser error without the inner
  position — a pre-existing limitation this spec does not fix.)

## 3. aliases

### 3.1 definition syntax

```
alias <name> <effect> <param> <value-or-?> [<param> <value-or-?> ...]
```

- one line, top-level only (same rule as blocks, §1.1). the
  effect must be a real effect name — **DECISION: an alias wraps
  one real effect, not another alias and not a block.** chaining
  aliases adds resolution-order machinery for no real gain: if
  you want a group, that is what a block is for. an alias whose
  effect is an alias/block name is an error at definition:
  `dsl:line:col: alias <name> must wrap an effect, got <name>`.
- values are any valid value form for that parameter (numbers,
  `%`, fractions, enums, palette names) or a placeholder `?` /
  `?name` (§1.3). predefined values are literal: they are the
  values the alias uses unless the placeholder says otherwise.
  an alias may have zero placeholders — then it is a fixed
  shorthand for one effect line, and its use site takes no
  arguments (extra arguments are an error, §3.2).
- duplicate placeholder names in one alias: error at
  definition: `dsl:line:col: placeholder ?<name> is given twice
  in alias <name>`.
- a `?` in a slot that takes a name (`as ?`): error at
  definition — placeholders are values, not names (§1.3).

### 3.2 alias use sites

an alias is used in either of two forms, which differ only in
how arguments are written:

- **bare reference line:** `<alias-name> [<arg> ...]
  [fade|blend ...] [as <name>]` — arguments are positional
  bare values and `name value` pairs, exactly as for blocks
  (§1.3). the fade is the aliased layer's fade.
- **`layer` line:** `layer <alias-name> <param> <value> ...
  [as <name>] [fade|blend ...]` — arguments are `name value`
  pairs only (it is a layer line; a bare value after the alias
  name is an `unknown parameter` error, as on any layer line).
  this is the natural form for a single effect, and it is how
  the builder model will usually emit alias uses.

both forms expand to one effect layer. editing an alias use's
parameters (in the IDE, §6) edits the use site's arguments,
never the definition. two uses of the same alias are
independent — flat-copy semantics, like `use`.

- too many arguments: `dsl:line:col: alias <name> takes <n>
  values, got <m>`. too few / unfilled placeholder:
  `dsl:line:col: alias <name> needs a value for <param>
  (placeholder ?<name>)` (§1.3). type/range errors point at
  the use line, naming the parameter and the alias (§1.3).

### 3.3 scope — local to the preset file

aliases are local to the preset file (settled, §0). concretely:

- an alias defined in a preset is visible only in that file's
  text, from its definition line down.
- when a preset is inlined by `use preset`, its aliases (and
  blocks, and named layers) are resolved *inside* the inlined
  text by the sub-parser, exactly as named layers are today
  (`sub.named = {}` — extended to a shared-namespace
  sub-namespace). the outer file cannot reference the inner
  preset's aliases or blocks, and the inner preset cannot
  reference the outer file's. the inlined layers lose their
  names on the way out, as today.
- shared/specialized aliases (a library of aliases, resolved
  user > server > global like presets and palettes) are a later
  step, not this spec. when they land, the resolution rule to
  reuse is the preset/palette one.

## 4. interaction with the existing DSL

### 4.1 `use` vs block reference vs bare name

| form | resolves to | expansion | fade |
|---|---|---|---|
| `use <name>` | named layer only | flat copy, 1 layer | the layer's own |
| `<name> ...` | layer / alias / block (§1.5) | layer: 1; alias: 1; block: its inner layers | reference-line fade replaces the item's own fade |
| `use preset <name>` | preset | its layers, depth ≤ 3 | each layer's own |
| `layer <alias> ...` | alias | 1 layer | the line's fade |

### 4.2 named layers inside blocks

names defined inside a block are scoped to that block (§1.4).
a layer line inside a block may still carry `as <name>` and be
referenced by a later inner line of the *same* block (`use
<name>` or a bare reference). a name defined inside a block
that collides with a top-level name is an error (one namespace
per scope — the block scope shadows nothing, it collides).

### 4.3 the 20-layer cap

the cap counts expanded effect layers, exactly as today:

- a block definition: 0.
- a block reference: the number of effect layers its expansion
  produces (inner layers, recursively expanded — a nested block
  reference inside counts as its own expansion).
- an alias use / named-layer reference: 1.
- `use preset`: as today.

the cap is enforced during parsing via the existing
`_check_cap` at each reference line, so the error points at the
line that pushed the total over 20.

### 4.4 errors and serialisation

- error positions are real file lines for everything defined in
  the file, including inner lines of blocks (§2.4). errors in an
  inlined preset's blocks/aliases surface the way inlined
  preset errors do today (first sub-parser error).
- the serialiser writes values exactly as written (`50%` stays
  `50%`, `1/2` stays `1/2`), and writes back whichever word a
  line used (`blend` or `fade`). block definitions serialise as
  the definition text, in definition order, before the layers
  that use them. reference lines serialise as the bare name +
  arguments in the order given + fade + `as`. `POST
  /dsl/validate`'s `normalized` includes definitions.
- `count_layers` (used by the API for the cap pre-check) counts
  definition lines as 0 and reference lines as 1 — the parser
  remains the authority on the expanded count, as today.

## 5. builder prompt teaching

the builder's prompt is registry-generated
(`builder.py:72`, `registry_prompt_text` — `dsl_syntax` plus
the `keywords` list), so blocks and aliases reach the model
through the registry, not a hardcoded prompt. the registry
changes:

- `dsl_syntax` gains a blocks + aliases paragraph (draft text,
  to be inserted verbatim into `primitives.json`):

> a block is a named group of filters. define it once at the
> top of the file: block <name> {, then one filter line per
> line, then } alone on a line. a block renders against a
> snapshot of the canvas as it was before the block started:
> the first inner line takes that snapshot as its input, inner
> lines run serially in definition order each with its own
> blend, and the group result blends back into the snapshot
> with the blend on the reference line. a block is sealed —
> inner lines only ever see the previous layer's output, never
> the block's base. reference a block by its bare name, with
> its blend on the same line: celshade blend soft_light 60%.
> an alias is a parametrized single effect: alias <name>
> <effect> <param> <value> ... , with ? where a value must be
> supplied at the use site. use an alias as a layer line
> (layer <alias> <param> <value> ...) or by bare name. a ?
> placeholder must be filled at every use site, positionally
> in definition order or by name (name value) — an unfilled
> placeholder is an error. define a block, alias, or layer
> before you use it. a preset is not parametrized — if the user
> wants variation, define a block with placeholders, do not
> parametrize the preset. canonical example — cel shading:
> block celshade { layer edges mode sobel threshold 30% /
> layer invert / layer blur mode gaussian radius 8 } then
> celshade blend soft_light 60%.

- `keywords` gains two entries:
  - `block` — "defines a named group of filters: block
    <name> { ... } at the top of the file, one filter line per
    line, } alone on a line. reference it by bare name with
    its blend on the same line. a block renders against a
    snapshot of the canvas as it was before the block started
    and blends back into it — inner lines only ever see the
    previous layer's output." usage: the celshade definition
    and reference from §tl;dr.
  - `alias` — "defines a parametrized single effect: alias
    <name> <effect> <param> <value> ... , with ? where a value
    must be supplied at the use site. use it as a layer line or
    by bare name. a ? placeholder must be filled at every use
    site." usage: `alias softblur blur mode gaussian radius ?`
    / `layer softblur 8`.
- the model must also be told, in the same registry text: a
  block reference's blend is the block's exit blend (not a
  layer fade); a block with no placeholders takes no arguments;
  blocks nest by reference, definitions live at the top level.
- no new bot commands. blocks and aliases are DSL text — the
  builder emits them in sessions, `/dsl` answers them from the
  registry (§5, second bullet), and the IDE edits them (§6).
  the builder's validation (compile + dry-run) already covers
  them once the parser does.

## 6. IDE needs

the frontend is `~/workspace/vercel-apps/gigglebitch/index.html`.
the IDE already renders `use` rows as reference rows (no param
controls, no duplicate button) — blocks follow that pattern.

- **autocomplete** (registry-fed, slot-aware, never hardcoded):
  `block` and `alias` offered at line start; block/alias/layer
  names offered in reference slots (bare-name position, and the
  effect slot of a `layer` line for aliases); after a block or
  alias name on a reference line, its placeholder names (with
  the parameter each fills) plus value hints from the
  parameter's range; inside a block definition, normal
  layer-line completion. `{` / `}` are structural, not
  completed.
- **go-to-definition:** activating a bare reference jumps to
  the definition line in the same file (blocks and aliases are
  top-level, so the target is always a line number in this
  file). `use <name>` already has its planned jump to the named
  layer; `use preset <name>` opens the referenced preset. the
  reverse — find-all-uses — lists every reference line of a
  block/alias/layer in the file.
- **rename:** renaming a block/alias/layer rewrites the
  definition line and every reference line in the same file.
  the rename checks the shared namespace for collisions across
  all three kinds (§1.4) and refuses with the duplicate-name
  error.
- **Layers panel:** a block reference renders as a reference
  row (like a `use` row): the block name, its expanded layer
  count, and a blend control for the reference line's blend —
  **DECISION: the block's own blend IS editable on the row**,
  because the blend belongs to the reference, not the
  definition. no param controls for the block itself (its
  parameters live in the definition). an alias use renders as a
  normal layer row (it is one effect): the alias name, the
  resolved effect, and its argument values as editable params.
  a block *definition* is not a stack row — definitions are
  shown in a separate collapsible "blocks & aliases" section
  above the stack (name, kind, one-line summary, jump to the
  definition line). the section is read-only in v1: definitions
  are edited as text.
- **live mirror + two-way sync:** the mirror rebuilds the stack
  rows from the text on the debounced validation pass, as today.
  a block row's blend control writes the reference line's fade
  (same two-way rule as any slider: the text updates, the mirror
  must not clobber an in-progress drag — the guard the two-way
  sync build adds). editing an alias row's params writes the
  use site's arguments. the mirror never rewrites definition
  text. text that does not parse keeps the last good stack, as
  today.
- **docs strip:** the token under the caret shows registry docs
  for `block` / `alias` / `?` when the caret is on them — the
  `block` and `alias` keyword entries (§5) are the source, plus
  a `?` entry: "a placeholder — fill it at the use site,
  positionally in definition order or by name".

## 7. implementation steps, ordered

each step lists its acceptance check. steps run in order; do not
parallelise across them — they touch the same files (`dsl.py`,
`core.py`, `primitives.json`, `builder.py`, the frontend).

**dependency:** this implementation runs AFTER the
currently-running effects build (blur / edges / invert) and the
queued memory build (float32, lazy history, feedback fix) land.
the effects build adds the effect params the cel-shading example
uses; the memory build changes the pipeline the snapshot stack
sits beside. the Rust core ports block semantics later, from
this spec — the snapshot-stack model in §2.1 is
language-neutral on purpose.

1. **parser — definitions.** `block` / `alias` definition
   lines, the shared namespace, placeholders, duplicate and
   define-before-use errors. acceptance: the §tl;dr example and
   the parametrized variant parse; an undefined reference, a
   duplicate name, and a forward reference each produce the
   exact error strings in §1–§3.
2. **parser — references and expansion.** bare-name reference
   lines, use-site argument filling (positional + named),
   unfilled/duplicate/extra-argument errors, cycle detection,
   depth ≤ 3, cap counting after expansion. acceptance:
   `celshade 30% 8` fills threshold then radius; `celshade
   radius 8` fills by name; a cyclic pair of blocks errors at
   the definition that closes the cycle; a 4-deep nesting
   errors; a block expanding past 20 layers errors at the
   reference line.
3. **compile — snapshot stack.** `Layer` kind `"block"` with
   flattened inner ops; `Pipeline` gains the snapshot stack
   (§2.1); history records post-block-exit states (§2.2.8).
   acceptance: the cel-shading block renders; a block of a
   single `invert` at 50% renders identically to the same stack
   written flat; nested blocks render; a block used twice
   rolls differently (flat-index RNG, §2.3); the sealed-room
   rule holds by construction (there is no path from an inner
   line to the base except through the snapshot).
4. **validation.** `POST /dsl/validate` reports block/alias
   errors with real line:col; the 128px dry-run covers blocks.
   acceptance: every error in §2.4/§3.2 appears in the
   `errors` list with the right position; a valid block
   validates with `normalized` carrying the definition text.
5. **registry + builder prompt.** `dsl_syntax` paragraph and
   `block` / `alias` keyword entries (§5); bot `/dsl` answers
   `block`, `alias`, and `?` from the registry; the builder
   prompt teaches the cel-shading example. acceptance: `/dsl
   query:celshade` is not the check — the check is `/dsl
   query:block` and `/dsl query:alias` returning the registry
   text, and a builder session emitting a valid block when
   asked for cel shading.
6. **IDE.** autocomplete, go-to-definition, find-all-uses,
   rename, block reference rows (blend editable), alias rows
   (params editable), the definitions section, mirror/sync
   rules (§6). acceptance: the frontend harness covers block
   reference rows and the definitions section; a block row's
   blend edit writes the reference line's fade and re-renders;
   a rename rewrites definition + all references.
7. **tests.** new `test_blocks.py`: grammar (definitions,
   references, placeholders, both alias forms), snapshot
   semantics (single-invert block == flat stack; first inner
   line sees the base; nested blocks; block used twice differs
   by base), errors (every string in §1–§3), cap counting,
   alias placeholder errors, cel-shading renders at 1200px and
   full res. acceptance: the suite green, plus the full existing
   suites green with no regressions.
8. **docs.** cheat sheet gains a blocks + aliases section (the
   cel-shading example verbatim); the DSL spec
   (`gigglebitch-dsl-v2.md`) gains a pointer to this spec. the
   Rust core design doc (`specs/rust-engine-core-design.md`)
   gains a blocks section pointing here — the Rust port follows
   this spec, it does not re-decide it.

## 8. open questions

1. **nested definitions** — decided top-level only (§1.1),
   flagged for correction. is there a real case for defining a
   block inside another block, or is top-level + reference
   enough?
2. **placeholder defaults** — decided none in v1 (§1.3). is
   `?radius 8` (default 8 unless given) worth a syntax, or
   does "write it literally" cover it?
3. **the `->`** — decided not syntax (§1.2). did oz mean
   something by it — an apply marker, a "this renders to"
   arrow — or was it sketch punctuation?
4. **named groups** — decided `as` is an error on block
   references (§1.2). should a block use be nameable so a later
   `use <name>` can copy the whole expanded group, or is
   re-referencing the block by name enough?
5. **max definitions per file** — no cap proposed. a preset
   with 50 block definitions is legal in this spec; is that
   fine, or should definitions count toward something?
6. **alias wrapping alias** — decided no (§3.1). is there a
   case for an alias of an alias, or does that just hide the
   effect?
7. **should `use` accept blocks/aliases too?** — decided no,
   `use` stays layer-only (§1.5). is the bare-name form enough,
   or is the `use` uniformity worth the ambiguity it would
   introduce?
8. **block-local history** — history today is global across the
   pipeline (§2.2.8). should entering a block reset or scope
   history (so `feedback` inside a block can only see states
   from inside the block), or is the global history the right
   behaviour? no opinion in this spec — the feedback fix lands
   separately and history semantics are its question, not
   blocks'.

## appendix — error catalogue

every error string this spec introduces, in one place, so the
implementation and the tests agree:

- `block <name> is missing its closing }`
- `} without a block to close`
- `block definitions live at the top level — move it out of <name>`
- `block <name> has no layers`
- `block <name> uses itself, directly or through other blocks`
- `block references nest too deep (max 3)`
- `<block> needs a value for <param> (placeholder ?<name>)`
- `<block> takes <n> values, got <m>`
- `placeholder ?<name> of <block> is filled twice`
- `<name> has no placeholder called <name>`
- `alias <name> needs a value for <param> (placeholder ?<name>)`
- `alias <name> takes <n> values, got <m>`
- `placeholder ?<name> is given twice in alias <name>`
- `alias <name> must wrap an effect, got <name>`
- `<name> is a block — write '<name> ...' not 'use <name>'`
- `<name> is an alias — write '<name> ...' not 'use <name>'`
- `block <name> expands to many layers — it can't be named as one layer with as <name>`
- `'_' is not a placeholder — use '?'`
- `unexpected token '->'`
- `<n> layers after expanding uses, max is 20` (existing, now
  also reachable through block expansion)
- `name <name> is already defined` (existing, extended to the
  shared namespace)
- `unknown <name> — define it first with ...` (existing, with
  did-you-mean across the shared namespace)
