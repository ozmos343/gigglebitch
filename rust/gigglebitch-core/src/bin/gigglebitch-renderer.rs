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
//! responsive mid-render; render jobs go through a channel of
//! depth 1 (one in flight, one queued). a render past 60s gets a
//! 504 — the worker finishes the orphaned render in the
//! background (its work is bounded by the API's caps: 4096px, 20
//! layers), the process never hangs, and the next job proceeds.
//!
//! limits (same as the API, so the sidecar can't be used to bypass
//! them): image at most 4096x4096, at most 20 steps, body at most
//! 80 MB (4096x4096x3 raw is ~50 MB, plus the small meta part).
//!
//! port: 127.0.0.1:18081 by default (`GIGGLE_RENDERER_PORT`
//! overrides, for tests). the bind is always 127.0.0.1 — the
//! sidecar never listens on a public interface.

use std::io::Read;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant};

use gigglebitch_core::{render_pixels, Step, BLEND_NAMES, EFFECT_NAMES};
use tiny_http::{Header, Method, Response, Server};

const DEFAULT_PORT: u16 = 18081;
const RENDER_TIMEOUT: Duration = Duration::from_secs(60);
const MAX_DIM: usize = 4096;
const MAX_STEPS: usize = 20;
const MAX_BODY: u64 = 80 * 1024 * 1024;

struct Job {
    image: Vec<u8>,
    width: usize,
    height: usize,
    steps: Vec<Step>,
    seed: i64,
    reply: mpsc::Sender<Result<(Vec<u8>, Vec<String>), String>>,
}

struct Counters {
    completed: AtomicU64,
    failed: AtomicU64,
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
    if steps_v.len() > MAX_STEPS {
        return Err(format!(
            "at most {MAX_STEPS} steps, got {}",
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
    jobs: &mpsc::SyncSender<Job>,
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
                    let job = Job {
                        image,
                        width,
                        height,
                        steps,
                        seed,
                        reply: tx,
                    };
                    // one queued job max; a second sender blocks
                    // until the worker takes the queued one.
                    if jobs.send(job).is_err() {
                        error_response(503, "renderer shutting down")
                    } else {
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
                                counters.failed.fetch_add(1, Ordering::Relaxed);
                                error_response(400, &e)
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
    })
    .to_string();
    let _ = request.respond(json_response(200, body));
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
    });
    // one worker, renders serialized. depth 1: one render in
    // flight, one queued — the peak stays one render's frames.
    let (jobs_tx, jobs_rx) = mpsc::sync_channel::<Job>(1);
    std::thread::spawn(move || {
        while let Ok(job) = jobs_rx.recv() {
            let result = render_pixels(&job.image, job.width, job.height, &job.steps, job.seed)
                .map(|r| (r.pixels, r.warnings));
            // the request thread may have timed out and gone away;
            // a failed send just drops the result.
            let _ = job.reply.send(result);
        }
    });
    eprintln!("gigglebitch-renderer listening on {addr} (pid {})", std::process::id());
    for request in server.incoming_requests() {
        let jobs = jobs_tx.clone();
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
            (&Method::Post, "/render") => handle_render(request, &jobs, &counters),
            _ => {
                let _ = request.respond(error_response(404, "unknown route"));
            }
        });
    }
}
