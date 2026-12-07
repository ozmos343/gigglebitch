# threaded renderer — concurrent renders in the sidecar

oz asked for this spec Dec 6, 2026 05:02 CST ("write the spec then
park it"). design only — no code has been written against it, and
nothing gets built from it until oz says so. it **extends**
`render-session-token.md` (built and deployed Dec 5, 2026): the
cancellation semantics there were designed for one worker, and this
spec reworks them for N workers. the single-worker model itself is
not replaced wholesale — the queue, the job shape, the timeout, and
the counters all survive, with the worker count as the one new
dimension.

every claim about the current system is grounded in the code it cites (file
paths, actual behaviour, no invented params). every decision that goes
beyond what oz settled is marked **DECISION** — argue with those. oz
answered the open questions on Dec 6, 2026 ~16:03 CST; they are recorded as
decided in §0 and §13, and no open questions remain.

## tl;dr

today the rust sidecar runs renders through **one worker thread**:
one render in flight, one queued, everything else waits
(`rust/gigglebitch-core/src/bin/gigglebitch-renderer.rs`, header
docstring: "one worker thread, renders serialized (a 1 vCPU box;
sequential keeps the peak bounded to one render at a time)"). that
was the right call for the box it was designed for. the box has
since grown to 2 vCPUs, and the single worker is now the bottleneck:
one long render blocks every other render behind it, and the
20-layer cap (`MAX_LAYERS = 20`) is doing duty as a crude throttle
on how long any one render can hold that worker.

this spec makes the sidecar run **N worker threads**, N derived from the
machine (cores and memory) and configurable, never hardcoded, with a floor
of 2: one render worker and one preview worker, the rest render workers. on
this box N = 2 — one render worker, one preview worker. each lane has its
own bounded queue and rejects the rest with a 503 instead of letting them
wait out their clock in line. the per-session cancellation rules survive
unchanged in spirit — latest wins per session, a session has at most one
live job and one queued job per lane — but they now range over N in-flight
jobs instead of one. the 60s timeout splits into a 20s queue-wait deadline
and a 40s render deadline (§5), and it gains a second job: when a request
times out, the sidecar now also abandons the orphaned render instead of
letting it run to completion, which is what makes dropping the layer cap
safe. the layer cap is gone (§7, decided Dec 6, 2026): the timeout plus a
memory admission check are the real bounds. the dry run leaves the render
path (§10): /render, /preview/stream, and the builder preview compile and
render directly, and the dry run stays only where 'does it actually render'
is the question being asked.

## the worked example — two tabs and the bot

oz has the IDE open in two tabs, dragging a slider in one, and the
discord bot is mid-render on a `/glitch` command. a 20-layer
kitchen-sink render is also running from a third session.

today (one worker): the kitchen-sink render holds the worker for
~21s. the bot's render queues behind it. the slider tab's previews
queue behind the bot's. the slider feels dead for the whole ~21s
plus the bot's render, even though the box has a second vCPU doing
nothing. the session-token rules do their job — each tab's own
stale renders get cancelled — but they cannot help across sessions:
a session can only cancel its own work, never anyone else's.

with this spec (one render worker, one preview worker): the kitchen-sink
render takes the render worker. the bot's render queues in the render lane —
one slot — and starts when kitchen-sink finishes. the slider tab's preview
takes the preview worker and runs concurrently with kitchen-sink, so the
slider stays live the whole time. when oz drags the slider again, the new
preview from the same session cancels the queued one (dropped without
starting, counted `previews_cancelled`) and takes its place; the in-flight
preview, if it belongs to the same session, is flagged and aborts at the
next layer boundary. a render never waits on a preview and a preview never
waits on a render. on this box renders still serialize — one render worker —
so the threading gain here is entirely that previews are never blocked by
renders; on a bigger box the extra workers go to the render lane and renders
run concurrently too.

## 0. settled decisions (oz, Dec 6, 2026 — do not re-decide)

- the 20-layer cap is an arbitrary round number, and arbitrary
  limits imposed for nothing other than vibes are out. a bound has
  to come from a real resource (Dec 6, 2026 04:59 CST).
- the real bound on a render is time and renderer occupancy, not
  memory. the pipeline streams through one accumulator frame
  (~29 MB f32 at 1920x1280) plus at most two history frames, so
  memory is fixed per image, not per layer (Dec 6, 2026 04:59 CST).
- threading is the fix for the occupancy problem: "so what i'm
  hearing is we need to make this threaded" (Dec 6, 2026 05:00
  CST).
- spec first, park it, back to the community design doc. nothing
  gets built from this spec until oz says so (Dec 6, 2026 05:02
  CST).

- the layer cap is dropped (§7, option A). the timeout plus the memory
  admission check are the real bounds (Dec 6, 2026 ~16:03 CST).

- worker count is auto-derived at startup, with the env override (§2) (Dec
  6, 2026 ~16:03 CST).

- queue depth = workers, per lane (§3) (Dec 6, 2026 ~16:03 CST).

- on a 503 the IDE retries automatically on Retry-After and shows a visible
  retrying state while it does (§10). this is the reading of oz's 'both?';
  correct it if it is wrong (Dec 6, 2026 ~16:03 CST).

- previews get a reserved slot (§8): always a minimum of two workers — 1
  render worker and 1 preview worker — and ideally more than 1 render worker
  (Dec 6, 2026 ~16:03 CST).

- the timeout splits into a queue-wait deadline and a render deadline (§5),
  20s + 40s (Dec 6, 2026 ~16:03 CST).

- `renders_timed_out` is split out of `failed` in /health (§9) (Dec 6, 2026
  ~16:03 CST).

- the dry run leaves the render path (§10). it stays in /dsl/validate,
  preset save, and builder turn acceptance (Dec 6, 2026 ~16:03 CST).

## 1. the machine as it stands

grounded, Dec 6, 2026. read this before arguing with the rest.

- **the box:** 2 vCPUs (Intel Xeon Platinum 8259CL @ 2.50 GHz),
  909 MB total RAM, ~170 MB free at the time of checking. the API
  runs at ~150–200 MB at rest, the discord bot ~100 MB
  (`systemd/gigglebitch-renderer.service` comment). there is not
  much headroom, and every number in this spec is derived from
  that.
- **the sidecar** (`rust/gigglebitch-core/src/bin/gigglebitch-renderer.rs`,
  binds 127.0.0.1:18081, `GIGGLE_RENDERER_PORT` overrides): one
  worker thread spawned in `main`, renders serialized. request
  threads are already one-per-request (`std::thread::spawn` per
  incoming request), so `/health` stays responsive mid-render —
  only the render work is serialized. there is no rayon and no
  data parallelism anywhere in the core: threading here means
  concurrent renders, not a faster single render. each render is
  single-threaded through its own layers.
- **the queue** (`JobQueue`, same file): depth 1 — one job in
  flight, one queued — implemented as a mutex + two condvars
  (`has_job`, `slot_free`), not a channel, so the enqueue side can
  see both jobs' session tokens. a request thread whose job cannot
  take the slot blocks on `slot_free`, which is the backpressure
  today: an unbounded wait, bounded only by the 60s clocks in §5.
- **the job** (`Job::Render` / `Job::Preview`): image bytes,
  width, height, steps, seed, an optional `session` token, a
  per-job `cancel: Arc<AtomicBool>`, and a reply channel (one-shot
  for renders, framed multipart chunks for previews). previews
  and renders go through the same queue and the same worker — a
  preview never runs concurrently with another render today.
- **cancellation** (spec: `render-session-token.md` §2, built):
  same token as the in-flight job → set its flag; the pipeline
  checks the flag at each hook point (after each fx op and each
  sub exit, `rust/gigglebitch-core/src/pipeline.rs:153-156,
  205-206`) and aborts with `Err(RENDER_CANCELLED)`. same token
  as the queued job → drop the queued job without starting it,
  enqueue the new one in its place. different token, or no token
  → queue behind. a session can only cancel its own renders; an
  untokened job cancels nothing and is cancelled by nothing.
  the known limit (§3 of that spec) stands: a single slow layer
  runs to completion, because the check only bites between
  layers.
- **the timeouts, all 60s, all measured from enqueue:**
  `RENDER_TIMEOUT: Duration = 60s` in the sidecar
  (renderer.rs:126); the sidecar request thread waits on the
  reply with `rx.recv_timeout(RENDER_TIMEOUT)`; the preview
  `ChannelReader` gets a deadline of `now + RENDER_TIMEOUT` at
  enqueue; the API wraps the whole render call in
  `asyncio.wait_for(..., timeout=RENDER_TIMEOUT_S)` with
  `RENDER_TIMEOUT_S = 60` (`server.py:126`, enforced at
  `server.py:1695` for `/render` and `server.py:1910` for
  `/preview/stream`, answering 504 "render timed out"); the
  sidecar client allows 65s (`SIDECAR_TIMEOUT_S = 65.0`,
  `gigglebitch/_rust.py:52`) so the API's 60s always fires first.
  a render past 60s gets a 504 and the worker finishes the
  orphaned render in the background — the header docstring is
  explicit that this is by design, and that the orphan's work is
  bounded by the API's caps (4096px, 20 layers). §5 of this spec
  is about that sentence.
- **the layer cap:** `MAX_LAYERS = 20` in `server.py:125` and
  `gigglebitch/dsl.py:96`, enforced after sub/alias expansion
  (`server.py:336-337`, `gigglebitch/dsl.py:896-898`), mirrored
  in the sidecar as `MAX_STEPS = 20` (renderer.rs:128, enforced
  in `parse_render`: "at most 20 steps"), and advertised by
  `GET /effects` as `max_layers` (`server.py:737`). the sub
  nesting depth is separately capped at 3 (`MAX_PRESET_DEPTH`,
  `gigglebitch/dsl.py:97`).
- **the memory budget:** the renderer unit sets
  `MemoryMax=512M` (`systemd/gigglebitch-renderer.service`), with
  a comment budgeting one render at 60–160 MB (two f32 frames +
  scratch + one history snapshot) and 512 MB as ~3x that peak, so
  a pathological render dies alone instead of OOMing the box.
  the API caps images at 4096x4096 (`MAX_DIMENSION`, `server.py`)
  and 10 MB upload (`MAX_IMAGE_BYTES`).
- **the counters** (`Counters` in the sidecar, merged into the
  API's `/health` at `server.py:586-617`): `renders_completed`,
  `renders_failed`, `renders_cancelled`, `previews_completed`,
  `previews_failed`, `previews_cancelled`. timeouts count as
  failed (the request thread increments `failed` on
  `RecvTimeoutError::Timeout`); a cancelled render counts as
  cancelled, never failed, never a timeout. an orphaned render
  that finishes after its request timed out counts as failed
  (the request thread already counted it) and never as
  completed — `completed` is incremented by the request thread
  on a successful reply, and a failed send just drops the
  result.
- **the dispatch** (`gigglebitch/_rust.py::run_pipeline`, line
  545): sidecar when `GIGGLE_RENDERER_URL` is set, falling back
  to the in-process rust extension and then the python engine on
  fast failures (`SidecarUnavailable`). a timeout raises
  `ValueError` and does **not** fall back; a 499 raises
  `SidecarCancelled` and does **not** fall back. any other
  non-200 status raises `SidecarUnavailable` — which **does**
  fall back. that last line matters for §3: a queue-full
  rejection must not be a status the client treats as "try
  in-process".
- **the dry run:** `validate_dsl` (`server.py:317`) compiles the DSL and
  then dry-runs the pipeline on a 128x128 image through the same
  `run_pipeline` dispatch (`server.py:353-356`). every `/render`,
  `/preview/stream`, and `/dsl/validate` call pays for one 128px render
  through the sidecar queue before the real render starts. at 128px that
  render is ~0.2 MB of frame and milliseconds of work — negligible in cost,
  but it still takes a queue slot and a round trip through the sidecar
  dispatch. §10 removes it from the render path and moves the dry run that
  remains onto the in-process engine.

## 2. worker count — derived, never hardcoded

**DECISION (oz, Dec 6, 2026 ~16:03 CST): workers = max(2, min(available
parallelism, floor(memory budget / typical peak per render))), with an
explicit env override. the floor of 2 is the lane minimum (§8): one render
worker and one preview worker. on this box that gives 2 — one render worker,
one preview worker.**

- the cpu bound: each render is single-threaded (no rayon, §1),
  so one worker saturates one core. more workers than cores buys
  nothing but context switches. rust's
  `std::thread::available_parallelism` gives the core count at
  startup: 2 here.
- the memory bound: the budget is the sidecar's `MemoryMax`
  (512 MB, §1), and the typical peak per render is 160 MB — the
  top of the range the unit file already budgets (two f32 frames
  + scratch + one history snapshot). floor(512 / 160) = 3.
- max(2, min(2, 3)) = **2 workers on this box: 1 render + 1 preview.** the
  memory bound does not bind here; the cpu bound does. that is the honest
  statement, and it has a consequence worth stating plainly: on this box the
  render lane is a single worker, so renders still serialize — the threading
  gain here is that previews are never blocked by renders, not that renders
  run concurrently. an explicit override to 3 workers (1 preview + 2 render)
  would restore render concurrency at the cost of oversubscribing the 2
  cores; the override exists for exactly that kind of call.
- **DECISION: the derivation runs at startup, and the result is
  overridable.** new env vars, following the existing `GIGGLE_RENDERER_PORT`
  pattern (PROPOSED): `GIGGLE_RENDERER_WORKERS` (explicit count, wins over
  the derivation, clamped to a minimum of 2 — the floor wins over an
  override below 2, because a single worker with a lane split is the old
  serialized model with extra steps), `GIGGLE_RENDERER_MEMORY_BUDGET_MB`
  (default 512, matching the unit's `MemoryMax` — the two must be kept in
  step when either changes, and the unit comment should say so). the startup
  log line prints the derived count and which bound decided it, so a future
  operator can see the reasoning instead of guessing.
- on a bigger box the same binary scales without a code change: 8 vCPUs and
  an 8 GB box with `MemoryMax=4G` gives max(2, min(8, floor(4096 / 160) =
  25)) = 8 workers: 1 preview + 7 render. the extra workers go to the render
  lane; the preview lane stays at 1. the memory admission check in §6 is
  what keeps a big box safe when individual jobs are large, not a smaller
  worker count.
- what threading does **not** do: it does not make any single render faster
  (each render is still serial through its layers), it does not raise total
  throughput past the core count, and it does not remove the need for a
  per-render bound (§5, §7). it removes the head-of-line blocking between
  lanes: one session's long render no longer stalls any session's preview,
  and on a box with more than one render worker it no longer stalls other
  sessions' renders either.

## 3. the queue — depth, backpressure, rejection

today the queue is depth 1 and a request thread that cannot take
the slot blocks indefinitely (bounded only by its 60s clock).
with N workers that shape has to change in two ways: the queue
holds more than one waiting job, and a full queue answers
instead of waiting.

**DECISION (oz, Dec 6, 2026 ~16:03 CST): queue depth = workers, per lane,
FIFO, reject with 503 + `Retry-After` when full. the render lane's depth is
its worker count (1 on this box), the preview lane's depth is 1. the depth
is configurable via `GIGGLE_RENDERER_QUEUE_DEPTH` (per lane).**

- why depth = workers: the queue exists to absorb bursts — two tabs dragging
  sliders, the bot firing at the same moment — not to warehouse work. a job
  at the back of a deeper queue spends most of its queue-wait deadline
  waiting (§5), so depth beyond workers mostly manufactures wait-deadline
  rejections. with depth = workers per lane, the total jobs in the system is
  2 × workers (4 on this box: 1 in flight + 1 queued per lane): enough that
  a burst lands, small enough that the last queued job still has a real
  chance of starting inside its wait deadline.
- FIFO, with the per-session replacement from §4 as the only reordering: a
  new job from a session drops that session's queued job and takes its
  place. one session can therefore never fill the queue with its own jobs —
  at most one queued job per session per lane, same as today. many different
  sessions can still fill it, and that is what the 503 is for.
- **PROPOSED: the rejection.** when the queue is full and the
  arriving job belongs to no session already queued, the sidecar
  answers `503 {"error": "renderer busy"}` with a `Retry-After:
  2` header (2s: long enough for a worker to free on a typical
  render, short enough that the IDE's retry is not a visible
  stall). the job is never enqueued, never rendered, never
  counted as failed — it is counted as rejected (§9).
- the API side (§10) must treat that 503 as "busy, do not fall back":
  `render_sidecar` gains an explicit branch for it, in the same pattern as
  the existing 499 and 504 branches. falling back to the in-process engine
  would move the work to the API process on the same 2-vCPU box — the same
  contention, plus an unqueued render path with no backpressure of its own —
  which is the queue's backpressure defeated by the client. there is no
  dry-run exception: the render paths no longer dry-run (§10), and the dry
  runs that remain (in /dsl/validate, preset save, builder turn acceptance)
  run in-process, so they never see a 503.
- the backpressure the request thread feels today — blocking on
  `slot_free` — stays, but only up to the queue depth: once the
  queue is full the enqueue returns immediately with the
  rejection instead of waiting. no request thread ever waits
  unboundedly for a slot.

## 4. cancellation with N workers — the session-token rules, reworked

the session-token spec's rules survive. what changes is that
"the in-flight job" becomes "the in-flight jobs", one per
worker, and the queue holds a list instead of a single slot.

- the queue tracks, per lane, the (session, cancel flag) of the job each
  worker in that lane is running, plus the ordered list of queued jobs in
  that lane with their sessions. the `Job` shape is unchanged
  (the per-job `cancel: Arc<AtomicBool>` already exists), and
  the pipeline's hook-point check is unchanged
  (`pipeline.rs:153-156, 205-206`).
- when a new job arrives from session S:
  - **same token as any in-flight job** → set that job's flag.
    there can be more than one if a previous arrival is still
    aborting (see the race below) — set all of them. the
    pipeline aborts each at its next hook point, exactly as
    today.
  - **same token as any queued job** → drop every queued job
    with that token without starting it (counted cancelled at
    the drop site, as today), and enqueue the new one.
  - **different token, or no token** → enqueue behind, FIFO.
  - an untokened job cancels nothing and is cancelled by
    nothing — unchanged.
- the invariant this preserves, stated exactly: **a session has at most one unflagged job in flight and at most one queued job per lane.** 'latest wins per session' means the same thing it meant with one worker; it just now ranges over N workers, and the lanes (§8) mean a session can hold one unflagged job in flight per lane — one render and one preview at once. the
  frontend's behaviour is unchanged — it already aborts the old
  fetch and moves its render token on — and the 499 answer for
  a superseded buffered render is unchanged.

- **DECISION: across lanes, a render supersedes a preview, not the
  reverse.** a new render from session S cancels S's queued or in-flight
  preview (the deliberate action supersedes the ambient one — the preview is
  stale the moment the user asks for a final render), but a new preview from
  S does not cancel S's in-flight render (the deliberate action is not
  superseded by an ambient preview). the two can therefore run concurrently
  on their own workers, and the session rules within each lane are
  unchanged. the tradeoff: a slider drag after hitting render leaves the
  render running, so the user sees the final image of the older DSL — which
  is what they asked for.
- the race to respect: job 1 from session S is in flight on
  worker 1; job 2 from S arrives, flags job 1, queues. worker 2
  frees and takes job 2 before job 1 has reached its next hook
  point — so for up to one layer's time, S has two jobs in
  flight, one of them flagged. that is fine and bounded: the
  flagged one aborts at the next hook point, and the window is
  one layer, not one render. the invariant is about unflagged
  jobs; a flagged job is already dead, it just has not stopped
  moving yet.
- the counters keep their meaning: a job dropped from the queue
  counts cancelled at the drop site; a job that aborts
  in-flight counts cancelled at the worker; neither ever counts
  as failed or as a timeout. §9 adds the queue-visibility
  counters.
- the single-slow-layer limit is unchanged (session-token spec
  §3): the check still only bites between layers, so a render
  dominated by one slow layer still does not cancel promptly.
  threading does not fix that, and this spec does not try to.

## 5. the timeout — the split clock, and the orphan fix

**DECISION (oz, Dec 6, 2026 ~16:03 CST): the 60s timeout splits into two
sequential deadlines — a queue-wait deadline and a render deadline — that
add to the 60s total. the split is the spec's pick (configurable, see
below): 20s of queue wait, 40s of render.**

- **the two deadlines.** the queue-wait deadline (20s) is how long a job may
  wait in the queue before a worker picks it up. the render deadline (40s)
  is how long it may run once a worker has it. they are sequential, not
  overlapping: a job that waits the full 20s and then renders the full 40s
  finishes at 60s from enqueue. the outer clocks are unchanged — the API's
  `wait_for` stays 60s, the sidecar request thread's `recv_timeout` stays
  60s from enqueue, the preview `ChannelReader` deadline stays 60s — so the
  outer bound never fires before the inner ones in the normal case. the
  sidecar has to know when each job started rendering, which the queue
  already knows (it hands the job to the worker). PROPOSED env vars:
  `GIGGLE_RENDERER_QUEUE_WAIT_S` (default 20), `GIGGLE_RENDERER_RENDER_S`
  (default 40).

- **when the queue-wait deadline fires:** the job is dropped from the queue
  without starting it. the drop site answers the request thread's reply
  channel with the rejection, so the caller gets a 503 with `Retry-After`
  immediately, not a 504 at 60s — a job that never rendered is a rejection,
  not a failure, and it counts as `queue_rejected` (§9), never as failed.
  the IDE retries it (decision 4, §10).

- **when the render deadline fires:** the cancel flag of the job is set and
  the worker aborts at the next hook point — the orphan fix, below. the
  caller gets a 504 'render timed out', and the job counts as
  `renders_timed_out` (§9), split out of `failed` by decision 7.

- **the honest cost of the split.** a render needing 40–60s of actual
  rendering time now fails where it would have succeeded under the single
  60s clock: the effective per-render budget is 40s, not 60s. that is the
  price of giving the queue a 20s wait budget inside a 60s total. the 20/40
  split is the spec's pick, not oz's — if he wants the full 60s render
  budget, the alternative is a longer total (e.g. 30s wait + 60s render =
  90s end-to-end, with the API's `wait_for` raised to match) or a different
  split. the values are configurable, so the split can be re-tuned from
  measurement without a code change.

- **DECISION: a timeout now also abandons the orphaned render.** today the
  sidecar finishes a timed-out render in the background, and the header
  docstring justifies it by saying the orphan's work is bounded by the API's
  caps (4096px, 20 layers). that justification breaks the moment the layer
  cap goes (§7): a 1,000-layer DSL that times out would keep its worker busy
  for the full 1,000 layers, and on a 2-worker box that is half the renderer
  dead for minutes. the fix uses the mechanism that already exists: when a
  render deadline fires (or the preview `ChannelReader` deadline passes),
  the request thread sets the cancel flag of the job it was waiting on — the
  queue's in-flight record already holds that flag — and the worker aborts
  at the next hook point. the orphan then counts as timed out (the request
  thread already counted it on timeout), never as completed, and the worker
  is free within one layer. the same applies to a superseded job's flag,
  which is the same flag — timeout cancellation and session cancellation
  converge on one mechanism, which is the point: there is one way for a
  render to be abandoned, and two triggers for it.

- the API side of the timeout is unchanged: `wait_for` fires, the caller
  gets a 504, and the orphaned `asyncio.to_thread` call runs out its own
  clock harmlessly (the httpx client gives up at 65s). no API change is
  needed for the orphan fix — the sidecar does it.

## 6. the memory budget — per-render peak and admission

threading multiplies the memory peak by the worker count, so the
memory bound that the single-worker design got for free now
needs to be explicit. the numbers below are computed from the
engine's own structures, not estimated from vibes.

- one frame is `w*h*3` f32s (`rust/gigglebitch-core/src/frame.rs:10-15`),
  i.e. `w*h*12` bytes: 28.1 MiB at 1920x1280, 192 MiB at
  4096x4096, 0.19 MiB at 128x128. one u8 RGB copy is `w*h*3`
  bytes: 7.0 MiB at 1920x1280, 48 MiB at 4096x4096.
- a render's structural peak, from
  `render_pixels_with_preview` (`pipeline.rs:111-118`): two
  frames ping-pong (`cur` + `alt`), one optional history frame
  (only when a step reads history — only `feedback` does), one
  snapshot frame per open sub (nesting depth ≤ 3,
  `MAX_PRESET_DEPTH`), plus `Scratch` (one frame + f32/u8/u32/
  bool planes, grown to demand, so its exact size depends on
  which effects run), plus the job's input u8 bytes and the
  output u8 bytes. appendix A tabulates it.
- typical 1920x1280 render (no subs, no feedback): ~80–100 MB —
  inside the 60–160 MB the unit file budgets. worst case at the
  same size (feedback + depth-3 nested subs): ~190–220 MB. a
  single 4096x4096 render: ~480–550 MB, at or over the 512M
  `MemoryMax` on its own — that is the existing behaviour (the
  unit comment accepts that a pathological render dies alone),
  and threading must not make it worse.
- **DECISION: admission at enqueue, from the structural
  estimate.** for each arriving job the sidecar computes an
  estimated peak from what `parse_render` already knows —
  width, height, step count, and the sub nesting depth (count
  the `enter` ops) plus whether any step needs history — using
  the frame formula above and a fixed scratch allowance. two
  cases:
  - the estimate exceeds the whole budget (512 MB): reject
    immediately with 400 ("render too large for this renderer").
    it could never run, so queueing it would only manufacture a
    timeout. this is a real resource bound (the box's memory),
    not an arbitrary cap — and it bites only on renders that
    would have died on `MemoryMax` anyway.
  - the estimate fits the budget but not right now (the other
    workers' running jobs already hold the memory): queue it.
    the memory frees when a worker finishes, so the wait is
    bounded by the same queue depth as §3. the queue depth is small enough that a queued job's wait is short, and its 20s queue-wait deadline (§5) is the backstop.
- `MemoryMax=512M` stays as the last-resort kill switch, and the
  unit comment's reasoning stays true: a render that exceeds
  its estimate (scratch growing past the allowance, a
  pathological effect) dies alone and the service restarts
  instead of OOMing the box. the admission check makes that
  rare; it does not replace it.
- what this spec does **not** do: it does not add per-effect
  memory accounting (scratch grows to demand and its exact size
  per effect is not statically known), and it does not page or
  spill renders. the estimate is structural and conservative,
  and the kill switch covers the error.

## 7. MAX_LAYERS — dropped

**DECISION (oz, Dec 6, 2026 ~16:03 CST): option A — drop it.** the timeout
(§5) is the per-render bound — a render that needs more than its render
deadline fails with a 504, which is a real resource limit — and the memory
admission check (§6) is the per-render size bound. with both of those in
place, the layer count is not load-bearing anywhere: a 100-layer DSL on a
small image renders inside its render deadline and occupies one worker while
it does, which is what the worker is for; a 100-layer DSL on a full-size
image times out and is then abandoned promptly (§5), instead of holding a
worker to completion. the cap's remaining job — keeping any one render short
— is fully covered by the timeout, and the cap's cost (an arbitrary round
number that says no to a legitimate 21-layer stack) goes away. dropping it
means removing `MAX_LAYERS` from `server.py` and `gigglebitch/dsl.py`,
`MAX_STEPS` from the sidecar, and the `max_layers` field from `GET /effects`
(the field goes away entirely — there is no bound left for it to advertise).
kitchen-sink, built to exactly 20 layers because of the cap, is no longer at
the edge of anything.

the options considered and rejected, kept here so the reasoning is not lost:

- **option B: keep it.** the cap also bounds how much CPU one render can
  consume before the timeout notices — a 60s render is still a full minute
  of a worker, and with 2 workers that is half the renderer. keeping the cap
  at 20 (or raising it) is the cheap way to keep any one render short. the
  cost is the one oz objected to: the number is still arbitrary, and it
  still says no to legitimate stacks for no reason the machine can state.

- **option C: replace it with a cost budget.** cap total pixel-operations
  (layers × pixels, or steps × pixels after expansion) instead of a layer
  count, so a small image gets more layers and a big one fewer. this is the
  most principled of the three — the bound is derived from the actual cost —
  but it is more machinery (a cost model, a per-effect cost table or a
  measured per-layer rate, and a new error), and it still needs a number for
  the budget, which is a round number of a different shape. it also overlaps
  the timeout: a cost budget is a prediction of time, and the timeout
  measures time.

nothing else in this spec moves with this decision — the worker, queue,
cancellation, timeout, and memory sections are all independent of which
option was picked.

## 8. the preview path — a reserved slot, not the shared pool

**DECISION (oz, Dec 6, 2026 ~16:03 CST): previews get a reserved worker, not
the shared pool. there is always a minimum of two workers — 1 render worker
and 1 preview worker — and ideally more than 1 render worker (§2).**

- a preview **is** a render: `render_pixels_with_preview` with a hook, same
  steps, same frames, same cost (`pipeline.rs:102`). the only difference is
  the reply shape (framed JPEG parts streamed over a channel, then the final
  full-res part). the difference that matters is who is waiting on it: a
  preview's client is a human dragging a slider, so previews are
  latency-sensitive in a way a bot's buffered render is not. a shared pool
  lets a buffered render hold the only worker while a preview waits behind
  it — which is the exact stall the single-worker design produced. the
  reserved slot means a preview never waits on a render and a render never
  waits on a preview.

- **the lanes.** the preview lane is exactly 1 worker, with its own queue of
  depth 1 (§3). the render lane is the remaining workers (1 on this box,
  more on a bigger box), with its own queue of depth equal to its worker
  count. a worker never crosses lanes: the preview worker never runs a
  render, and a render worker never runs a preview. that is the point of the
  reservation, and it is also its cost — on this box the render lane is a
  single worker, so renders still serialize (§2).

- **when the preview worker is busy:** a preview queues behind it (one slot,
  §3) and starts when the worker frees. the session rules (§4) apply inside
  the lane: a new preview from the same session cancels the queued preview
  and flags the in-flight one, so a dragging tab never has more than one
  preview in the system. if the preview queue is full — the worker busy and
  one preview already queued — the arriving preview is rejected with 503 +
  `Retry-After`, exactly like a render (§3), and the IDE retries it
  (decision 4, §10). the preview queue is only ever one deep, so a preview's
  wait is bounded by one preview's render time, and the 20s queue-wait
  deadline (§5) is the backstop.

- the preview's 60s `ChannelReader` deadline (§5) is unchanged as the outer
  bound, and the timeout-abandons-orphan rule (§5) applies to previews the
  same way: when the render deadline passes, the job's cancel flag is set
  and the worker aborts at the next hook point. a stream that ends early
  with no final part is still the only signal a failed preview gives, and
  the API still treats that as a failed preview only when the request is
  still current (`server.py`, session check before the buffered fallback).

- if the counters (§9) show previews still waiting routinely — the preview
  worker saturated while the render lane sits idle — the follow-up is to let
  the preview worker steal a render when its own lane is empty, not to
  un-reserve the slot. that is a measurement question for after landing, not
  a design question for now. the module docstring's 'max 20 steps means max
  20 frames' line goes away with §7 — there is no step cap left to describe
  — and the docstring needs updating either way (§11).

## 9. /health — counters, old and new

the existing six counters keep their exact meaning (§1); the
change is additive, so anything reading `/health` today keeps
working.

- **new fields on the sidecar's `/health` (PROPOSED shape, DECIDED
  content):** `workers` (configured worker count), `workers_busy` (workers
  currently running a render, all lanes), `queue_depth` (jobs waiting, all
  lanes), `queue_capacity` (the configured depth, §3), `queue_rejected`
  (jobs turned away with 503 since startup), `renders_timed_out` — **DECIDED
  (oz, Dec 6, 2026 ~16:03 CST): split out of `failed`.** timeouts are now
  their own counter, so /health shows how often jobs die on the clock versus
  failing for other reasons, instead of conflating the two. the lanes add a
  per-lane breakdown alongside the totals: `render_workers_busy`,
  `preview_workers_busy`, `render_queue_depth`, `preview_queue_depth` — the
  totals answer 'is the renderer busy', the breakdown answers 'which lane is
  busy', which is what the rollout verification (§12) and the preview-worker
  question (§8) need.
- the API's `/health` merges the new fields the same way it
  merges the cancelled counters today (`server.py:586-617`):
  from the one sidecar probe, null when the sidecar is down.
  `workers` and `queue_capacity` are configuration, so they are
  reported even when the queue is empty; `workers_busy` and
  `queue_depth` are the live state that makes "is it safe to
  restart the sidecar" answerable without guessing — today
  there is no way to know from outside whether a render is in
  flight.
- `renders_cancelled` / `previews_cancelled` behave exactly as
  today, just with more workers behind them: a queued job
  dropped by a same-session arrival counts at the drop site; an
  in-flight job that aborts counts at the worker. the per-second
  rate of these counters is the observable proof that the
  session rules still work under N workers (§12).

## 10. the API side — what changes in `server.py` / `_rust.py`

the sidecar is the bulk of this spec; the API changes are small and all in
the client, not the engine.

- **`gigglebitch/_rust.py::render_sidecar`:** a new explicit branch for 503,
  in the same pattern as the existing 499 and 504 branches — raise a
  distinct exception (PROPOSED: `SidecarBusy`), and `run_pipeline` must
  **not** fall back on it for a real render (§3). a new explicit branch is
  required rather than a status-code check in `run_pipeline`, because today
  any non-200/499/504 status raises `SidecarUnavailable`, which falls back —
  the busy case must not take that path.

- **the dry run leaves the render path (DECIDED, oz, Dec 6, 2026 ~16:03
  CST).** `validate_dsl` (`server.py:317`) compiles the DSL and then
  dry-runs it on a 128x128 image through the same `run_pipeline` dispatch,
  and the /render path (`server.py:1632`), the /preview/stream path
  (`server.py:1859`), and the builder preview (`server.py:1291`,
  `_render_builder_preview`) all call it — so every render and every preview
  currently pays for a throwaway dry run through the sidecar queue before
  the real render starts. oz's call: skip it on the render path. those three
  paths get a compile-only path (PROPOSED: a `compile_dsl_for_render` that
  does everything `validate_dsl` does — compile, layer count, palette
  resolution and substitution, parse warnings — except the 128px dry run),
  and render directly. a DSL that passes compile but fails at runtime then
  fails with a real render error, which is acceptable for those edge cases.
  the cost, stated honestly: the dry run's CPU is trivial (128x128, ~0.7% of
  a full frame's pixels) — the waste was the queue slot and the round trip
  through the sidecar dispatch, which this removes. one consequence: the
  compile-only path does not collect the dry-run warnings (dropped glyphs,
  bag ignoring stochastic) — the render paths do not surface warnings
  anyway, so nothing visible is lost.

- **the dry run stays where 'does it actually render' is the question.** the
  call-site map, verified against `server.py` (Dec 6, 2026): KEEP the dry
  run in `POST /dsl/validate` (`server.py:773`) — the endpoint's whole job
  is answering whether the DSL renders; in preset save (`server.py:815`, and
  the builder session save-as-preset at `server.py:1521`) — catch a bad DSL
  before it is saved; and in builder turn acceptance (`server.py:1437`, the
  `validate_for_owner` lambda) — catch a bad DSL before a turn is accepted.
  DROP it in /render (`server.py:1632`), /preview/stream (`server.py:1859`),
  and the builder preview (`server.py:1291`) — the real render follows
  immediately in the same call, so the dry run is pure waste there. the dry
  run's job in the KEEP sites is catching the render-time failures that
  parse + range checks miss — the `validate_dsl` docstring names two: a jpeg
  byte offset that does not exist at this size, and a palette mode the
  engine rejects.

- **DECISION: the dry run that remains runs in-process, never through the
  sidecar queue.** this is what removes the carve-out question entirely:
  `validate_dsl`'s dry run currently goes through `run_pipeline`, so a busy
  sidecar would hand it a 503 — and with the 503 branch above not falling
  back, a busy sidecar would make /dsl/validate return valid=false on a DSL
  that is fine. instead, the dry run uses the in-process engine (the
  in-process rust extension when `GIGGLE_RUST_CORE=1`, else the python
  engine) — the same engine code as the sidecar, minus the queue. it costs
  no queue slot, it never sees a 503, and it still exercises the engine that
  will render. there is no flag to plumb through `run_pipeline` and no
  exception for the dry run to catch: `run_pipeline`'s 503 branch is
  uniform, and the dry run never reaches it. (this is the spec's mechanism
  for oz's decision, not oz's decision itself — the decision was to skip the
  dry run on the render path; if the in-process dry run is wrong, the KEEP
  sites need a different answer to the busy-sidecar question.)

- **`server.py` render / preview_stream:** map `SidecarBusy` to a 503
  JSONResponse ('renderer busy, retry') with the sidecar's `Retry-After`
  passed through. no other change: the 60s `wait_for`, the 504, the
  `SidecarCancelled` → superseded response, and the session-currency check
  before the buffered fallback are all untouched.

- **/health merge:** the new sidecar fields from §9 merge the same way the
  cancelled counters do today (null when the sidecar is down). no new
  top-level shape.

- **/effects:** the `max_layers` field goes away with §7 (decided). the
  field was the advertisement of the bound, and there is no bound left for
  it to advertise.

- **frontend change (DECIDED, oz, Dec 6, 2026 ~16:03 CST): on a 503 the IDE
  retries automatically on `Retry-After` AND shows a visible retrying state
  while it does.** the API returning a clean, retryable 503 is the contract;
  the retry policy is the client's, and oz's answer was 'both?' — auto-retry
  plus a visible state, not a silent wait and not a hard failure. this is
  the spec's reading of that answer; correct it if it is wrong. the IDE
  already aborts stale fetches, debounces, and moves its render token on;
  the retry state is the new piece.

- **no discord bot change.** the bot sends no token, so its renders are
  untokened jobs: they cancel nothing, are cancelled by nothing, and queue
  FIFO like any other job. a bot render that hits a full queue gets the same
  503 as anyone else.

## 11. implementation steps, ordered

1. §7 and §13 are settled (oz, Dec 6, 2026 ~16:03 CST) — the layer cap is
   dropped, the worker count is auto-derived with the env override, the
   queue depth is workers per lane, the 503 retry is auto-retry plus a
   visible state, previews get a reserved slot, the clock splits 20s + 40s,
   `renders_timed_out` splits out of `failed`, and the dry run leaves the
   render path. nothing below starts before a fresh go-ahead — this spec is
   parked.

2. sidecar (`rust/gigglebitch-core/src/bin/gigglebitch-renderer.rs`):
   `JobQueue` becomes per-lane queues — in-flight state per worker (session
   + flag), an ordered queued list per lane, the §4 same-session rules
   ranging over all of them plus the cross-lane render-supersedes-preview
   rule, the §3 depth limit with the 503 rejection per lane, the §6
   admission estimate at enqueue, and the §5 split clock (the queue-wait
   deadline drops the job, the render deadline sets the flag) in both
   request handlers. spawn N workers in `main` instead of one, N from §2,
   with lane assignment (1 preview, the rest render). `/health` gains the §9
   fields. update the module docstring (the process model paragraph and the
   'max 20 steps means max 20 frames' line are both stale after this — the
   step cap is gone). 3. pipeline (`rust/gigglebitch-core/src/pipeline.rs`):
   no change needed — the cancel flag is already checked at each hook point,
   and the timeout rule in §5 sets the same flag the session rule sets. if
   step 2 finds a place where the flag cannot be reached (the request thread
   does not hold it after enqueue), that is the one pipeline-adjacent
   change: hand the flag to the queue's in-flight record so the request
   thread can set it on timeout.

4. unit (`systemd/gigglebitch-renderer.service`): the `MemoryMax` comment
   updates to the N-worker budget (§6), and the new env vars
   (`GIGGLE_RENDERER_WORKERS`, `GIGGLE_RENDERER_QUEUE_DEPTH`,
   `GIGGLE_RENDERER_MEMORY_BUDGET_MB`, `GIGGLE_RENDERER_QUEUE_WAIT_S`,
   `GIGGLE_RENDERER_RENDER_S`) are documented there. the `MemoryMax` value
   itself does not change — 512M is still the kill switch.

5. api (`gigglebitch/_rust.py`, `server.py`): the 503 branch in
   `render_sidecar` (§10), the compile-only path and the in-process dry run
   (§10), the 503 mapping in the render / preview_stream handlers, the
   `/health` merge of the new fields, and the removal of the `max_layers`
   field from `/effects` (§7).

6. tests: sidecar tests — a render and a preview from different sessions
   overlap in wall-clock (prove the lanes); two overlapping renders from
   different sessions: on this box the second queues and completes after the
   first (one render worker), on a box with 2+ render workers both complete
   concurrently; same-session overlap still cancels the first (499,
   `renders_cancelled` climbs); queue-full returns 503 with `Retry-After`
   and the counter climbs, per lane; a timed-out render's worker frees
   within one layer (prove the orphan fix — measure the worker becoming
   free, not just the 504); a 4096px render with nested subs is rejected at
   enqueue with 400; a queued job that exceeds its 20s wait deadline is
   dropped with a 503, not a 504. api tests — the 503 passes through without
   falling back to in-process (assert the fallback did not run); a DSL that
   passes compile but fails the dry run (a jpeg byte offset valid at full
   size but not at 128px) renders fine on /render and returns valid=false on
   /dsl/validate; /dsl/validate still validates when the sidecar is busy
   (the dry run is in-process). the existing threading shape in
   `test_sidecar.py` (two threads posting, lines 443-515) is the pattern for
   the concurrency tests. 7. deploy + verify live, per §12.

## 12. rollout + verification

the sidecar is a live service; the deploy is a binary swap plus
a service restart, and a restart drops in-flight renders — so
the order matters.

- build the release binary on the VM (`cargo build --release
  --target x86_64-unknown-linux-gnu` — linux builds need the
  explicit target, the checked-in `.cargo/config.toml` targets
  windows) and rsync it to the box
  (`/home/ubuntu/gigglebitch-api/bin/gigglebitch-renderer`;
  the binary is NOT in git — `rust/*/target/` is gitignored).
  keep the previous binary on the box as the rollback (copy it
  aside before swapping, the same way the harness deploy keeps
  a `.bak` binary).
- before restarting: check for open builder sessions (the
  standing rule for gigglebitch restarts — read `sessions.json`
  in the data dir) **and** check the new `workers_busy` /
  `queue_depth` on `/health` — a restart with a render in
  flight drops it, so restart in a quiet moment. then
  `sudo systemctl restart gigglebitch-renderer.service`
  (the unit has `Restart=always`, `RestartSec=5`).
- verify the new behaviour live, in order:
  1. `/health` on the sidecar reports `workers: 2`,
     `render_queue_capacity: 1`, `preview_queue_capacity: 1`,
     `workers_busy: 0`, `queue_depth: 0`.
  2. a `/render` and a `/preview/stream` from different sessions
     overlap in wall-clock — prove with timestamps, not just both
     succeeding. the existing `test_sidecar.py` threading shape does
     this. (on this box two overlapping `/render` calls do not overlap
     — one render worker — the second queues and completes after the
     first; that is the expected behaviour, not a failure.)
  3. same-session overlap: first returns 499, second 200,
     `renders_cancelled` increments by 1 — the session rules
     still work under N workers.
  4. fill the render lane (1 in flight + 1 queued), then a third
     concurrent render gets 503 with `Retry-After`, `queue_rejected`
     increments, and the API surfaces the 503 without falling back
     (check the API log shows no in-process render for it). repeat
     for the preview lane: 1 in flight + 1 queued, then a third
     concurrent preview gets 503.
  5. a render that times out frees its worker within one layer:
     watch `workers_busy` drop back promptly after the 504 (the
     render deadline is 40s, §5), instead of staying busy until the
     orphaned render would have finished. this is the proof for the
     §5 orphan fix.
  6. memory: watch the sidecar's memory under two concurrent
     1920x1280 renders (expect ~160–200 MB total) and confirm
     it stays well under the 512M `MemoryMax`; run one 4096px
     render and confirm the admission estimate behaves (§6).
  7. the IDE: drag a slider fast in two tabs at once and watch
     both previews track, with `previews_cancelled` climbing —
     the browser check, same as the session-token verification.
     and confirm a preview never waits behind a render: start a
     long render, then drag a slider and watch the preview track
     immediately.
- rollback: swap the old binary back, restart the service. the
  API needs no rollback for a sidecar revert — it talks to the
  sidecar over HTTP, and the old binary answers the same
  endpoints (the new `/health` fields just go absent, which the
  API already treats as null). if the API changes in §10 land
  in the same deploy, they roll back with the usual rsync +
  service restart; the 503 branch is inert against an old
  sidecar that never sends 503.

## 13. decisions made (oz, Dec 6, 2026 ~16:03 CST)

the eight open questions from the first draft, answered. no open questions
remain.

1. **§7 — the layer cap: A, drop it.** the timeout plus the memory admission
check are the real bounds.

2. **worker count: auto-derive at startup, with the env override (§2).** the
derivation is only as good as the 160 MB typical-peak figure, which comes
from the unit file's budget, not a measurement.

3. **queue depth = workers, per lane (§3).** live p50/p95 render times would
let it be derived instead of picked.

4. **the 503 retry: both (§10).** the IDE retries automatically on
`Retry-After` AND shows a visible retrying state while it does. this is the
spec's reading of oz's 'both?'; correct it if it is wrong.

5. **preview: reserved slot (§8).** always a minimum of two workers — 1
render worker and 1 preview worker — and ideally more than 1 render worker.

6. **split clock (§5).** the timeout splits into a queue-wait deadline and a
render deadline, 20s + 40s.

7. **`renders_timed_out` split out of `failed` (§9): yes.**

8. **the dry run (§10): skip it on the render path.** /render,
/preview/stream, and the builder preview compile and render directly; the
dry run stays in /dsl/validate, preset save, and builder turn acceptance,
where it now runs in-process.

the spec's own picks that oz did not decide (marked DECISION where they
appear, so he can argue with them): the 20s + 40s split values (§5), the
cross-lane rule that a render supersedes a preview but a preview does not
supersede a render (§4), and the in-process dry run as the mechanism for the
KEEP sites (§10).

## appendix A — the numbers

per-render memory, from the engine's own structures
(`frame.rs:10-15`, `pipeline.rs:111-118`). one frame is
`w*h*12` bytes; one u8 RGB copy is `w*h*3` bytes.

| image | 1 frame | 2 frames (cur+alt) | + hist | + 3 snapshots | in+out u8 |
|---|---|---|---|---|---|
| 128x128 (dry run) | 0.19 MiB | 0.38 MiB | 0.19 | 0.56 | 0.09 MiB |
| 1920x1280 | 28.1 MiB | 56.3 MiB | 28.1 | 84.4 | 14.1 MiB |
| 4096x4096 | 192 MiB | 384 MiB | 192 | 576 | 96 MiB |

typical 1920x1280 render (no subs, no feedback): two frames
56.3 + scratch ~10–30 + in/out u8 14.1 ≈ **80–100 MB**.
worst case at 1920x1280 (feedback + depth-3 nested subs):
+ hist 28.1 + snapshots 84.4 ≈ **190–220 MB**. a single
4096x4096 render: ≈ **480–550 MB**, at or over the 512M
`MemoryMax` on its own (existing behaviour).

worker derivation on this box: max(2, min(available parallelism 2, floor(512 / 160) = 3)) = **2 workers: 1 render + 1 preview**. total in system at full load: 2 in flight + 2 queued = 4 jobs (1 + 1 per lane).

the timeout chain, 60s from enqueue in total: queue-wait deadline 20s + render deadline 40s, inside the outer clocks — API `wait_for` 60s (`server.py:1695, 1910`) → sidecar request thread `recv_timeout` 60s → preview `ChannelReader` deadline 60s → httpx client 65s (`SIDECAR_TIMEOUT_S`, fires last by design). the API's 60s always fires first, so the API's 504 is the bound the caller sees.

## appendix B — what this spec does not do

- no data parallelism inside a render (no rayon, no per-effect
  threading). each render stays serial through its layers; the
  parallelism is between renders. a single render does not get
  faster.
- no per-effect memory accounting, no paging or spilling (§6).
- no server-side debounce and no similarity check — both were
  discussed and rejected for the session-token spec (oz, Dec 5,
  2026 18:35 CST), and nothing here reopens them.
- no auth, no rate limiting, no per-session quotas. the session
  token stays identity, not a credential, and the 503 is
  backpressure, not a quota.
- no cancellation in the fallback paths. in-process rust and
  python renders ignore the token and run to completion, as
  today (session-token spec §5). the sidecar is the live
  default and the only path with a queue worth cancelling.
- the dry run leaves the render path (§10): /render, /preview/stream, and the builder preview compile and render directly. it stays in /dsl/validate, preset save, and builder turn acceptance, where it now runs in-process instead of through the sidecar queue.
- no discord bot change. the frontend gains the auto-retry plus visible retrying state on 503 (§10, decision 4).
- no change to determinism: each render is independent, seeds
  are per job, and the pipeline holds no shared mutable state
  across renders (frames, scratch, and history are locals in
  `render_pixels_with_preview`, `pipeline.rs:111-118`) — the
  queue and the counters are the only shared state, and both
  are already synchronized.
