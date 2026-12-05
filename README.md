# gigglebitch api + discord bot

one engine, many frontends. the python gigglebitch engine renders, the web
ui and the discord bot both just call this api. the js engine in
`~/workspace/vercel-apps/gigglebitch/index.html` is retired as the
renderer — a copy is retained under `legacy-js-engine/` for reference,
and the web frontend itself was not deleted or touched.

canonical engine decision (oz, 2026-12-04): python gigglebitch.
the js and python engines are close dialects, not pixel-identical;
oz confirmed no preexisting art he knows of was made with the js
engine, so switching dialects is fine.

rust core (Dec 5, 2026): the engine core is also implemented in
rust (the gigglebitch-core repo, `rust/gigglebitch-core/`, pyo3,
design in `specs/rust-engine-core-design.md`), live via the flag
`GIGGLE_RUST_CORE=1`. python remains the default when the flag is
unset. the rust core adds 8 glitché-parity effects
(`grayscale`, `pixelate`, `rotate`, `mirror`, `lcd`, `polygon`,
`noise`, `scan`) that render only with the flag on; on the python
path they raise a clean rust-only error. `/health` reports the
live engine string and a `rust_core` dict (`available`, `enabled`).
29 effects, 20 blends, 77 presets.

standalone renderer (Dec 5, 2026): the same rust core served as
its own process (gigglebitch-core repo,
`rust/gigglebitch-core/src/bin/gigglebitch-renderer.rs`,
`systemd/gigglebitch-renderer.service`, 127.0.0.1:18081) so the
python API's ~150 MB baseline no longer sits inside the render
peak. opt-in via `GIGGLE_RENDERER_URL=http://127.0.0.1:18081`
— when set, renders try the sidecar first and fall back to the
in-process extension and then the python engine on fast failures
(a sidecar timeout raises instead of falling back; the API's 60s
clock is already spent). `/health` reports a `renderer` dict
(`mode`: `python` / `rust-in-process` / `rust-sidecar`, plus the
sidecar's configured/available state). the sidecar holds no
secrets and reads no `.env`; it is capped at 512 MB by its
systemd unit so a pathological render dies alone.

## what is here

- `server.py` — fastapi api wrapping the installed gigglebitch engine
  (the `gigglebitch` package, from the gigglebitch-core repo —
  see `requirements.txt`)
- `cli.py` — the gigglebitch cli, a thin client over the api
  (like the discord bot, which lives in its own repo,
  gigglebitch-bot)
- `store.py` — sqlite storage: library + presets + palettes metadata in `$GIGGLE_DATA_DIR/giggle.db`, image blobs content-addressed under `$GIGGLE_DATA_DIR/blobs/`
- the 69 shipped `.glitch` files live in the engine package
  (`gigglebitch/shipped_presets/`) — the read-only seed source for
  the global preset layer, via `store.seed_globals`
- `data/presets-user/`, `data/presets/user/`, `data/presets/server/`, `data/library/` — LEGACY file layout, migration sources only. live data is NOT here anymore (see "storage" below)
- `legacy-js-engine/` — retained js renderer + note
- `systemd/` — draft units for the ec2 box (not deployed)
- `test_api.py` — verification script against a running api
- `test_library.py` — verification script for the library + scoped presets
- `requirements.txt` — pinned; python 3.12

## api

base url default `http://127.0.0.1:8000`

| route | what it does |
| --- | --- |
| `GET /health` | status, engine, preset/effect counts, whether posts need a token |
| `GET /` | route list |
| `GET /presets?include=all\|builtin\|file\|user\|server&user_id=&guild_id=` | list presets (name, source, dsl, layers). with `user_id`/`guild_id` the list is resolved user > server > global, deduped by name; without them it's the legacy flat list (77 shipped + legacy user) |
| `GET /presets/{name}?user_id=&guild_id=` | one preset, resolved the same way |
| `GET /effects` | 29 effects with param names/defaults, 20 blends, 4 detectors, palettes |
| `POST /render` | multipart: exactly one of `image` file / `image_id`, exactly one of `preset`, `dsl`, `dsl_file`; optional `seed` (default 343), `id` (base id for a fresh upload), `slug` (iteration name), `save` (`true` to store), `user_id`, `guild_id`. returns png bytes, with `X-Giggle-Seed`, `X-Giggle-Preset`, `X-Giggle-Layers`, `X-Giggle-Entry-Id`, `X-Giggle-Base-Id`, `X-Giggle-Stored` (`true`/`false`) headers. **ephemeral by default** — nothing is stored unless `id` / `slug` / `save=true` opts in (see below) |
| `POST /presets` | json `{name, dsl, overwrite?, scope=user\|server, user_id, guild_id}` — validates the dsl first. scoped saves go to sqlite in the user/server layer and may shadow a global name; unscoped saves go to the legacy unscoped layer and still 409 on shipped names |
| `DELETE /presets/{name}?scope=&user_id=&guild_id=` | delete a scoped (or legacy) preset |
| `POST /presets/{name}/share` | json `{user_id, guild_id}` — copy a personal preset into the server layer |
| `POST /palettes` | json `{name, chars, scope=user\|server, user_id, guild_id, overwrite?}` — save a custom palette, 201. a name that matches one of the 16 shipped palettes is a 409, never a shadow |
| `GET /palettes?include=all\|builtin\|user\|server&user_id=&guild_id=` | list palettes, resolved user > server > global, deduped by name, with a `source` label per row |
| `GET /palettes/{name}?user_id=&guild_id=` | one palette, resolved the same way, with its layer + characters |
| `DELETE /palettes/{name}?scope=&user_id=&guild_id=` | delete your own palette (user or server layer). deleting a shipped palette is a 400 — builtins can never be deleted |
| `POST /palettes/{name}/share` | json `{user_id, guild_id}` — copy a personal palette into the server layer. same collision rule as presets: the server already has that name from someone else → 409, the same contributor may overwrite |
| `POST /library` | multipart: `image` file + `user_id`, optional `id`, `guild_id`, `scope=user\|server\|global` — store an image directly, no render, 201. this is what `/library add` calls. `scope=server` uploads straight into the guild's library (no personal entry); `scope=global` is owner-gated (see below) |
| `GET /library?scope=user\|server\|all\|global&owner_id=&guild_id=` | list library entries (metadata only) |
| `GET /library/{id}` | one entry's metadata. `{id}` may contain slashes, e.g. `tower/vhs_ghost` |
| `GET /library/{id}/image` | the stored png for an entry |
| `DELETE /library/{id}?scope=&owner_id=&guild_id=` | delete an entry (only its owner; global entries only their adder) |
| `POST /library/{id}/share` | json `{user_id, guild_id, copy?}` — reference share by default (linked lifecycle); `copy:true` makes a detached copy |
| `POST /library/{id}/unshare` | json `{user_id, guild_id}` — remove your entry from the guild's library (does not apply to global entries) |

## image library + scoped presets (2026-12-04)

**library, per user by default — and opt-in saving (2026-12-04).**
`/glitch` is ephemeral by default: upload, render, png back, nothing
stored. it only stores when you opt in, any of these ways:
- `id:` — naming the base keeps it. a fresh upload is stored under
  that id (or an auto id like `gig-8f3a2c` if you only gave a slug
  or `save:true`), and the output is stored as `<source>/<slug>`.
- `save:true` — store it under the auto `gig-xxxxxx` id if you
  didn't give one.
- `slug:` — naming the iteration keeps it. a fresh upload with only
  a slug still stores the original under an auto id, so the chain
  has a base to hang off.

a stored output is named `<source>/<slug>` with nested lineage:
`tower/vhs_ghost`, `tower/vhs_ghost/wet_socks`. any stored id can be
reglitch with `/glitch image_id:<id> …`, so you never re-upload —
but a reglitch with no `id:` / `slug:` / `save:true` is ephemeral
too, and that chain step is not stored. the slug is your `slug:` if
given, else the preset name, else `dsl-<first 6 hex of sha256 of
the dsl>` for inline dsl. if an id already exists the next one gets
`/2`, then `/3`: `tower/vhs_ghost`, `tower/vhs_ghost/2`. resolution
for an `image_id` is your library first, then the guild's server
library, then the global library (user > server > global). the render reply says plainly whether it was stored
(`saved as <id>`) or not, and `POST /render` reports it in the
`X-Giggle-Stored` header too.

**`/library add`** stores an image directly in your library with no
render: `/library add image:<attachment> id:<optional>` — replies
with the id (auto `gig-xxxxxx` if you didn't give one). same id
rules and collision 409 as everywhere else.

**sharing — three ways into the server library, do not collapse them.**

1. **reference (default):** `/library share <id>` — the server entry is a pointer to your personal entry, no byte copy. lifecycle is *linked*: if you delete your personal entry, the server reference goes away too. `/library unshare <id>` removes just the pointer.
2. **copy:** `/library share <id> copy:true` — the server entry gets its own independent bytes. lifecycle is *detached*: you can delete your personal copy and the server copy stays for everyone else. this is the "gift it and walk away" mode.
3. **direct server upload:** `/library add scope:server` — the image is stored straight into the guild's library, never creates a personal entry, never pollutes your namespace. only the uploader can delete/unshare it.

the 409 rule still holds: a server id already shared by someone else blocks a share, unless the same contributor overwrites. server cap is 500 rows per server library. server entries are their own namespace, so a server `tower` never collides with your personal `tower`.

**global library.** a third scope, alongside user and server: `library/global/<id>` in the data dir, rows in sqlite with `scope=global`. resolution for an `image_id` is personal first, then server, then global (user > server > global, same as presets) — a personal or server entry with the same id shadows the global one; global never shadows anything. global entries are usable by anyone who can use the bot — they are the experiment pool, so you do not have to upload anything to try it. the demo tower is seeded as global entry `tower` on first start (idempotent), so `/glitch image_id:tower` works out of the box. the global library otherwise starts empty; no other seed images are invented.

add gate, for now: **oz only.** adding to the global library requires the api token (when set) AND a caller id in `GIGGLE_OWNERS` (env var, comma-separated Discord user ids — oz's id; it is not hardcoded anywhere, it must be set in the box `.env`). anyone else gets a clear 403, not a silent personal add. roadmap: the long-term idea is anyone can add, gated by permissions/capabilities / a role-based system — that is NOT built; the owner allowlist is the placeholder a role check can replace later. only the adder can delete a global entry; unshare does not apply to global. global has no per-user cap, just an overall guard of 1000 entries.

**scoped presets, same three layers.** resolution is
user > server > global (shipped). your presets shadow a server or
shipped preset of the same name for you; a server preset shadows a
shipped one for everyone in that server. `/preset save` saves one
for you, `/preset share` promotes it to the server layer.
`/glitch` preset autocomplete shows the winning layer for each
name, e.g. `wet_socks (yours)` / `(server)` / `(global)`.

## custom palettes (2026-12-05)

a custom palette is a named character string, darkest to brightest,
saved like a preset — same three layers, same resolution
(user > server > global), same store. the global layer is the 16
shipped palettes from `gigglebitch/filters/ascii.py` (`dense`, `sparse`,
`brutal`, `matrix`, `baroque`, `wet_socks`, `wet_socks_2`,
`liturgical`, `meat_printer`, `aphasia`, `low_tide`, `braille_fog`,
`debt`, `static_litany`, `moth_ball`, `phoneme_soup`), which can
never be overwritten or deleted: saving a custom palette with a
shipped name is a 409, and deleting one is a 400.

- **sqlite is the source of truth.** the 16 shipped palettes are
  seeded into the `palettes` table on startup as system rows
  (`scope=global`, `owner_id='system'`, `system=1`) — idempotent,
  re-running refreshes the characters and inserts nothing twice.
  the engine's `PALETTES` dict is only the seed data for that, plus
  the standalone fallback for direct engine use (unit tests). the
  api render path never mutates it: it resolves a palette name
  through the store and hands the resolved characters to the engine
  explicitly, on the effect's `palette_chars` attribute — the
  compiled pipeline carries the characters, the global dict is
  never touched. `GET /palettes` and `GET /builder/primitives`
  list from the store (system rows labelled `system`/`global`).
  `/health` reports `system_palettes` (16) and `custom_palettes`.
- **validation:** name lowercase `[a-z0-9-_]`, starts with a letter
  or digit, max 64 chars (same as preset names). characters 2–16,
  no control characters, no newlines, at least one non-space char
  (all spaces draws nothing). duplicate name in the same layer
  without `overwrite` → 409.
- **use:** `ascii palette <name>` or `ghost_ascii palette <name>`
  in a dsl, or in a preset, or in a builder turn. the api resolves
  the name for the render call's `user_id`/`guild_id` and renders
  with the saved characters exactly as saved, darkest first. an
  unknown palette name is a clean 400 naming the palette — the
  engine's fallback to `dense` on unknown names never leaks through
  the api. `GET /builder/primitives?user_id=&guild_id=` lists the
  caller's custom palettes and extends the `ascii`/`ghost_ascii`
  `palette` values with their names, so the builder model can see
  and use them.
- **bot:** `/palette save <name> <characters> | list | delete <name>
  | share <name>`, mirroring `/preset`. `/palette list` labels the
  layer (yours / server / shipped). `/dsl query:<name>` resolves
  custom palettes too and shows their characters.
- **font note (limitation, documented not invented):** glyphs are
  drawn with Menlo if installed, otherwise PIL's default font.
  whether a given character actually renders cannot be detected
  reliably — PIL's `getmask().getbbox()` reports ink for missing
  glyphs too (it draws the .notdef box), and fontTools is not
  installed to read real coverage. so the api does **not** claim
  per-character coverage: the save response carries a generic
  `font_note` saying unusual characters (braille, IPA, symbols) may
  draw blank in some fonts. if a palette looks wrong, try simpler
  characters first.
- **storage:** a `palettes` table in the same `giggle.db`
  (scope, owner_id, name, chars, shared_by, created_at,
  updated_at, system) — no new database file. verified by
  `test_palettes.py`, which also proves a custom render leaves the
  engine's `PALETTES` dict exactly as imported.

## the cli is a client of the api (2026-12-05)

the api is the cli: `cli.py` (`python cli.py run`)
is a thin client over the api, exactly like the discord bot. it
never renders through the engine directly — it posts to
`POST /render` and the api resolves presets/palettes and runs the
engine. the engine stays a library the api wraps; engine-level
unit tests can still call it directly, but no product entry point
(bot, cli) renders through it. (the web frontend still runs the
js engine in-browser — switching it to the api is outstanding,
not part of this change.)

```bash
.venv/bin/python -m gigglebitch.cli run demo.webp -o out.png --preset vhs_ghost
.venv/bin/python -m gigglebitch.cli run demo.webp -o out.png --text "layer ascii palette inkblot cell 10 fade normal"
.venv/bin/python -m gigglebitch.cli run demo.webp -o out.png --dsl my.glitch
```

- **which api:** `--api-url` flag, else `GIGGLE_API_URL` env (same
  as the bot), else the main instance `http://54.204.96.124:8000`.
  the main host is the default, never the only option.
- **auth:** `GIGGLE_API_TOKEN` env, same as the bot — sent as a
  bearer token when set. a local instance with no token needs none.
- **identity:** `--user-id` (default `0`) is the id the api
  resolves presets/palettes for. `0` is the cli's own identity on
  that instance — its saved palettes/presets live under `0` there.
  pass your discord id to use your saved stuff instead.
- **if the configured api is down:** the cli health-checks it
  first (`GET /health`, 3s timeout). if it is unreachable, the cli
  starts a local api instance itself — uvicorn on localhost, an
  ephemeral port, data in `~/.gigglebitch-data` — renders through
  it, then shuts it down afterwards. `--no-local-api` disables the
  fallback: unreachable api, hard failure instead. a locally-started
  instance has its own data — fresh seeds, its own sqlite, not the
  main instance's library/presets/palettes — so a render works, but
  your saved stuff from the main instance is not there. point the
  cli at another instance instead if you need your saved stuff.
- **tradeoff, stated plainly:** one code path means the cli cannot
  render with no api at all — unless the fallback starts one. that
  is the intended consequence, not a bug to work around.

### run your own api instance

anyone can spin up an instance — each instance carries its own
data (palettes, presets, library) in its own sqlite, not shared
with the main instance:

```bash
git clone <this repo> && cd gigglebitch-api
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run_api.sh   # uvicorn on http://127.0.0.1:8000, data in data-local/
```

a fresh instance seeds its own 16 system palettes and 77 shipped
presets into its own sqlite on first start, so it works standalone
with no setup — point the cli at it with
`GIGGLE_API_URL=http://127.0.0.1:8000` or `--api-url`. the data dir
is `$GIGGLE_DATA_DIR` if set, else `data-local/` under the project
for `./run_api.sh`, or `~/.gigglebitch-data` for a cli-started
instance. deploys never touch the data dir (see the deploy rule
under "storage" below).

## percentages in the dsl (2026-12-05)

a `%` after a number means percent: divide by 100. `feedback
decay 60%`, `ghost_ascii dim 35%`, `channel_shift amount 2%`
(amount is a fraction of image width, so `2%` is genuinely nicer
than `0.02`), `fade screen 80%`. `0.5` keeps working everywhere.
ranges work on either end: `decay 40%..80%`, mixed `decay 0.4..80%`.

- **accepts %:** the float parameters whose natural scale is a
  fraction — `channel_shift amount`, `ghost_ascii dim`,
  `ghost_ascii glyph_opacity`, `feedback decay`, `sine_warp amp`,
  `moire amp`, `voronoi_shatter max_shift`, `automata thresh`,
  `automata density`, `chroma_drift drift`, `ascii` / `ghost_ascii
  jitter` — plus blend opacity.
  marked `"percent": true` in `primitives.json`, enforced by the
  same table in `gigglebitch/dsl.py`, surfaced to the builder model in
  the system prompt.
- **does not accept %:** all int parameters; `pixel_sort thresh`
  (0–255 luminance, not a fraction); `sine_warp wavelength`
  (pixels); `moire freq` (a frequency) and `moire angle` (radians);
  bool / enum parameters. a `%` there is a clean 400 naming the
  parameter.
- **range-checked after conversion:** a `%` value must land inside
  the parameter's documented range — `decay 150%` is 1.5, outside
  0 to 1, so 400. since the Dec 5 range audit (see
  `specs/param-range-audit.md`), plain floats are checked against
  the same table — `decay 1.5` is a 400 too, naming the parameter.
  the nine %-params now all read 0 to 1, and the other ranges were
  widened to honest values (e.g. `scanline bands` 1 to 100,
  `bit_plane plane` 0 to 7, `sine_warp wavelength` 5 to 2000);
  every shipped preset value falls inside the new ranges, so
  nothing shipped breaks. `50 %` with a space is a 400.
- a preset saved with `decay 60%` re-parses to `0.6`; `%` renders
  byte-identical to the plain-float form at the same seed. verified
  by `test_api.py` (including all 77 shipped presets still parsing).

## the dsl (2026-12-05)

one line = one layer. a layer line reads `layer <effect> <param>
<value> ...` — no `=` anywhere, values follow their parameter as a
bare word — with an optional `as <name>` and a `fade <blend>
<opacity>` at the end. the fade is the blend: `fade screen 80%` is
a screen fade at 80%; omit it and the fade is `normal` at `1.0`.
values carry their meaning: `35%` is a percent, `1/2` a fraction,
`10px` pixels on pixel parameters (`cell`, `wavelength`, `window`,
`shift`, `max_gap`, `radius`). ranges keep the `a..b` form and roll
deterministically from the seed. max 20 layers.

named layers let one preset re-use a layer: `layer ascii palette
dense cell 10 as grain` then `use grain` later in the same preset —
a flat copy, not a live link, and the name must be defined before
it is used. `use preset <name>` inlines another preset's layers,
resolved user > server > global for the caller, up to 3 deep, no
cycles. the model prompt, the cheat sheet and `/dsl` all read the
same registry (`primitives.json`, via `GET /builder/primitives`),
so the bot's answers and this file cannot drift apart.

errors are `dsl:line:col` with a "did you mean" suggestion — e.g.
`dsl:2:1: unknown effect 'scnaline' — did you mean 'scanline'?`
live validation without an image: `POST /dsl/validate` (json `dsl`,
`seed?`, `user_id?`, `guild_id?`), always 200 — `valid`, `layers`,
`errors`, `warnings`, and `normalized` (the model written back as
dsl text, values exactly as written). the web frontend's dsl studio
uses it for inline errors (see the frontend repo). the full
reference is `DSL-CHEAT-SHEET.md`, served by `/dsl` with no query.

proof, not assertion: `test_dsl_v2.py` renders all 77 shipped
presets through the new parser and compares against hashes of the
last renders under the previous parser (`test_v1_baseline.json`,
same image, seed 343). 54 are byte-identical; the 23 that differ
all use `automata`, whose `density` is now a true probability
(default 0.5 flips half the cells, not 5% — a deliberate change,
not a regression; `mildew_sonata` still matches because its
automaton converges either way). the converter that moved the
presets over lives at `gigglebitch/convert_v1.py` (`python -m
gigglebitch.convert_v1 file.glitch`, or stdin to stdout) — a migration
tool, not a documented feature.

## blur, edges, invert (2026-12-05)

three new effects, 21 total — the second half of the photoshop
drop-in, after the blends. all three are in `primitives.json`, so
the builder prompt, `/dsl` and the frontend autocomplete learn them
with no code change anywhere else.

- `blur` — parametric blur, one effect with a `mode`: `gaussian`
  (everyday soft focus, Pillow GaussianBlur), `box` (cheap flat
  average, Pillow BoxBlur), `motion` (smear along `angle` in
  degrees, 0 horizontal / 90 vertical, shift-and-add so memory
  stays flat at any radius), `radial` (zoom blur out from the image
  centre, 10 samples along each ray). `radius` is pixels, no cap —
  nothing breaks up to 500 (measured Dec 5, 2026: gaussian/box/
  radial flat vs radius, motion ~2 s at radius 200 full res,
  ~5.5 s at 500; previews at 800px stay under a second). motion
  is the slow/heavy one at large radius and full res. radius is
  NOT a %-param (`radius 8%` is a 400) and angle is degrees, not
  percent either.
- `edges` — edge detection, first pass (canny is step two, not
  here). modes `sobel | scharr | prewitt | roberts | laplacian`,
  all single-convolution, numpy only, verified against their
  standard kernels on a synthetic step edge. output is a grayscale
  edge map as a layer, so it blends like anything else. magnitudes
  are normalised per kernel's theoretical max, so `threshold` 0–1
  means the same thing in every mode; `threshold` accepts %
  (`threshold 50%` is 0.5). `invert` (bool, default false) flips
  the map to black edges on white.
- `invert` — 255 minus the value on every channel, no params.
  a partial inversion is the blend opacity. double invert is
  identity (verified byte-identical).

cel shading — the first real use case for a block, edge detection +
colour inversion + gaussian blur layered with a blend:

```
layer edges mode sobel
layer invert blend screen 50%
layer blur mode gaussian radius 8
```

verified end to end (`test_effects.py`, 79 checks): known vectors
for every mode, flat-field identity, motion direction, radial
centre sharpness, double-invert identity, determinism at fixed
seed, and the cel-shading stack rendering at 1200px and full res,
byte-identical on repeat.

## storage — sqlite, on the api side (2026-12-05)

this is the fix for a real data loss (2026-12-04): the library used to live inside the deploy tree as png files + `index.json`, and a deploy rsync with `--delete` mirrored the local empty library onto the box and deleted a live entry. live data now lives **outside the deploy tree**, in `$GIGGLE_DATA_DIR` (`/home/ubuntu/gigglebitch-data` on the box, `data-local/` under the project locally, never in git):

```
$GIGGLE_DATA_DIR/
  giggle.db                  — the single sqlite file (library + presets + palettes tables)
  blobs/<first 2 hex>/<blob id>.png   — image bytes, content-addressed by sha256
  builder/sessions.json, builder/images/, builder/previews/
  legacy/                    — old data/ moved here before the first sqlite deploy
```

- **library:** metadata in sqlite (`library` table: scope, owner, id, guild, source, preset, dsl, seed, slug, shared_by, created_at, dimensions, bytes, blob id, share mode, ref source). png bytes live in `blobs/`, one blob per content hash; a blob file is deleted only when its refcount hits zero (last referencing row gone). reference shares point at the *same* blob as the personal entry; copy shares get their *own* blob id (same bytes, separate blob). the human-readable id/lineage (`tower/vhs_ghost`) is the addressing; blobs are internal.
- **presets:** dsl text in sqlite only (`presets` table) — no preset files in the data dir. the 69 shipped `.glitch` files in the installed engine package
(`gigglebitch/shipped_presets/`) are the read-only seed source for
the global layer, refreshed on startup (idempotent).
- **palettes:** character strings in sqlite only (`palettes` table: scope, owner_id, name, chars, shared_by, system) — no palette files anywhere. the 16 shipped palettes are seeded as system rows (`scope=global`, `owner_id='system'`, `system=1`) from the engine (`gigglebitch/filters/ascii.py` `PALETTES`), which is only the seed source — the table is the global layer.
- **migration:** on first start, legacy files are imported if found — in `$GIGGLE_DATA_DIR/legacy/` first, then `<code>/data/` — library `index.json` + pngs, `presets-user/*.glitch`, `presets/user/<uid>/*.glitch`, `presets/server/<gid>/*.glitch`, builder sessions. ids, lineage, owner, and scope are preserved; legacy files are left alone, never deleted; re-running imports nothing twice. `/health` reports the last migration.
- **deploy rule — the one that matters:** deploys rsync the code tree and **exclude the data dir entirely, never `--delete` on it**. the deploy command is `rsync -a --exclude=.venv --exclude=__pycache__ --exclude=.env --exclude=data-local --exclude=data/library --exclude=data/presets-user --exclude=data/presets/user --exclude=data/presets/server --exclude=data/builder <src>/ <dst>/` — no `--delete` at all. live data is never in the rsync source, so a deploy cannot wipe it, even with `--delete` (verified by `test_storage.py`, which runs the old wipe-y command and asserts the entries survive).

**limits / safety.** ids are validated strictly — lowercase
`[a-z0-9_-]` segments, max 8 segments, no `..`, no absolute paths,
so no path traversal out of the data dir. max 100 library
entries per user, 500 per server, 1000 total global; the existing render limits still
apply (10mb image, 4096px, 20 layers, 60s). deleting an entry
removes just that step — its children in a chain stay addressable. deleting a personal entry also removes its reference shares (linked lifecycle); copy and direct server entries are detached and stay.

dsl format, exactly as gigglebitch defines it (one line = one layer):

```
layer <effect> <param> <value> ... [as <name>] [fade <blend> [<opacity>]]
layer <name> as <effect> <param> <value> ...
use <name>                  — re-use a named layer (flat copy)
use preset <name>           — inline another preset's layers
```

blank lines and `#` comments are ignored. `a..b` ranges roll
deterministically from the seed; values carry their meaning
(`35%` is a percent, `1/2` a fraction, `10px` pixels on pixel
parameters). the fade is the blend: `fade screen 80%` at the end
of a layer line. bad dsl never evals anything — it goes through
`compile_dsl` and comes back as a clean 400 with
`{"detail": ..., "errors": [...]}` in `dsl:line:col` form, with a
"did you mean" suggestion where the registry can offer one. live
validation without an image: `POST /dsl/validate` (json `dsl`,
`seed?`, `user_id?`, `guild_id?`) — always 200, `valid` plus
`errors` and the `normalized` dsl.

limits: image max 10mb, max dimension 4096px, max 20 layers,
render timeout 60s. unsupported formats (anything outside
png/jpeg/webp/bmp/gif) are rejected 400.

auth: if `GIGGLE_API_TOKEN` is set in the environment, mutating calls
need it — `POST /presets` + preset/palette/library writes, deletes
and shares, and builder session creation/turns/save/reset/close.
auth is `Authorization: Bearer <token>` (preferred) or `?token=<token>`
for clients that need it. renders are public by design: an ephemeral
`POST /render` needs no token, so the web frontend can render with
nothing held in the browser. a render only needs the token when it
stores something (`id:` / `slug:` / `save=true` with a `user_id`).
`GET`s stay open so the web ui can list presets/effects without a
secret. local dev runs with no token set.

tradeoff, stated plainly: a token in a query string can land in
access logs, so the header stays the preferred way for anything
authenticated. and unauthenticated renders are public by design on
this box — anyone can burn render time. the box is a t3.micro (1
vCPU, 1gb ram); a single render occupies one cpu for roughly 0.1–6s
depending on preset and size (measured dec 4, 2026: 0.11–1.61s at
1200px, up to 5.48s at 1920×1280 for the heaviest preset), so
concurrent renders queue behind each other. that exposure is
accepted — no rate limiting is built in.

the web frontend talks to the api at `https://api.casuconsulto.click`
(caddy on the box terminates tls and reverse-proxies to
127.0.0.1:8000). the frontend's api base is configurable: `?api=<url>`
wins, else `window.GIGGLE_API_URL`, else that host. the browser holds
no token — preset saving to the api from the web is not available;
save downloads a `.glitch` file instead.

determinism: gigglebitch derives each step's rng from
`hash((seed, step, effect_name))`, and python randomises string
hashing per process unless `PYTHONHASHSEED=0`. the run scripts and
the systemd units both set it. verified 2026-12-04: the same preset
+ seed renders byte-identical across a server restart with it set
(`vhs_ghost`, seed 343, sha256 `4ca1cd16eccdee17cbf8858a06c5bb535a07799df3a9d40c249ea093724d6a55`).
without it, repeats inside one running server are still identical,
but restarts can differ. do not drop that env var.

## run locally

```bash
cd ~/workspace/gigglebitch-api
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # optional; leave DISCORD_TOKEN blank until you have it
./run_api.sh           # uvicorn on http://127.0.0.1:8000
```

in another terminal:

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/presets | head -c 400
```

render a test image:

```bash
curl -o /tmp/glitched.png \
  -F image=@~/workspace/vercel-apps/gigglebitch/assets/demo-tower.webp \
  -F preset=vhs_ghost -F seed=343 \
  http://127.0.0.1:8000/render
file /tmp/glitched.png   # PNG image data, 1920 x 1280
```

## test

```bash
./run_api.sh            # terminal 1 (uses data-local/ under the project)
.venv/bin/python test_api.py   # terminal 2 — start the server with GIGGLE_OWNERS=111111 for the global-library checks in test_library.py
.venv/bin/python test_library.py   # library + scoped presets + opt-in saving + three share modes + global scope, cleans up after itself
.venv/bin/python test_builder.py   # preset builder, starts its own server + stub harness on an isolated data dir
.venv/bin/python test_storage.py   # sqlite migration + deploy-survival simulation, isolated data dir
.venv/bin/python test_palettes.py  # custom palettes: store-backed system seed, no PALETTES mutation, share/precedence/builder turns, isolated data dir
.venv/bin/python test_cli.py       # cli as api client: --api-url / env, custom palette via api, --no-local-api, local-instance fallback, isolated data dir
.venv/bin/python test_api_effects.py   # api half of the effects checks (engine half in gigglebitch-core/test_effects.py): blur/edges/invert renders, cel-shading stack, isolated data dir
.venv/bin/python test_api_blends.py     # api half of the blend checks (engine half in gigglebitch-core/test_blends.py)
.venv/bin/python test_api_ascii_features.py  # api half of the ascii jitter + set-palette checks
```

verified 2026-12-04, all checks passed (see below for the exact run).
the script checks: health, 77 presets (69 file + 8 builtin),
29 effects, 20 blends, renders with `vhs_ghost`, `apostle_static`,
`wet_socks`, inline dsl, and a `.glitch` file upload; repeat render
byte-identical; different seed differs; bad dsl → 400 with errors;
unknown preset → 404; no pipeline → 400; save/list/render a user
preset, then removes the test preset again.

## discord bot

```bash
DISCORD_TOKEN=... GIGGLE_API_URL=http://127.0.0.1:8000 ./run_bot.sh
# or: put both in .env and run ./run_bot.sh
```

slash commands, in any server the bot is invited to:

```
/glitch image:<attachment> | image_id:<autocomplete> preset:<autocomplete> dsl:<text> seed:<int> id:<text> slug:<text> save:<bool>
/library add <image> [id] | list | show <id> | delete <id> | share <id> | unshare <id>
/preset save <name> <dsl> | list | delete <name> | share <name>
/dsl [query]
```

`/dsl` is the cheat sheet: with no query it sends `DSL-CHEAT-SHEET.md`
as a file attachment (read live from disk at command time, not a
hardcoded copy). with a query it answers from the live registry
(`GET /builder/primitives`, cached 60s) — one effect, blend, palette,
detector or keyword in full detail, e.g. `/dsl query:scanline`,
`/dsl query:overlay`, `/dsl query:wet_socks`, `/dsl query:layer`,
`/dsl query:blend`, `/dsl query:fade`, `/dsl query:mode`. `query:blend` / `query:fade` lists the
20 blends: the blends ARE the fade types — the blend name is the fade
type, the opacity after it is the fade amount, default `normal 1.0`.
`blend` is the preferred word, `fade` means the same thing.
`query:syntax` gives the dsl syntax; `query:blends` / `palettes` /
`detectors` list that category. a palette answer shows that palette's
exact characters, darkest to brightest, parsed out of the engine
(`gigglebitch/filters/ascii.py` `PALETTES`) — the same source the cheat
sheet's palette table comes from. an unknown name gets a short reply
with the closest names. in a `/preset build` thread, `help <name>`
does the same thing without spending a turn (`help` alone says how
to ask); the controls `save` / `show dsl` / `reset` / `done` still
take precedence. if the api is unreachable the bot says so — it
never answers from a stale invented copy.

exactly one of `preset` / `dsl`, exactly one of `image` /
`image_id`. preset autocompletes from `GET /presets` with the
caller's user/server ids, showing the winning layer per name;
`image_id` autocompletes from the caller's library plus the
server's. the bot downloads the attachment (or resolves the
library id), posts it to the api, and replies with the png plus
preset name, seed, layer count — and whether it was stored
(`saved as tower/vhs_ghost — reglitch it with /glitch
image_id:tower/vhs_ghost preset:…`) or ephemeral (`not saved to
your library — add id:, slug:, or save:true to keep it`).
`/glitch` stores nothing by default; `/library add` is the direct
way to put an image in your library without rendering it.
api errors come back as a plain follow-up message, not a crash.

config is env-only: `DISCORD_TOKEN`, `GIGGLE_API_URL`
(default `http://127.0.0.1:8000`), optional `DISCORD_GUILD_ID`
(sync commands to one guild instantly while testing — global sync
can take up to an hour), optional `GIGGLE_API_TOKEN`. the token is
never logged, never printed, never written to a file by the bot.
with no token set the bot exits 2 with a clean error.

the bot was verified to compile and to refuse to start without a
token. it was **not** verified live against discord — that needs a
real token and an invited bot, which are still missing (see below).

note: `cli.py`, `bot.py` (gigglebitch-bot repo) and `test_api.py` all use `httpx(..., trust_env=False)`.
localhost api calls must not go via any http proxy from the
environment — in this vm httpx chokes parsing the sandbox proxy
vars, and on any box a proxy would send local traffic out anyway.

## deploy notes — ec2, ubuntu 24.04 (draft, not deployed)

do not deploy from here. the box still needs to be launched, and
the discord token is still with oz (see "still missing").

1. launch ubuntu 24.04, t3.micro or better. the api + bot are light
   (a 1920x1280 render takes ~5s, mostly numpy); a 1gb box is fine,
   the same size as the cloudzy box already running bouncer +
   harness + tcpbot.
2. open inbound: 22 (ssh, your key only). the api binds
   `127.0.0.1:8000` only — it is **not** public. the discord bot
   talks to it over localhost. if the web frontend is to call it
   from browsers, put it behind a reverse proxy (caddy/nginx) with
   tls at e.g. `https://glitch.casuconsulto.click/api` and set
   `GIGGLE_API_TOKEN` so posts are not open to the internet.
3. on the box, as user `oz`:
   ```bash
   sudo apt-get update && sudo apt-get install -y python3-venv git
   git clone <repo> /home/oz/gigglebitch-api   # or scp/rsync this folder
   cd /home/oz/gigglebitch-api
   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
   cp .env.example .env && chmod 600 .env
   # edit .env: DISCORD_TOKEN=..., GIGGLE_API_TOKEN=<random long string>
   ```
4. install the units:
   ```bash
   sudo cp systemd/gigglebitch-api.service systemd/gigglebitch-discord.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now gigglebitch-api gigglebitch-discord
   sudo systemctl status gigglebitch-api gigglebitch-discord
   curl http://127.0.0.1:8000/health
   ```
5. the discord bot needs the app invited to a server first
   (developer portal → oauth2 → url generator → scopes `bot` +
   `applications.commands`, permissions send messages / attach files
   / embed links / read message history / use slash commands).
   set `DISCORD_GUILD_ID` in `.env` for instant command sync while
   testing, remove it later for global sync.

## preset builder — multi-turn, in a private discord thread (live 2026-12-05)

`/preset build [image | image_id]` opens a private thread and builds a preset
with you, turn by turn. every message in the thread is a turn: the
api calls the 343-harness (openai-compatible, via the ssh tunnel
`harness-tunnel.service` on the ec2 box — harness at
`http://127.0.0.1:18085`, localhost-only on cloudzy, never exposed),
validates the returned dsl against the real engine, and replies
with the updated dsl + a 1200px preview render. it edits the last
dsl instead of starting over. in-thread controls: `save <name>`
(saves the current dsl as one of your presets), `show dsl`,
`reset`, `done` (closes the session and archives the thread).
max 20 turns, sessions expire after 24h. previews are ephemeral
— nothing is stored unless you `save` it.

the preview source is an attached image, a library entry
(`image_id:`, your library first, then the server library —
iterations work as sources too, e.g. `tower/vhs_ghost`), or the
demo tower if neither is given. the session remembers the preview
source as an image_id, not a copied file, so turns keep rendering
that entry; if the entry is deleted mid-session, the next turn
fails cleanly naming the entry, with the previous dsl and turn count
kept — it never silently falls back to the demo tower.

inference: no model name is hardcoded. the api negotiates
`GET /v1/models` on every turn (cached 10 min) and takes the
cheapest available: $0 in + $0 out models first, in harness order
(max 3 attempts), then the cheapest paid models by input+output
cost (max 2 attempts, ~$0.00006 a turn at ~1000 tokens — a
fraction of a cent). the paid fallback exists because every $0
model is an openrouter model, and when openrouter goes into
cooldown the whole $0 tier 502s at once (seen live 2026-12-05:
all providers reporting exhausted / in cooldown, direct
completions failing for flint, gemini and llama alike, then
recovering later). a turn that returns invalid dsl gets one
repair attempt with the same model, then falls through to the
next candidate. if no candidate works, the turn fails with the
last error and the previous dsl is kept — the builder never renders
an invalid dsl. verified 2026-12-05:
`recursive/flint-latest:free` and `baidu/ernie-5.5-flash-preview:free`
both return valid dsl; `liquid/lfm-3-1.7b:free` returns invented
syntax and is unusable, which is why the fallback order matters.
validation is compile + a 128px dry-run render, because a dsl that
parses can still fail at render time (a jpeg byte offset that does
not exist at this size, a palette mode the engine rejects).

the model's knowledge is `primitives.json` — what each of the 21
effects is, what it does, and the options you can pass it, plus the
20 blends and the dsl syntax — generated from the engine and
cross-checked against the engine signatures by `test_builder.py`.
no training, no fine-tuning.

api: `GET /builder/primitives`, `GET /builder/models`,
`POST /builder/sessions` (multipart: user_id, guild_id?, thread_id?,
image_id? | image), `GET /builder/sessions/{id}`,
`GET /builder/sessions/by-thread/{thread_id}`,
`POST /builder/sessions/{id}/turn` (json: user_id, message),
`GET /builder/sessions/{id}/preview`,
`POST /builder/sessions/{id}/save|reset|close`.
sessions persist in `data/builder/sessions.json`; preview images
in `data/builder/images/` and `data/builder/previews/`. the backend
is shared and web-reusable — the web chat panel is the next
frontend on the same session api, not built yet.

config: `HARNESS_URL` (default `http://127.0.0.1:18085`, set in the
box `.env`). the harness has no auth token set; it is reachable
only via the tunnel, and the builder is the only caller.

## live status (2026-12-05)

api + bot are deployed on the ec2 box (54.204.96.124, ubuntu 24.04,
t3.micro, `gigglebitch-api` + `gigglebitch-discord` systemd units,
`/home/ubuntu/gigglebitch-api/`). the old "not deployed" notes above
are stale. the tunnel `harness-tunnel.service` runs on the same box.
`/health` answers ok, 77 presets, 29 effects.

## web frontend switch (done 2026-12-05)

gigglebitch at `~/workspace/vercel-apps/gigglebitch/index.html`
(live at glitch.casuconsulto.click) drives this api: preview/export
are `POST /render` calls, `GET /presets` / `GET /builder/primitives`
replace the embedded tables (the bundled presets stay as the
offline fallback), and the preset panel's text box is a DSL studio —
highlighting, registry-fed slot-aware autocomplete, arrow-key / `+` /
`-` nudging, live validation via `POST /dsl/validate`, docs for the
token under the caret, dirty badge. preset saving is still a
`.glitch` file download (the browser holds no api token); the
download stays as the permanent copy. the embed page at
`daily.casuconsulto.click/toys/gigglebitch-embed/` has NOT switched
yet — it still renders with the old js engine, and should switch
the same way. frontend tests: `node test-frontend-dsl.mjs` in the
frontend dir (parser round-trip, classifier, nudging, no DOM).

## still missing

- **ec2 box** — live since 2026-12-04 (54.204.96.124, see "live
  status" above). the launch notes above are stale.
- **discord token** — on the box's `.env` since 2026-12-04; the bot
  is logged in and connected to the gateway.
- **live discord test** — `/glitch` in a real server, end to end,
  and now `/preset build` in a real server too.
- **embed page switch** — `daily.casuconsulto.click/toys/gigglebitch-embed/`
  still runs the old js engine; switch it to the api like the main
  frontend.
- **all-the-things bot** — oz said 2026-12-04 he eventually wants
  the bot to do all the things. this build is deliberately just the
  gigglebitch slice: one api, one slash command, thin client.
  kinesys and the other site tools are separate api jobs on the
  same pattern, not folded in here.
