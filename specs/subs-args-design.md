# subs + aliases — design spec

oz approved writing this spec Dec 5, 2026 21:13 CST ("yeah" to
writing it, after the design settled in discussion). design only —
no code has been written against it. it **supersedes**
`blocks-aliases-design.md` (the block + `?`-placeholder design,
built and deployed Dec 5, 2026): the implementation is replaced,
not extended — the old spec stays in git history, and §7 says how
the replacement lands. it is grounded in the DSL as it ships
today (`gigglebitch/dsl.py` — `BlockDef`, `AliasDef`,
`Placeholder`, `_parse_block` line 718, `_parse_alias`,
`_fill_args` line 1014, `_parse_reference` line 1274,
`_parse_line` line 1634, `serialize_layer` line 1950,
`serialize_layers` line 2018, `serialize_document` line 2024;
`primitives.json` keywords `block`, `alias`, `?`), in the paren
form + layer-optional spec (`specs/paren-form-layer-optional.md`,
settled Dec 5, 2026 20:28 CST, not yet built), and in the settled
decisions in §0. every decision that goes beyond what oz settled
is marked **DECISION** — argue with those. the open questions
are in §8.

## tl;dr

a **sub** is a named, parametrized group of filters — a
subroutine. it declares its arguments up front in a signature,
references them in its body with `$`, and is called positionally,
like any other filter. an **alias** is a parametrized single
effect — a lambda: its arguments are the `?` holes in its one
effect line, filled positionally left to right. both are defined
once — top-level, or nested inside a sub body (either way they
register in the one global namespace, §1.1) — and referenced by
bare name.
a sub renders against a snapshot of the canvas as it was before
the sub started; its inner lines run serially, each with its own
blend; the group result blends back into the snapshot with the
sub's own blend. a sub is a sealed room: inner lines only ever
see the previous layer's output, never the sub's base.

## the worked example — cel shading

this is the first real use case (oz, Dec 5, 2026 00:32 CST):
edge detection + color inversion + gaussian blur, layered with a
blend. the whole thing is one sub, and the preset that uses it
is three lines:

```
# cel shading: edges + invert + gaussian blur, blended back
sub celshade(edge: 0.3) {
  layer edges mode sobel threshold $edge
  layer invert
  layer blur mode gaussian radius 8
}

layer scanline bands 12
celshade blend soft_light 60%
```

what happens, step by step:

1. `layer scanline bands 12` renders onto the canvas as usual.
2. `celshade blend soft_light 60%` is a sub reference. the
   pipeline snapshots the canvas — this snapshot is the sub's
   base.
3. inside the sub, the first line (`edges`) takes the base as
   its input, with `threshold` filled from the argument `edge`
   (0.3, the declared default — the call passed nothing), and
   blends its output back at normal 1.0 (no fade written, so
   default normal at full strength). `invert` takes that result,
   `blur` takes that result. serial, one thing at a time,
   exactly like top-level layers.
4. at sub exit, the sub's accumulated result blends back into
   the base with the reference line's blend — `soft_light 60%` —
   and that becomes the canvas.

the parametrized call, same sub, with the edge threshold
supplied at the use site:

```
celshade 30% blend soft_light 60%
```

`30%` fills `edge` positionally. and the alias form of a
single effect, for contrast:

```
alias softblur blur mode gaussian radius ?
softblur 12
```

## 0. settled decisions (oz, Dec 4–5, 2026 — do not re-decide)

carried over from the blocks design (the semantics did not
change, only the parameter mechanism and the name):

- a sub is a named, parametrized group of filters. a preset can
  be a sub of subs/layers/etc. (Dec 4, 2026 23:37 CST.)
- sub semantics: renders against a snapshot of the canvas as it
  was before the sub started; inner lines render serially in
  definition order, each with its own blend enforced; then the
  group result blends back into the original snapshot with the
  sub's blend. the sub's base is the pre-block image, not
  transparency. (Dec 4, 2026 23:37 CST.)
- inner lines: anything the parser recognizes as a valid filter
  line — an effect name, an alias, a full layer line, even a
  reference to another sub. subs nest / are recursive. a line
  with no fade is default normal at full strength. (Dec 4, 2026
  23:41 CST.)
- aliases: a parametrized single effect (a sub is the group
  version of the same idea). (Dec 4, 2026 23:34 CST.)
- a preset is NOT parametrized — it is a full replication of steps
  you go in and edit. (Dec 4, 2026 23:34 CST.)
- **sealed-room decision** (Dec 5, 2026 01:04 CST): a sub is
  sealed — inner layers only ever see the previous layer's output,
  never the sub's base. future exploration (noted, NOT in this
  spec's build): allow effects inside a sub to reference the
  sub's base, e.g. feedback ghosting against the pre-sub image.
- first use case: cel shading (Dec 5, 2026 00:32 CST) — §tl;dr.
- user-implementable filters: parked (needs an actual
  computational paradigm) — out of scope for this spec.
- history: only `feedback` reads history, and it is being fixed
  separately to read the previous state (`history[-2]`, falling
  back to its own input when no earlier state exists). subs do
  not change history; sub snapshots are a separate stack (depth
  = nesting depth). (Dec 5, 2026 01:04 CST.)

new in this design (Dec 5, 2026 20:34–21:13 CST):

- **`sub` replaces `block`.** a block with parameters is a
  subroutine; an alias is more like a lambda (one expression
  instead of a body). the keyword is `sub`; `alias` stays
  `alias` — oz's own examples write it. (Dec 5, 2026 20:34
  CST, confirmed by the alias example Dec 5, 2026 20:40 CST.)
- **arguments replace `?` for subs.** a sub takes arguments
  (optional, required, default) and the user puts those
  arguments as values in the sub. (Dec 5, 2026 20:34 CST.)
- **body reference is `$name`.** the `$` sigil marks an
  argument reference, so it is always unambiguous and a bare
  word is always a literal. (Dec 5, 2026 20:36 CST.)
- **declaration syntax** is `sub <name>(<arg>, ...)` — args in
  parens in the signature. (Dec 5, 2026 20:40 CST.)
- **optional is the default state of an argument.** unfilled,
  it defaults to an empty value — the parameter it fills is
  omitted and the effect's own default applies. (Dec 5, 2026
  20:40 CST.)
- **the use site treats a sub/alias like any other filter.**
  arguments are positional, filled left to right:
  `alias x filter(a:?, b:?)` then `x 1 2`. (Dec 5, 2026 20:40
  CST.)
- **required is `!` at the end of the param name** in the
  signature (`edge!` — must be supplied, else a validate
  error). (Dec 5, 2026 20:42 CST.)
- **`?` is for aliases.** alias-only — sub bodies use declared
  args and `$` exclusively. (Dec 5, 2026 20:42 CST.)
- **`as` on a sub reference is unnecessary — the identifier is
  the subname.** no naming a sub's use with `as`; to reuse a
  sub's result, reference the sub by name again. (Dec 5, 2026
  21:13 CST.) this closes the old spec's §8.4 (named groups).
- **layer-optional + paren form settled** (Dec 5, 2026 20:28
  CST): `layer` is optional everywhere, and filter arg lists
  use parens with `:` pairs separated by a comma, a newline,
  or both. the sub signature and a paren-form sub call read
  like that call syntax — that coherence is deliberate, not
  accidental.

decided while answering §8 (Dec 5, 2026 21:47 CST):

- **paren-form sub calls take named and positional args.**
  `celshade(edge: 30%)` is the ideal call; a bare value in the
  parens fills the next unfilled argument left to right.
- **`?` holes are optional-only, no `?!`.** too few leaves
  the unfilled holes out; too many drops the extras silently.
- **no alias defaults.** a hole is optional-empty only; use a
  sub when you need a default.
- **nested definitions are allowed, one global scope.** a
  definition inside a sub body registers globally at its file
  position — no closures, no locals, no namespacing.
- **no cap on definitions per file.** define 500, use one;
  the bounds are on use (depth 3, cycle detection, 20-layer
  cap after expansion).
- **alias wrapping alias: no.** an alias wraps one real effect.
- **`use` stays layer-only.** no subs/aliases through `use`;
  the bare-name form is enough.
- **history stays global.** it is the less memory-intensive
  option — one history list, at most 2 frames; scoping it
  would hold a saved history per open sub.
- **`block` removal, no deprecation.** nobody used blocks.
- **cycles are a compile-time error, even when unused.** a
  cycle fires at definition time, not at expansion — a preset
  file is either fully valid or not.

## 1. the grammar

### 1.1 sub definitions

```
sub <name>(<arg> [, <arg> ...]) {
  <inner line>
  ...
}
```

- `sub <name>(...) {` opens a definition. the `{` is on the
  definition line; the closing `}` is alone on a line. inner
  lines are the same line grammar as top-level lines (layer
  lines, bare references, `use` lines, comments, blank lines).
  indentation is cosmetic — the tokenizer already ignores
  leading whitespace, and `}` is recognised after stripping.
- an argument in the signature is one of three forms:
  - `name` — optional, defaults to empty when not supplied
    (§0: optional is the default state).
  - `name: <default>` — optional, with a default value.
  - `name!` — required, must be supplied at every use site.
  - `name!: <default>` is an error at definition:
    `dsl:line:col: argument <name> of <sub> is required — it
    can't have a default`. required and defaulted contradict
    each other; say which one it is.
- **DECISION — parens are required when there are arguments,
  optional when there are none.** `sub celshade {` is a no-arg
  sub; `sub celshade() {` is the same thing. the use site for
  a no-arg sub is the bare name, no parens, so the definition
  without parens matches it.
- argument names are `NAME_RE` (lowercase `[a-z0-9-_]`, max 64
  chars), unique within the signature. a duplicate is an error
  at definition: `dsl:line:col: argument <name> is given twice
  in sub <name>`.
- a default is any valid value form (`50%`, `1/2`, a range, an
  enum word, a palette name, a number). it is stored as written
  and checked against each parameter it fills at expansion
  time, at the use site (§1.3) — a default cannot be checked at
  definition, because the signature does not say which
  parameter the argument fills.
- **DECISION — nested definitions are allowed, and they define
  into the one global namespace (oz, Dec 5, 2026 21:47 CST).**
  a `sub` line inside a sub body is legal; it registers at its
  file position, exactly as if it were written at the top
  level, and the define-before-use rule applies in file order
  — a reference to it must come after its definition line,
  whether the reference sits at the top level or inside
  another sub's body. there is no scoping: a sub defined
  inside another sub is visible everywhere below its line,
  not only inside the outer sub. this is deliberately the
  whole scoping story — one global scope, no closures, no
  locals, no namespacing (oz: "this is slowly becoming a whole
  programming language"). if a real case for local scope ever
  appears, that is a new design, not an extension of this one.
- **DECISION — define before use.** a sub, alias, or named
  layer must be defined above the line that references it. a
  forward reference is an `unknown <name>` error at the
  reference line, with did-you-mean across the shared namespace
  (§1.4). this is the rule `use` already has; subs follow it.
- a sub definition is validated when it is defined, not lazily
  at first use: unknown names, `$` references to undeclared
  arguments, cycles, and duplicate names all error at the
  definition, so a preset file is either fully valid or not.
  an unused broken sub still errors — that is deliberate, same
  as an unused broken layer line today.
- unclosed sub at end of file: `dsl:line:col: sub <name>
  is missing its closing }` at the definition line. a `}` with
  no open sub: `dsl:line:col: } without a sub to close`.
- a sub definition counts **0** toward the 20-layer cap
  (§4.3). definitions are not layers.
- **DECISION — no cap on definitions per file (oz, Dec 5,
  2026 21:47 CST).** define 500, use one — the definitions
  are cheap next to the render work, and the unused ones cost
  nothing at render time. the bounds that do apply are the
  ones on use: expansion depth max 3 (§2.4), cycle detection
  (§2.4), and the 20-layer cap after expansion (§4.3) — a use
  that chains through many subs still has to fit in 20
  expanded layers.
- **DECISION — `block` is removed, not deprecated.** a `block`
  line is an error with a pointer: `dsl:line:col: 'block' is
  now 'sub' — rename the definition to sub <name>(...) {`.
  the blocks design went live Dec 5, 2026 and the 77 shipped
  presets use no blocks, so the breakage surface is any preset
  written in the last day plus builder sessions — small, and
  the error tells the user exactly what to do. argue with
  this if a deprecation period is wanted (§8.9).

### 1.2 sub references (use sites)

a sub is referenced by a bare name line:

```
<name> [<arg> ...] [fade|blend <blend> [<opacity>]]
```

- the fade on the reference line is the sub's exit blend: the
  group result blends back into the base with it. omitting it
  means `normal 1.0`. the blend word follows the existing rule —
  `blend` preferred, `fade` accepted as a synonym, the serialiser
  keeps whichever word the line used.
- **no `as` on a sub reference** (§0, Dec 5, 2026 21:13 CST):
  `dsl:line:col: sub <name> expands to many layers — it can't
  be named as one layer with as <name>`. the identifier is the
  subname; reference the sub again by name to reuse it.
- **DECISION — the `->` in oz's example is not syntax.** oz's
  sketch (Dec 4, 2026 23:37 CST) ended the use line with `->`:
  `abc fade normal 50% ->`. there is no terminator anywhere else
  in the DSL — every line is self-contained — so `->` is read as
  an artifact of the sketch (an arrow meaning "this is what
  happens"), not a token. a literal `->` on a reference line is
  an error: `dsl:line:col: unexpected token '->'`. if oz meant
  `->` as an apply/terminator token, say so and it can be added —
  but it needs a meaning no other line has.
- **use-site arguments.** on a reference line, arguments are
  bare values (positional) and `name value` pairs (named), and
  the fade keyword terminates the argument list:
  - a bare value fills the next unfilled argument in signature
    order.
  - a `name value` pair fills the argument named `name`.
    `name` must be an argument of this sub, else
    `dsl:line:col: <sub> has no argument called <name>`.
  - filling the same argument twice is an error:
    `dsl:line:col: argument <name> of <sub> is filled twice`.
    this can only happen with two named pairs naming the same
    argument — a positional value always targets the first
    argument not already filled, so it can never double-fill.
  - an unfilled argument at the end of the reference line is
    fine when it is optional (it defaults to empty, §1.3) and
    an error when it is required: `dsl:line:col: <sub> needs
    a value for <arg> (required argument <name>)`. the error
    points at the reference line, at the column of the sub name.
  - extra values with no argument left to fill are an error:
    `dsl:line:col: <sub> takes at most <n> values, got <m>`.
    `<n>` is the declared argument count — a maximum, not an
    exact count, because optional arguments may be left out.
- a supplied value is type- and range-checked at the use site,
  against the parameter the argument fills, with the error
  pointing at the use line (the column of the offending
  argument) and naming the parameter and the sub:
  `dsl:line:col: celshade threshold is 150%, outside its range
  0.0 to 1.0`. the definition itself cannot check a supplied
  value — there is no value there to check. a default is
  checked the same way, at each slot it fills, when the call
  leaves the argument unfilled.
- **DECISION — paren-form sub calls take named and positional
  arguments (oz, Dec 5, 2026 21:47 CST).** `celshade(edge:
  30%)` is the ideal / expected call for a single-param sub —
  named, by key. but a bare value inside the parens is
  positional: `celshade(30%)` fills the first unfilled
  argument in signature order, exactly as a bare value does in
  the flat form. a positional value never double-fills: it
  targets the first argument not already filled by name, so
  `celshade(30%, blur: 8)` fills `edge` positionally and
  `blur` by name. named and positional may mix in either
  order; the blend follows the `)` with the keyword optional,
  per the paren spec §2.4: `celshade(edge: 30%) soft_light
  60%`. this is deliberately different from filter parens
  (paren spec §6 question 4: no bare values in filter parens,
  `blur(8)` is an error) — a sub call is a function call with
  a declared signature, a filter's parens are a named-arg map.
  if that asymmetry reads wrong, the fix is to pick one rule
  for both (§8.1).

### 1.3 sub arguments — the mechanism

a sub's arguments are declared in its signature and referenced
in its body with `$`. the `$` is what makes an argument
reference unambiguous: `$edge` is always an argument, `edge`
is always a literal.

- a `$name` reference may sit in any value slot an inner line
  has: effect params, blend opacity on an inner line's fade
  (`fade normal $edge`), enum slots (effect mode, palette
  name, blend name). at expansion, the supplied value (or the
  default, or empty) is validated against that slot — an enum
  slot checks the value against the enum / palette resolution,
  error at the use line. a `$name` where a *name* is expected
  (`as $x`, a sub reference name) is an error at definition:
  arguments are values, not names.
- **binding, in order.** at a use site, an argument ends up
  in exactly one of three states: supplied (positionally or
  by name, §1.2), defaulted (declared with a default, call
  left it out), or empty (optional, no default, call left it
  out). supplied beats default; default beats empty.
- **empty means the parameter is omitted.** when an argument
  is empty and it fills a parameter slot in the body, that
  parameter is absent from the expanded layer — the effect
  uses its own default for it. an empty argument in a fade
  opacity slot means no opacity was written (1.0); in an enum
  slot it means the parameter is absent (the effect's default
  mode / palette). this is what "defaults to an empty value"
  (§0) means in the engine: nothing is passed, nothing is
  invented.
- **the same argument may fill more than one slot.** each
  slot checks the bound value against its own parameter, so
  one argument can drive two parameters only when the value
  is valid for both.
- **tokenizer.** `$` and `!` are delimiters, split off
  wherever they appear — this spec extends the paren spec's
  tokenizer (§2.7 there), which splits `(`, `)`, `,` and `:`.
  `$` is valid only immediately before an argument name in a
  value slot inside a sub body; `!` is valid only immediately
  after an argument name in a sub signature. anywhere else
  either is an error: `dsl:line:col: unexpected token '$'` /
  `unexpected token '!'`.
- **a `$name` outside a sub body is an error.** at the top
  level there is no argument in scope:
  `dsl:line:col: $<name> is not valid here — $ arguments only
  exist inside a sub`. inside a sub body, a `$name` that is
  not a declared argument of that sub is an error at
  definition: `dsl:line:col: $<name> is not an argument of
  <sub> — declare it in the signature`.
- **a `?` inside a sub body is an error.** `?` is for aliases
  (§0, Dec 5, 2026 20:42 CST): `dsl:line:col: '?' is for
  aliases — in a sub, declare the argument in the signature
  and use $name`. this is the one error that tells a user of
  the old blocks design exactly what changed.
- **DECISION — an argument declared but never used in the
  body is a validate warning, not an error:**
  `argument <name> of <sub> is never used`. dead code is worth
  flagging and not worth refusing — the sub still renders.

### 1.4 names — one shared namespace

**DECISION — layers, subs, and aliases share one namespace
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
  extended to subs and aliases.
- names defined *inside* a sub (a layer line with `as <name>`
  in a sub body) are scoped to that sub: they do not leak
  out, and referencing one from outside the sub is an
  `unknown <name>` error. **DECISION.** a sub is a
  self-contained group; its internal names are implementation
  detail. the reverse holds too: an inner line may reference a
  name defined *before* the sub at the top level — subs
  close over the file scope at their definition point. (an inner
  line referencing a name defined *after* the sub is a
  define-before-use error, §1.1.)
- **DECISION — argument names are a separate scope.** an
  argument name does not collide with the shared namespace: an
  argument called `blur` is fine, and an argument may share
  the name of the parameter it fills (`threshold $threshold`).
  arguments are values, not definitions, so they never enter
  the namespace a bare reference resolves against.

### 1.5 bare-name reference lines

a line starting with a bare name is a reference to whatever that
name is in the shared namespace — or, if no name is defined, an
effect (a layer line, per the paren spec's layer-optional rule).
file-defined names win over effect names (paren spec §1.3);
a bare name that shadows an effect produces a validate warning,
and `layer` is the escape hatch for the effect.

```
<name> [<arg> ...] [fade|blend <blend> [<opacity>]] [as <name>]
```

- if `<name>` is a **sub**: a sub reference (§1.2).
  arguments fill its declared arguments; the fade is the sub's
  exit blend; `as` is an error (§1.2).
- if `<name>` is an **alias**: an alias use (§3.2). arguments
  fill its `?` holes; the fade is the aliased layer's fade;
  `as` is allowed (it names the single expanded layer).
- if `<name>` is a **named layer**: a layer reference. no
  arguments (a layer has no arguments — extra tokens are an
  error); the fade, when present, **replaces** the layer's own
  fade; without a fade the layer's own fade applies; `as` is
  allowed (it names the copy). **DECISION — reference-line fade
  overrides.** this is new behaviour for layers (today `use
  grain` copies the layer verbatim, fade included), and it is
  the useful half of the sub semantics applied to layers:
  reuse a layer with a different blend at the use site.
- if `<name>` is an **effect** and no name is defined: a layer
  line, `layer` optional (paren spec §1). the line is parsed
  as a layer with that effect.
- `use <name>` stays as the explicit layer-copy form and keeps
  working exactly as today (verbatim copy, layer's own fade, no
  arguments, no fade on the `use` line). **DECISION — `use` is
  layer-only.** `use <name>` where `<name>` is a sub or alias
  is an error with a pointer: `dsl:line:col: <name> is a sub —
  write '<name> ...' not 'use <name>'` (same shape for an
  alias). the two forms coexist because `use` predates subs;
  the serialiser writes back whichever form the user wrote.
- a bare name that is none of the above: `unknown <name>` with
  did-you-mean across the shared namespace (sub + alias +
  layer names), same `_suggest` rule as today (edit distance,
  one best match, cutoff 0.6).

## 2. snapshot semantics

### 2.1 the model

the pipeline gains a snapshot stack, separate from history.
history is the ring buffer of past accumulator states that
`feedback` reads (being fixed separately to read the previous
state). the snapshot stack holds sub bases. the two never
interact: a snapshot is not a history entry and a history entry
is not a snapshot.

at compile time a preset flattens to a list of ops, in
definition order, depth-first:

- **effect step** — `(fx, blend)`, as today.
- **sub enter** — push a snapshot of the current accumulator
  onto the snapshot stack.
- **sub exit** — pop the snapshot (the sub's base), blend
  the sub's accumulated result into it with the reference
  line's blend, and make that the accumulator.

`use` and `use preset` keep flattening exactly as today (flat
copies, no ops). subs are the first nested structure in the
model — the `Layer` model gains kind `"sub"` (reference: sub
name, resolved args, fade, `expanded` = the flattened inner
ops) and kind `"sub_def"` is not a layer at all: definitions
live in the parser's namespace, not in the layer list, and
serialise back as the definition text. the existing
`BlockDef` / kind `"block_ref"` are renamed, not kept alongside.

### 2.2 the rules, precisely

1. when a sub reference is reached, the snapshot is taken
   from the accumulator *as it is at that moment* — the canvas
   before the sub, including every layer above the reference.
2. the first inner line takes the snapshot as its input. (the
   base is not transparency and it is not blank — it is the
   pre-sub image, and the first inner effect renders onto it.)
3. inner lines render serially in definition order, each
   blending into the running result with its own blend (default
   normal 1.0 when no fade is written). the running result
   starts as the snapshot.
4. at sub exit, the running result blends back into the
   snapshot with the reference line's blend, and that becomes
   the accumulator. the snapshot is popped.
5. nested subs: each level snapshots its own base — the
   accumulator at that level's entry. the stack depth equals
   the nesting depth. a sub used inside another sub sees the
   outer sub's running result as its base, not the outer
   sub's base — the sealed-room rule (§0) holds at every
   level: each sub's inner lines see only the previous layer's
   output within that sub.
6. a sub with zero inner lines (empty body, or only comments)
   is an error at definition: `dsl:line:col: sub <name> has
   no layers`. a group that does nothing is not a group.
7. a sub used twice renders its inner lines twice, from two
   different bases (the canvas at each use site). the two uses
   are independent — editing the definition changes both, but
   the renders differ because the bases differ.
8. history records the accumulator after every effect step AND
   after every sub exit (the blended-back result). snapshot
   enter/exit ops do not themselves read history. `feedback`
   inside a sub reads history exactly as outside one — its
   history may include states from before the sub started.
   that is existing behaviour, not a sub concern.
   **DECIDED (oz, Dec 5, 2026 21:51 CST): global history stays
   because it is the less memory-intensive option** — one list,
   at most 2 frames, against a save/restore stack holding up
   to 2 saved frames per open sub (§8.8).

### 2.3 determinism (RNG)

per-step seeds today are `hash((seed, i, fx.name))` where `i` is
the flat step index (`core.py: Pipeline.run`). subs flatten
in definition order, depth-first, and the flat index is what
counts — so the same sub used twice rolls differently each
time, exactly like `use` today. **DECISION.** the alternative
(index within the sub, so two uses roll identically) was
rejected: it would make a sub's inner layers depend on the
sub rather than on their position in the render, and it
breaks the rule that the flat step list is the render. the
snapshot enter/exit ops take no RNG and consume no index.
ranges inside a sub (`decay 40%..80%`) roll from the same
shared `rng` stream as today, in flattened order.

### 2.4 error cases

- undefined sub/alias/layer at a reference line:
  `dsl:line:col: unknown <name> — define it first with ...`
  with did-you-mean (§1.5).
- cyclic sub references (direct or through other subs):
  `dsl:line:col: sub <name> uses itself, directly or through
  other subs` at the reference line inside the definition
  that closes the cycle. detected at definition time via a
  definition stack, the same shape as the preset cycle guard
  (`stack` in `_Parser._parse_use`). **DECISION — this is a
  compile-time error (oz, Dec 5, 2026 21:52 CST): it fires at
  definition time even when neither sub in the cycle is ever
  used.** a preset file is either fully valid or not (§1.1) —
  an unused cycle is still a broken definition. the
  alternative (detecting the cycle only at expansion time,
  when a render re-enters a sub already on the expansion
  stack) was rejected: it would let a broken preset validate
  clean and fail a render instead.
- sub used before definition: define-before-use error (§1.1).
- sub expansion depth: max 3, same as `use preset`
  (`MAX_PRESET_DEPTH`). a sub nesting deeper than 3:
  `dsl:line:col: sub references nest too deep (max 3)`.
  **DECISION** — 3 is enough for real stacks (a sub of subs
  of subs) and it is the cap the codebase already has.
- a sub whose expansion would exceed the 20-layer cap: the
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

- one line. the nesting rule is the same as subs (§1.1): an
  alias line inside a sub body is legal and registers into
  the global namespace at its file position. the effect must
  be a real effect name — **DECISION: an alias wraps
  one real effect, not another alias and not a sub.** chaining
  aliases adds resolution-order machinery for no real gain: if
  you want a group, that is what a sub is for. an alias whose
  effect is an alias/sub name is an error at definition:
  `dsl:line:col: alias <name> must wrap an effect, got <name>`.
- values are any valid value form for that parameter (numbers,
  `%`, fractions, enums, palette names) or a placeholder `?` /
  `?name` (§1.3 of the old design, carried over). predefined
  values are literal: they are the values the alias uses unless
  the placeholder says otherwise. an alias may have zero
  placeholders — then it is a fixed shorthand for one effect
  line, and its use site takes no arguments (extra arguments
  are an error, §3.2).
- the definition may also be written in paren form (paren spec
  §2.6, oz's own example Dec 5, 2026 20:40 CST):
  `alias x filter(a:?, b:?)`. the `?` holes work the same in
  either form.
- **DECISION — no default syntax for an alias hole (oz, Dec
  5, 2026 21:47 CST).** a hole is optional-empty only; if you
  need a default, that is what a sub is for (§8.3).
- duplicate placeholder names in one alias: error at
  definition: `dsl:line:col: placeholder ?<name> is given twice
  in alias <name>`.
- a `?` in a slot that takes a name (`as ?`): error at
  definition — placeholders are values, not names (§1.3).
- **`?` is alias-only.** a `?` anywhere else in the file — a
  sub body, a top-level layer line — is an error (§1.3).

### 3.2 alias use sites

an alias is used in either of two forms, which differ only in
how arguments are written:

- **bare reference line:** `<alias-name> [<arg> ...]
  [fade|blend ...] [as <name>]` — arguments are positional
  bare values and `name value` pairs, exactly as for subs
  (§1.2), filling the `?` holes left to right in definition
  order. the fade is the aliased layer's fade.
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

- **changed from the old design: an unfilled hole is no
  longer an error.** a `?` hole is optional by default (§0,
  Dec 5, 2026 20:40 CST) — an unfilled hole means the parameter
  is omitted from the expanded layer, exactly like an empty
  sub argument (§1.3). `softblur` with no arguments renders
  `blur mode gaussian` with no radius — the effect's own
  default applies.
- **DECISION — `?` holes are optional-only, no `?!` (oz, Dec
  5, 2026 21:47 CST).** arguments fill holes left to right.
  too few: the holes with no argument are left out — the
  parameter is omitted, exactly like an empty sub argument
  (§1.3). too many: the values past the last hole are dropped
  silently, no error, no warning. there is no required-hole
  form and no alias-default syntax (§8.2, §8.3 decided).
- type/range errors point at the use line, naming the
  parameter and the alias (§1.2).

### 3.3 scope — local to the preset file

aliases are local to the preset file (settled, §0). concretely:

- an alias defined in a preset is visible only in that file's
  text, from its definition line down.
- when a preset is inlined by `use preset`, its aliases (and
  subs, and named layers) are resolved *inside* the inlined
  text by the sub-parser, exactly as named layers are today
  (`sub.named = {}` — extended to a shared-namespace
  sub-namespace). the outer file cannot reference the inner
  preset's aliases or subs, and the inner preset cannot
  reference the outer file's. the inlined layers lose their
  names on the way out, as today.
- shared/specialized aliases (a library of aliases, resolved
  user > server > global like presets and palettes) are a later
  step, not this spec. when they land, the resolution rule to
  reuse is the preset/palette one.

## 4. interaction with the existing DSL

### 4.1 `use` vs sub reference vs bare name

| form | resolves to | expansion | fade |
|---|---|---|---|
| `use <name>` | named layer only | flat copy, 1 layer | the layer's own |
| `<name> ...` | layer / alias / sub (§1.5) | layer: 1; alias: 1; sub: its inner layers | reference-line fade replaces the item's own fade |
| `use preset <name>` | preset | its layers, depth ≤ 3 | each layer's own |
| `layer <alias> ...` | alias | 1 layer | the line's fade |

### 4.2 named layers inside subs

names defined inside a sub are scoped to that sub (§1.4).
a layer line inside a sub may still carry `as <name>` and be
referenced by a later inner line of the *same* sub (`use
<name>` or a bare reference). a name defined inside a sub
that collides with a top-level name is an error (one namespace
per scope — the sub scope shadows nothing, it collides).

### 4.3 the 20-layer cap

the cap counts expanded effect layers, exactly as today:

- a sub definition: 0.
- a sub reference: the number of effect layers its expansion
  produces (inner layers, recursively expanded — a nested sub
  reference inside counts as its own expansion).
- an alias use / named-layer reference: 1.
- `use preset`: as today.

the cap is enforced during parsing via the existing
`_check_cap` at each reference line, so the error points at the
line that pushed the total over 20.

### 4.4 errors and serialisation

- error positions are real file lines for everything defined in
  the file, including inner lines of subs (§2.4). errors in an
  inlined preset's subs/aliases surface the way inlined preset
  errors do today (first sub-parser error).
- the serialiser writes values exactly as written (`50%` stays
  `50%`, `1/2` stays `1/2`), and writes back whichever word a
  line used (`blend` or `fade`). sub definitions serialise as
  the definition text, in definition order, before the layers
  that use them. reference lines serialise as the bare name +
  arguments in the order given + fade + `as` (where allowed).
  `POST /dsl/validate`'s `normalized` includes definitions.
- a sub reference carries `form: "flat" | "paren"` and
  `paren_text` like a layer (paren spec §3) — the serialiser
  never converts one form into the other.
- `count_layers` (used by the API for the cap pre-check) counts
  definition lines as 0 and reference lines as 1 — the parser
  remains the authority on the expanded count, as today.

### 4.5 the paren form + layer-optional

- a sub body line may be a bare effect name (`layer` optional,
  paren spec §1) or a paren-form layer line, and a `$arg`
  reference may sit in a paren-form value slot:
  `blur(radius: $edge)`.
- a sub call in parens takes named and positional arguments
  (§1.2, DECISION, oz Dec 5, 2026 21:47 CST):
  `celshade(edge: 30%)` named, `celshade(30%)` positional.
- `?` in parens is alias-only (conforming change to the paren
  spec §2.6): the paren spec's example
  `alias softblur blur(radius: ?)` stands as written; a `?`
  inside a sub body's parens is the §1.3 error.
- the sub signature parens are the same delimiters as the
  paren form's — the tokenizer extension in §1.3 (`$` and `!`
  as delimiters) covers the whole file, not just signatures.

## 5. builder prompt teaching

the builder's prompt is registry-generated
(`builder.py:72`, `registry_prompt_text` — `dsl_syntax` plus
the `keywords` list), so subs and aliases reach the model
through the registry, not a hardcoded prompt. the registry
changes:

- `dsl_syntax` gains a subs + aliases paragraph (draft text,
  to be inserted verbatim into `primitives.json`):

> a sub is a named group of filters — a subroutine. define it
> once at the top of the file: sub <name>(<arg>, ...) {, then
> one filter line per line, then } alone on a line. declare
> each argument in the signature: name is optional and
> defaults to empty, name: <default> is optional with a
> default, name! is required. inside the body, put an argument
> where a value goes, with a $ in front: threshold $edge. a
> sub renders against a snapshot of the canvas as it was before
> the sub started: the first inner line takes that snapshot as
> its input, inner lines run serially in definition order each
> with its own blend, and the group result blends back into
> the snapshot with the blend on the reference line. a sub is
> sealed — inner lines only ever see the previous layer's
> output, never the sub's base. call a sub by its bare name,
> with its arguments positionally like any other filter:
> celshade 30% blend soft_light 60%. an alias is a
> parametrized single effect — a lambda: alias <name> <effect>
> <param> <value> ... , with ? where a value is supplied at
> the use site. use an alias as a layer line (layer <alias>
> <param> <value> ...) or by bare name. a ? hole is optional
> — leave it out and the parameter is omitted. ? is for
> aliases only; subs use declared arguments and $. define a
> sub, alias, or layer before you use it. a preset is not
> parametrized — if the user wants variation, define a sub
> with arguments, do not parametrize the preset. canonical
> example — cel shading: sub celshade(edge: 0.3) { layer edges
> mode sobel threshold $edge / layer invert / layer blur mode
> gaussian radius 8 } then celshade blend soft_light 60%.

- `keywords` changes:
  - `block` is **removed** and replaced by `sub` — "defines a
    named group of filters, a subroutine: sub <name>(<arg>,
    ...) { ... } at the top of the file, one filter line per
    line, } alone on a line. declare arguments in the
    signature (name optional, name: <default> defaulted,
    name! required) and use them in the body as $name.
    reference it by bare name with its arguments
    positionally and its blend on the same line. a sub renders
    against a snapshot of the canvas as it was before the sub
    started and blends back into it — inner lines only ever
    see the previous layer's output." usage: the celshade
    definition and reference from §tl;dr.
  - `alias` — rewritten: "defines a parametrized single
    effect, a lambda: alias <name> <effect> <param> <value>
    ... , with ? where a value is supplied at the use site. use
    it as a layer line or by bare name. a ? hole is optional —
    leave it out and the parameter is omitted. ? is for aliases
    only." usage: `alias softblur blur mode gaussian radius ?`
    / `softblur 12`.
  - `?` — rewritten: "a placeholder in an alias definition —
    fill it at the use site, positionally in definition order
    or by name. ? is for aliases only; in a sub, declare the
    argument in the signature and use $name."
  - `$` — new: "references a sub's declared argument where a
    value goes: threshold $edge. $ is always an argument, a
    bare word is always a literal." usage: the celshade body.
  - `!` — new: "marks a sub argument required in the
    signature: edge! must be supplied at every use site."
    usage: `sub celshade(edge!) { ... }`.
- the model must also be told, in the same registry text: a
  sub reference's blend is the sub's exit blend (not a layer
  fade); a sub with no arguments takes none; subs nest by
  reference, definitions live at the top level; an unfilled
  optional argument omits the parameter — it does not invent
  a value.
- no new bot commands. subs and aliases are DSL text — the
  builder emits them in sessions, `/dsl` answers them from the
  registry (§5, second bullet), and the IDE edits them (§6).
  the builder's validation (compile + dry-run) already covers
  them once the parser does.

## 6. IDE needs

the frontend is `~/workspace/vercel-apps/gigglebitch/index.html`.
the IDE already renders `use` rows as reference rows (no param
controls, no duplicate button) — sub references follow that
pattern, with one change from the old design (§6, fourth
bullet): a sub's arguments live at the call, so the row shows
them.

- **autocomplete** (registry-fed, slot-aware, never hardcoded):
  `sub` and `alias` offered at line start; sub/alias/layer
  names offered in reference slots (bare-name position, and the
  effect slot of a `layer` line for aliases); after a sub or
  alias name on a reference line, its argument / placeholder
  names (with the parameter each fills, required/optional,
  and the default) plus value hints from the parameter's
  range; inside a sub definition, normal layer-line
  completion, plus the sub's declared arguments offered in
  value slots with a `$` prefix. `{` / `}` are structural, not
  completed.
- **go-to-definition:** activating a bare reference jumps to
  the definition line in the same file (subs and aliases are
  top-level, so the target is always a line number in this
  file). `use <name>` already has its planned jump to the named
  layer; `use preset <name>` opens the referenced preset. the
  reverse — find-all-uses — lists every reference line of a
  sub/alias/layer in the file.
- **rename:** renaming a sub/alias/layer rewrites the
  definition line and every reference line in the same file.
  the rename checks the shared namespace for collisions across
  all three kinds (§1.4) and refuses with the duplicate-name
  error. renaming a sub's argument rewrites the signature and
  every `$name` in its body.
- **Layers panel:** a sub reference renders as a reference
  row (like a `use` row): the sub name, its expanded layer
  count, and a blend control for the reference line's blend —
  **DECISION: the sub's own blend IS editable on the row**,
  because the blend belongs to the reference, not the
  definition. **DECISION (changed from the old design): the
  row also shows the call's argument values as editable
  params** — the arguments are supplied at the use site, so
  they belong to the row, like an alias use's params. an alias
  use renders as a normal layer row (it is one effect): the
  alias name, the resolved effect, and its argument values as
  editable params. a sub *definition* is not a stack row —
  definitions are shown in a separate collapsible "subs &
  aliases" section above the stack (name, kind, one-line
  summary, jump to the definition line). the section is
  read-only in v1: definitions are edited as text.
- **live mirror + two-way sync:** the mirror rebuilds the stack
  rows from the text on the debounced validation pass, as today.
  a sub row's blend control writes the reference line's fade
  and its arg controls write the reference line's arguments
  (same two-way rule as any slider: the text updates, the mirror
  must not clobber an in-progress drag — the guard the two-way
  sync build adds). editing an alias row's params writes the
  use site's arguments. the mirror never rewrites definition
  text. text that does not parse keeps the last good stack, as
  today.
- **docs strip:** the token under the caret shows registry docs
  for `sub` / `alias` / `?` / `$` / `!` when the caret is on
  them — the keyword entries (§5) are the source.

## 7. implementation steps, ordered

each step lists its acceptance check. steps run in order; do not
parallelise across them — they touch the same files (`dsl.py`,
`core.py`, `primitives.json`, `builder.py`, the frontend).

**dependency:** this implementation **replaces** the live
blocks implementation (landed Dec 5, 2026 09:51 UTC) — the
parser, registry, cheat sheet, bot, and IDE changes land
together in one pass, and the old `block` keyword plus `?`
in sub bodies become errors with pointers (§1.1, §1.3).
there is no deprecation period (DECISION, §8.9 — oz's
no-legacy precedent; the 77 shipped presets use no blocks).
the snapshot stack itself does not change semantics, only its
name — the Rust core ports sub semantics from this spec, and
its design doc (`specs/rust-engine-core-design.md`) gains a
subs section pointing here instead of a blocks section.

1. **parser — sub definitions.** `sub` definition lines and
   the signature parser (`name`, `name: default`, `name!`),
   the shared namespace, `$` references, the tokenizer
   extension (`$`, `!`), `block` removal with its pointer
   error, `?`-in-sub-body error, duplicate and
   define-before-use errors. acceptance: the §tl;dr example
   parses; a `block` line, an undeclared `$name`, a `!` with
   a default, and a duplicate argument each produce the exact
   error strings in §1; `sub celshade {` (no parens, no args)
   parses.
2. **parser — references and arg binding.** bare-name
   reference lines, use-site argument filling (positional +
   named), optional-empty omission, required-argument errors,
   extra-argument errors (sub references; alias excess is
   dropped silently, §3.2), cycle detection, depth ≤ 3, cap
   counting after expansion. acceptance: `celshade 30%`
   fills `edge`; `celshade edge 30%` fills by name;
   `celshade` with all-optional arguments is valid and the
   unfilled parameter is omitted (the effect's default
   applies); a required argument left out errors at the
   reference line; a cyclic pair of subs errors at the
   definition that closes the cycle; a 4-deep nesting
   errors; a sub expanding past 20 layers errors at the
   reference line.
3. **compile — snapshot stack (rename) + expansion with arg
   substitution.** `BlockDef` becomes `SubDef` (args replace
   placeholders), `Layer` kind `"block_ref"` becomes
   `"sub_ref"`, `arg_fills` maps argument names to bound
   values (or empty); `Pipeline` gains the snapshot stack
   (§2.1) — the stack itself is the old block stack, renamed;
   history records post-sub-exit states (§2.2.8).
   acceptance: the cel-shading sub renders; a sub of a
   single `invert` at 50% renders identically to the same
   stack written flat; nested subs render; a sub used twice
   rolls differently (flat-index RNG, §2.3); the sealed-room
   rule holds by construction (there is no path from an inner
   line to the base except through the snapshot); an empty
   argument omits the parameter.
4. **validation.** `POST /dsl/validate` reports sub/alias
   errors with real line:col; the 128px dry-run covers subs.
   acceptance: every error in §2.4/§3.2 appears in the
   `errors` list with the right position; an unused declared
   argument appears in `warnings`; a valid sub validates with
   `normalized` carrying the definition text.
5. **registry + builder prompt.** `dsl_syntax` paragraph and
   `sub` / `alias` / `?` / `$` / `!` keyword entries (§5);
   bot `/dsl` answers `sub`, `alias`, `?`, `$`, `!` from the
   registry; the builder prompt teaches the cel-shading
   example. acceptance: `/dsl query:sub` and `/dsl query:$`
   return the registry text, and a builder session emits a
   valid sub when asked for cel shading.
6. **IDE.** autocomplete, go-to-definition, find-all-uses,
   rename (definitions + `$` arguments), sub reference rows
   (args editable + blend editable), alias rows (params
   editable), the definitions section, mirror/sync rules (§6).
   acceptance: the frontend harness covers sub reference rows
   and the definitions section; a sub row's arg edit writes
   the reference line's arguments and re-renders; a rename
   rewrites definition + all references.
7. **tests.** `test_blocks.py` is **retired and replaced by
   `test_subs.py`**: the snapshot-semantics tests move over
   with `sub` syntax; the `?`-block tests are deleted, not
   kept — the mechanism is replaced. the new suite covers:
   grammar (definitions, signatures, `$`, `!`, references,
   both alias forms), snapshot semantics (single-invert sub
   == flat stack; first inner line sees the base; nested
   subs; sub used twice differs by base), arg binding
   (positional, named, default, empty omission, required
   error, too-many error), errors (every string in §1–§3),
   cap counting, alias placeholder errors, cel-shading
   renders at 1200px and full res. acceptance: the suite
   green, plus the full existing suites green with no
   regressions.
8. **docs.** cheat sheet gains a subs + aliases section (the
   cel-shading example verbatim, new form); the DSL spec
   (`gigglebitch-dsl-v2.md`) §1.6 pointer is rewritten for
   subs; the paren spec §2.6 gets its conforming note (§4.5);
   the Rust core design doc gains a subs section pointing
   here. the old blocks spec stays in git history only — no
   doc points at it after this step.

## 8. questions — all decided (Dec 5, 2026 21:51 CST)

every question in this section is now answered; the section
stands as the decision record.

1. **paren-form sub calls — DECIDED (oz, Dec 5, 2026 21:47
   CST).** `celshade(edge: 30%)` is the ideal / expected call
   for a single-param sub, and paren-form calls also accept
   positional values — the params are named, but a bare value
   fills the next unfilled argument left to right (§1.2). the
   remaining asymmetry to watch: filter parens take no bare
   values (`blur(8)` is an error, paren spec §6 Q4) while sub
   parens do — deliberate (§1.2), revisit if it reads wrong.
2. **required alias args — DECIDED (oz, Dec 5, 2026 21:47
   CST).** no `?!`: `?` holes are optional-only. too few
   arguments leaves the unfilled holes out; too many drops
   the extras silently (§3.2).
3. **alias defaults — DECIDED (oz, Dec 5, 2026 21:47 CST).**
   no default syntax for an alias hole — optional-empty only;
   use a sub when you need a default (§3.1).
4. **nested definitions — DECIDED (oz, Dec 5, 2026 21:47
   CST).** allowed, no scoping: a nested definition registers
   into the one global namespace at its file position (§1.1).
   the design stops at one global scope — no closures, no
   locals (oz: "this is slowly becoming a whole programming
   language").
5. **max definitions per file — DECIDED (oz, Dec 5, 2026
   21:47 CST).** no cap; definitions are cheap next to render
   work. the bounds on use (depth 3, cycle detection,
   20-layer cap after expansion) are what constrain a chain
   (§1.1).
6. **alias wrapping alias — DECIDED no (oz, Dec 5, 2026 21:51
   CST).** an alias wraps one real effect, not another alias
   (§3.1 stands).
7. **should `use` accept subs/aliases too? — DECIDED no (oz,
   Dec 5, 2026 21:51 CST).** `use` stays layer-only (§1.5
   stands); the bare-name form is enough.
8. **sub-local history — DECIDED (oz, Dec 5, 2026 21:51 CST):
   whichever is less memory intensive — that is global
   history, the status quo.** one history list, at most 2
   frames, shared across the whole preset (§2.2.8). scoping
   history per sub would mean saving the outer history at
   every sub entry and restoring it at exit — up to 2 saved
   frames per open sub on top of the sub's own live history —
   so global is cheaper by up to 3× at depth 3, and simpler
   (no save/restore stack). `feedback` inside a sub keeps
   reading history exactly as outside one.
9. **`block` removal vs deprecation — DECIDED removal (oz,
   Dec 5, 2026 21:51 CST).** no deprecation period: nobody
   used blocks — the 77 shipped presets use none, and the
   design went live today (§1.1 stands).

## appendix — error catalogue

every error string this spec introduces or changes, in one
place, so the implementation and the tests agree:

- `sub <name> is missing its closing }`
- `} without a sub to close`
- `sub <name> has no layers`
- `sub <name> uses itself, directly or through other subs`
- `sub references nest too deep (max 3)`
- `'block' is now 'sub' — rename the definition to sub <name>(...) {`
- `argument <name> is given twice in sub <name>`
- `argument <name> of <sub> is required — it can't have a default`
- `<sub> needs a value for <arg> (required argument <name>)`
- `<sub> takes at most <n> values, got <m>`
- `argument <name> of <sub> is filled twice`
- `<sub> has no argument called <name>`
- `$<name> is not an argument of <sub> — declare it in the signature`
- `$<name> is not valid here — $ arguments only exist inside a sub`
- `'?' is for aliases — in a sub, declare the argument in the signature and use $name`
- `unexpected token '$'`
- `unexpected token '!'`
- `unexpected token '->'`
- `placeholder ?<name> is given twice in alias <name>`
- `alias <name> must wrap an effect, got <name>`
- `<name> is a sub — write '<name> ...' not 'use <name>'`
- `<name> is an alias — write '<name> ...' not 'use <name>'`
- `sub <name> expands to many layers — it can't be named as one layer with as <name>`
- `'_' is not a placeholder — use '?'`
- `<n> layers after expanding uses, max is 20` (existing, now
  also reachable through sub expansion)
- `name <name> is already defined` (existing, extended to the
  shared namespace)
- `unknown <name> — define it first with ...` (existing, with
  did-you-mean across the shared namespace)

warnings (in `POST /dsl/validate`'s `warnings`, not errors):

- `argument <name> of <sub> is never used`
- a bare name that shadows an effect name (paren spec §1.3)
