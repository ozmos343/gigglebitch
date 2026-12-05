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
//! POST /render  {"image_b64": "<base64 raw RGB, w*h*3>",
//!                "width": 1920, "height": 1280,
//!                "steps": [{"op":"effect","effect":...,"params":{...},
//!                           "blend":"normal","opacity":1.0,"index":0},
//!                          {"op":"enter"}, {"op":"exit","blend":...}],
//!                "seed": 343}
//!          -> 200, Content-Type: application/octet-stream,
//!             body is the raw RGB pixels (w*h*3); the caller
//!             encodes PNG exactly as before (Pillow), so the
//!             sidecar needs no PNG encoder. warnings ride in
//!             X-Giggle-Warnings as a JSON array.
//!             errors: 400 JSON {"error": ...} for a bad request,
//!             504 JSON {"error": ...} when a render passes 60s.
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
//! 80 MB (4096x4096x3 raw is ~50 MB, base64 ~67 MB).
//!
//! port: 127.0.0.1:18081 by default (`GIGGLE_RENDERER_PORT`
//! overrides, for tests). the bind is always 127.0.0.1 — the
//! sidecar never listens on a public interface.

use std::io::Read;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant};

use base64::Engine;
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

fn parse_render(body: &[u8]) -> Result<(Vec<u8>, usize, usize, Vec<Step>, i64), String> {
    let v: serde_json::Value =
        serde_json::from_slice(body).map_err(|e| format!("bad json: {e}"))?;
    let d = v.as_object().ok_or("render body must be an object")?;
    let width = d
        .get("width")
        .and_then(|w| w.as_u64())
        .ok_or("render needs 'width'")? as usize;
    let height = d
        .get("height")
        .and_then(|h| h.as_u64())
        .ok_or("render needs 'height'")? as usize;
    if width == 0 || height == 0 || width > MAX_DIM || height > MAX_DIM {
        return Err(format!(
            "width/height must be 1..={MAX_DIM}, got {width}x{height}"
        ));
    }
    let seed = d
        .get("seed")
        .and_then(|s| s.as_i64())
        .ok_or("render needs 'seed'")?;
    let image_b64 = d
        .get("image_b64")
        .and_then(|s| s.as_str())
        .ok_or("render needs 'image_b64'")?;
    let image = base64::engine::general_purpose::STANDARD
        .decode(image_b64)
        .map_err(|e| format!("bad base64 image: {e}"))?;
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
        .ok_or("render needs 'steps'")?;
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
            match parse_render(&body) {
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
                                Response::from_data(pixels)
                                    .with_status_code(200)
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
        std::thread::spawn(move || match (request.method(), request.url()) {
            (&Method::Get, "/health") => handle_health(request, started, &counters),
            (&Method::Post, "/render") => handle_render(request, &jobs, &counters),
            _ => {
                let _ = request.respond(error_response(404, "unknown route"));
            }
        });
    }
}
