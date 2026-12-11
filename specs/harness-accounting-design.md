# harness accounting: per-model + per-caller — design

**status:** design only, written Dec 5, 2026, for oz to build. no code has been
written against this doc. no harness code was modified, nothing deployed, no
service restarted.

**tl;dr:** the ledger already stores per-call rows in sqlite with `client` and
`user` columns — the gap is not storage, it is that (a) the HTTP path never
fills those columns with anything real, and (b) `/usage` never aggregates by
them, and (c) the served model is never recorded at all. this design adds three
columns (`requested_model`, `served_model`, `pricing_source`), plumbs the
provider-echoed model through the adapters into the ledger, prices cost off the
**served** model's advertised pricing, and extends `/usage` with `by_model`
(keyed by requested → served pair, with a substitution count) and `by_caller`
(keyed by user, with a per-client breakdown and a per-model breakdown inside).
caller identity stays on the mechanism that already exists and already works:
the `x-harness-client` / `x-harness-user` headers, with the OpenAI `user` body
field accepted as a fallback. no auth changes, no routing changes, no quota
changes.

## 0. what the brief assumed vs what the code actually does

three assumptions in the brief are wrong, and the design is built around the
code instead of the assumptions. read first if you only read one section.

### 0.1 there already is a sqlite ledger — with client/user columns

`crates/router/src/ledger.rs` — `Ledger` is sqlite-backed. live file:
`/home/oz/.config/harness/ledger.sqlite3` (oz-owned; contents not read for
this design). table `ai_usage_ledger`:

```sql
id INTEGER PRIMARY KEY AUTOINCREMENT,
timestamp INTEGER NOT NULL,
client TEXT NOT NULL DEFAULT 'cli',
user TEXT NOT NULL DEFAULT 'local',
provider TEXT NOT NULL,
key_alias TEXT NOT NULL DEFAULT 'default',
model TEXT NOT NULL,
prompt_tokens INTEGER NOT NULL DEFAULT 0,
completion_tokens INTEGER NOT NULL DEFAULT 0,
total_tokens INTEGER NOT NULL DEFAULT 0,
cost_usd REAL NOT NULL DEFAULT 0.0,
status TEXT NOT NULL DEFAULT 'success',
turn_type TEXT NOT NULL DEFAULT 'agent_step'
```

plus `ai_quotas` (per-provider daily/monthly caps, pause, cooldown). one
index: `idx_ledger_ts_prov (provider, timestamp)`.

so the storage question is a **migration** (three new columns + two indexes),
not a new store. `Ledger::open` runs `CREATE TABLE IF NOT EXISTS` in an
`execute_batch` — the migration goes in that same batch.

### 0.2 the OpenAI `user` body field is silently dropped today — the headers are the mechanism that already works

`handle_chat_completions` (`crates/harness-cli/src/server.rs`, ~line 750)
reads identity from headers only:

```rust
let client_name = headers.get("x-harness-client") ... .unwrap_or("http");
let user_name  = headers.get("x-harness-user")  ... .unwrap_or("anonymous");
```

and passes both through `chat_completion(..., &client_name, &user_name)` into
`complete_with_meta`, which passes them into `ledger.record_full(...)`
(`crates/router/src/pool.rs`, success + both failure paths). the columns are
populated on every row; the values are just useless today because no HTTP
caller sends the headers.

`ChatCompletionRequest` (`server.rs:66-74`) has exactly four fields —
`model`, `messages`, `tools`, `stream`. there is **no `user` field**, and
serde has no `deny_unknown_fields`, so a client that sends `"user": "..."` in
the body today gets it silently ignored and lands in the ledger as
`user = "anonymous"`. that is a trap, not a feature: the brief's "already in
the protocol" is false on this harness. adopting the body field means adding
it to the struct and plumbing it — ~10 lines, but it is a change, and it must
be made deliberately, not assumed.

### 0.3 the `model` column records the *intended* model, and the served model is unknowable today

in `complete_with_meta` (`pool.rs:240-460`), `candidate.model` is set to the
caller's override (`model_override`, the literal `model` string from the
request) on the first try, or to the negotiator's pick when the request was
`auto`/empty. `record_full` writes `candidate.model`. that is the model the
router **asked for**.

the model the provider **actually served** never reaches the ledger:

- `CompletionResponse` (`crates/router/src/adapters/mod.rs:20-25`) has only
  `content`, `tool_calls`, `input_tokens`, `output_tokens`. no model field.
- the OpenAI-compatible adapter (`adapters/openai.rs:165-240`) parses
  `choices[0].message` and `usage` from the provider JSON and returns. the
  provider-echoed top-level `"model"` field in that same JSON is never read.
- the same holds for the gemini/anthropic/ollama adapters (not re-read line
  by line for this design — verify each one captures its echo when
  implementing §5; the OpenAI-compatible one covers groq, openrouter, mistral,
  cerebras, cohere, nvidia, cloudflare, and any other `openai`-protocol entry,
  which is where the observed substitution happened).

consequence: the Dec 4 substitution (requested `example/requested-free-model`,
served as `example/served-model`) is invisible in the ledger. the row says
`example/requested-free-model`, 0 cost, and nothing anywhere records that a
different model did the work. any per-model accounting built on the `model`
column alone would attribute the served model's tokens and cost to the
requested model. the design in §5 exists specifically to close this hole.

### 0.4 cost today comes from a hardcoded table, not from advertised pricing

`record_full` computes cost as
`cost_override.unwrap_or_else(|| estimate_cost(model, prompt, completion))`
(`ledger.rs:285-330`). `estimate_cost` (`ledger.rs:790-830`) is a
pattern-match table (`flash` → 0.15/0.60, `sonnet` → 3.00/15.00, …,
default `(0.50, 1.50)` per 1M), with `:free` or `local` → 0.0.

meanwhile the negotiator maintains **advertised** pricing separately:
`NegotiatedModel` (`negotiator.rs:11-21`) carries `input_cost_per_m`,
`output_cost_per_m`, and `pricing_source` (`"advertised" | "table" |
"local_free" | "unknown"`), and `/v1/models` serves exactly that
(`handle_models`, `server.rs:278-312`). the two price sources never meet:
the ledger prices off its own table while `/v1/models` advertises the
provider's numbers. the cost rule in §6 unifies them — and it matters for
substitution, because a `$0` requested model served by a paid model must not
stay priced at `$0`.

### 0.5 the live `/usage` shape, and the reconciliation gap, explained

live `GET /usage` on Dec 5, 2026 returns
`{period, totals, by_provider, daily, monthly}`. `by_provider` comes from
`compute_stats()` (all-time scan of every row, grouped by provider, with a
`key_breakdown` per API-key alias). `daily`/`monthly` come from
`daily_summary()` / `monthly_summary()` (SQL `GROUP BY provider` over
today's / this month's rows). `UsageQuery` accepts `?period=` (accepted,
ignored for the shape) and `?provider=`.

the known gap — "gemini daily showed 3 requests but 0 tokens while
by_provider showed 5720" — is **consistent with the code, not a bug in the
sums**: error rows are recorded with 0 prompt / 0 completion tokens by
construction (the two failure `record_full` calls in `pool.rs` pass `0, 0`),
and `daily` covers today only while `by_provider` is all-time. a day of four
failed gemini calls reads as 4 requests / 0 tokens in `daily` and the 5720
tokens from earlier successful calls still show in `by_provider`. the design
does not fix this — it inherits the semantics and makes them legible (§7:
every new aggregate carries an error count and the doc states the rule
"error rows carry 0 tokens; daily is today only, by_* is all-time" in the
response itself).

`/health` flags lag real failures (observed Dec 4–5); that is a health/readiness
problem, out of scope here. nothing in this design touches readiness.

## 1. by_model

### shape

`/usage` gains a top-level `by_model`: a JSON object keyed by the pair
`"<requested> -> <served>"`, one entry per distinct pair ever recorded.
each entry:

```json
"example/requested-free-model -> example/served-model": {
  "requested_model": "example/requested-free-model",
  "served_model": "example/served-model",
  "provider": "openrouter",
  "total_calls": 1,
  "successful_calls": 1,
  "rate_limit_429_calls": 0,
  "errors": 0,
  "prompt_tokens": 5591,
  "completion_tokens": 129,
  "total_tokens": 5720,
  "estimated_cost_usd": 0.0006107,
  "pricing_source": "advertised",
  "substitutions": 1,
  "last_used": "2026-12-05T02:55:48+00:00"
}
```

rules:

- **keyed by pair, not by model.** a request for X served by Y and a request
  for Y served by Y are different entries with different costs. this is the
  whole point: the pair is the unit of accounting.
- **`substitutions`** counts rows where `requested_model` is a concrete id,
  `served_model` is known, and the two differ. a pair entry whose requested
  and served ids are equal has `substitutions: 0` by construction. a pair
  entry with `served_model: "unknown"` (see §4) never counts a substitution.
- **`provider`** is the pool entry that served the rows (all rows in a pair
  share one provider in practice — the pair is per request, and a request
  goes to one entry; if failover ever produced two providers for one pair
  key, the entry keeps the provider of the most recent row and the doc says
  so; the pair key itself does not include the provider, deliberately, so
  the same substitution across two providers does not split the count).
- **`pricing_source`**: `"advertised"` if every row in the pair was priced
  from negotiated advertised pricing, `"table"` if every row fell back to
  the hardcoded table, `"mixed"` otherwise. cost is always the sum of the
  per-row costs, whatever their source — the field exists so an audit can
  tell an advertised dollar from a table guess.
- **`errors`** counts rows with `status != 'success'` in the pair.
  `rate_limit_429_calls` counts the subset with status `rate_limit_429`.
  failed rows carry 0 tokens (see §0.5) and are included in `total_calls`
  but not in token/cost sums beyond the 0 they carry.
- **rows with no requested model** (`auto`/empty request — the negotiator
  picked cheapest eligible, `negotiator.rs:194-224`) are keyed
  `"auto -> <served>"` with `requested_model: "auto"`. they never count as
  substitutions.
- **rows with no served model** (provider did not echo one, or the call
  failed before a response) are keyed `"<requested> -> unknown"` with
  `served_model: "unknown"`. they never count as substitutions. historical
  rows all land here (see §4).
- **aggregation is all-time**, like `by_provider`. no daily/monthly split
  in v1 of this change (see open questions, §10).

### implementation note

follow the existing pattern: extend `compute_stats()` in `ledger.rs` to
aggregate the new grouping in the same full-table scan that already builds
`by_provider` (the table is 38 rows on Dec 5, 2026; a scan is fine — do not
add a second query path). add a `ModelPairSummary` struct next to
`ProviderUsageSummary` and a `by_model: BTreeMap<String, ModelPairSummary>`
field on `LedgerStats`. the pair key is built as
`format!("{} -> {}", requested, served_or_unknown)`. `handle_usage` in
`server.rs` already serialises `stats.by_provider` verbatim — add
`"by_model": stats.by_model` to the same `json!` block. no new endpoint.

## 2. by_caller

### shape

`/usage` gains a top-level `by_caller`: a JSON object keyed by **user**,
each entry carrying totals, a per-client breakdown, and a per-model
breakdown (by *served* model — what actually ran for that caller):

```json
"discord:729398719027478638": {
  "total_calls": 6,
  "successful_calls": 6,
  "rate_limit_429_calls": 0,
  "errors": 0,
  "prompt_tokens": 5591,
  "completion_tokens": 129,
  "total_tokens": 5720,
  "estimated_cost_usd": 0.0006107,
  "last_used": "2026-12-05T02:55:48+00:00",
  "clients": {
    "gigglebitch-builder": {
      "total_calls": 6,
      "successful_calls": 6,
      "total_tokens": 5720,
      "estimated_cost_usd": 0.0006107
    }
  },
  "by_model": {
    "example/requested-free-model": {
      "total_calls": 5,
      "total_tokens": 5000,
      "estimated_cost_usd": 0.0
    },
    "example/served-model": {
      "total_calls": 1,
      "total_tokens": 720,
      "estimated_cost_usd": 0.0006107
    }
  }
}
```

rules:

- **keyed by `user`, not by `client`.** `client` is *which application*
  (`gigglebitch-builder`, `cli`, `http`); `user` is *on whose behalf*
  (a Discord id, `local`, `anonymous`). the question this answers is "who
  burned the tokens", so the user is the key. the `clients` map inside each
  entry answers the follow-up "through which app", which matters because
  the same user string can arrive from different clients — notably
  `"anonymous"`, which today is every HTTP caller that sends no identity.
- **`by_model` inside a caller is keyed by served model only** (not the
  pair). the pair-level substitution detail lives in `by_model` (§1); the
  per-caller view answers "what actually ran for this person and what did
  it cost", so served is the right key. a caller's served-`"unknown"` rows
  group under `"unknown"`.
- **failed rows** count in `total_calls`/`errors`, carry 0 tokens, same
  rule as everywhere else.
- **aggregation is all-time**, same scan as §1 — add a `by_caller` map to
  the same `compute_stats()` loop. `handle_usage` adds
  `"by_caller": stats.by_caller` to the same response.

## 3. caller identity — decision

### primary: the headers that already exist

- `x-harness-client`: which application. default `"http"`.
- `x-harness-user`: on whose behalf. default `"anonymous"`.

these are already read in `handle_chat_completions`, already threaded
through `chat_completion` → `complete_with_meta` → `record_full`, and
already stored in the ledger columns. **zero harness changes are needed to
support them** — the work is on the client side: callers must start sending
them. that is why they are primary.

### fallback: the OpenAI `user` body field

add `user: Option<String>` to `ChatCompletionRequest` (`server.rs:66-74`)
and use it when the header is absent. precedence, stated once and
implemented in exactly one place (`handle_chat_completions`):

1. `x-harness-user` header, if present and non-empty — wins.
2. body `"user"`, if present and non-empty.
3. `"anonymous"`.

rationale for accepting both instead of picking one: the header is what
already works and what the harness's own clients (CLI-adjacent tooling,
the gigglebitch builder) can send with no protocol change; the body field
is where the OpenAI spec puts it and where any stock OpenAI SDK client
would send it. supporting both costs one struct field and a three-line
precedence, and it removes the silent-drop trap (§0.2) — a client sending
`user` in the body will now actually be recorded instead of landing as
`anonymous` with no indication anything was lost.

### rejected alternatives

- **`X-Caller` header (a new custom header):** loses. it is a third
  spelling of a thing two spellings already cover, it is easy to forget and
  trivial to spoof, and it would need the same client changes everywhere as
  the existing headers — with no advantage over them. do not add it.
- **one bearer token per caller:** loses, and is not available yet. it
  needs the bearer-auth roadmap item first (the harness already supports a
  bearer token when one is set in its env — `check_auth` allows all only
  when the token is empty — but no per-caller tokens exist), and it
  conflates authentication with identity: a caller that is *allowed* to use
  the harness is not the same question as *whose* usage a call counts
  toward. if per-caller tokens ever land, they should be mapped to a
  default `user` at auth time and still flow through the same columns —
  that is a later change, not this one.

### identity is attribution, not authentication

say this in the doc and in any user-facing text: anyone who can reach the
harness (localhost, or the EC2 tunnel) can send any `x-harness-user` value.
a caller value is a claim, not a credential. this design answers "who do we
*attribute* this to", never "who is *allowed*". per-caller quotas or budgets
would need authentication first — that is enforcement, explicitly out of
scope (§9, §10).

### hygiene

- treat `user`/`client` as opaque strings, cap at 128 chars (truncate on
  write, do not error the call — a too-long identity must never fail an
  inference call), trim whitespace, empty after trim → default.
- no PII beyond what the caller itself sends. a Discord snowflake is an
  opaque id, not a name; do not resolve it to a username anywhere in the
  harness.

### the gigglebitch builder's exact values

the builder **sends no identity today** — verified in
`~/workspace/gigglebitch-api/builder.py`, `harness_chat()` (~line 175):
the POST body is `{model, messages, temperature: 0.3, max_tokens: 600}`
with no `user` field and no headers. every builder turn today lands in the
ledger as `client = "http"`, `user = "anonymous"`. (that is also why the
Dec 4 usage totals cannot be split by caller after the fact.)

from this change, the builder sends, on every harness call:

- header `x-harness-client: gigglebitch-builder` (constant — identifies the app)
- header `x-harness-user: discord:<owner-id>` where `<owner-id>` is the
  Discord snowflake that owns the builder session (the session's
  `owner_id`; e.g. `discord:729398719027478638` for oz). for turns with no
  Discord owner (local test turns, non-Discord drivers), `x-harness-user:
  gigglebitch-builder`.

why `discord:<id>` and not the bare id: the prefix is the namespace, so a
future caller (an IRC user, a web user, a CLI user) cannot collide with a
Discord id by accident, and the value is self-describing in `by_caller`
without a lookup table. why the owner id and not the guild/thread: the
session has one owner; the spend belongs to the person driving the build,
not the room it happened in. the builder change is a gigglebitch-side
change (in `harness_chat`), not a harness change — it can land
independently, before or after the harness ships this design, and rows
recorded before it lands simply stay `anonymous`.

## 4. storage + migration + backfill

### migration

in `Ledger::open`'s `execute_batch` (`ledger.rs`, the `CREATE TABLE IF NOT
EXISTS ai_usage_ledger` block), add to the table definition for fresh
databases, plus `ALTER TABLE` for the live one (guarded so re-running is a
no-op — `ALTER TABLE` on an existing column errors, so check
`PRAGMA table_info(ai_usage_ledger)` first, or use a `user_version` pragma;
do not rely on `CREATE TABLE IF NOT EXISTS` to add columns to an existing
table, it will not):

```sql
ALTER TABLE ai_usage_ledger ADD COLUMN requested_model TEXT;
ALTER TABLE ai_usage_ledger ADD COLUMN served_model TEXT;
ALTER TABLE ai_usage_ledger ADD COLUMN pricing_source TEXT NOT NULL DEFAULT 'unknown';

CREATE INDEX IF NOT EXISTS idx_ledger_model_pair
    ON ai_usage_ledger (requested_model, served_model);
CREATE INDEX IF NOT EXISTS idx_ledger_user
    ON ai_usage_ledger (user);
```

`requested_model` / `served_model` are nullable by design: NULL means
"not recorded", which is different from "recorded as X" and must stay
distinguishable. `pricing_source` defaults to `'unknown'` for the same
reason — a row priced before this change was priced by the table, but the
row does not say so, and the honest value is `unknown`, not `table`.

also update the in-memory fallback schema in `Ledger::load` (same file) so
tests using `:memory:` see the same columns, and update the `LedgerRecord`
struct with the three new fields.

### backfill (one-time, at migration time, in the same change)

- `requested_model = model` for every historical row. the `model` column
  is the intended/requested model (§0.3) — it is the best available record
  of what was asked for, and copying it is honest.
- `served_model = NULL` for every historical row. do **not** copy `model`
  into `served_model`: that would assert the requested model was served,
  which is exactly the claim the substitution incident disproved. unknown
  stays unknown.
- `pricing_source = 'unknown'` for every historical row (the default
  above). do not rewrite historical costs — they were computed by the
  table at the time and stay as recorded.
- `user` / `client` keep their stored values. historical HTTP rows are
  `http` / `anonymous` and stay that way — the design does not invent
  callers after the fact.

after backfill, historical rows appear in `by_model` under
`"<requested> -> unknown"` and in `by_caller` under their stored user
(mostly `"anonymous"`). they contribute to totals, never to the
substitution count.

### write path

`record_full` gains the three new parameters (extend the signature; update
the three call sites in `pool.rs` — one success, two failure — and the
`record()` CLI wrapper, which passes `requested_model = model`,
`served_model = None`). the success call site is the only one that can
supply a served model (it has the adapter response); the two failure call
sites pass `served_model = None`, `pricing_source = "unknown"`, cost 0.0
(as today).

## 5. plumbing the served model

the one genuinely new piece of data flow in this design. steps, in order:

1. **`CompletionResponse`** (`adapters/mod.rs:20-25`) gains
   `pub served_model: Option<String>`. it is `None` when the provider did
   not echo a model id.
2. **the OpenAI-compatible adapter** (`adapters/openai.rs`) reads
   `res_json.get("model")` (string, verbatim — no normalisation, no
   `~`-stripping, no lower-casing) and returns it in the new field. this
   covers groq, openrouter, mistral, cerebras, cohere, nvidia, cloudflare,
   and every other `openai`-protocol entry. **verify the gemini, anthropic,
   and ollama adapters capture their equivalent echo in the same change**
   (each provider names the serving model differently — gemini nests it,
   anthropic returns it top-level — record whatever the provider says, and
   `None` if it says nothing; do not guess).
3. **`RoutedCompletion`** (`pool.rs`) gains the served model from the
   adapter response, and `handle_chat_completions` (`server.rs`) already
   returns `routed.model` in the response JSON — after this change it
   returns the **served** model there (that is what an OpenAI-compatible
   client expects the `model` field to mean), while the ledger records both.
   note this as a behaviour change in the changelog: today the response
   echoes the requested id; after, it echoes the served id. that is the
   correct OpenAI-compatible behaviour and it is also how a caller can
   *see* a substitution without reading `/usage`.
4. **`complete_with_meta`** passes `requested_model` (the caller's literal
   `model` string, or `None` for auto/empty — do not store the string
   `"auto"` in the DB, store NULL and present `"auto"` in the API) and the
   new `served_model` into `record_full`.

substitution paths this records (all three exist in the code today):

- **provider-side:** the override id is sent to the provider; the provider
  serves a different model (the Dec 4 OpenRouter case). requested = the
  override, served = the echo. counted.
- **failover:** the first entry fails (failure row, served NULL, not a
  substitution); a later entry serves with its own model. requested = the
  original id, served = the failover entry's model. counted — from the
  caller's point of view a failover that changes the model *is* a
  substitution.
- **auto:** no requested id; the negotiator picks cheapest eligible
  (`negotiator.rs:194-224`, sorts by cost then context length). requested
  NULL → `"auto"`, served = the pick. never counted as a substitution.

## 6. cost rule

**cost is priced off the served model, and the doc says so explicitly.**

at record time (success path only; failures cost 0.0 as today):

1. if the served model is known, price from its **negotiated advertised
   pricing** — the `input_cost_per_m` / `output_cost_per_m` the negotiator
   already resolved for that model id (the same numbers `/v1/models`
   serves, with `pricing_source: "advertised"`). the lookup is by served
   model id against the negotiator's most recent model list; the exact
   lookup mechanics (cache vs re-list) are oz's call at implementation
   time — the invariant is *advertised first, and the source is recorded
   per row*.
2. else (served unknown, or the served id has no advertised pricing —
   e.g. an ollama/local model, or a provider that does not advertise),
   fall back to the existing `estimate_cost` table in `ledger.rs` applied
   to the **served** id (or the requested id when served is unknown), and
   record `pricing_source: "table"`. for ollama/local entries the existing
   `Some(0.0)` override stays, recorded as `"local_free"`.
3. a `$0` requested model served by a paid model now costs what the served
   model costs — this is the behaviour change that makes substitution
   visible in money, not just in counts. say it plainly in the changelog:
   historical rows priced the requested model; new rows price the served
   one.

this replaces the current behaviour (cost always from the hardcoded table
applied to the intended model) for new rows only. historical costs are not
rewritten (§4). the `estimate_cost` table stays as the fallback — it is not
deleted, and its default `(0.50, 1.50)` arm stays for ids nothing knows
about, recorded as `"table"` so the guess is visible.

## 7. endpoints

### `GET /usage` — extended, same endpoint, same auth

add two top-level keys to the existing response; everything else is
byte-for-byte the current shape (`period`, `totals`, `by_provider`,
`daily`, `monthly`). no new endpoint, no new query params in v1.

```json
{
  "period": "daily",
  "totals": { "total_calls": 38, "calls_today": 33, "total_tokens": 55343,
              "tokens_today": 49543, "total_estimated_cost_usd": 0.0211807,
              "cost_today_usd": 0.02057 },
  "by_provider": { "...": "unchanged" },
  "by_model": {
    "example/requested-free-model -> example/served-model": {
      "requested_model": "example/requested-free-model",
      "served_model": "example/served-model",
      "provider": "openrouter",
      "total_calls": 1, "successful_calls": 1, "rate_limit_429_calls": 0,
      "errors": 0, "prompt_tokens": 5591, "completion_tokens": 129,
      "total_tokens": 5720, "estimated_cost_usd": 0.0006107,
      "pricing_source": "advertised", "substitutions": 1,
      "last_used": "2026-12-05T02:55:48+00:00"
    },
    "example/requested-free-model -> unknown": {
      "requested_model": "example/requested-free-model",
      "served_model": "unknown",
      "provider": "openrouter",
      "total_calls": 23, "successful_calls": 20, "rate_limit_429_calls": 2,
      "errors": 3, "prompt_tokens": 34599, "completion_tokens": 7797,
      "total_tokens": 42396, "estimated_cost_usd": 0.0154955,
      "pricing_source": "unknown", "substitutions": 0,
      "last_used": "2026-12-05T03:03:54+00:00"
    }
  },
  "by_caller": {
    "discord:729398719027478638": {
      "total_calls": 6, "successful_calls": 6, "rate_limit_429_calls": 0,
      "errors": 0, "prompt_tokens": 5591, "completion_tokens": 129,
      "total_tokens": 5720, "estimated_cost_usd": 0.0006107,
      "last_used": "2026-12-05T02:55:48+00:00",
      "clients": { "gigglebitch-builder": {
        "total_calls": 6, "successful_calls": 6,
        "total_tokens": 5720, "estimated_cost_usd": 0.0006107 } },
      "by_model": {
        "example/served-model": { "total_calls": 1, "total_tokens": 720,
                                "estimated_cost_usd": 0.0006107 },
        "example/requested-free-model": { "total_calls": 5, "total_tokens": 5000,
                                    "estimated_cost_usd": 0.0 }
      }
    },
    "anonymous": { "...": "all pre-identity HTTP traffic lands here" }
  },
  "daily": [ "...": "unchanged" ],
  "monthly": [ "...": "unchanged" ]
}
```

(the numbers in `by_model`/`by_caller` above are illustrative, built from
the live Dec 5 totals — 38 calls, 55,343 tokens, $0.021 — not a claim about
which model served what; the live ledger does not record that yet, which is
the point of this change.)

### `GET /quota` — unchanged

quotas are per-provider (`ai_quotas`, `quota_statuses()`), and this change
adds accounting, not enforcement. `/quota` gains nothing. if per-caller
quotas ever follow, they are a separate design (§10).

### `GET /v1/models`, `GET /health` — unchanged

`/v1/models` already serves the advertised pricing this design prices from.
`/health` is not touched.

## 8. rollout — ordered implementation steps for oz

1. **migration** — the three columns + two indexes in `Ledger::open`
   (`ledger.rs`), same for the `:memory:` fallback in `Ledger::load`;
   `LedgerRecord` + `record_full` signature extended; `record()` wrapper
   updated. run the existing `test_sqlite_ledger_and_quotas` test — it must
   pass unmodified (it uses `record()` with the old arity; the wrapper
   keeps the old call shape working).
2. **backfill** — the one-time `UPDATE` from §4, run at startup the first
   time the columns exist (or as a manual sqlite step — either is fine,
   but say which in the commit; do not leave historical rows with NULL
   `requested_model`, or `by_model` will show a `"unknown -> unknown"`
   bucket that means nothing).
3. **served-model plumbing** — `CompletionResponse.served_model`, the
   OpenAI-compatible adapter echo, `RoutedCompletion`, response `model`
   now echoes served (§5 step 3). verify the gemini/anthropic/ollama
   adapters in the same pass. unit-test the adapter parse against a canned
   provider JSON that echoes a different model id than the one requested.
4. **cost** — record-time pricing from the served model's negotiated
   advertised pricing with the `estimate_cost` table as fallback (§6);
   store `pricing_source` per row. keep the ollama `Some(0.0)` override.
5. **aggregation** — `ModelPairSummary` + `by_model` and `by_caller` in
   `compute_stats()`; `handle_usage` adds the two keys. no new endpoint.
6. **identity fallback** — `user: Option<String>` on
   `ChatCompletionRequest` + the header > body > `"anonymous"` precedence
   in `handle_chat_completions`. verify a body-`user` request is recorded
   under that user (this is the test that would have caught §0.2).
7. **gigglebitch side (separate, can land any time)** — `harness_chat()` in
   `~/workspace/gigglebitch-api/builder.py` sends
   `x-harness-client: gigglebitch-builder` and
   `x-harness-user: discord:<owner-id>` (or `gigglebitch-builder` when
   there is no Discord owner). verify a builder turn then shows up under
   that caller in `/usage`.
8. **deploy** — `cargo build --release`, restart `harness.service` on
   Cloudzy (the EC2 tunnel needs no change — it forwards TCP, it does not
   care about the payload). verify live: `/usage` shows `by_model` +
   `by_caller`, a known substitution-free call lands in a
   `requested == served` pair, and the old `by_provider`/`daily`/`monthly`
   numbers are unchanged by the deploy (compare before/after — the
   migration must not move a single existing total).

## 9. what to test

- **substitution case:** request `example/requested-free-model` on openrouter in
  a setup that serves `example/served-model` (or simulate it with a canned
  adapter response echoing a different id). assert: one row with
  `requested_model = example/requested-free-model`, `served_model = example/served-model`; `by_model`
  shows the pair with `substitutions: 1`; the row's cost is priced off
  the served model's advertised pricing, not $0; the chat response's `model`
  field says `example/served-model`.
- **multi-caller case:** two calls with different `x-harness-user` values
  (and one with no identity at all). assert: `by_caller` has two named
  entries plus `"anonymous"` with exactly the unattributed call; totals
  still equal the sum of the parts.
- **cost-reconciliation case:** a served model with advertised pricing vs
  the old table. assert the row's `pricing_source` is `"advertised"` and
  its cost equals `(prompt/1M × in) + (completion/1M × out)` from the
  negotiated pricing; then a model with no advertised pricing asserts
  `"table"`. assert the sum of `by_model` costs equals `totals.
  total_estimated_cost_usd` and the sum of `by_caller` costs equals the
  same number — the three views must reconcile by construction, which is
  the property the current daily-vs-by_provider gap does not have.
- **backfill case:** against a copy of the live ledger (38 rows, Dec 5):
  after migration every historical row has `requested_model = model`,
  `served_model = NULL`, `pricing_source = 'unknown'`; `/usage` totals
  are identical before and after.
- **identity precedence case:** a request with both header and body `user`
  records the header; body-only records the body; neither records
  `"anonymous"`. a >128-char user value is truncated, and the call still
  succeeds.
- **no-regression case:** `cargo test` green; `/quota`, `/health`,
  `/v1/models` responses byte-identical in shape to before; a plain
  `auto` request still negotiates and records `requested_model = NULL`
  (presented as `"auto"`).

## 10. what NOT to change

- **no auth changes.** `check_auth` is untouched. the bearer-token
  roadmap item is separate; per-caller tokens are not this change.
- **no provider routing changes.** candidate selection, the negotiator,
  failover, cooldowns, and pool priorities are untouched. this change
  *observes* substitution; it does not prevent it, prefer different
  models, or penalise a provider for substituting.
- **no quota behaviour changes.** `available_for_rotation`, `ai_quotas`,
  `/quota` — untouched. accounting only.
- **no historical cost rewrites.** old rows keep their recorded costs.
- **no retention/pruning.** the ledger keeps growing as today.

## 11. open questions

1. **per-caller quotas / budgets** — oz named accounting only, not
   enforcement. if budgets follow later, do they live in `ai_quotas` keyed
   by user, and does enforcement need authentication first (yes, per §3 —
   a spoofable header cannot gate spend)? separate design, not this one.
2. **daily/monthly windows for the new views** — v1 is all-time only, like
   `by_provider`. should `by_model`/`by_caller` gain `daily`/`monthly`
   variants, or a `?period=` that actually scopes them? the current
   `?period=` param is accepted and ignored; decide whether to make it
   real or remove it when scoping is added.
3. **the `~` prefix on some model ids** — the gigglebitch builder strips a
   leading `~` from model ids (`builder.py`, `pick_free_models`), but no
   `~` was found in the router source read for this design. where does it
   come from, and should the ledger record the id verbatim (as sent /
   as echoed) or normalised? the design says verbatim — but if the `~`
   marks something meaningful (a negotiated alias? a fallback?), the pair
   key should probably use the canonical form. needs one look at a live
   `/v1/models` response, not a guess.
4. **how big can the ledger get** — no pruning exists today and this
   change adds two indexes. at 38 rows it is irrelevant; if the harness
   becomes the single inference source for everything (the Dec 1
   343-harness decision), say when, if ever, old rows get archived. not
   decided here.
5. **`turn_type` as a third dimension** — rows already carry `agent_step`
   vs `http_chat`. should `by_caller` split by it (builder turns vs raw
   HTTP calls from the same user)? cheap to add later; not in v1.
6. **pricing lookup mechanics** — §6 says "advertised first" but leaves
   cache-vs-re-list to the implementation. the failure mode to avoid: a
   served model whose pricing was negotiated five minutes ago must not be
   priced as `"table"` because the lookup missed a cache. whichever
   mechanism is chosen, the test in §9 (advertised vs table) must pass
   for a served id that `/v1/models` lists.
