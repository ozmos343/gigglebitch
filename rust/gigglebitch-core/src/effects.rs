//! effect dispatch — the registry of effect names to implementations
//! (design §1, effects.rs).
//!
//! every effect has the same shape: it reads `ctx.input` (the
//! accumulator, read-only), writes its output into `ctx.out` (a
//! full frame — every pixel must be written), and may borrow the
//! pipeline's reusable scratch buffers. it never allocates a frame
//! of its own. the RNG streams are fixed: `rng` is the per-step
//! stream, `aux` the secondary stream (per-pixel randomness),
//! `jit` the ascii jitter stream. `history` is the `history[-2]`
//! snapshot (the state before the previous layer), or None when
//! there is no earlier state.
//!
//! unknown effect names are rejected with an error, never silently
//! ignored (design §6.1).

use crate::font::FontSet;
use crate::frame::{Frame, Scratch};
use crate::params::Params;
use crate::rng::StepRng;

pub mod ascii;
pub mod glitch1;
pub mod glitch2;
pub mod imagefx;
pub mod parity;

pub struct EffectCtx<'a> {
    /// the accumulator going into this step (read-only).
    pub input: &'a Frame,
    /// the effect output — every pixel must be written.
    pub out: &'a mut Frame,
    /// reusable scratch buffers owned by the pipeline.
    pub scratch: &'a mut Scratch,
    /// the per-step RNG stream.
    pub rng: &'a mut StepRng,
    /// the secondary stream ("aux") — per-pixel randomness.
    pub aux: &'a mut StepRng,
    /// the ascii jitter stream.
    pub jit: &'a mut StepRng,
    /// the history[-2] snapshot, or None on the first step.
    pub history: Option<&'a Frame>,
    /// the process-wide font set (ascii / ghost_ascii only).
    pub fonts: &'a FontSet,
    /// warnings the render produced (density drops, bag vs
    /// stochastic) — the pipeline returns them to the shim.
    pub warnings: &'a mut Vec<String>,
}

pub type EffectFn = fn(&mut EffectCtx, &Params) -> Result<(), String>;

/// the full effect registry: the 21 ported effects plus the 8
/// parity effects. the names must match `primitives.json` exactly
/// — the registry is the contract surface.
pub const EFFECT_NAMES: [&str; 29] = [
    "channel_shift",
    "scanline",
    "jpeg_corrupt",
    "ascii",
    "ghost_ascii",
    "pixel_sort",
    "block_displace",
    "channel_smear",
    "dither",
    "feedback",
    "sine_warp",
    "moire",
    "voronoi_shatter",
    "automata",
    "chroma_drift",
    "bit_plane",
    "hist_kidnap",
    "row_echo",
    "blur",
    "edges",
    "invert",
    "grayscale",
    "pixelate",
    "rotate",
    "mirror",
    "lcd",
    "polygon",
    "noise",
    "scan",
];

pub fn is_effect(name: &str) -> bool {
    EFFECT_NAMES.contains(&name)
}

pub fn apply_effect(name: &str, ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    let f: EffectFn = match name {
        "channel_shift" => glitch1::channel_shift,
        "scanline" => glitch1::scanline,
        "pixel_sort" => glitch1::pixel_sort,
        "block_displace" => glitch1::block_displace,
        "jpeg_corrupt" => glitch1::jpeg_corrupt,
        "channel_smear" => glitch1::channel_smear,
        "dither" => glitch1::dither,
        "row_echo" => glitch1::row_echo,
        "feedback" => glitch2::feedback,
        "sine_warp" => glitch2::sine_warp,
        "moire" => glitch2::moire,
        "voronoi_shatter" => glitch2::voronoi_shatter,
        "automata" => glitch2::automata,
        "chroma_drift" => glitch2::chroma_drift,
        "bit_plane" => glitch2::bit_plane,
        "hist_kidnap" => glitch2::hist_kidnap,
        "ascii" => ascii::ascii,
        "ghost_ascii" => ascii::ghost_ascii,
        "blur" => imagefx::blur,
        "edges" => imagefx::edges,
        "invert" => imagefx::invert,
        "grayscale" => parity::grayscale,
        "pixelate" => parity::pixelate,
        "rotate" => parity::rotate,
        "mirror" => parity::mirror,
        "lcd" => parity::lcd,
        "polygon" => parity::polygon,
        "noise" => parity::noise,
        "scan" => parity::scan,
        _ => return Err(format!("unknown effect {name:?}")),
    };
    f(ctx, params)
}

/// roll a full frame by (dy, dx) with toroidal wrap — the
/// `np.roll` rule. writes into `out`, which may be the same frame
/// as `input` only when the caller has already copied it (a roll
/// reads and writes overlapping regions, so in-place is wrong).
pub fn roll_frame(input: &Frame, out: &mut Frame, dy: isize, dx: isize) {
    let (w, h) = (input.w as isize, input.h as isize);
    for y in 0..input.h {
        for x in 0..input.w {
            let sx = (x as isize - dx).rem_euclid(w) as usize;
            let sy = (y as isize - dy).rem_euclid(h) as usize;
            for c in 0..3 {
                out.set(x, y, c, input.get(sx, sy, c));
            }
        }
    }
}
