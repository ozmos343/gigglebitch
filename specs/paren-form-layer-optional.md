# paren form + optional `layer` — DSL spec

written Dec 5, 2026, from oz's decisions that day. this is a design
spec, not an implementation: no code has been written against it.
it covers two changes that land together because they are one
grammar change — the `layer` keyword becomes optional, and a filter
can be written in a parenthesised, programmatic form. both are
decided; the open questions at the end are the details oz has not
settled.

the form was braces first (`blur { radius: 8 }`, decided Dec 5,
2026 15:18 CST) and became parens the same evening (Dec 5, 2026
20:28 CST): parens disambiguate a filter arg list from a sub
definition, which also uses braces. `{` stays sub-only; `(` is
filter args. the change is terminological plus the separator rule
(§2.2) — every other decision carries over unchanged.

## tl;dr

today every layer line starts with the `layer` keyword and params
are flat `name value` pairs:

```
layer blur mode gaussian radius 8 fade normal 50%
```

after this change, the keyword is optional and the params can be
grouped in parens:

```
blur(radius: 8) normal 50%
```

both lines are the same layer. the flat form stays valid, every
shipped preset keeps working, and the serialiser preserves whichever
form a line was written in. the paren form may span lines; pairs
inside it are separated by a comma, a newline, or both. the blend
comes after the closing paren, with no `fade`/`blend` keyword —
the paren delimits the params, so the keyword is unnecessary in
this form — but the flat form keeps the keyword, because without a
delimiter the blend is ambiguous with a param.

decisions, with dates:

- `layer` optional everywhere (oz, Dec 5, 2026 18:49 CST): a line
  starting with an effect name is a layer; old presets keep
  working; the serialiser preserves the written form.
- paren form shape (oz, Dec 5, 2026 20:28 CST, replacing the
  braced form): `blur(radius: 8)`, blend definitely after the
  closing paren.
- `as` with parens (oz, Dec 5, 2026 18:53 CST, decided for braces
  and carried over unchanged): both existing forms work —
  trailing (`blur(radius: 8) as soft`) and name-first (`soft as
  blur(radius: 8)`). the inverted `"label" as blur {...}` oz
  proposed is just the name-first form; the quotes were only so
  names could have spaces, and there is no need for spaces, so no
  quotes and no quoted strings in the DSL.
- multi-line parens allowed (oz, Dec 5, 2026 18:54 CST, decided
  for braces and carried over): the grammar is line-oriented
  because it was defined that way, but nowhere was it said one
  line has to be one thing. a parenthesised filter may span
  lines.
- separators (oz, Dec 5, 2026 20:28 CST): pairs are separated by
  a comma, a newline, or both — commas optional if newlines
  separate, newlines optional if commas separate. never
  `filter(a:1 b:2)`: without a separator that is just the flat
  syntax with colons, and the explicit delimiters marking the
  parameter list are the point of the form.
- worth it (oz, Dec 5, 2026 19:18 CST): he likes the form, so
  it is a go — the second syntax earns its keep on long param
  lists and programmer familiarity.

## grounding — where things stand

- **the parser** (`gigglebitch/dsl.py`): `_parse_line` (line
  1634) dispatches on the first token. a bare effect name today
  is an error — `"'blur' is an effect — a layer line reads
  `layer blur <param> <value> ...`"` — which is the exact line
  the layer-optional change touches: that error becomes a layer.
  a bare name that resolves to a layer, alias or sub goes to
  `_parse_reference` (line 1274); anything else is an unknown-name
  error with a "did you mean" suggestion.
- **name-first form** (`dsl.py`, `_parse_line`, ~line 1700):
  `layer <name> as <effect> ...` already parses. without the
  keyword, `<name> as <effect> ...` must parse the same way — the
  dispatch has to check the `as` pattern before the bare-name
  reference resolution, because a name-first line starts with a
  name, not an effect.
- **the serialiser** (`dsl.py`, `serialize_layer`, line 1950):
  effect layers always emit `"layer"` first today, and
  `serialize_layers` (line 2018) is "one line per layer". both
  have to change: the layer carries its written form, and a
  parenthesised layer may span lines. the model already has the
  shape for this — `Layer.form` records the alias bare vs `layer`
  form, and `fade_word` records which blend keyword the line used
  — so the serialiser writing back what was written is established
  precedent, not a new idea. definitions are stored verbatim
  (`BlockDef.text`, re-emitted as-is by `serialize_document`,
  line 2024) — the same verbatim treatment is the model for
  paren layout (see §3).
- **subs already span lines** (`_parse_sub`, line 718):
  a sub header opens a brace and the body runs until the
  matching close. the paren form extends the same mechanism —
  delimiter-depth tracking across lines — it does not invent
  one. and the paren change simplifies the sub side: `{` and
  `}` now mean subs and only subs, so the parser never has
  to ask which kind of group a brace opens.
- **the registry** (`primitives.json`, `keywords` list, line
  891): `layer`, `use`, `as`, `sub`, `alias`, `?`, `blend`,
  `fade`, `mode`. parens `(`, `)`, `:` and `,` are syntax tokens,
  not keywords — they need no registry entry, but the cheat
  sheet, the bot's `/dsl` answers and the IDE docs strip all
  need a parens entry (see §5).
- **the IDE mirror is line-based** (`~/workspace/vercel-apps/
  gigglebitch/index.html`: `layerToLine` ~1261, `stackToDSL`
  ~1381, `canonDsl` ~1883, `topLevelLineIndexes` ~3264). a
  multi-line parenthesised layer breaks the one-line-per-layer
  assumption the mirror is built on — the mirror has to become
  span-based for paren layers (§4). this is the largest IDE cost
  in the change, and it is the price of the multi-line decision.
- **validation** (`server.py`, `validate_dsl`): compile + 128px
  dry-run; `POST /dsl/validate` returns `normalized`, the model
  serialised back as DSL text. the paren form must round-trip
  through `normalized` exactly like the flat form does.
- **the 77 shipped presets** all use `layer` and the flat form.
  they stay valid and render identically — this change adds
  syntax, it does not change any existing line's meaning.
- **single-param bare values** (IDE feedback batch item 4) are a
  separate DSL change: `layer pixelate 12` instead of `layer
  pixelate size 12`. its interaction with parens (`pixelate(12)`)
  is decided in §6, question 4 — no, parens are for key-value
  pairing. the flat bare form itself is decided too (oz, Dec 5,
  2026 20:31 CST): a bare value is allowed when the effect has
  only one parameter — numbers and enums alike, so `mirror
  vertical` and `hist_kidnap flat` are valid, and `blur 8` is not
  (blur has three params). 11 of the 29 effects have exactly one
  param; the registry check is in the Dec 5 discussion, not
  re-derived here.

## 1. the `layer` keyword becomes optional

### 1.1 the rule

a line starting with an effect name is a layer, exactly as if
`layer` had been written in front of it:

```
blur radius 8
scanline bands 12
ghost_ascii palette wet_socks cell 10
```

every param, range, `%`, fraction, `px`, fade/blend and `as`
rule that applies to a `layer` line applies to a bare one.
`layer blur radius 8` and `blur radius 8` are the same layer,
the same render, the same seed behaviour.

### 1.2 the name forms, without the keyword

both existing name forms work bare:

```
blur radius 8 as soft          # trailing as
soft as blur radius 8          # name-first as
```

the name-first form is the dispatch subtlety: the line starts
with a name, not an effect, so the parser checks the `<name> as
<effect>` pattern before it tries the bare-name reference
resolution. a name that is not followed by `as <effect>` falls
through to the reference rules (§1.3).

### 1.3 precedence: a bare name that is both

one shared namespace per file for layers, subs and aliases
(subs spec) — effect names live in the registry, not in that
namespace, so a bare name can match both an effect and a
file-defined sub or alias. recommended: **the file's own
definition wins**, with a validate warning that the name shadows
an effect of the same name. the `layer` keyword is the escape
hatch that keeps the effect reachable: `layer blur radius 8`
always means the effect, `blur` alone means the file's definition
when one exists. the warning keeps the shadowing honest without
forbidding a naming choice the user made deliberately.

the existing error stays for the genuinely unknown: a bare name
that matches nothing is still `unknown 'x' — define it first
with sub x(...) { ... }, alias x ..., or layer ... as x` (plus a
"did you mean" where one exists). the only error that goes away
is the "is an effect — a layer line reads ..." one, which becomes
a layer instead.

### 1.4 what the keyword still means

`layer` stays a keyword and stays valid everywhere. it is the
disambiguator (§1.3), and it is what the serialiser writes for
lines that were written with it. nothing that uses `layer` today
— presets, the bot, the builder prompt, the IDE — needs to
change its own text.

## 2. the paren form

### 2.1 the shape

```
blur(radius: 8)
blur(mode: gaussian, radius: 8, angle: 30)
edges(mode: sobel, threshold: 30%)
```

an effect name, then `(`, then `param: value` pairs, then `)`.
pairs are `name: value` — the colon is the separator, and it is
required: `blur(radius 8)` is an error naming the param and the
missing colon (see §2.8). values are exactly the values the flat
form takes: numbers, `%`, fractions, ranges (`..`), `px`, enums,
booleans, `?` placeholders (§2.6). the point of the parens is
key-value pairing that can be vertically scanned by someone
trying to understand a preset (oz, Dec 5, 2026 20:18 CST) — every
value inside parens has its key, which is why a bare value inside
parens is not valid (§6, question 4).

### 2.2 separators: comma, newline, or both — never neither

pairs inside parens must be separated by a comma, a newline, or
both:

```
filter(a:1, b:2)
filter(
a:1
b:2
)
filter(
a:1,
b:2
)
```

all three are the same layer. a single pair needs no separator.
a trailing comma and/or a trailing newline before `)` are fine.
what is never valid:

```
filter(a:1 b:2)
```

without a separator that is just the flat syntax with colons,
and the explicit delimiters marking the parameter list are the
point of the form — so the form requires them. the parser
rejects the separator-less case with the error in §2.8, it does
not silently accept it as flat syntax in parens.

### 2.3 multi-line

parens may span lines, and the lines inside may be indented
however the writer likes:

```
blur(
  mode: gaussian,
  radius: 8,
  angle: 30
)
```

indentation is whitespace; the parser does not care. a
parenthesised layer is one layer whatever lines it occupies, and
it counts 1 toward the 20-layer cap. parens nest with subs: a
parenthesised filter inside a `sub { }` body is a normal inner
layer, and the two bracket kinds stay visually distinct — which
is why the form is parens and not braces.

### 2.4 the blend after `)`

the blend comes after the closing paren, definitely (oz, Dec 5,
2026 20:28 CST) — with no `fade`/`blend` keyword, because the
paren delimits the params:

```
blur(radius: 8) normal 50%
blur(radius: 8) fade overlay 60%     # also valid — the keyword is allowed, not required
```

the second line is valid too: writing the keyword after `)` is
accepted and preserved, exactly as the flat form preserves
whichever of `fade`/`blend` was written. the flat form keeps
the keyword **required** — `blur radius 8 normal 50%` is an
error, because without a delimiter the blend is ambiguous with
a param name (`normal` would fail as an unknown param). the
inconsistency is deliberate and is the point of the paren: the
paren is what makes the keyword droppable.

### 2.5 `as` with parens, and empty parens

```
blur(radius: 8) as soft          # trailing as
soft as blur(radius: 8)          # name-first as
layer blur(radius: 8)            # the keyword and the parens compose
```

`layer` and parens are independent features — a line may use
either, both, or neither. empty parens are a layer with all
defaults, and are valid:

```
blur()
```

### 2.6 placeholders in parens

`?` placeholders work inside parens, for aliases defined in
paren form:

```
alias softblur blur(radius: ?)
softblur 12
```

the `?` token is already a registry keyword (subs spec), and
the fill rules are the same as the flat form — positional or
by name, unfilled omits the parameter. a parenthesised alias
use at the use site is the same alias: `softblur 12` does not
need parens. **`?` is alias-only** (subs spec §0): a `?`
inside a sub body's parens is an error, and a sub body's
paren-form value slot holds a `$` argument reference instead
(`blur(radius: $edge)`).

### 2.7 the tokenizer

`(`, `)`, `,` and `:` are delimiters: the tokenizer splits
them off wherever they appear, so spacing inside parens is
insignificant and these are all the same token stream:

```
filter(a:1, b:2)
filter( a: 1, b: 2 )
filter(
  a: 1,
  b: 2
)
```

oz's own example has the `(` attached to the effect name and
the `)` attached to the last value, so the tokenizer must
handle that — a whitespace-only tokenizer would read
`filter(` as one token and fail. `:` and `,` have no meaning
outside parens: a `,` outside parens is an error (§2.8), and a
`:` outside parens is an error too — the colon appears nowhere
in the flat form, so there is nothing for it to mean there.

### 2.8 errors

errors stay `dsl:line:col`, and name the thing that is wrong:

- unclosed paren: `dsl:<line>:<col>: 'blur' is missing its
  closing ')'` — the line and column are the opening paren.
- `)` without an open paren: `dsl:<line>:<col>: ')' without a
  filter to close`.
- missing separator: `dsl:<line>:<col>: pairs inside (...) need
  a comma or a newline between them — 'filter(a:1 b:2)' has
  neither`.
- unknown param inside parens: the same error as the flat form,
  with the same "did you mean" suggestion.
- missing colon: `dsl:<line>:<col>: 'radius' needs a ':' after
  it in a parenthesised filter, e.g. 'radius: 8'`.
- a value that fails its range: the same range error as the flat
  form, naming the value as written.
- a `,` or `:` outside parens: `dsl:<line>:<col>: ',' has no
  meaning outside a parenthesised filter` (and the same for
  `:`).

a parenthesised layer that fails to parse is a validate error
like any other — the IDE shows it inline, the preview stays on
the last good render.

## 3. the model and the serialiser

the layer model carries the written form, and the serialiser
honours it — the same precedent as `fade_word` and `Layer.form`
today:

- `layer_keyword: bool` — whether the line was written with
  `layer`. the serialiser writes the keyword only when it was
  written. new layers the panel or the builder create are written
  **without** the keyword (see §6, question 1) — the shorter
  form is the new default.
- `form: "flat" | "paren"` — which param syntax the line used.
  the serialiser writes the params back in that form.
- `paren_text: str | None` — for a parenthesised layer, the raw
  text inside the parens, verbatim. the serialiser re-emits it as
  written, so a multi-line layout survives a round-trip instead
  of collapsing to one line on the next panel write. this is the
  definitions precedent (`BlockDef.text`, re-emitted verbatim by
  `serialize_document`) applied to layers.

consequences:

- a flat line stays flat, with or without its keyword; a paren
  line stays paren, with its layout intact. the serialiser never
  converts one form into the other.
- `POST /dsl/validate`'s `normalized` round-trips both forms —
  a paren preset validates to itself, a flat one to itself.
- the 20-layer cap counts a paren layer as 1, a sub reference
  as its expanded layers, a definition as 0 — unchanged from
  today.

## 4. the IDE

the mirror is line-based today (`layerToLine`, `stackToDSL`,
`canonDsl`, `topLevelLineIndexes` in
`~/workspace/vercel-apps/gigglebitch/index.html`). a multi-line
parenthesised layer breaks its one-line-per-layer assumption, so
the mirror becomes span-based for paren layers:

- each layer tracks its span — start line and end line in the
  text — alongside its model. a flat layer's span is one line;
  a paren layer's span is its paren span.
- a panel deletion removes the layer's whole span, not one line
  (the same text-edit rule as the layer-row deletion fix: a panel
  deletion is a text edit).
- a panel edit to a paren layer rewrites only the changed
  param's value inside the span — a targeted replacement at the
  param's position — so the layout the writer chose survives the
  edit. rewriting the whole span in canonical one-line form
  would silently reformat the user's text, and the mirror must
  not do that.
- `canonDsl` (which drops blank lines before comparing) gains
  the same treatment for paren layout: the comparison is over
  the model, not the whitespace inside a paren span — so a
  panel write does not mark the text dirty over its own
  formatting.
- autocomplete inside parens is slot-aware like the flat form:
  after `(` or `,` or a newline it offers the effect's params;
  after a param name it offers `:`; after `:` it offers the
  param's values; after `)` it offers blends and `as`. the arg
  dropdown (the collapsed list of a filter's args) works on a
  paren filter exactly as on a flat one — clicking an arg inserts
  `name: <default>` with the value selected.
- the docs strip describes the token under the caret: on `(`, `)`
  or `:` it shows the parens entry (the shape, the separator
  rule, the blend-after-`)` rule); on a param inside parens it
  shows that param, as today.
- go-to-definition, find-all-uses and rename work across both
  forms — they operate on names, and names do not change.

## 5. the builder, the bot, and the docs

- **builder prompt** (generated from the registry): teaches
  both forms. decided (§6, question 2): the flat form first —
  it is the canonical compact form — and the paren form for
  layers with three or more params. the prompt must also teach
  that `layer` is optional, so the model does not emit the
  keyword out of habit.
- **registry keywords**: `layer` stays a keyword. parens need
  no registry entry, but the `dsl_syntax` text in
  `primitives.json` gains the paren form and the optional
  keyword, because that text is what the builder prompt, the
  cheat sheet and the bot's `/dsl` answers all read.
- **cheat sheet** (`DSL-CHEAT-SHEET.md`): a parens section —
  the shape, the separator rule, multi-line, the blend after
  `)`, and the optional keyword — with the cel-shading sub
  rewritten in paren form as the worked example.
- **bot** (`/dsl query:`): the registry answers gain a parens
  entry, so `/dsl query:parens` and `/dsl query:(` both describe
  the form.
- **the 77 shipped presets**: unchanged. they are flat and
  keyworded, and they stay that way — no migration, no rewrite.
  a preset written in the paren form is stored as written.

## 6. open questions — decided Dec 5, 2026 20:18 CST, with the
## paren carry-overs decided Dec 5, 2026 20:28 CST

1. **new layers: with or without `layer`?** decided: without —
   the panel and the builder write the shorter form, and the
   keyword survives only where the writer wrote it or where it
   disambiguates (§1.3).
2. **which form does the builder model default to?** decided:
   flat for short layers, paren for layers with three or more
   params.
3. **the bot query word**: decided for braces, carried over to
   parens: both answer — `query:parens` and `query:(`,
   `parens` documented.
4. **single-param bare values inside parens** (batch item 4
   interaction): decided: **no** — `pixelate(12)` is not valid.
   oz's principle: parens are specifically for key-value
   pairing, in a way that can be vertically scanned easily by
   someone trying to understand a preset. a bare value inside
   parens defeats that purpose, so every value inside parens
   must have its key. the flat bare form (`pixelate 12`) is a
   separate question for item 4 and is unaffected by this — and
   it is decided (oz, Dec 5, 2026 20:31 CST): a bare value is
   allowed when the effect has only one parameter, numbers and
   enums alike, so `mirror vertical` and `hist_kidnap flat` are
   valid.
5. **should the serialiser ever normalise?** decided: probably
   not — §3 is the rule, the written form is preserved exactly.

## implementation steps

1. parser (`gigglebitch/dsl.py`): line dispatch — a bare effect
   name becomes a layer (replacing the "is an effect" error);
   name-first `<name> as <effect>` without the keyword; the
   tokenizer — `(`, `)`, `,` and `:` split off as delimiters
   (§2.7); the paren scanner — paren-depth tracking across
   lines, separator enforcement (§2.2), param `name: value`
   pairs, the blend after `)` with the keyword optional; span
   tracking per layer (start/end line, param positions); the
   shadowing warning (§1.3); the error strings in §2.8.
2. model + serialiser: `layer_keyword`, `form`,
   `paren_text` on the layer; `serialize_layer` honours them;
   `serialize_document` round-trips both forms; the cap counts
   paren layers as 1.
3. validation: `POST /dsl/validate` — the paren form
   round-trips through `normalized`; the 77 shipped presets
   still parse and render identically (they are all flat and
   keyworded, so no change is expected — verify, do not assume).
4. registry + docs: `dsl_syntax` gains the paren form and the
   optional keyword; the cheat sheet gains a parens section;
   the bot's `/dsl` answers gain the parens entry.
5. IDE: span-based mirror (§4); slot-aware autocomplete inside
   parens; the arg dropdown inserting `name: <default>`; the
   docs strip's parens entry; panel deletion and edits operating
   on spans.
6. builder prompt: both forms, `layer` optional, and the
   flat-short / paren-long default.
7. tests: parser tests for every shape in §1–§2 and every error
   in §2.8; a round-trip test (parse → serialise → parse gives
   the same model, and the text is unchanged for both forms);
   the 77-preset compatibility check; the IDE harness covering
   the span mirror (a multi-line paren layer survives a panel
   edit with its layout intact) and the arg-dropdown insert
   inside parens.
