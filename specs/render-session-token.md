# render session token — abandon and restart per session

## tl;dr

the web ide sends a stable per-tab session token with each render
(`X-Giggle-Session` on the api request). the sidecar tracks the token
of the render in flight and the one queued behind it. when a new
render arrives from the same token, the old one is abandoned — the
in-flight render aborts between layers, the queued one is dropped
without ever starting — and the new one takes its place. latest wins
per session; anything else queues as today. no token means today's
behaviour. the discord bot sends no token and is unaffected. there is
no server-side debounce and no similarity check — both were discussed
and rejected (oz, Dec 5, 2026 18:35 CST). client-side debouncing
(250ms trailing, 600ms max wait, landed Dec 5, 2026) stays; this spec
is the server-side half of the same problem.

status: design only, for oz to accept and queue. no code has been
written against this spec.

## the problem, as measured

the frontend already cancels stale renders client-side: a newer
render aborts the one it supersedes (`AbortController` per render,
landed Dec 5, 2026) and the stale stream's reader is dropped. but
that cancellation does not reach the engine. the sidecar keeps
rendering the orphaned result to completion on its single worker
thread, so while oz drags a slider, dead renders queue up ahead of
the live one.

the shape of the waste, measured Dec 5, 2026: a valid ascii preview
at 800px takes ~0.31s server-side to first frame; an out-of-range
value made every drag step cost ~1.5s (stream 400 + buffered fallback
400) with no image update. the range bug that caused that specific
case is fixed (registry wins for ranges, landed Dec 5, 2026), but the
underlying waste stands: any cancelled stream still costs a full
render on the worker.

## current behaviour, grounded

- `rust/gigglebitch-core/src/bin/gigglebitch-renderer.rs`: one
  worker thread, renders serialized. `mpsc::sync_channel::<Job>(1)`
  — depth 1: one render in flight, one queued. `Job::Render` and
  `Job::Preview` carry image / width / height / steps / seed plus
  reply channels, and no session field today. the worker loop
  (`while let Ok(job) = jobs_rx.recv()`) runs `render_pixels` /
  `render_pixels_with_preview` to completion. the request threads
  wait on the reply with a 60s deadline; a failed send just drops
  the result (the comment already anticipates the request thread
  having timed out and gone away).
- `rust/gigglebitch-core/src/pipeline.rs`: `render_pixels_with_preview`
  takes an optional observation-only hook, called after each fx op and
  each block-exit op. the preview hangs its downscale + JPEG encode
  off this hook. the hook is the natural place for a cancellation
  check: it already runs once per layer.
- `gigglebitch/_rust.py`: `render_sidecar` (line 255) posts multipart
  to `/render?stream=1` via httpx with `SIDECAR_TIMEOUT_S`;
  `render_sidecar_preview` (line 411) posts to `/preview`. neither
  sends any session header today. fallback chain:
  `SidecarUnavailable` → in-process rust → python; a timeout raises
  `ValueError` and does not fall back.
- `server.py`: `render` (line 1454) and `preview_stream` (line 1677)
  both call `validate_dsl` first (compile + 128px dry-run render),
  then the sidecar functions. the dry run is not part of this spec:
  it is tiny, fast, and it produces the warnings and the clean
  "dsl compiles but does not render" error.
- `~/workspace/vercel-apps/gigglebitch/index.html`:
  `renderStreamed(fd, token, signal)` (line 1731) fetches
  `/preview/stream` with an `AbortSignal`; `renderNow` (line 1788)
  fetches `/render` as the buffered fallback. the `token` parameter
  there is the render token (stale-render token), not the session
  token — the two must not be confused. `builderWebUserId()` (line
  3604) mints a stable 18-digit numeric id in localStorage, reused
  for builder sessions; the session token is a different id (see
  §1), not that one.
- the sidecar `/health` reports `renders_completed` / `renders_failed`
  and `previews_completed` / `previews_failed`. verified live Dec 5,
  2026: 637 renders completed, 0 failed; 320 previews completed,
  0 failed.

## 1. the token

- the web ide mints one session token per tab, on page load, kept in
  `sessionStorage` (not `localStorage`): two tabs of the same ide are
  independent rendering sessions, and one tab's renders must not
  cancel the other's. format: 18 random digits, same shape as
  `builderWebUserId()` (leading digit non-zero), so it reads as the
  same kind of id and needs no new validation logic. a fresh tab load
  mints a fresh token; a reload is a new session, which is correct —
  nothing survives a reload that needs cancelling.
- the token travels as the `X-Giggle-Session` header on the api
  request, on both `/preview/stream` and `/render`. the api passes
  it to the sidecar as the same header on the sidecar request.
- the token is identity, not a credential. it is never
  authenticated, never checked against any list, and never logged
  with the render. same standing as the builder `user_id`: an
  ownership key, not a secret. a request with no token behaves
  exactly as today.
- the discord bot sends no token, so its renders are never cancelled
  by this mechanism and never cancel anyone else's. the bot's
  renders are discrete commands, not a drag stream — there is no
  rapid-resubmission pattern there to fix.

## 2. sidecar semantics

- `Job::Render` and `Job::Preview` gain a `session: Option<String>`
  field and a shared cancellation flag (`Arc<AtomicBool>`, one per
  job, set at enqueue time).
- the sidecar tracks the token of the job in flight and the token of
  the job queued behind it (the queue is depth 1, so there is at
  most one of each).
- when a new job arrives:
  - same token as the in-flight job → set the in-flight job's flag.
    the pipeline checks the flag at each hook point (after each fx
    op and each block exit) and aborts, returning a `Cancelled`
    result. the worker drops the result, does not count it as
    completed or failed, and takes the next job.
  - same token as the queued job → drop the queued job without
    starting it, enqueue the new one in its place.
  - different token, or no token → today's behaviour: the new job
    queues behind the in-flight one.
  - a session can only ever cancel its own renders. it cannot cancel
    another session's, and an untokened job cancels nothing and is
    cancelled by nothing.
- the queue stays depth 1. worst case for a new render is one
  in-flight render from another session plus one queued — bounded,
  and unchanged from today.
- counters: `/health` gains `renders_cancelled` and
  `previews_cancelled`, so the behaviour is observable. a cancelled
  render counts as cancelled, never as failed and never as a timeout.
  the 60s render timeout is untouched.

## 3. the known limit

a single slow layer still runs to completion. the check only bites
between layers, so a `voronoi_shatter` that takes seconds on its own
cannot be interrupted mid-layer. this is the same granularity the
preview hook already has, and it is the right granularity: nothing
in the pipeline is re-entrant mid-effect, and the per-layer check is
where the engine already yields. a render made of many fast layers
cancels promptly; a render dominated by one slow layer does not.

## 4. what the abandoned render's client sees

nothing new, by design. when the frontend starts render B, it
already aborts render A's fetch (`AbortController`, item 7) and
moves its render token on — so by the time the server cancels A,
the frontend has already abandoned it. the server ending A's stream
early (no final part) is therefore never observed by the frontend:
A's `renderNow` call is already gone. the invariant the
implementation must hold: the buffered `/render` fallback runs only
for the current render token, never for a stale one. the existing
client logic already guarantees that; this spec adds no new client
handling for the abandoned case.

the one race to respect: the frontend aborts A's fetch at the moment
B starts, and the server receives B and cancels A. either order
leaves the same end state — A is dropped on both sides, B renders.
if the api handler for A is torn down by client disconnect before
the sidecar answers, that is already handled: a failed send just
drops the result.

## 5. what this spec does not do

- no server-side debounce. discussed and rejected (oz, Dec 5, 2026
  18:35 CST): delaying every render to see if another comes fights
  the realtime feel, and it double-delays on top of the client
  debounce. coalescing belongs on the client, where the user's
  intent is visible; the server's job is only to kill stale work
  fast once the new request arrives.
- no similarity check. discussed and rejected (oz, Dec 5, 2026
  18:35 CST): similarity is fuzzy — edit distance on the dsl text,
  same effect with a different value, same preset — and it does not
  matter. any new request from the same session supersedes the old
  one whether it is similar or not. latest-wins per session covers
  every case.
- no auth, no rate limiting, no per-session quotas. the token is not
  a credential and this spec does not make it one. if abuse ever
  becomes a question, that is a separate spec.
- no cancellation in the fallback paths. in-process rust and python
  renders ignore the token and run to completion, as today. the
  sidecar is the live default and the only path with a queue worth
  cancelling.
- no change to the dry-run validation. it runs before the real
  render on every `/render` and `/preview/stream` call, it is tiny,
  and it is what produces the warnings and the clean validation
  error. cancelling it would save nothing measurable.
- no discord changes. the bot sends no token.

## 6. implementation steps

1. sidecar (`rust/gigglebitch-core/src/bin/gigglebitch-renderer.rs`):
   `Job` gains `session` + the cancellation flag; the worker tracks
   the in-flight and queued tokens; same-token arrival abandons as
   in §2; `/health` gains the two cancelled counters.
2. pipeline (`rust/gigglebitch-core/src/pipeline.rs`):
   `render_pixels` / `render_pixels_with_preview` take an optional
   cancellation flag, checked at each hook point, returning a
   `Cancelled` result. the hook itself stays observation-only.
3. api (`gigglebitch/_rust.py`, `server.py`): `render` and
   `preview_stream` read `X-Giggle-Session` and pass it to
   `render_sidecar` / `render_sidecar_preview`, which send it as a
   header on the sidecar request. a stream that ends early because
   its render was superseded is not an error and must not trigger
   the buffered fallback for a stale token (see §4).
4. frontend (`~/workspace/vercel-apps/gigglebitch/index.html`):
   mint the per-tab token in `sessionStorage` on load; send it as
   `X-Giggle-Session` on the `/preview/stream` and `/render`
   fetches in `renderStreamed` / `renderNow`. no other frontend
   change: the render token, abort, debounce and pill logic already
   handle the display side.
5. tests: sidecar tests — two same-token renders, first cancelled,
   second completes; different tokens queue in order; no token
   behaves as today; counters increment. api tests — the header
   passes through; an abandoned stream is not a fallback trigger.
   frontend harness — the token is sent on both fetches, and a
   reload mints a fresh one.
6. deploy + verify live: sidecar binary + api restart on the box
   (no open builder sessions first, as always), frontend deploy via
   the real vercel cli, browser check: drag a slider fast and watch
   the sidecar's cancelled counter climb while the preview tracks
   the latest value.

## open questions for oz — decided Dec 5, 2026 18:48 CST

1. per-tab token (this spec, §1) vs reusing the per-browser builder
   id. decided: per-tab.
2. should the token also be sent on `/render` for the ide export,
   or preview-only? decided: both.
3. should the queued-job replacement (§2) apply to `/render` jobs
   as well as `/preview` jobs? decided: both.
4. should a cancelled render be visible anywhere besides the
   `/health` counters — e.g. a line in the ide readout? decided:
   probably not.
5. anything to do about the single-slow-layer limit (§3) — e.g. a
   finer-grained check inside `voronoi_shatter` — or is
   between-layers good enough? decided: fine as is for now;
   evaluate later if a slow layer is observed blocking cancellation
   in practice.
