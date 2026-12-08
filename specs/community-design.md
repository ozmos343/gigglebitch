# the gigglebitch community — design spec

design only — no code has been written against it. oz asked for it
Dec 6, 2026 04:33 CST ("start the community design doc"), after the
vision + access + storage principles settled in discussion that
morning (Dec 6, 2026 03:05–03:07 CST). it is grounded in the API
as it ships today (`server.py`, `store.py`, `builder.py`,
`primitives.json`, `gigglebitch/dsl.py`) and in the IDE restore as
it ships today (`~/workspace/vercel-apps/gigglebitch/index.html`).
every claim about the current system cites the file it comes from.
anything that does not exist yet is marked **PROPOSED**. every
decision that goes beyond what oz settled is marked **DECISION** —
argue with those. identity is settled in full (§3); the remaining
open questions are §9 Q6 and Q7, plus the flagged items (Q2
tentative, Q1b's reading, Q4's proposed numbers, Q8's inferred
delete rule). revised Dec 7, 2026: §3.8 adds email + password as a
second provider-less way in — see the revision note there; it
revises the §3.4 DECISION "passkeys are the provider-less way in",
which now reads as "passkeys are the recommended provider-less
way in".

## tl;dr

the web IDE grows into a community: people upload images, build
libraries, glitch them, save them, share URLs for them, comment on
other people's stuff, view the preset or DSL string behind any
image, and remix. the Suno parallel: the recipe travels with the
artifact.

the settled shape (§0): the engine is fully usable unauthenticated
and logged out — only the extras (own library, publishing,
commenting) need auth, and anything published to the global/shared
pool is readable by everyone including logged out. nothing is
stored except the source image and a DSL string — renders are
reproducible on demand, a cache, not data. identity is settled in
full (§3). publishing offers both reference and copy, reference
the default (tentative). the pool has no cap — abuse is detected,
not gated. share URLs are a short route carrying only the item id.
preset versions are explicit, following the git model, with no cap.

**identity** (§3) is settled: one account, many ways in — passkeys
(WebAuthn) and email + password as the provider-less ways in, plus
OAuth2 providers (Discord and GitHub first, Google in the starting
set), each linkable to the same account, so linking a provider syncs
the account's library and presets to that provider's surface. the
first sign-in creates the account (email registration is the
explicit-create exception, §3.8); a provider already linked to
another account offers to merge; handles are first-come-first-
served and changeable; library rows saved under the anonymous
browser id are adopted into the account. today's write auth is a
single shared bearer token — it proves you hold the secret, not
who you are — so publishing and commenting need this per-user
identity, which does not exist yet.

presets are versioned (§2.6), explicitly: a new version is created
only when the saver says so, with the IDE suggesting one after
significant changes; versions are immutable, uncapped, and follow
the git model. a published item pins the preset version it was
made with. and comments attach to a preset version as well as to
a published item (§5.5) — the version is the unit of
conversation, because the DSL being discussed is the version's
DSL. a preset version needs a publish step to be listed in the
pool, but anyone with its share URL can preview it and comment
on it.

## the worked example — a published glitch, seen by a stranger

this is the shape the whole design serves. walk it once, then the
sections below are just the machinery that makes each step true.

1. **ana opens the IDE logged out.** no account, no sign-in. she
   uploads a photo from her phone. the IDE restores her state when
   she comes back (localStorage + IndexedDB, §1.5) — still logged
   out, still no account.
2. **she glitches it.** she types a DSL string, or builds one in
   the layer panel, or asks the builder. every render is ephemeral
   — the API returns a PNG and stores nothing (`POST /render`,
   §1.1). she tries twenty variations; none of them touch the
   server's storage.
3. **she likes one and saves it.** saving is the first thing that
   needs identity (§3): she is logged in — a passkey, or one of
   her linked providers — so the API stores her source image and the DSL string + seed as a
   library record in her own library (`POST /render` with
   `save=true`, §1.2). the render itself is not stored — it can be
   re-rendered any time from the record.
4. **she publishes it.** one action: the record goes into the
   global/shared pool (§2). the API renders a thumbnail at publish
   time and pins it to the record — that thumbnail is what the pool
   shows, and it is the record of what the image looked like when
   she published it.
5. **ben opens the shared URL logged out.** the URL loads the
   published record: the thumbnail, the DSL string, the seed, ana's
   handle. he can read all of it without an account — published
   things are readable by everyone, including logged out (§0).
6. **ben remixes it.** one button: the IDE takes the published
   item's source image, loads ana's DSL as a starting point, and
   lets ben change it. his remix is a new record — its own source
   ref, its own DSL — with a `remixed_from` pointer back to ana's
   item (§4). ana's item is untouched.
7. **ben comments on ana's item.** commenting needs identity too
   (§3, §5). his comment is text, attributed to his handle, and
   visible to everyone. if it is abusive, anyone can report it and
   it hides pending review (§5).
8. **ben opens the preset itself.** ana made her image with
   `vhs_ghost` v2. ben can open that version, read its history,
   and comment on v2 specifically (§2.6, §5.5) — his comment
   stays on v2 even after v3 lands. ana published v2, so it is
   listed (§5.5) — if she had only shared its URL, ben could
   still preview it and comment on it.

nothing in that walkthrough needs a render stored on the server,
and nothing before step 3 needs an account.

## 0. settled decisions (oz, Dec 6, 2026 — do not re-decide)

**0.1 the vision.** the web IDE grows into a community where
people upload images, build libraries, glitch images, save them,
share URLs for them, comment on other people's stuff, view the
preset or DSL string used to make an image, and remix — the Suno
style-tags parallel, the recipe travels with the artifact.

**0.2 the access principle** (oz's words, Dec 6, 2026 03:06 CST):
"people can have full use of the engine itself unauthenticated and
logged out. they just can't access all the extra stuff (except
maybe global/shared resources that have been published as such)".
in tiers: anonymous = the full engine + local IDE restore + the
readable published/global pool + remix anything visible; authed
extras = own library, publishing, commenting. `/render` and
`/dsl/validate` are already public, so the open engine is the
status quo stated as a principle, not a new exposure (§1.1).

**0.3 the storage principle** (oz's words, Dec 6, 2026 03:07 CST):
"then we don't need to actually store them; all we need to store
is the source image and a dsl string for how to transform it."
renders are reproducible on demand — deterministic: same source +
DSL + seed = same PNG, byte-identical on repeat, verified live
(§1.6). so the library record is the source image ref + DSL + seed
+ metadata; renders are a cache, not data.

**0.4 the consequences of the storage principle** (recorded with
the principle, Dec 6, 2026): thumbnails generated at publish time
pin "what it looked like"; source images are content-addressed
(the box blob store already leans that way, §1.2); source images
are dependencies — retained while referenced; and the caveat:
engine-version drift — if an effect's behavior changes, a
re-render could differ slightly from the published thumbnail
(§7).

**0.5 the public engine is the status quo.** nothing in this design
opens the engine further. `/dsl/validate` and ephemeral `/render`
are public today and stay public; the community adds attributed
writes (publishing, commenting) on top, it does not gate the
engine behind them.

**0.6 identity is settled in shape (oz, Dec 6, 2026 ~20:11
CST).** one account, multiple linked providers; a provider is a
way in, not the account. passkeys (WebAuthn) and email + password
are the provider-less ways in (§3.4, §3.8 — email added Dec 7,
2026, revising this line: passkeys were the only provider-less way
in until then); OAuth2 providers (Discord, GitHub, Google to start) are
linkable to the same account, and linking one syncs the account's
library and presets to that provider's surface (§3). identity
only ever gates publishing and commenting — everything else stays
anonymous (§0.2). the details are settled too (§0.7, Dec 7, 2026).

**0.7 identity, the details (oz, Dec 7, 2026 ~14:40 CST).**
provider list at launch confirmed: Discord and GitHub first,
Google in the starting set (§3.4). account creation: the first
sign-in creates the account. **FLAGGED:** oz's answer was a bare
"yes" to the 1a/1b pair, so first-sign-in-creates is tacitus's
reading of it — correctable if he meant the explicit
create-account step. a provider already linked to a different
account offers to merge, not refuse. handles are
first-come-first-served, and changeable. library rows saved
under the anonymous browser id before the account existed are
adopted into the account (§3.6).

**0.8 publish offers both, reference default — TENTATIVE (oz,
Dec 7, 2026 ~14:40 CST).** publishing offers both reference and
copy, following the existing library share semantics (§1.3):
reference is the default, copy is opt-in. oz's words: "follow
discord notion and offer both? idk. by reference is a valid
argument for disk space conservation." the "idk" is part of the
decision: this is tentative, not firm, and the reference default
rests on the disk-space argument. (§6.)

**0.9 no pool cap (oz, Dec 7, 2026 ~14:40 CST).** the pool has no
cap. the 1000-entry global guard in `store.py`
(`library_store`) does not apply to the pool — it is removed
for global writes, because the pool IS the global scope and oz
does not want normal use gated under a cap. abuse is handled by
detecting abusive use, not by gating normal use under a cap.
the detection mechanism is not designed yet (PROPOSED, §2.3).
the per-scope caps (100 per user, 500 per server) are a separate
question: they cap personal and server libraries, not the pool,
and are untouched by this decision.

**0.10 comment limits (oz, Dec 7, 2026 ~14:40 CST).** the rate
limit is per identity OR per host, inclusive or — both buckets
are enforced, and either one can trigger (§5.1). the numbers
are tacitus's proposal, not oz's: length cap 2000 characters
(Discord message parity — the community's home is Discord, so
the number has a reason); rate limit 10 comments per minute per
identity and 60 per minute per host (host as the coarser backstop
for floods). oz asked tacitus to propose the numbers; they are
PROPOSED for him to adjust. no rate limiting exists in the
codebase today — this is new machinery.

**0.11 share URLs (oz, Dec 7, 2026 ~14:40 CST).** a short route
carrying only the item id. the DSL is read from the record after
loading, not carried in the URL (§2.4).

**0.12 preset versioning, explicit, git model (oz, Dec 7, 2026
~14:40 CST).** versions are explicit — only some saves become
versions; a save does not automatically create one. the IDE
suggests a new version after significant changes (a nudge, not
automatic). no cap on versions per preset. deletion: a single
version is not separately deletable; only the whole preset is
deletable — versions are history, like commits. **FLAGGED:**
that deletion rule is tacitus's inference from oz's "follow the
git model", not oz's words — correctable if he wants
single-version deletion. (§2.6.)

**0.13 preset visibility, publish step + share-URL access (oz,
Dec 7, 2026 ~14:40 CST).** a preset version needs a publish step
to be listed in the pool as a standalone preset item; but anyone
with the share URL can preview it and comment on it — unlisted,
following the Suno model. the share URL carries the preset
version (§5.5).

**0.14 moderation: oz alone, for now (oz, Dec 7, 2026 ~14:47
CST).** moderators are oz, and oz only, for now — no one else.
this supersedes the earlier "oz + `GIGGLE_OWNERS` to start":
`GIGGLE_OWNERS` is not the moderator set. it is the existing
allowlist for adding to / deleting from the global library
(§1.4), a separate capability from moderation, and it currently
contains oz only. the role-based gate from `.env.example`
("the long-term idea is a role-based gate, which replaces this
list") remains the long-term home for moderators — others may be
added later through it — but no timeline is set; "for now"
leaves the when open. (§5.2.)

**0.15 the Discord bot gets pool-browsing, in scope for this
design (oz, Dec 7, 2026 ~14:50 CST).** the bot can browse the
published pool from Discord: a command that pages through
published items, shows the thumbnail and the DSL behind an item,
and lets the user open or remix it from Discord. the exact
command name and interaction shape are build-time details — the
name is undecided, and this spec does not invent one (§8). any
other bot-side community features beyond pool-browsing stay a
later design. (§8, §9 Q7.)

## 1. what exists today — the ground the design stands on

this section is description, not proposal. every claim cites the
code. if a claim here is wrong, the design above it is wrong too,
so check this section first.

### 1.1 the engine is already public

`POST /dsl/validate` (`server.py:748`) is public — compile the DSL
and dry-run it on a 128px image, no image in or out, always 200
(a bad DSL is a valid answer, not an HTTP error: `valid=false`
with every error in `dsl:line:col` form, plus `warnings` and the
`normalized` text — the model written back as DSL so the editor
can show what the parser understood). no token needed.

`POST /render` (`server.py:1530`) is ephemeral by default: it
returns a PNG and stores nothing. it stores only when the caller
opts in — naming the base (`id:`), naming the iteration (`slug:`),
or `save:true` — and only when a `user_id` is given. storing is a
mutation, so it needs the API token (`require_api_token`, §1.4).
exactly one pipeline source (preset | dsl | dsl_file, the file
capped at 64KB) and exactly one image source (fresh upload |
`image_id`). limits: max dimension 4096px (`MAX_DIMENSION`,
`server.py:124`), render timeout 60s (`RENDER_TIMEOUT_S`), default
seed 343 (`DEFAULT_SEED`). response headers carry the provenance:
`X-Giggle-Seed`, `X-Giggle-Preset`, `X-Giggle-Layers`,
`X-Giggle-Stored`, and when stored `X-Giggle-Entry-Id`,
`X-Giggle-Base-Id`, `X-Giggle-Source-Id`, `X-Giggle-Warnings`.

`POST /preview/stream` (`server.py:1767`) streams previews
(`multipart/x-mixed-replace`) for the IDE. `GET /health`
(`server.py:581`) reports the truth about auth:
`auth_required_for_writes` (whether a token is set) and
`public_posts` (ephemeral `/render`, `/dsl/validate`, builder
session create/turn/reset/close). all reads — `GET /presets`,
`/effects`, `/palettes`, `/library` — are open.

`primitives.json` is the registry the whole system shares: 29
effects, 20 blends, 4 detectors, 16 palettes.

### 1.2 the library — the record the community is built on

`store.py` is the store: sqlite (`giggle.db`) + content-addressed
blobs under `blobs/` (`blob_path`, `store.py:220` — two-char
prefix dirs, `<sha256>.png`). a library row carries (`store.py`,
`library_store`, line 677): scope (`user` | `server` | `global`),
`owner_id`, `id`, `guild_id`, `source_id`, `preset`, `dsl`, `seed`,
`slug`, `shared_by`, `created_at`, `width`, `height`, `bytes`,
`path`, `blob_id`, `mode` (`personal` | `reference` | `copy` |
`direct`), `ref_of`. that is already the storage principle in
code: the row is a source image ref (`blob_id`) + a DSL string
(`dsl`) + a seed + metadata. no render is stored as a record —
only source images and rendered outputs that were explicitly
saved, both as blobs.

caps (`library_store`): 100 entries per user, 500 per server
(guild), 1000 total in the global scope. blobs are refcounted
(`blob_refcount`) and a blob file is deleted only when no row
references it any more (`_delete_blob_if_unreferenced`).

lineage is already in the model. a reglitch — `POST /render`
with an `image_id` — stores its output as `<source>/<slug>[/n]`
(`library_next_iteration`, `store.py:781`; repeat slug → `/2`,
`/3`) with `source_id` set to the source entry's id. a fresh
upload saved with `id:` stores the original first (auto base id
`gig-xxxxxx` when none is given) and then the output under it.
the slug defaults, in order: the caller's slug, the preset name,
or `dsl-<sha256[:6]>` of the DSL text (`server.py`, `/render`).
so a rendered output already knows what it was rendered from and
with what DSL and seed — the recipe already travels with the
artifact inside the library. what is missing for the community is
the *published* pointer (§4) and the *author* (§3).

### 1.3 share semantics — the pattern publishing reuses

`library_share` (`store.py:793`) already has the two ways of
putting one person's image somewhere shared, and the design
reuses them rather than inventing a third:

- **reference** (default, `copy=false`): the shared row points
  at the SAME blob — no byte copy. linked lifecycle: deleting
  the personal entry deletes the server reference rows too
  (`library_delete`, `store.py:740`).
- **copy** (`copy=true`): the shared row gets its OWN blob id
  (sha256 of the bytes + a random suffix, so it is never the same
  blob) — detached; the server copy stays even if the personal
  entry is deleted.

unshare deletes the server row. global entries are deleted, not
unshared (`server.py`, `/library/{id}/unshare`). §6 is the
decision of which of these two publishing is.

### 1.4 auth and identity as they exist today

writes are gated by a single shared bearer token. `require_api_token`
(`server.py:563`): if `GIGGLE_API_TOKEN` is set, a mutating call
needs `Authorization: Bearer <token>` (preferred) or `?token=`
(the query form can land in access logs; the header stays
preferred). GETs stay open so the web UI can list presets and
effects without a secret. the token is called on every mutating
endpoint — presets, palettes, library upload/delete/share/unshare,
builder save, and `/render` when it stores. **the token cannot
distinguish users.** it proves you hold the secret, not who you
are. that is the gap §3 has to close: publishing and commenting
need per-user identity, and the token is not it.

identity today is Discord snowflakes. every `user_id` and
`guild_id` the API accepts is validated as a numeric Discord id
(`validate_snowflake`, `server.py:371` — 1–20 digits, "must be a
numeric discord id"). the bot passes Discord ids; the library
scopes (`user` / `server` / `global`) are Discord-shaped (a
server scope IS a guild). preset resolution is user > server >
global (`store.py:873`), with the shipped global presets as the
base layer; `GET /health` reports 77 presets.

the one allowlist in the system is `GIGGLE_OWNERS`
(`store.py:669`): comma-separated Discord user ids allowed to add
to / delete from the global library. oz only, for now. the
`.env.example` comment on it is worth quoting because it already
names the future: "the long-term idea is a role-based gate, which
replaces this list." that gate is the natural home for moderators
later (§5). empty means nobody can add globally (safe default).

the web has no identity of its own. the IDE renders anonymously.
the one exception is the builder, which mints a per-browser
18-digit numeric id (`builderWebUserId`, `index.html:5545`,
stored in localStorage, returned if it matches `/^\d{1,20}$/`)
— an ownership key, not a credential — used to own builder
sessions. builder sessions themselves (`builder.py`): max 20
turns (`MAX_TURNS`), 24h expiry (`SESSION_TTL_S`), owner-only
close/reset, `/save` token-gated AND owner-only
(`server.py:1481`), sessions persisted in
`data/builder/sessions.json`.

### 1.5 the IDE restore — anonymous, per-browser, already built

the IDE restore (`index.html`, from `IDE_STATE_KEY`) keeps the
whole IDE state in localStorage under
`gigglebitch.ide.state.v1` — the DSL text verbatim (comments
kept), preset name, seed, muted layer indexes, living-background
flag — and an uploaded image's full bytes in IndexedDB (db
`gigglebitch-ide`, store `images`, key `upload`); the demo image
reloads by name and nothing is stored for it. restore runs in
place of the default first-load init; a missing or corrupt record
falls back to the demo, never a blank page. saves are debounced
400ms off edits, and there is deliberately no save on unload
(a save on unload re-wrote state the user had just cleared).
no server-side identity is involved — the restore is per-browser
and anonymous, and the access principle says it stays that way:
anonymous users get the full engine and the local restore.

### 1.6 determinism — why the storage principle holds

same source + same DSL + same seed = same PNG. the python engine
needs `PYTHONHASHSEED=0` (it uses `hash()` per step); the rust
sidecar derives per-step seeds inside rust. the live renderer is
the rust sidecar. repeat renders are byte-identical — verified
live: the kitchen-sink preset (20 layers, the cap) rendered twice
against the demo tower and produced the same sha256 both times.
that is the fact the whole storage principle rests on: a library
record can stand in for its render, because the render can be
reproduced from the record exactly. the one caveat is §7.

## 2. the published pool — what publishing means

**2.1 publishing is placing a library record into the global
pool.** the pool IS the global library scope (§1.2) — a single
shared namespace, with no cap (§2.3), readable by everyone
including logged out (`GET /library?scope=global` is
already an open read). publishing does not copy the source image
into a second store and does not change the engine; it makes a
record visible to everyone, with an author attached. publishing is
a write, so it needs identity (§3) — the shared token alone
cannot attribute a publisher.

**2.2 a published record is the library row plus publishing
metadata.** the row already carries everything the recipe needs
(source ref, DSL, seed — §1.2). **PROPOSED** fields, none of
which exist on the row today:

- `title` — optional, defaults to the entry id / slug. the pool
  needs something to call an item besides its id.
- `author` — the publisher's handle, from identity (§3). the row
  today has `shared_by` (a Discord id on shared rows) but no
  display handle.
- `published_at` — when it entered the pool. the row has
  `created_at` (when the record was made), which is not the same
  thing: a record can sit in a personal library for weeks before
  it is published.
- `engine_version` — which engine rendered it, see §7.
- `remixed_from` — the published item this one was remixed from,
  see §4.
- `preset` + `preset_version` — the named preset (if any) the
  image was made from, and the version of it (§2.6). the DSL
  string is already on the row and is the ground truth for
  reproduction; these two are the provenance — "made with
  vhs_ghost v2".

whether these live as new columns on the `library` table or as a
separate `published` table keyed by the library row is an
implementation choice for the build, not a design decision — but
the design notes the constraint: the library row is the record,
the published fields are annotations on it, and unpublishing must
not delete the underlying record (§6).

**2.3 the pool has no cap (oz, Dec 7, 2026 ~14:40 CST).** the
guard oz asked about is real and is this one: the 1000-entry
global guard in `store.py` (`library_store`) — a 409 "global
library is full (max 1000 entries)" once the global scope
reaches 1000 rows. it does not apply to the pool: it is removed
for global writes, because the pool IS the global scope and oz
does not want normal use gated under a cap. what replaces the
guard is abuse detection, not a different cap: abusive use is
detected and dealt with, and ordinary use is never gated. the
detection mechanism is not designed yet — what signals count as
abusive (volume? identical reposts? report rate?) and what
happens when one is detected (throttle? hide? owner review?)
are PROPOSED / to be designed, not decided here. the per-scope
caps (100 per user, 500 per server, `store.py`) are untouched:
they cap personal and server libraries, not the pool, and
whether they survive as-is is a separate question for the
build.

**2.4 share URLs (PROPOSED).** today there is no public page per
library entry — the IDE is a single-page app and a library entry
is an id you pass to the API. a published item needs a URL that
loads it: **DECISION (oz, Dec 7, 2026 ~14:40 CST): a short route
carrying only the item id** — e.g. `glitch.casuconsulto.click/p/<id>`
(the exact prefix is a build detail). the URL carries only the id,
not the DSL: it fetches the published record and shows the image,
the DSL string, the seed, and the author, with a remix button.
the URL resolves to the *record*, not to a stored render: the
image shown is the pinned thumbnail (§2.5) with a fresh render
available on demand. a preset version's share URL carries the
preset version (§5.5).

**2.5 thumbnails pin "what it looked like" (PROPOSED).** at
publish time the API renders the published DSL on the source
image once, at a small size, and pins that thumbnail to the
record. the thumbnail is what the pool listing and the shared URL
show first. it is a cached render, not data — it can be
regenerated from the record at any time — but the pinned copy is
kept because it is the record of the look at publish time. that
is the deliberate, named exception to "renders are a cache": the
thumbnail is the published artifact's face, and §7 is why it
matters. the thumbnail is stored as a blob referenced by the
record (the blob store already holds rendered outputs that were
explicitly saved, §1.2), and it follows the same refcount rules:
when the published record goes, the thumbnail blob goes when
unreferenced.

**2.6 preset versioning (PROPOSED).** a preset today is a named
DSL string (`POST /presets`, appendix A): one name, one current
DSL, no history. saving over a name replaces it, and nothing
records what it was. that is the gap versioning closes.

**DECISION (oz, Dec 7, 2026 ~14:40 CST): versions are
explicit, following the git model.** a new version is created
only when the saver says so — a save does not automatically
create one. the IDE suggests creating a new version after
significant changes: a nudge, not automatic versioning. what
counts as "significant" is a build-time detail, likely a DSL-diff
heuristic — open, not decided here. each version is immutable —
v1, v2, v3, ... — carrying the DSL, the author (from identity,
§3), `created_at`, and an optional note. a version is never
edited in place: to change a preset you save a new version. the
preset resolves to its latest version by default; any version is
addressable by number (`GET /presets/{name}?version=N`,
appendix A). there is no cap on versions per preset.

why versions matter to the community, not just to the preset
author: a published item is a record of a recipe at a moment in
time, and the recipe is often a preset. when an image is made
from a preset, the library record pins the preset name **and**
the version it was made with (proposed fields `preset` +
`preset_version`, §2.2) — in addition to the DSL string itself,
which is already pinned and is the ground truth for
reproduction. the version pin is the human-readable provenance:
"made with vhs_ghost v2". without it, the preset can move under
a published item and the item's page can no longer say which
preset made it — the DSL is still exact, but the story is lost.
the same pin is what a remix starts from (§4): the remix's
starting DSL is the pinned version's DSL, so the remix starts
from exactly what the original used, even if the preset has
since moved on.

deleting a preset deletes all its versions — the preset is the
unit. a single version is not separately deletable: versions are
history, like commits, and deleting one would rewrite the history
the pool and the comments point at. **FLAGGED:** this is
tacitus's inference from oz's "follow the git model", not oz's
words — correctable if he wants single-version deletion.

## 3. identity — one account, many ways in

**3.1 the requirement.** publishing and commenting are writes
attributed to a person. today's write auth — one shared bearer
token (§1.4) — cannot attribute anything. so the community needs
per-user identity for exactly two actions: publishing and
commenting. everything else stays anonymous (§0.2). the identity
choice only ever gates those two actions; that bounds the
decision, and it bounds the build: no identity is needed for the
engine, the restore, the pool reads, or remixing-as-an-action
(a remix is just a render until the remixer publishes it).

**3.2 the note against Discord auth, and why it no longer
blocks.** the earlier public-presets idea stalled on identity,
with a note against Discord auth. the reason for that note is
**not on record** in the specs — this doc does not invent one.
what oz settled on Dec 6, 2026 (~20:11 CST) makes the note stop
mattering the same way: the original idea was Discord auth as a
bridge — your Discord library and presets show up in the web IDE
— and the note was against Discord as the (only) auth. Discord is
now one provider among several, not the only door. the bridge
idea itself survives: it is the seed of the model below, with
linking a provider syncing the account's library and presets to
that provider's surface (§3.5). nothing here depends on what the
note's reason was, so it is left unreconstructed.

**3.3 the model (oz, Dec 6, 2026 ~20:11 CST — settled in
shape).** one account, multiple linked providers. a provider is
a way in, not the account. the account is the hub: it holds the
handle, the library, the presets, the published items, the
comments. providers are links attached to the account. signing
in with any linked way in opens the same account. this replaces
the earlier framing of identity as picking one provider — that
framing is superseded, and no single provider is the account.

**3.4 the ways in.** three kinds, and an account may hold any
number of each.

**passkeys (WebAuthn) — the provider-less way in, first-class,
and still the recommended one.**
no third-party account, no password to forget, no email address
to hand over. the device (or password manager) holds the
credential; the API stores only the public part. oz, Dec 6,
2026: "support logging in with a passkey to make it even easier
for people." this is the recommended way in for someone with no
third-party account, and the easiest for everyone else too — it
is the provider-less path the old handle + passcode option was
trying to be, without the shared secret. what is new: the API
has no per-user sessions and no credential storage today (§1.4),
so passkeys need both — a standard WebAuthn ceremony (challenge,
credential, verification) and a per-user session — but that
machinery is the same machinery the OAuth providers need, so it
is built once for all ways in.

**OAuth2 providers — Discord, GitHub, Google to start.** all
three are standard OAuth2 authorization-code flows, roughly
equal effort to set up, and more providers can be added the same
way — oz: "all of them for all I care". Discord and GitHub are
the natural first two: the system already speaks Discord
snowflakes (§1.4), so a Discord link is the same shape as the
ids already stored; and oz's people are on GitHub. Google is the
third because nearly everyone has one. each link stores the
provider's user id against the account; the provider verifies
the identity, and the API never sees a password. the provider
list at launch is settled: Discord and GitHub first, Google in
the starting set (oz, Dec 7, 2026, §0.7).

**email + password — the second provider-less way in (oz, Dec 7,
2026; built the same day, §3.8).** the familiar path: a handle,
an email address, a password. the email is the recovery channel
handle + passcode lacked, and verification proves the registrant
owns the address — those two facts are the whole reason this
exists alongside passkeys. the API stores only a slow hash of the
password (scrypt, per-user salt — never plaintext, never a fast
hash), and the account starts unverified: the extras stay gated
until the address is verified (§3.8). passkeys remain the
recommended way in — no password to forget, nothing to phish —
but email + password is the path for someone who wants an account
with nothing but an address, and for password recovery by email.
the mailer is a pluggable SMTP sender (§3.8); until oz picks the
transport, registration is refused with a clear not-configured
error rather than pretending to send mail.

**handle + passcode — dropped.** the old option B (the
hardchats / dashboard pattern) is superseded as the
recommended provider-less method by passkeys, and it is not kept
as a fallback: its only advantage was "no third party, minimal
machinery", and passkeys now cover "no third party" without the
weak secret — no password recovery (a forgotten passcode is a
lost account unless oz resets it by hand), passcodes are weak
secrets (sharing, guessing, reuse), and the machinery it would
have needed (sessions, stored credential hashes) is needed for
passkeys anyway, so keeping it saves nothing. **DECISION:** drop
it. **REVISED Dec 7, 2026:** the drop stands — handle + passcode
is not resurrected by email + password, which is a different
thing: it has the recovery channel handle + passcode lacked (a
forgotten password is reset by email, not by oz by hand) and
verification proves address ownership, so the two fatal flaws
named above do not apply to it. what the revision changes is
only the tail of the decision: passkeys are no longer the ONLY
provider-less way in, they are the recommended one (§3.8).

**the minted browser id — dropped.** the old no-accounts option
(keying publishing and commenting off the per-browser
`builderWebUserId`, §1.4) is superseded by the model itself:
there are accounts now. a browser id cannot attribute actions
across devices, is trivially impersonatable (anyone can claim
any handle, and the id is just a number in localStorage), and
gives moderation (§5) no leverage — a banned publisher clears
storage and comes back as someone new. **DECISION:** drop it;
attributed writes need an account.

**3.5 what linking a provider does — the sync.** linking is
done from the account, on the web: you add a provider, complete
that provider's flow (OAuth authorize, or register a passkey),
and the provider's external id is stored against the account.
linking syncs the account's library and presets to that
provider's surface, in both directions:

- **web → Discord.** once Discord is linked, the account's
  library and presets are visible to the Discord bot as that
  Discord user's library and presets — the bot resolves the
  Discord snowflake to the account and serves the account's
  library and presets through the existing bot commands (§1.4).
  this is the original bridge idea, generalized: the bot and the
  web are two surfaces on the same account.
- **Discord → web.** the Discord user's existing library and
  presets are already keyed by Discord snowflake (§1.2, §1.4) —
  the snowflake IS the link — so linking Discord attaches those
  existing rows to the account rather than duplicating them. the
  web IDE then shows the account's library, which includes what
  the user built in Discord. **DECISION:** the link attaches the
  existing snowflake-keyed rows; there is no separate migration
  and no second copy.

the author handle is the account's handle, not any provider's
display name: one handle per account, shown on everything the
account publishes or comments on (§2.2, §5.1). **DECISION:** the
handle belongs to the account; provider display names do not
leak into authorship.

unlinking a provider removes that way in (and that surface's
sync); the account, its library, its presets, and its published
items stay. the last way in cannot be unlinked — removing it
would lock the account with no way back in — so the UI refuses
it. **DECISION:** unlinking is safe by construction; the last
way in stays.

**3.6 how an account comes into being — settled (oz, Dec 7,
2026 ~14:40 CST).** the first sign-in creates the account: you
sign in with a provider or register a passkey, and that creates
the account with that way in attached. email registration is the
one exception to first-sign-in-creates: it is an explicit
create-account step — pick a handle, give an email and a password,
then verify the address (§3.8) — and the account exists before
the first sign-in, unverified, until the verification lands.
**FLAGGED:** oz's answer
was a bare "yes" to the 1a/1b pair, so first-sign-in-creates is
tacitus's reading of it — correctable if he meant the explicit
create-account step (pick a handle, then add ways in). when you
sign in with a provider that is already linked to a different
account, the API offers to merge the two accounts rather than
refusing. handles are first-come-first-served, and a handle can
be changed. library rows saved under the anonymous browser id
before the account existed are adopted into the account. the
model in §3.3–§3.5 does not depend on these mechanics, but they
are now settled rather than open.

**3.7 the bound — unchanged.** identity only ever gates
publishing and commenting, and nothing else. anonymous by
default; the engine, the restore, the pool reads, and
remixing-as-an-action need no identity (§0.2, §3.1). whichever
ways in an account holds, the bound is the same.

**3.8 email + password (oz, Dec 7, 2026 — REVISION of the §3.4
DECISION; built the same day).** the revision: "passkeys are the
provider-less way in" becomes "passkeys are the recommended
provider-less way in, email + password is the second one". why
now: email is the recovery channel handle + passcode lacked — a
forgotten password is reset by email, not by oz by hand — and
verification proves address ownership, so an email account is
anchored to something real in a way a bare handle + passcode
never was. passkeys and OAuth are untouched by this section.

the model is the same as providers: email is another way in on
the one account, not the account. one credential row per account
— an email address belongs to at most one account — holding the
address and the password hash. an email credential counts as a way
in for the last-way-in rule (§3.5): it is counted alongside
providers and passkeys, so an account holding only an email
credential is never left with zero ways in. (there is no
unlink-email endpoint in this step; the count matters for the
existing unlink-provider guard.)
linking an email credential onto an existing passkey/OAuth
account is not built — registration creates a new account; the
link flow is a follow-up, not part of this step.

- **registration.** `POST /auth/register` takes `{handle, email,
  password}`. handle rules are the passkey rules (§3.4:
  3–32 chars, `[a-z0-9_]`). email is lowercased and must look
  like an address; password is at least 8 characters. a taken
  handle is 409, same as passkey registration; a taken email is
  409 too, and the error names the resend/login path. the account
  is created unverified, the credential row is stored, a
  verification token is issued, and the verification mail is
  sent. registration returns no session token — an unverified
  account holds no usable session — just the account and
  `verified: false`.
- **the password hash.** `hashlib.scrypt` from the stdlib, no new
  dependency: per-user random salt (16 bytes), `n=16384, r=8,
  p=1, dklen=32`, compared with `hmac.compare_digest`. the salt
  and hash are stored; the plaintext password is never stored,
  never logged, and never leaves the request. a fast hash of the
  password alone is never the credential.
- **the verification token.** random (`secrets.token_urlsafe`),
  single-use, ~24h expiry. only a sha256 hash of the token is
  stored — a database read must not leak a usable token — and
  consuming it marks it used. resending issues a fresh token and
  invalidates the pending ones.
- **the verification link.** the mail carries a frontend link,
  `https://glitch.casuconsulto.click/?verify=<token>` (frontend
  URL from `GIGGLE_AUTH_FRONTEND_URL`, same as the OAuth
  redirect base). the frontend reads `?verify=` and POSTs
  `{"token": "<token>"}` to `POST /auth/verify`; the API does
  not serve a redirect of its own, so the token never lands in
  the API's access logs as a query string. a verified token marks
  the account verified and returns a session, same shape as the
  other logins: `{"account": {...}, "session_token": "<token>"}`.
  an unknown, expired, or already-used token is 400.
- **login.** `POST /auth/login/email` takes `{email, password}`
  and returns the same `{"account", "session_token"}` shape as
  the other logins. a wrong password is 401 — and the response
  does not say whether the email exists. an unverified account
  is 403 with "email not verified", pointing at resend.
- **resend.** `POST /auth/verify/resend` takes `{email}` and
  always returns `{"ok": true}` — it never reveals whether the
  email exists. when the address belongs to an unverified account
  it sends a fresh verification mail; otherwise it sends nothing
  and still says ok.
- **gating.** the account's extras (publishing, commenting,
  library) stay gated until verified. passkey and OAuth accounts
  are verified by construction — they were verified the moment
  they were created — so the gate only ever bites on email
  accounts, and only between registration and verification. the
  enforcement is the verified flag on the account plus a
  verified-session check the publishing/commenting steps use;
  no session is issued to an unverified account in the first
  place, so the gate is defence in depth, not the only lock.
  `/auth/me` reports `verified` on the account.
- **the mailer.** a pluggable SMTP sender driven by env vars:
  `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`,
  `SMTP_FROM` (port 465 uses SMTP-over-SSL, otherwise STARTTLS
  unless `SMTP_TLS=0`). **the transport is the one open decision
  (oz, Dec 7, 2026: Gmail SMTP vs Resend, asked while this was
  built)** — the code speaks plain SMTP, so either choice lands
  as env vars, not a code change. there is no fake sender and no
  log-only fallback: when no SMTP config is present, `POST
  /auth/register` returns 503 with "email verification is not
  configured yet" and creates nothing, and resend 503s the same
  way. the env vars are documented in `.env.example`.

## 4. remixing

**4.1 a remix is a reglitch of a published item's source image,
with a new DSL.** the mechanics already exist: `POST /render`
with an `image_id` (§1.2) renders any library entry — including
a published item's source image — with any DSL, and stores the
output as `<source>/<slug>[/n]` with `source_id` set. remixing
adds two things on top, both **PROPOSED**: the IDE loads the
published item's DSL as the remixer's starting point (one button
from the published item's page, §2.4), and the new record carries
a `remixed_from` pointer to the published item itself.

the web IDE is the remix surface this section describes, but
it is not the only one: a pool item opened from the Discord bot
(§0.15) can be remixed from Discord too. the mechanics are the
same — `POST /render` with the item's source image as
`image_id` and a new DSL — the difference is only the surface:
the bot has no layer panel, so the remixer supplies a DSL string
or a preset through the bot's existing commands. the
`remixed_from` pointer and the non-mutation rule (§4.2, §4.4)
apply exactly as on the web.

**4.2 what a remix records.** the new record's `source_id`
points at the published item's source image (the existing lineage
field, §1.2), and the **PROPOSED** `remixed_from` field points at
the published item (the record, not just its image) — so the pool
can show "remixed from X" with a link back. today the row has
`source_id` / `preset` / `dsl` / `seed` / `slug` but no
`remixed_from`; the lineage is implicit in `source_id`. the two
fields are different things and both are kept: `source_id` is
"rendered from this image", `remixed_from` is "made from this
published item". a remix made without publishing the original
first has no `remixed_from` — it is just a reglitch, which is
fine; the pointer only exists when there is a published item to
point at.

if the original was made from a preset, the remix's starting
DSL is that preset version's DSL — the original's record pins
`preset` + `preset_version` (§2.6), so the remix starts from
exactly what the original used, even if the preset has since
moved on to a newer version.

**4.3 remix from the source, not from the render.** the default
is the source image: a clean remix is source + new DSL, one hop.
remixing from a rendered output is already possible through the
existing lineage (any library entry can be an `image_id`,
including a rendered output) — it just makes a longer chain, and
the chain is visible through the `source_id` links. the design
settles the default (source) and notes the chain option exists;
it does not forbid chaining.

**4.4 attribution and non-mutation.** a remix shows the original's
author handle + a link to the original published item. the remix
is its own published item (if the remixer publishes it) with its
own author. remixing never mutates the original — the original's
record, DSL, and thumbnail are untouched. a remix is itself
publishable, commentable, and remixable under the same rules as
any published item.

## 5. comments + moderation

**5.1 comments (PROPOSED).** no comment table, no comment
endpoints, and no comment storage exist today — this whole section
is proposed. a comment is a small record: id, item id, author
handle/id (from identity, §3), text, `created_at`, status
(`visible` | `hidden` | `removed`), reports count. commenting is
an authed extra (per the access principle, §0.2); reading
comments is open to everyone, including logged out. rules
(proposed): text only — no images, no DSL execution, so a comment
can never trigger a render; no editing (delete your own and
re-post if you want to change it); a length cap and a rate limit.
**PROPOSED numbers (tacitus, Dec 7, 2026 — oz asked for a
proposal, not his numbers): length cap 2000 characters** — Discord
message parity, and the community's home is Discord, so the
number has a reason rather than being round. **rate limit 10
comments per minute per identity, and 60 per minute per host** —
the host bucket is the coarser backstop for floods and for many
identities from one IP. the rate limit is per identity OR per
host, inclusive or, by oz's decision (§0.10): both buckets are
enforced, and either one can trigger. no rate limiting exists in
the codebase today — no throttle code in `server.py` or
`store.py` — so this is new machinery, not a tweak.

**5.2 who moderates.** oz, and oz only, for now — no one else.
**DECISION (oz, Dec 7, 2026 ~14:47 CST): "moderation: just me
for now."** this supersedes the earlier "oz + `GIGGLE_OWNERS`
to start": `GIGGLE_OWNERS` is not the moderator set. it is the
existing allowlist for adding to / deleting from the global
library (§1.4) — a separate capability from moderation, and one
that currently contains oz only. the `.env.example` comment
already names the long-term shape ("the long-term idea is a
role-based gate, which replaces this list") and that gate is the
natural home for moderators later, so others may be added through
it — but no timeline is set; "for now" leaves the when open.
moderators are named people, not a vote: the pool is small and
curated, and the design does not pretend community moderation
scales itself.

**5.3 how moderation works (PROPOSED).** anyone can report a
comment or a published item. a reported item is **hidden pending
review** — not deleted: hidden first, decided after. a moderator
can hide, remove, or restore. removal takes the item out of the
pool; the underlying library record and blob then follow the
normal deletion / refcount rules (§6). there is no moderation
tooling today — the only existing primitive is owners deleting
global entries, which is a separate capability under
`GIGGLE_OWNERS` (§1.4), not a moderation action. the report →
hide → review flow, the moderator
actions, and any moderator UI are all proposed and all after
identity (§8).

**5.4 what moderation cannot do — stated plainly.** the pool is
not pre-moderated: a published item goes live when it is
published, and reports + hidden-pending-review is the mechanism.
abuse vectors the design names rather than solves in advance:
spam (a publisher flooding the pool — there is no cap (§2.3),
so the control is abuse detection, PROPOSED and not yet designed:
what signals count as abusive and what happens when one is
detected are open);
impersonation (bounded by identity, §3: a handle belongs to an
account whose ways in are verified provider identities, a
passkey credential, or a verified email address, and the
minted-browser-id option, which had no defence at all, is dropped); abusive source images (the pool shows user-supplied
images; moderation is reactive, and oz is the backstop); abuse of
the public render endpoint (already public today — publishing
does not change the render surface, §0.5).

**5.5 comments on presets (PROPOSED).** comments are not only
on published items. a preset is itself something to talk about —
"v2's scanline bands are too wide", "v3 fixed the ghosting" —
and that talk belongs on the preset, tied to the version it is
about. so the comment record's target (§5.1) is either a
published item id **or** a preset name + version number
(`preset` + `preset_version`, appendix B). a comment on v2
stays on v2: when v3 lands, the v2 comments do not migrate, and
the v3 page does not show them — the version is the unit of
conversation, because the DSL being discussed is the version's
DSL. the preset's page lists its versions, and each version
shows its own comments.

the same rules as §5.1 apply (text only, no edit, delete-own,
length cap, rate limit) and the same moderation (§5.2–§5.3).
**DECISION (oz, Dec 7, 2026 ~14:40 CST): a preset version needs
a publish step to be listed in the pool as a standalone preset
item.** but anyone with the share URL can preview the version
and comment on it — unlisted, following the Suno model:
accessible by link, not listed publicly. the share URL carries
the preset version (§2.4). reading a version and its comments
is open to everyone, including logged out, whether the version
is listed or only shared by URL.

## 6. deletion — the publisher's control

**6.1 the question.** a publisher deletes their source image
(their personal library entry). what happens to the published
item? the answer is a choice between the two share semantics the
system already has (§1.3), applied to the pool.

**6.2 option 1 — publish as a reference (the default).** the
published pool row points at the same blob as the publisher's
personal entry. if the publisher deletes their personal entry,
the published item goes with it — the pool row is deleted too,
exactly like a server reference row today
(`library_delete`, `store.py:740`). rationale: the publisher keeps
control of their bytes; the pool never holds bytes the publisher
deleted; it reuses the existing, tested linked-lifecycle
machinery; the pool stays a view over publishers' libraries, not
a second copy of the internet. cost: published items can vanish —
a shared URL can go dead because the publisher deleted the
source, and a remix's `remixed_from` link can dangle (the remix
itself survives — its image is its own record, §6.4 — but the
"remixed from" link points at a gone item).

**6.3 option 2 — publish as a copy (opt-in).** the pool row gets its own
blob (like `library_share` with `copy=true`, §1.3: sha256 + a
random suffix, so it is never the same blob). if the publisher
deletes their personal entry, the published item stays. rationale:
published items are stable; shared URLs do not go dead; the pool
is a real archive. cost: the publisher cannot take a published
item down by deleting their source — taking it down becomes a
separate action (unpublish, §6.5), and the pool holds bytes the
publisher may have wanted gone; storage grows by a copy per
published item.

**DECISION (oz, Dec 7, 2026 ~14:40 CST) — TENTATIVE:**
publishing offers both, following the existing library share
semantics (§1.3): reference is the default, copy is opt-in
(`copy=true`). reference keeps control with the publisher and
reuses tested machinery (§6.2); copy gives published items
stability (§6.3) for the publisher who wants it. the default
rests on the disk-space argument — oz: "by reference is a valid
argument for disk space conservation." the "idk" is part of the
decision: this is tentative, not firm, and the call can be
revisited. the publish action carries the choice; unpublish
(§6.5) and the remix survival rule (§6.4) work the same under
either.

**6.4 remixes survive either way.** a remix's image is its own
record with its own blob (§4.1) — deleting the original's source
never deletes a remix. only the `remixed_from` link dangles, and
under option 1 that is the expected, visible cost: the pool page
for a remix whose original is gone shows "remixed from [deleted
item]" rather than a link.

**6.5 unpublish is distinct from delete.** unpublish removes the
pool row but keeps the personal entry — the publisher takes the
item out of the pool and keeps their own copy. delete removes the
personal entry (and, under option 1, the pool row with it). under
either option, oz retains the ability to remove any pool item
(moderation, §5) — the publisher's control and oz's moderation
are separate powers, and neither depends on the other.

## 7. engine-version drift

**7.1 the caveat.** the storage principle (§0.3) rests on
determinism (§1.6): the record stands in for its render because
the render can be reproduced from the record exactly. that holds
only while the engine holds still. if an effect's behavior
changes, a re-render of a published record could differ slightly
from the published thumbnail. the record is still valid — the DSL
still parses, the render still runs — but the image may not be
the image that was published.

**7.2 mitigations (PROPOSED).** (a) the thumbnail pinned at
publish time (§2.5) is what the pool shows, so the published look
is preserved even if a fresh render drifts; (b) record the engine
version on the published record (`engine_version`, §2.2) — today
there is no version marker on library rows (`/health` reports
the engine mode and whether the rust core is enabled, but not a
version), so the marker itself is proposed: a render-version
marker, bumped when an effect's behavior changes, naming the
live renderer (the rust core / sidecar build), not the python
engine, which is a reference; (c) when the engine has moved since
a record was published, the item page says so ("rendered with an
older engine — the image may differ slightly from the published
thumbnail") and offers both the thumbnail and a fresh render.
effect behavior changes should be rare and deliberate — the drift
caveat is a guard, not an expectation — and the marker exists so
a drift is visible rather than silent.

## 8. implementation steps, ordered (PROPOSED)

nothing here is built; this is the order the build would go in,
and each step depends on the ones above it.

1. **identity (§3)** — decided in full (oz, Dec 6–7, 2026); the
   step is the auth mechanism: per-user sessions, provider
   linking, and WebAuthn (the API has no per-user session today).
   everything attributed waits on this.
2. **preset versioning (§2.6)** — the version table (explicit
   versions), the pin on the library record, the versioned preset
   reads. it lands before publish, because publish pins the
   version.
3. **publish** — the publish action (**PROPOSED** endpoint,
   e.g. `POST /library/{id}/publish`), the proposed record fields
   (§2.2), and the pool listing (the read already exists:
   `GET /library?scope=global`). plus the §6 decision (both
   offered, reference default — tentative), which the publish
   action implements. pool-browsing from the Discord bot rides
   on this step: the bot command pages the same pool listing
   read — no new endpoint — and shows the thumbnail and the DSL
   behind an item, with open / remix from Discord (§0.15). the
   command name is undecided (PROPOSED at build time). the
   browse presentation depends on this step's fields and on step
   4's thumbnails: the listing read today returns the recipe
   (source ref, DSL, seed) and the adder's snowflake, but no
   author handle, no `published_at`, no `preset_version`, and no
   thumbnail — those land here and in step 4, so a bot browse
   built before them would show snowflake ids instead of handles
   and no images.
4. **thumbnails at publish time** (§2.5) — a small render, pinned
   to the record as a blob.
5. **share URLs** (§2.4) — the frontend route that loads a
   published record by id, with the remix button.
6. **remix** (§4) — mostly existing reglitch + the proposed
   `remixed_from` field + the pool UI ("remixed from X").
7. **comments** (§5.1, §5.5) — the table, the endpoints, the UI;
   comments on published items and on preset versions.
8. **moderation tools** (§5.3) — report → hide → review, and the
   moderator actions (oz, §0.14). the owner delete already exists;
   the rest is new.
9. **the engine-version marker** (§7) — a field on the record; it
   can land with publishing or later, and it only matters once the
   engine changes.

the Discord bot is in scope for two things, and only two: as a
surface for a linked account — linking Discord makes the bot
serve the account's library and presets (§3.5) — and for
pool-browsing (§0.15, step 3). the bot otherwise keeps working
as today (it already shares the library — `/library`, `/preset`,
`/glitch`, §1.4). any other bot-side community features beyond
pool-browsing are a later design, not this one.

## 9. questions — decided

decided Dec 7, 2026 ~14:40–14:50 CST (oz's answers to the §9
list as it stood Dec 6; Q6 and Q7 followed the same afternoon).
all nine are decided; the flags are part of the record, not
footnotes.

1. **identity (§3) — decided.** provider list at launch:
   Discord + GitHub first, Google in the starting set. account
   creation: first sign-in creates the account — FLAGGED: oz's
   answer was a bare "yes" to the 1a/1b pair, so this is tacitus's
   reading, correctable. provider already linked elsewhere:
   offer to merge. handles: first-come-first-served, changeable.
   pre-account browser-id rows: adopted. (§0.7, §3.6.)
2. **publish as reference or copy (§6)? — decided, TENTATIVE.**
   both offered, reference default, copy opt-in — following the
   existing library share semantics. the default rests on the
   disk-space argument; oz's "idk" stands, and the call can be
   revisited. (§0.8, §6.)
3. **pool cap — decided: no cap.** the 1000-entry global guard
   does not apply to the pool; abuse is detected, not gated. the
   detection mechanism is PROPOSED / to be designed. (§0.9,
   §2.3.)
4. **comment length cap + rate limits (§5.1) — dimension
   decided, numbers PROPOSED.** rate limit per identity OR per
   host, inclusive or — both buckets enforced, either can
   trigger. proposed numbers (tacitus, for oz to adjust): length
   cap 2000 characters (Discord parity); 10 comments per minute
   per identity, 60 per minute per host. (§0.10, §5.1.)
5. **share URL shape (§2.4) — decided.** short route, only the
   item id; the DSL is read from the record, not carried in the
   URL. (§0.11.)
6. **who moderates besides oz (§5.2)? — decided: oz alone, for
   now.** moderators are oz, and oz only. `GIGGLE_OWNERS` is not
   the moderator set — it is the existing allowlist for global
   library add/delete (§1.4), a separate capability. the
   role-based gate from `.env.example` remains the long-term
   shape for moderators later; no timeline is set. (§0.14.)
7. **does the Discord bot get pool-browsing? — decided: yes,
   in scope for this design.** the bot gets pool-browsing as part
   of this design, not a later one — a command that pages through
   published items, shows the thumbnail and the DSL behind an
   item, and lets the user open or remix it from Discord. the
   command name and interaction shape are build-time details,
   undecided. (§0.15, §8.)
8. **preset versioning (§2.6) — decided.** versions explicit,
   suggested after significant changes; no cap; git model.
   single-version deletion: not offered — FLAGGED: tacitus's
   inference from "follow the git model", not oz's words.
   (§0.12.)
9. **preset visibility (§5.5) — decided.** a publish step is
   needed to list a preset version in the pool; anyone with the
   share URL can preview it and comment on it (Suno model); the
   share URL carries the preset version. (§0.13.)

## appendix A — endpoint inventory

existing (in `server.py` today):

| endpoint | what it does |
| --- | --- |
| `POST /dsl/validate` | public; compile + 128px dry-run, returns valid/layers/errors/warnings/normalized |
| `POST /render` | public ephemeral; stores only on opt-in (id/slug/save=true + user_id), token-gated when storing |
| `POST /preview/stream` | streams previews to the IDE |
| `GET /health` | status + the auth truth (`auth_required_for_writes`, `public_posts`) |
| `GET /presets`, `GET /presets/{name}` | preset reads, resolution user > server > global |
| `POST /presets`, `DELETE /presets/{name}`, `POST /presets/{name}/share` | preset writes, token-gated; a save may create a new version when the saver says so — versions are explicit (§2.6) |
| `GET /presets/{name}/versions`, `GET /presets/{name}?version=N` | proposed: list a preset's versions / read one version (§2.6) |
| `GET /palettes`, `POST /palettes`, `DELETE /palettes/{name}`, `POST /palettes/{name}/share` | palettes, same shape as presets |
| `POST /library` | store an image directly, no render; scopes user/server/global, global gated by `GIGGLE_OWNERS` |
| `GET /library`, `GET /library/{id}`, `GET /library/{id}/image` | library reads, open |
| `DELETE /library/{id}` | delete; global: adder-or-owner; server: only the contributor |
| `POST /library/{id}/share`, `POST /library/{id}/unshare` | share into a guild (reference default, `copy=true` detached) / unshare |
| `POST /builder/sessions`, `GET /builder/sessions/{id}`, `POST /builder/sessions/{id}/turn`, `POST /builder/sessions/{id}/save`, `POST /builder/sessions/{id}/reset`, `POST /builder/sessions/{id}/close` | builder sessions; create/turn/reset/close public, save token-gated + owner-only |

proposed (do not exist — new):

| endpoint | what it would do |
| --- | --- |
| `POST /library/{id}/publish` | place a personal library record into the global pool, with the §2.2 fields; needs identity (§3) |
| `POST /library/{id}/unpublish` | remove a pool row, keep the personal entry (§6.5); needs identity |
| `GET /library?scope=global` | already exists — the pool listing is a read, not a new endpoint |
| comment endpoints (names TBD) | create / list / delete / report a comment (§5.1, §5.3, §5.5); needs identity; the target is a published item id or a preset name + version |
| report + moderator endpoints (names TBD) | report an item/comment, hide/remove/restore (§5.3); moderator-only |

## appendix B — record shapes

the library row today (`store.py`, `library_store`): scope,
`owner_id`, `id`, `guild_id`, `source_id`, `preset`, `dsl`, `seed`,
`slug`, `shared_by`, `created_at`, `width`, `height`, `bytes`,
`path`, `blob_id`, `mode`, `ref_of`. the recipe is `blob_id` +
`dsl` + `seed`.

the published record (proposed additions, §2.2): the same row,
plus `title` (optional, defaults to id/slug), `author` (handle,
from identity), `published_at`, `engine_version` (§7),
`remixed_from` (§4), `preset` + `preset_version` (§2.6). the
thumbnail (§2.5) is a blob referenced by the record, not a field
on it.

a preset's versions (proposed, §2.6): a preset has versions; each
version carries its version number, the DSL, the author, `created_at`,
and an optional note. the preset resolves to its latest version by
default; any version is addressable by number. versions are
immutable — a version is never edited in place.

a comment (proposed, §5.1, §5.5): id, target, author handle/id
(from identity), text, `created_at`, status (`visible` | `hidden` |
`removed`), reports count. the target is a published item id **or**
a preset name + version number (`preset` + `preset_version`) — the
version is the unit of conversation, so a comment on v2 stays on
v2.
