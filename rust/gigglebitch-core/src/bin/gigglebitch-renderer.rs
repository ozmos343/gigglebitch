//! the standalone gigglebitch renderer (sidecar).
//!
//! the same rust engine core the pyo3 extension wraps, served over
//! HTTP on localhost so the python API's ~150 MB baseline no longer
//! sits inside the render peak. the API talks to it over
//! `GIGGLE_RENDERER_URL` and falls back to the in-process extension
//! and then the python engine when the sidecar is unreachable —
//! the sidecar is opt-in, never required.
//!
//! transport (localhost only, no auth — same posture as the
//! harness tunnel):
//!
//! ```text
//! GET  /health  -> {"status":"ok","service":"gigglebitch-renderer",
//!                   "engine":"gigglebitch (rust)","effects":29,
//!                   "blends":20,"version":"0.1.0",
//!                   "uptime_secs":12,"renders_completed":3,
//!                   "renders_failed":0}
//! POST /render  multipart/form-data, two parts:
//!                "image": the raw RGB bytes (w*h*3, no encoding —
//!                         the request used to carry base64 inside
//!                         JSON, which added a +33% copy and an
//!                         encode/decode round trip on both ends for
//!                         nothing: localhost bandwidth is free and
//!                         the bytes are the cost, not the size)
//!                "meta":  JSON {"width": 1920, "height": 1280,
//!                         "seed": 343,
//!                         "steps": [{"op":"effect","effect":...,
//!                                    "params":{...},"blend":"normal",
//!                                    "opacity":1.0,"index":0},
//!                                   {"op":"enter"},
//!                                   {"op":"exit","blend":...}]}
//!          -> 200, Content-Type: application/octet-stream,
//!             body is the raw RGB pixels (w*h*3); the caller
//!             encodes PNG exactly as before (Pillow), so the
//!             sidecar needs no PNG encoder. warnings ride in
//!             X-Giggle-Warnings as a JSON array.
//!             errors: 400 JSON {"error": ...} for a bad request,
//!             504 JSON {"error": ...} when a render passes 60s.
//!             a JSON body (the old transport) is a 400 — the
//!             sidecar speaks exactly one request dialect.
//!
//! POST /preview  the same multipart request as /render, and the
//!             same render — but streamed per layer for the web
//!             IDE's live preview. the response is
//!             multipart/x-mixed-replace: one part per layer,
//!             Content-Type: image/jpeg, a ~400px-wide JPEG of the
//!             accumulator after that layer (the render hook hands
//!             the frame over; the hook downscales with CatmullRom
//!             and encodes at quality 92 with the core's existing
//!             jpeg encoder — downscale + encode live in rust so
//!             no full-res frame ever crosses to python), then a
//!             final part, Content-Type: application/octet-stream,
//!             the full-res raw RGB pixels — the API turns those
//!             into the PNG with Pillow, exactly like /render, so
//!             the final part is byte-identical to the buffered
//!             render. one frame per fx op plus one per sub-exit
//!             op (enter ops change nothing, so they emit nothing);
//!             the step cap counts effect ops only (at most 20,
//!             mirroring the api's layer cap) — enter/exit ops are
//!             sub structure, not frames. the parts stream
//!             as the layers land: the worker sends each framed
//!             part over a channel and the request thread reads
//!             them through a channel-backed reader with a 60s
//!             deadline, so a stalled render aborts the stream
//!             instead of hanging it. a render that fails mid-way
//!             ends the stream early with no final part — the API
//!             treats that as a failed preview. warnings do not
//!             ride on /preview: they are only known when the
//!             render finishes, after the headers (and the first
//!             frames) have already gone out.
//!
//! response modes: buffered is the default — the whole frame goes
//! out with a Content-Length, exactly as before. streaming is
//! opt-in with `?stream=1` on /render: the same pixels go out
//! chunked (Transfer-Encoding: chunked), and the API reads them
//! incrementally instead of waiting for one content-length body.
//! the mode only changes how the bytes are moved, never what they
//! are — same pixels, same hashes. honest limit, verified: it
//! saves no peak memory today. the engine produces the whole
//! frame at once, so the sidecar holds the rendered frame either
//! way; and Pillow cannot share memory for RGB (frombuffer copies
//! for RGB — only L/RGBX/RGBA/CMYK share), so the API holds the
//! accumulated bytes plus the image either way. streaming is the
//! plumbing a future progressive mode would build on, not a
//! memory win by itself. per-layer progressive output and
//! interlaced PNG are NOT this — those are separate
//! frontend/API questions.
//! ```
//!
//! the step JSON is the same shape the python shim builds
//! (`gigglebitch/_rust.py::pipeline_to_steps`), parsed by
//! `Step::from_json` with the same validation as the pyo3 path —
//! the sidecar is never a second, divergent dialect.
//!
//! process model: one worker thread, renders serialized (a 1 vCPU
//! box; sequential keeps the peak bounded to one render at a
//! time). requests are handled on one thread each so /health stays
//! responsive mid-render; render jobs go through the `JobQueue`
//! (depth 1: one in flight, one queued) instead of a channel, so
//! the enqueue side can see both jobs' session tokens and abandon
//! same-session work. a render past 60s gets a 504 — the worker
//! finishes the orphaned render in the background (its work is
//! bounded by the API's caps: 4096px, 20 layers), the process never
//! hangs, and the next job proceeds.
//!
//! limits (same as the API, so the sidecar can't be used to bypass
//! them): image at most 4096x4096, at most 20 effect steps (plus
//! the sub enter/exit markers around them), body at most
//! 80 MB (4096x4096x3 raw is ~50 MB, plus the small meta part).
//!
//! port: 127.0.0.1:18081 by default (`GIGGLE_RENDERER_PORT`
//! overrides, for tests). the bind is always 127.0.0.1 — the
//! sidecar never listens on a public interface.

use std::io::{self, Read};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use gigglebitch_core::{
    jpeg_encode, render_pixels_with_preview, resize_rgb, Frame, Step,
    RENDER_CANCELLED, BLEND_NAMES, EFFECT_NAMES,
};
use rand::Rng;
use tiny_http::{Header, Method, Response, Server};

const DEFAULT_PORT: u16 = 18081;
const RENDER_TIMEOUT: Duration = Duration::from_secs(60);
const MAX_DIM: usize = 4096;
const MAX_STEPS: usize = 20;
const MAX_BODY: u64 = 80 * 1024 * 1024;
/// preview frames are downscaled to this width (aspect kept).
const PREVIEW_WIDTH: usize = 400;

/// a render job for the single worker thread. preview jobs carry
/// a channel for framed multipart chunks (see handle_preview);
/// render jobs carry the old one-shot reply channel.
///
/// `session` is the web IDE's per-tab render session token
/// (`X-Giggle-Session`, spec: render-session-token §1) — None for
/// the discord bot and any client that sends no token. `cancel`
/// is this job's own flag: the queue sets it when a newer job
/// from the same session arrives while this one is in flight,
/// and the pipeline checks it at each hook point.
enum Job {
    Render {
        image: Vec<u8>,
        width: usize,
        height: usize,
        steps: Vec<Step>,
        seed: i64,
        session: Option<String>,
        cancel: Arc<AtomicBool>,
        reply: mpsc::Sender<Result<(Vec<u8>, Vec<String>), String>>,
    },
    Preview {
        image: Vec<u8>,
        width: usize,
        height: usize,
        steps: Vec<Step>,
        seed: i64,
        session: Option<String>,
        cancel: Arc<AtomicBool>,
        boundary: String,
        frames: mpsc::Sender<Vec<u8>>,
    },
}

impl Job {
    fn session(&self) -> Option<&str> {
        match self {
            Job::Render { session, .. } | Job::Preview { session, .. } => {
                session.as_deref()
            }
        }
    }

    /// is this a render job (not a preview)? decides which
    /// cancelled counter a dropped job increments.
    fn is_render(&self) -> bool {
        matches!(self, Job::Render { .. })
    }

    /// notify the owner that this queued job was dropped without
    /// starting (same-session replacement, §2): a render job's
    /// request thread wakes with the Cancelled error and answers
    /// 499; a preview job's frames sender just drops, so its
    /// stream ends early with no final part. the caller counts
    /// the cancellation — this only delivers the news.
    fn notify_cancelled(self) {
        if let Job::Render { reply, .. } = self {
            let _ = reply.send(Err(RENDER_CANCELLED.to_string()));
        }
        // Preview: dropping self drops `frames`; the ChannelReader
        // hits EOF and the stream ends early.
    }
}

struct Counters {
    completed: AtomicU64,
    failed: AtomicU64,
    previews_completed: AtomicU64,
    previews_failed: AtomicU64,
    renders_cancelled: AtomicU64,
    previews_cancelled: AtomicU64,
}

/// the single worker's job queue: one slot, depth 1 like the old
/// `sync_channel(1)`, but the enqueue side can see the queued
/// job's session and the in-flight job's session + cancel flag —
/// that visibility is what lets a new job from the same session
/// abandon both (spec §2). the worker takes the queued job and
/// runs it without holding the lock; request threads block on
/// `slot_free` when the slot is held by another session's job,
/// which is the same backpressure the channel's send gave them.
struct JobQueue {
    inner: Mutex<QueueState>,
    has_job: Condvar,
    slot_free: Condvar,
}

struct QueueState {
    queued: Option<Job>,
    /// token + cancel flag of the job the worker is running now.
    in_flight: Option<(Option<String>, Arc<AtomicBool>)>,
}

impl JobQueue {
    fn new() -> Self {
        JobQueue {
            inner: Mutex::new(QueueState {
                queued: None,
                in_flight: None,
            }),
            has_job: Condvar::new(),
            slot_free: Condvar::new(),
        }
    }

    /// enqueue a job. same-session rules (§2), re-checked after
    /// every wake — the in-flight job can change while this call
    /// waits for a free slot:
    /// - same token as the in-flight job → set its flag; the
    ///   pipeline aborts it at the next hook point.
    /// - same token as the queued job → drop the queued job
    ///   without starting it (counted cancelled here, at the
    ///   drop site — the worker never sees it) and take the slot.
    /// - different token, or no token → wait for the slot, as the
    ///   old channel send did. an untokened job cancels nothing
    ///   and is cancelled by nothing.
    fn enqueue(&self, job: Job, counters: &Arc<Counters>) {
        let mut state = self.inner.lock().unwrap();
        loop {
            if let Some(session) = job.session() {
                if let Some((Some(in_flight), flag)) = &state.in_flight {
                    if in_flight == session {
                        flag.store(true, Ordering::Relaxed);
                    }
                }
                if let Some(queued) = &state.queued {
                    if queued.session() == Some(session) {
                        let old = state.queued.take().unwrap();
                        let render = old.is_render();
                        old.notify_cancelled();
                        if render {
                            counters
                                .renders_cancelled
                                .fetch_add(1, Ordering::Relaxed);
                        } else {
                            counters
                                .previews_cancelled
                                .fetch_add(1, Ordering::Relaxed);
                        }
                    }
                }
            }
            if state.queued.is_none() {
                state.queued = Some(job);
                self.has_job.notify_one();
                return;
            }
            state = self.slot_free.wait(state).unwrap();
        }
    }

    /// the worker's take: wait for a queued job, move it out,
    /// free the slot, record it as in flight. runs until process
    /// exit — there is no shutdown signal in this program, same
    /// as the old `while let Ok(job) = jobs_rx.recv()` loop.
    fn take(&self) -> Job {
        let mut state = self.inner.lock().unwrap();
        while state.queued.is_none() {
            state = self.has_job.wait(state).unwrap();
        }
        let job = state.queued.take().unwrap();
        self.slot_free.notify_all();
        let (session, cancel) = match &job {
            Job::Render {
                session, cancel, ..
            }
            | Job::Preview {
                session, cancel, ..
            } => (session.clone(), Arc::clone(cancel)),
        };
        state.in_flight = Some((session, cancel));
        job
    }

    /// the worker calls this when a job finishes, whatever the
    /// outcome, so the next same-session arrival no longer sees
    /// a stale in-flight token.
    fn finish(&self) {
        let mut state = self.inner.lock().unwrap();
        state.in_flight = None;
    }
}

fn json_response(status: u16, body: String) -> Response<std::io::Cursor<Vec<u8>>> {
    Response::from_data(body.into_bytes())
        .with_status_code(status)
        .with_header(
            Header::from_bytes(&b"Content-Type"[..], &b"application/json"[..])
                .expect("static header"),
        )
}

fn error_response(status: u16, msg: &str) -> Response<std::io::Cursor<Vec<u8>>> {
    json_response(status, serde_json::json!({"error": msg}).to_string())
}

/// the `X-Giggle-Session` header: the web IDE's per-tab render
/// session token (spec §1). identity, not a credential — taken
/// as-is, never validated against anything. missing or blank
/// means no token: today's behaviour, cancels nothing and is
/// cancelled by nothing.
fn session_header(request: &tiny_http::Request) -> Option<String> {
    let v = request
        .headers()
        .iter()
        .find(|h| h.field.equiv("X-Giggle-Session"))
        .map(|h| h.value.as_str().trim().to_string())?;
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }
    haystack.windows(needle.len()).position(|w| w == needle)
}

/// the multipart boundary from the request's Content-Type header.
/// tiny_http ships no multipart parser, so the boundary is read
/// here and the body is split by hand below (~50 lines); the only
/// client is our own API, which sends exactly two parts.
fn render_boundary(request: &tiny_http::Request) -> Result<Vec<u8>, String> {
    let ct = request
        .headers()
        .iter()
        .find(|h| h.field.equiv("Content-Type"))
        .map(|h| h.value.as_str())
        .ok_or("render needs Content-Type: multipart/form-data")?;
    if !ct.to_ascii_lowercase().starts_with("multipart/form-data") {
        return Err("render needs Content-Type: multipart/form-data".to_string());
    }
    let lower = ct.to_ascii_lowercase();
    let pos = lower
        .find("boundary=")
        .ok_or("multipart Content-Type needs a boundary")?;
    let mut rest = ct[pos + "boundary=".len()..].trim();
    if let Some(semi) = rest.find(';') {
        rest = rest[..semi].trim();
    }
    if rest.len() >= 2 && rest.starts_with('"') && rest.ends_with('"') {
        rest = &rest[1..rest.len() - 1];
    }
    if rest.is_empty()
        || rest.len() > 70
        || !rest.bytes().all(|b| b > 32 && b < 127)
    {
        return Err("multipart boundary is missing or invalid".to_string());
    }
    Ok(rest.as_bytes().to_vec())
}

/// the `name=` of one part's Content-Disposition header.
fn part_name(headers: &[u8]) -> Result<String, String> {
    let text = std::str::from_utf8(headers)
        .map_err(|_| "multipart part headers are not valid UTF-8")?;
    for line in text.split("\r\n") {
        if line.to_ascii_lowercase().starts_with("content-disposition:") {
            let lower = line.to_ascii_lowercase();
            let pos = lower.find("name=").ok_or("multipart part has no name")?;
            let mut rest = line[pos + "name=".len()..].trim();
            if let Some(semi) = rest.find(';') {
                rest = rest[..semi].trim();
            }
            if rest.len() >= 2 && rest.starts_with('"') && rest.ends_with('"') {
                rest = &rest[1..rest.len() - 1];
            }
            if rest.is_empty() {
                return Err("multipart part has an empty name".to_string());
            }
            return Ok(rest.to_string());
        }
    }
    Err("multipart part has no Content-Disposition".to_string())
}

/// split a multipart body into (name, bytes) parts, in order.
/// the image part is copied once out of the buffered body; no
/// other copies are made. a boundary collision inside the image
/// bytes would corrupt the split — the same property every
/// multipart parser has; the client generates a random boundary,
/// so it is not a real risk on localhost.
fn parse_multipart(body: &[u8], boundary: &[u8]) -> Result<Vec<(String, Vec<u8>)>, String> {
    let mut delim = Vec::with_capacity(boundary.len() + 2);
    delim.extend_from_slice(b"--");
    delim.extend_from_slice(boundary);
    // loop invariant: pos is at the start of a delimiter. the
    // bytes after the delimiter decide: "--" closes the body,
    // "\r\n" opens the next part. (an earlier shape checked the
    // two bytes AT pos for "--" — but every delimiter starts with
    // "--", so it returned after the first part.)
    let mut pos = 0;
    let mut parts = Vec::new();
    loop {
        if !body[pos..].starts_with(&delim) {
            return Err("malformed multipart body (expected boundary)".to_string());
        }
        let after = pos + delim.len();
        if body.len() >= after + 2 && &body[after..after + 2] == b"--" {
            // closing delimiter: --boundary--
            return Ok(parts);
        }
        if body.len() < after + 2 || &body[after..after + 2] != b"\r\n" {
            return Err(
                "malformed multipart body (expected CRLF after boundary)".to_string(),
            );
        }
        pos = after + 2;
        let headers_end = find_subslice(&body[pos..], b"\r\n\r\n")
            .ok_or("malformed multipart body (part headers never end)")?;
        let name = part_name(&body[pos..pos + headers_end])?;
        let data_start = pos + headers_end + 4;
        let mut end_delim = Vec::with_capacity(delim.len() + 2);
        end_delim.extend_from_slice(b"\r\n");
        end_delim.extend_from_slice(&delim);
        let data_end = find_subslice(&body[data_start..], &end_delim)
            .ok_or("malformed multipart body (part never ends)")?;
        if parts.iter().any(|(n, _)| n == &name) {
            return Err(format!("duplicate multipart part '{name}'"));
        }
        parts.push((name, body[data_start..data_start + data_end].to_vec()));
        // skip the CRLF before the delimiter; land on the delimiter.
        pos = data_start + data_end + 2;
    }
}

fn parse_render(
    request: &tiny_http::Request,
    body: &[u8],
) -> Result<(Vec<u8>, usize, usize, Vec<Step>, i64), String> {
    let boundary = render_boundary(request)?;
    let parts = parse_multipart(body, &boundary)?;
    let mut image: Option<Vec<u8>> = None;
    let mut meta: Option<serde_json::Value> = None;
    for (name, data) in parts {
        match name.as_str() {
            "image" => image = Some(data),
            "meta" => {
                let v: serde_json::Value = serde_json::from_slice(&data)
                    .map_err(|e| format!("bad meta json: {e}"))?;
                meta = Some(v);
            }
            _ => {} // unknown parts are ignored
        }
    }
    let image = image.ok_or("render needs an 'image' part (raw RGB bytes)")?;
    let meta = meta.ok_or("render needs a 'meta' part (width, height, seed, steps)")?;
    let d = meta.as_object().ok_or("meta part must be a JSON object")?;
    let width = d
        .get("width")
        .and_then(|w| w.as_u64())
        .ok_or("meta needs 'width'")? as usize;
    let height = d
        .get("height")
        .and_then(|h| h.as_u64())
        .ok_or("meta needs 'height'")? as usize;
    if width == 0 || height == 0 || width > MAX_DIM || height > MAX_DIM {
        return Err(format!(
            "width/height must be 1..={MAX_DIM}, got {width}x{height}"
        ));
    }
    let seed = d
        .get("seed")
        .and_then(|s| s.as_i64())
        .ok_or("meta needs 'seed'")?;
    if image.len() != width * height * 3 {
        return Err(format!(
            "image bytes {} do not match {}x{} RGB (expected {})",
            image.len(),
            width,
            height,
            width * height * 3
        ));
    }
    let steps_v = d
        .get("steps")
        .and_then(|s| s.as_array())
        .ok_or("meta needs 'steps'")?;
    // the cap mirrors the api's layer cap (20 fx layers): enter/exit
    // ops are sub structure, not work. a 20-fx pipeline with subs
    // sends up to 26 wire steps (kitchen-sink: 20 fx + 3 enter + 3
    // exit) and must not be rejected for markers. the wire bound
    // stays: at most 20 fx steps, each in its own sub, is 20 enter
    // + 20 exit markers, so 60 wire steps covers every valid
    // pipeline. frames are still bounded by the render timeout
    // (one frame per fx op plus one per sub-exit).
    let fx_steps = steps_v
        .iter()
        .filter(|s| s.get("op").and_then(|v| v.as_str()) == Some("effect"))
        .count();
    if fx_steps > MAX_STEPS {
        return Err(format!(
            "at most {MAX_STEPS} effect steps, got {fx_steps}"
        ));
    }
    if steps_v.len() > MAX_STEPS * 3 {
        return Err(format!(
            "at most {} steps, got {}",
            MAX_STEPS * 3,
            steps_v.len()
        ));
    }
    let mut steps = Vec::with_capacity(steps_v.len());
    for (i, s) in steps_v.iter().enumerate() {
        steps.push(Step::from_json(s).map_err(|e| format!("step {i}: {e}"))?);
    }
    Ok((image, width, height, steps, seed))
}

fn handle_render(
    mut request: tiny_http::Request,
    queue: &Arc<JobQueue>,
    counters: &Arc<Counters>,
) {
    let mut body = Vec::new();
    let n = request
        .as_reader()
        .take(MAX_BODY + 1)
        .read_to_end(&mut body);
    let resp = match n {
        Err(e) => error_response(400, &format!("could not read body: {e}")),
        Ok(n) if n as u64 > MAX_BODY => {
            error_response(400, "body too large (max 80 MB)")
        }
        Ok(_) => {
            let (tx, rx) = mpsc::channel();
            match parse_render(&request, &body) {
                Err(e) => error_response(400, &e),
                Ok((image, width, height, steps, seed)) => {
                    let session = session_header(&request);
                    let job = Job::Render {
                        image,
                        width,
                        height,
                        steps,
                        seed,
                        session,
                        cancel: Arc::new(AtomicBool::new(false)),
                        reply: tx,
                    };
                    // one queued job max; a second sender blocks
                    // until the worker takes the queued one. the
                    // queue never closes — there is no shutdown
                    // path in this program — so enqueue returns
                    // once the job is in the slot.
                    queue.enqueue(job, counters);
                    {
                        match rx.recv_timeout(RENDER_TIMEOUT) {
                            Ok(Ok((pixels, warnings))) => {
                                counters.completed.fetch_add(1, Ordering::Relaxed);
                                let warnings_json =
                                    serde_json::to_string(&warnings).unwrap_or_default();
                                // streaming (?stream=1) sends the same
                                // pixels chunked; buffered (the
                                // default) sends them with a
                                // Content-Length. tiny_http chunks any
                                // body over its 32 KiB default
                                // threshold, so buffered mode sets the
                                // threshold to the max to stay
                                // content-length, and streaming sets
                                // it to 0 to force chunked.
                                let streaming = request
                                    .url()
                                    .split('?')
                                    .nth(1)
                                    .map_or(false, |q| {
                                        q.split('&').any(|p| p == "stream=1")
                                    });
                                Response::from_data(pixels)
                                    .with_status_code(200)
                                    .with_chunked_threshold(if streaming {
                                        0
                                    } else {
                                        usize::MAX
                                    })
                                    .with_header(
                                        Header::from_bytes(
                                            &b"Content-Type"[..],
                                            &b"application/octet-stream"[..],
                                        )
                                        .expect("static header"),
                                    )
                                    .with_header(
                                        Header::from_bytes(
                                            &b"X-Giggle-Warnings"[..],
                                            warnings_json.as_bytes(),
                                        )
                                        .expect("static header"),
                                    )
                            }
                            Ok(Err(e)) => {
                                if e == RENDER_CANCELLED {
                                    // superseded by a newer render
                                    // from the same session: counted
                                    // cancelled at the cancel site
                                    // (worker or enqueue), never
                                    // failed, never a timeout. the
                                    // client has already moved on —
                                    // the frontend aborts the old
                                    // fetch before it sends the new
                                    // one (spec §4) — so 499 here is
                                    // a signal for other clients,
                                    // not something the IDE sees.
                                    json_response(
                                        499,
                                        serde_json::json!({"error": "render superseded by a newer render from the same session"}).to_string(),
                                    )
                                } else {
                                    counters.failed.fetch_add(1, Ordering::Relaxed);
                                    error_response(400, &e)
                                }
                            }
                            Err(mpsc::RecvTimeoutError::Timeout) => {
                                // the worker is still on the orphaned
                                // render (bounded work — the API caps
                                // image size and layer count). the
                                // client gets its 504 now; the process
                                // never hangs.
                                counters.failed.fetch_add(1, Ordering::Relaxed);
                                error_response(504, "render timed out (over 60s)")
                            }
                            Err(mpsc::RecvTimeoutError::Disconnected) => {
                                counters.failed.fetch_add(1, Ordering::Relaxed);
                                error_response(503, "renderer shutting down")
                            }
                        }
                    }
                }
            }
        }
    };
    let _ = request.respond(resp);
}

fn handle_health(
    request: tiny_http::Request,
    started: Instant,
    counters: &Arc<Counters>,
) {
    let body = serde_json::json!({
        "status": "ok",
        "service": "gigglebitch-renderer",
        "engine": "gigglebitch (rust)",
        "effects": EFFECT_NAMES.len(),
        "blends": BLEND_NAMES.len(),
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_secs": started.elapsed().as_secs(),
        "renders_completed": counters.completed.load(Ordering::Relaxed),
        "renders_failed": counters.failed.load(Ordering::Relaxed),
        "renders_cancelled": counters.renders_cancelled.load(Ordering::Relaxed),
        "previews_completed": counters.previews_completed.load(Ordering::Relaxed),
        "previews_failed": counters.previews_failed.load(Ordering::Relaxed),
        "previews_cancelled": counters.previews_cancelled.load(Ordering::Relaxed),
    })
    .to_string();
    let _ = request.respond(json_response(200, body));
}

/// one accumulator frame as a ~400px-wide JPEG part body: u8
/// conversion (truncation, like the final pixels), CatmullRom
/// downscale (the core's resize, same filter as fit_array), then
/// the core's existing JPEG encoder at quality 92. a frame
/// already at or under 400px wide is encoded at native size —
/// never upscaled.
fn preview_jpeg(frame: &Frame) -> Result<Vec<u8>, String> {
    let rgb = frame.to_u8_trunc();
    let tw = frame.w.min(PREVIEW_WIDTH);
    let th = ((frame.h * tw) / frame.w).max(1);
    let small = if tw == frame.w {
        rgb
    } else {
        resize_rgb(&rgb, frame.w as u32, frame.h as u32, tw as u32, th as u32)
    };
    jpeg_encode(&small, tw as u32, th as u32)
}

/// a `Read` over a channel of byte chunks: each `read` drains
/// the current chunk, then blocks for the next one until the
/// deadline. EOF when the sender is dropped (the worker finished
/// the render and sent the closing delimiter, or failed). a
/// timeout is an io error — tiny_http aborts the response, so
/// the client sees a truncated stream rather than a hang.
struct ChannelReader {
    rx: mpsc::Receiver<Vec<u8>>,
    cur: Vec<u8>,
    pos: usize,
    deadline: Instant,
    done: bool,
}

impl ChannelReader {
    fn new(rx: mpsc::Receiver<Vec<u8>>, deadline: Instant) -> Self {
        ChannelReader {
            rx,
            cur: Vec::new(),
            pos: 0,
            deadline,
            done: false,
        }
    }
}

impl Read for ChannelReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.pos >= self.cur.len() {
            if self.done {
                return Ok(0);
            }
            let remaining = self.deadline.saturating_duration_since(Instant::now());
            match self.rx.recv_timeout(remaining) {
                Ok(chunk) => {
                    self.cur = chunk;
                    self.pos = 0;
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    return Err(io::Error::new(
                        io::ErrorKind::TimedOut,
                        "preview render timed out (over 60s)",
                    ));
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    self.done = true;
                    return Ok(0);
                }
            }
        }
        let n = std::cmp::min(buf.len(), self.cur.len() - self.pos);
        buf[..n].copy_from_slice(&self.cur[self.pos..self.pos + n]);
        self.pos += n;
        Ok(n)
    }
}

/// POST /preview: the same multipart request as /render, streamed
/// back per layer (see the module docstring). the job goes
/// through the same single-worker queue as /render, so a preview
/// never runs concurrently with another render. the response
/// starts streaming as soon as the first layer lands — the
/// headers go out before the render finishes, which is the
/// point, and also why a mid-render failure can only end the
/// stream early, never produce a clean error status.
fn handle_preview(
    mut request: tiny_http::Request,
    queue: &Arc<JobQueue>,
    counters: &Arc<Counters>,
) {
    let _ = counters;
    let mut body = Vec::new();
    let n = request
        .as_reader()
        .take(MAX_BODY + 1)
        .read_to_end(&mut body);
    let early_err: Option<String> = match n {
        Err(e) => Some(format!("could not read body: {e}")),
        Ok(n) if n as u64 > MAX_BODY => Some("body too large (max 80 MB)".to_string()),
        Ok(_) => None,
    };
    if let Some(e) = early_err {
        let _ = request.respond(error_response(400, &e));
        return;
    }
    let parsed = parse_render(&request, &body);
    let (image, width, height, steps, seed) = match parsed {
        Err(e) => {
            let _ = request.respond(error_response(400, &e));
            return;
        }
        Ok(v) => v,
    };
    // a random boundary: JPEG bytes could in principle contain a
    // fixed one, and the API parses on it — same property as the
    // request parser, but free to avoid here.
    let boundary = format!(
        "{:016x}{:016x}",
        rand::rng().random::<u64>(),
        rand::rng().random::<u64>()
    );
    let (tx, rx) = mpsc::channel();
    let session = session_header(&request);
    let job = Job::Preview {
        image,
        width,
        height,
        steps,
        seed,
        session,
        cancel: Arc::new(AtomicBool::new(false)),
        boundary: boundary.clone(),
        frames: tx,
    };
    queue.enqueue(job, counters);
    let reader = ChannelReader::new(rx, Instant::now() + RENDER_TIMEOUT);
    let content_type = format!("multipart/x-mixed-replace; boundary={boundary}");
    let resp = Response::new(
        tiny_http::StatusCode(200),
        vec![Header::from_bytes(&b"Content-Type"[..], content_type.as_bytes())
            .expect("boundary is ascii hex")],
        reader,
        None,
        None,
    )
    .with_chunked_threshold(0);
    let _ = request.respond(resp);
}

fn main() {
    let port: u16 = std::env::var("GIGGLE_RENDERER_PORT")
        .ok()
        .and_then(|p| p.parse().ok())
        .unwrap_or(DEFAULT_PORT);
    let addr = format!("127.0.0.1:{port}");
    let server = Server::http(&addr).unwrap_or_else(|e| {
        eprintln!("gigglebitch-renderer: cannot bind {addr}: {e}");
        std::process::exit(1);
    });
    let started = Instant::now();
    let counters = Arc::new(Counters {
        completed: AtomicU64::new(0),
        failed: AtomicU64::new(0),
        previews_completed: AtomicU64::new(0),
        previews_failed: AtomicU64::new(0),
        renders_cancelled: AtomicU64::new(0),
        previews_cancelled: AtomicU64::new(0),
    });
    // one worker, renders serialized. depth 1: one render in
    // flight, one queued — the peak stays one render's frames.
    // the queue (not a channel) is what lets a new job from the
    // same session abandon the in-flight and queued jobs (§2).
    let queue = Arc::new(JobQueue::new());
    let worker_queue = Arc::clone(&queue);
    let worker_counters = Arc::clone(&counters);
    std::thread::spawn(move || loop {
        let job = worker_queue.take();
        match job {
            Job::Render {
                image,
                width,
                height,
                steps,
                seed,
                session: _,
                cancel,
                reply,
            } => {
                // the buffered path has no preview hook, but the
                // cancel flag is checked at the hook points either
                // way (pipeline.rs), so a /render aborts between
                // layers exactly like a /preview.
                let result = render_pixels_with_preview(
                    &image, width, height, &steps, seed, None, Some(&cancel),
                )
                .map(|r| (r.pixels, r.warnings));
                if let Err(e) = &result {
                    if e == RENDER_CANCELLED {
                        // counted cancelled here, at the worker —
                        // the request thread answers 499 and counts
                        // nothing.
                        worker_counters
                            .renders_cancelled
                            .fetch_add(1, Ordering::Relaxed);
                    }
                }
                // the request thread may have timed out and gone away;
                // a failed send just drops the result.
                let _ = reply.send(result);
            }
            Job::Preview {
                image,
                width,
                height,
                steps,
                seed,
                session: _,
                cancel,
                boundary,
                frames,
            } => {
                    // the hook frames each layer's JPEG as a
                    // multipart part and sends it down the channel
                    // as it lands; the request thread streams those
                    // chunks out. the channel is unbounded, so the
                    // hook never blocks on a slow reader — the
                    // reader either keeps up or disconnects, and a
                    // disconnected reader just makes sends fail
                    // silently here. encoding failures are skipped:
                    // a layer with no frame is better than a dead
                    // stream, and the final part still lands.
                    let tx = frames.clone();
                    let b = boundary.clone();
                    let mut hook = |_idx: usize, frame: &Frame| {
                        if let Ok(jpeg) = preview_jpeg(frame) {
                            let mut chunk =
                                Vec::with_capacity(jpeg.len() + 128);
                            chunk.extend_from_slice(
                                format!(
                                    "--{b}\r\nContent-Type: image/jpeg\r\nContent-Length: {}\r\n\r\n",
                                    jpeg.len()
                                )
                                .as_bytes(),
                            );
                            chunk.extend_from_slice(&jpeg);
                            chunk.extend_from_slice(b"\r\n");
                            let _ = tx.send(chunk);
                        }
                    };
                    let result = render_pixels_with_preview(
                        &image,
                        width,
                        height,
                        &steps,
                        seed,
                        Some(&mut hook),
                        Some(&cancel),
                    );
                    match result {
                        Ok(r) => {
                            let mut tail =
                                Vec::with_capacity(r.pixels.len() + 256);
                            tail.extend_from_slice(
                                format!(
                                    "--{b}\r\nContent-Type: application/octet-stream\r\nContent-Length: {}\r\n\r\n",
                                    r.pixels.len()
                                )
                                .as_bytes(),
                            );
                            tail.extend_from_slice(&r.pixels);
                            tail.extend_from_slice(
                                format!("\r\n--{b}--\r\n").as_bytes(),
                            );
                            let _ = frames.send(tail);
                            worker_counters
                                .previews_completed
                                .fetch_add(1, Ordering::Relaxed);
                        }
                        Err(e) if e == RENDER_CANCELLED => {
                            // no final part: the client sees the
                            // stream end early. the request thread
                            // already sent 200, so there is no clean
                            // error status to give — the API treats
                            // a stream with no final part as a
                            // failed preview only when the request
                            // is still current (server.py checks
                            // the session). counted cancelled here,
                            // never failed.
                            worker_counters
                                .previews_cancelled
                                .fetch_add(1, Ordering::Relaxed);
                        }
                        Err(_) => {
                            // no final part: the client sees the
                            // stream end early. the request thread
                            // already sent 200, so there is no clean
                            // error status to give — the API treats
                            // a stream with no final part as a
                            // failed preview.
                            worker_counters
                                .previews_failed
                                .fetch_add(1, Ordering::Relaxed);
                        }
                    }
                    // `frames` drops here: the reader hits EOF.
                }
        }
        worker_queue.finish();
    });
    eprintln!("gigglebitch-renderer listening on {addr} (pid {})", std::process::id());
    for request in server.incoming_requests() {
        let queue = Arc::clone(&queue);
        let counters = Arc::clone(&counters);
        // the query string is not part of the route: /render?stream=1
        // is /render. strip it before matching.
        let path = request
            .url()
            .split('?')
            .next()
            .unwrap_or("")
            .to_string();
        std::thread::spawn(move || match (request.method(), path.as_str()) {
            (&Method::Get, "/health") => handle_health(request, started, &counters),
            (&Method::Post, "/render") => handle_render(request, &queue, &counters),
            (&Method::Post, "/preview") => handle_preview(request, &queue, &counters),
            _ => {
                let _ = request.respond(error_response(404, "unknown route"));
            }
        });
    }
}
