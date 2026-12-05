//! blur, edges, invert (design §5).
//!
//! blur modes: gaussian (separable kernel), box (separable box
//! mean), motion (shift-and-add along the angle — the python
//! implementation already uses f32, port its shape, including the
//! edge-replicated padding), radial (average of 10 rescaled copies
//! from the centre, bicubic resample). gaussian/box go through u8
//! quantization in python (truncate to u8, filter, back to f32) —
//! port that, it is part of the look. no RNG anywhere in blur.
//!
//! edges modes: sobel / scharr / prewitt / roberts / laplacian.
//! kernels and normalisation constants are in
//! `gigglebitch/filters/glitch.py`, `EdgeDetect.KERNELS` — port
//! them verbatim as data. edge-replicated padding (no wrap).
//! magnitudes normalised by each kernel's theoretical max, so
//! threshold means the same thing in every mode; pixels below the
//! threshold are cut to black; invert flips the map.
//!
//! invert: `1.0 - x` per channel, no params. double invert is
//! identity — the invariant test pins it.

use crate::effects::EffectCtx;
use crate::frame::Frame;
use crate::params::Params;
use crate::resize::resize_rgb;

/// copy the input frame into the output unchanged.
fn copy_input(ctx: &mut EffectCtx) {
    ctx.out.data.copy_from_slice(&ctx.input.data);
}

/// the python u8 quantization: clip to [0, 1], scale to 255,
/// truncate toward zero (numpy `astype(np.uint8)`), back to f32.
#[inline]
fn quant_u8(v: f32) -> f32 {
    ((v.clamp(0.0, 1.0) * 255.0) as u8) as f32 / 255.0
}

/// separable convolution with a symmetric 1-D kernel, applied to
/// the u8-quantized input, edge-replicated padding. the horizontal
/// pass goes into a scratch plane, the vertical pass into `out`.
/// the kernel is f64 weights that sum to 1; accumulation is f64.
fn blur_separable(ctx: &mut EffectCtx, kernel: &[f64]) {
    let (w, h) = (ctx.input.w, ctx.input.h);
    let kr = (kernel.len() - 1) / 2;
    let plane = ctx.scratch.plane(w * h);
    for c in 0..3 {
        // horizontal pass: quantized input -> plane.
        for y in 0..h {
            for x in 0..w {
                let mut acc = 0.0f64;
                for (ki, &wk) in kernel.iter().enumerate() {
                    let sx = x as isize + ki as isize - kr as isize;
                    acc += wk * quant_u8(ctx.input.get_edge(sx, y as isize, c)) as f64;
                }
                plane[y * w + x] = acc as f32;
            }
        }
        // vertical pass: plane -> out, edge-replicated.
        for y in 0..h {
            for x in 0..w {
                let mut acc = 0.0f64;
                for (ki, &wk) in kernel.iter().enumerate() {
                    let sy =
                        (y as isize + ki as isize - kr as isize).clamp(0, h as isize - 1) as usize;
                    acc += wk * plane[sy * w + x] as f64;
                }
                ctx.out.set(x, y, c, acc as f32);
            }
        }
    }
}

/// motion blur: shift-and-add along the angle, exactly the
/// python `_motion` shape — k = round(radius) taps at
/// round(t * dx), round(t * dy) for t in -k..=k, averaged, over
/// an edge-padded f32 copy of the input (no u8 quantization
/// here: python's `_motion` takes the float array directly).
/// `out` is the accumulator (zeroed first); the padded copy
/// lives in the scratch frame. time grows linearly with radius.
fn blur_motion(ctx: &mut EffectCtx, r: f64, angle: f64) {
    let (w, h) = (ctx.input.w, ctx.input.h);
    let k = r.round() as i64;
    if k <= 0 {
        copy_input(ctx);
        return;
    }
    let th = angle.to_radians();
    let (dx, dy) = (th.cos(), th.sin());
    let pad = (k + 2) as usize;
    let (pw, ph) = (w + 2 * pad, h + 2 * pad);
    // edge-padded copy of the input in the scratch frame.
    let padded = ctx.scratch.frame(pw, ph);
    for y in 0..ph {
        for x in 0..pw {
            for c in 0..3 {
                padded.set(
                    x,
                    y,
                    c,
                    ctx.input
                        .get_edge(x as isize - pad as isize, y as isize - pad as isize, c),
                );
            }
        }
    }
    ctx.out.fill(0.0);
    let n = (2 * k + 1) as f32;
    for t in -k..=k {
        let ox = (t as f64 * dx).round() as isize;
        let oy = (t as f64 * dy).round() as isize;
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    let v = padded.get(
                        (x as isize + pad as isize + ox) as usize,
                        (y as isize + pad as isize + oy) as usize,
                        c,
                    );
                    let cur = ctx.out.get(x, y, c);
                    ctx.out.set(x, y, c, cur + v);
                }
            }
        }
    }
    for v in ctx.out.data.iter_mut() {
        *v = (*v / n).clamp(0.0, 1.0);
    }
}

/// radial blur: average K=10 copies scaled up from the centre,
/// the python `_radial` shape. radius is the farthest a corner
/// pixel moves, so the top scale is 1 + r / (centre-to-corner
/// distance). works on the u8 image (python builds the Pillow
/// image from the u8 array); each tap is resized with CatmullRom
/// and centre-cropped back to (w, h). accumulates in f32 in
/// `out` (zeroed first), then clip(acc / 10, 0, 255) / 255.
fn blur_radial(ctx: &mut EffectCtx, r: f64) {
    let (w, h) = (ctx.input.w, ctx.input.h);
    let u8buf: Vec<u8> = ctx
        .input
        .data
        .iter()
        .map(|&v| (v.clamp(0.0, 1.0) * 255.0) as u8)
        .collect();
    let maxd = ((w * w + h * h) as f64).sqrt() / 2.0;
    let top = 1.0 + r / maxd;
    ctx.out.fill(0.0);
    for i in 0..10 {
        let s = 1.0 + (top - 1.0) * (i as f64 / 9.0);
        if s <= 1.0 {
            for (idx, &b) in u8buf.iter().enumerate() {
                ctx.out.data[idx] += b as f32;
            }
            continue;
        }
        let bw = (w as f64 * s).round() as usize;
        let bh = (h as f64 * s).round() as usize;
        let big = resize_rgb(&u8buf, w as u32, h as u32, bw as u32, bh as u32);
        let (x0, y0) = ((bw - w) / 2, (bh - h) / 2);
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    let bv = big[((y0 + y) * bw + x0 + x) * 3 + c] as f32;
                    let cur = ctx.out.get(x, y, c);
                    ctx.out.set(x, y, c, cur + bv);
                }
            }
        }
    }
    for v in ctx.out.data.iter_mut() {
        *v = (*v / 10.0).clamp(0.0, 255.0) / 255.0;
    }
}

pub fn blur(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["mode", "radius", "angle"])?;
    let mode = params.string("mode", "gaussian")?;
    let radius = params.f64("radius", 8.0)?;
    let angle = params.f64("angle", 0.0)?;
    let r = radius.max(0.0);
    if r == 0.0 {
        copy_input(ctx);
        return Ok(());
    }
    match mode.as_str() {
        "gaussian" => {
            // separable gaussian, sigma = r, kernel truncated at
            // ceil(3*sigma) and normalized to sum 1.
            let sigma = r;
            let kr = (3.0 * sigma).ceil() as usize;
            let mut kernel: Vec<f64> = (0..=2 * kr)
                .map(|i| {
                    let d = i as f64 - kr as f64;
                    (-d * d / (2.0 * sigma * sigma)).exp()
                })
                .collect();
            let sum: f64 = kernel.iter().sum();
            for wk in kernel.iter_mut() {
                *wk /= sum;
            }
            blur_separable(ctx, &kernel);
        }
        "box" => {
            // separable box mean, kernel width 2*round(r)+1.
            let half = r.round() as usize;
            let width = 2 * half + 1;
            let kernel = vec![1.0 / width as f64; width];
            blur_separable(ctx, &kernel);
        }
        "motion" => blur_motion(ctx, r, angle),
        "radial" => blur_radial(ctx, r),
        // python's else branch: unknown mode returns the input.
        _ => copy_input(ctx),
    }
    Ok(())
}

// ----------------------------------------------------------------
// edges
// ----------------------------------------------------------------

// kernels and normalisation constants, ported verbatim as data
// from `EdgeDetect.KERNELS` in `gigglebitch/filters/glitch.py`.
// each entry is (gx, gy or None for laplacian, gmax): the max
// |gradient magnitude| for [0, 1] input, so the threshold means
// the same thing in every mode.
const SOBEL_GX: &[&[f64]] = &[&[-1.0, 0.0, 1.0], &[-2.0, 0.0, 2.0], &[-1.0, 0.0, 1.0]];
const SOBEL_GY: &[&[f64]] = &[&[-1.0, -2.0, -1.0], &[0.0, 0.0, 0.0], &[1.0, 2.0, 1.0]];
const SCHARR_GX: &[&[f64]] = &[&[-3.0, 0.0, 3.0], &[-10.0, 0.0, 10.0], &[-3.0, 0.0, 3.0]];
const SCHARR_GY: &[&[f64]] = &[&[-3.0, -10.0, -3.0], &[0.0, 0.0, 0.0], &[3.0, 10.0, 3.0]];
const PREWITT_GX: &[&[f64]] = &[&[-1.0, 0.0, 1.0], &[-1.0, 0.0, 1.0], &[-1.0, 0.0, 1.0]];
const PREWITT_GY: &[&[f64]] = &[&[-1.0, -1.0, -1.0], &[0.0, 0.0, 0.0], &[1.0, 1.0, 1.0]];
const ROBERTS_GX: &[&[f64]] = &[&[1.0, 0.0], &[0.0, -1.0]];
const ROBERTS_GY: &[&[f64]] = &[&[0.0, 1.0], &[-1.0, 0.0]];
const LAPLACIAN: &[&[f64]] = &[&[0.0, 1.0, 0.0], &[1.0, -4.0, 1.0], &[0.0, 1.0, 0.0]];

fn edge_kernels(
    mode: &str,
) -> Result<(&'static [&'static [f64]], Option<&'static [&'static [f64]]>, f64), String> {
    match mode {
        "sobel" => Ok((SOBEL_GX, Some(SOBEL_GY), 32f64.sqrt())),
        "scharr" => Ok((SCHARR_GX, Some(SCHARR_GY), 512f64.sqrt())),
        "prewitt" => Ok((PREWITT_GX, Some(PREWITT_GY), 18f64.sqrt())),
        "roberts" => Ok((ROBERTS_GX, Some(ROBERTS_GY), 2f64.sqrt())),
        "laplacian" => Ok((LAPLACIAN, None, 4.0)),
        _ => Err(format!("unknown edges mode {mode:?}")),
    }
}

/// convolve the luminance plane with a small kernel at (x, y).
/// reads are edge-replicated (`get_edge`), which is exactly the
/// shift-and-add over an edge-padded plane that python's `_conv`
/// does — the tap at (dy, dx) reads the pixel offset by
/// (dx - kw//2, dy - kh//2), clamped to the image.
fn conv(lum: &Frame, x: usize, y: usize, kernel: &[&[f64]]) -> f64 {
    let kh = kernel.len();
    let kw = kernel[0].len();
    let (ph, pw) = (kh / 2, kw / 2);
    let mut acc = 0.0f64;
    for (dy, row) in kernel.iter().enumerate() {
        for (dx, &k) in row.iter().enumerate() {
            if k != 0.0 {
                acc += k
                    * lum.get_edge(
                        x as isize + dx as isize - pw as isize,
                        y as isize + dy as isize - ph as isize,
                        0,
                    ) as f64;
            }
        }
    }
    acc
}

pub fn edges(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["mode", "threshold", "invert"])?;
    let mode = params.string("mode", "sobel")?;
    let threshold = params.f64("threshold", 0.1)?;
    let invert = params.bool("invert", false)?;
    let (gx_k, gy_k, gmax) = edge_kernels(&mode)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    // luminance: f64 mean per pixel, rounded back to f32 — the
    // python rule (`arr.mean(axis=2, dtype=float64).astype(f32)`).
    // held in channel 0 of the scratch frame so the convolution
    // can use the edge-replicated read.
    let lum = ctx.scratch.frame(w, h);
    for y in 0..h {
        for x in 0..w {
            lum.set(x, y, 0, ctx.input.lum_f64(x, y) as f32);
        }
    }
    for y in 0..h {
        for x in 0..w {
            let gx = conv(lum, x, y, gx_k);
            let mag = match gy_k {
                Some(gy) => {
                    let gyv = conv(lum, x, y, gy);
                    (gx * gx + gyv * gyv).sqrt() / gmax
                }
                // laplacian: no gy, magnitude is |lap| / gmax.
                None => gx.abs() / gmax,
            };
            let mut m = mag.clamp(0.0, 1.0);
            if m < threshold {
                m = 0.0;
            }
            if invert {
                m = 1.0 - m;
            }
            let mf = m as f32;
            for c in 0..3 {
                ctx.out.set(x, y, c, mf);
            }
        }
    }
    Ok(())
}

/// colour inversion: 255 minus the value on every channel. no
/// parameters — a partial inversion is the blend opacity.
/// the pattern implementation for the crate: the simplest effect,
/// kept as the reference for the shape every other effect follows.
pub fn invert(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&[])?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    for y in 0..h {
        for x in 0..w {
            for c in 0..3 {
                ctx.out.set(x, y, c, 1.0 - ctx.input.get(x, y, c));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::effects::EffectFn;
    use crate::frame::Frame;
    use crate::params::{ParamValue, Params};
    use crate::rng::{secondary_rng, step_rng, step_seed};
    use std::collections::HashMap;

    fn params_of(pairs: &[(&str, ParamValue)]) -> Params {
        Params {
            map: pairs
                .iter()
                .map(|(k, v)| (k.to_string(), v.clone()))
                .collect::<HashMap<_, _>>(),
        }
    }

    fn run_fx(input: &Frame, params: &Params, f: EffectFn, name: &str) -> Frame {
        let mut out = Frame::new(input.w, input.h);
        let mut scratch = crate::frame::Scratch::default();
        let mut rng = step_rng(343, 0, name);
        let mut aux = secondary_rng(step_seed(343, 0, name), "aux");
        let mut jit = secondary_rng(step_seed(343, 0, name), "jitter");
        let mut warnings = Vec::new();
        let fonts = crate::font::fonts();
        let mut ctx = EffectCtx {
            input,
            out: &mut out,
            scratch: &mut scratch,
            rng: &mut rng,
            aux: &mut aux,
            jit: &mut jit,
            history: None,
            fonts,
            warnings: &mut warnings,
        };
        f(&mut ctx, params).unwrap();
        out
    }

    /// a high-frequency pattern: checkerboard-ish, so blurring
    /// measurably reduces gradient energy.
    fn noisy_frame(w: usize, h: usize) -> Frame {
        let mut f = Frame::new(w, h);
        for y in 0..h {
            for x in 0..w {
                let v = (((x * 7 + y * 13) % 5) as f32) / 4.0;
                for c in 0..3 {
                    f.set(x, y, c, v);
                }
            }
        }
        f
    }

    /// gradient energy: sum of |neighbour differences|.
    fn gradient_energy(f: &Frame) -> f32 {
        let mut e = 0.0f32;
        for y in 0..f.h {
            for x in 0..f.w {
                if x + 1 < f.w {
                    e += (f.get(x + 1, y, 0) - f.get(x, y, 0)).abs();
                }
                if y + 1 < f.h {
                    e += (f.get(x, y + 1, 0) - f.get(x, y, 0)).abs();
                }
            }
        }
        e
    }

    /// half-black half-white step, vertical edge between x=3,4.
    fn step_frame() -> Frame {
        let mut f = Frame::new(8, 4);
        for y in 0..4 {
            for x in 0..8 {
                let v = if x < 4 { 0.0 } else { 1.0 };
                for c in 0..3 {
                    f.set(x, y, c, v);
                }
            }
        }
        f
    }

    #[test]
    fn invert_twice_is_identity() {
        let mut f = Frame::new(4, 3);
        for (i, v) in f.data.iter_mut().enumerate() {
            *v = (i as f32 * 0.07) % 1.0;
        }
        let once = run_fx(&f, &Params::default(), invert, "invert");
        let twice = run_fx(&once, &Params::default(), invert, "invert");
        for (a, b) in f.data.iter().zip(twice.data.iter()) {
            assert!((a - b).abs() < 1e-6, "{a} vs {b}");
        }
    }

    #[test]
    fn blur_radius_zero_is_identity() {
        let f = noisy_frame(16, 16);
        for mode in ["gaussian", "box", "motion", "radial"] {
            let p = params_of(&[
                ("mode", ParamValue::Str(mode.to_string())),
                ("radius", ParamValue::Float(0.0)),
            ]);
            let out = run_fx(&f, &p, blur, "blur");
            for (a, b) in f.data.iter().zip(out.data.iter()) {
                assert!((a - b).abs() < 1e-6, "{mode}: {a} vs {b}");
            }
        }
    }

    #[test]
    fn blur_is_deterministic() {
        let f = noisy_frame(16, 16);
        for mode in ["gaussian", "box", "motion", "radial"] {
            let p = params_of(&[
                ("mode", ParamValue::Str(mode.to_string())),
                ("radius", ParamValue::Float(3.0)),
                ("angle", ParamValue::Float(30.0)),
            ]);
            let a = run_fx(&f, &p, blur, "blur");
            let b = run_fx(&f, &p, blur, "blur");
            assert_eq!(a.data, b.data, "{mode} not deterministic");
        }
    }

    #[test]
    fn blur_radius_is_monotonic_for_gaussian() {
        let f = noisy_frame(16, 16);
        let e0 = gradient_energy(&f);
        let mk = |r: f64| {
            run_fx(
                &f,
                &params_of(&[
                    ("mode", ParamValue::Str("gaussian".to_string())),
                    ("radius", ParamValue::Float(r)),
                ]),
                blur,
                "blur",
            )
        };
        let e1 = gradient_energy(&mk(1.0));
        let e8 = gradient_energy(&mk(8.0));
        assert!(e1 < e0, "radius 1 should smooth: {e1} vs {e0}");
        assert!(e8 < e1, "radius 8 should smooth more: {e8} vs {e1}");
    }

    #[test]
    fn blur_box_and_radial_smooth_too() {
        let f = noisy_frame(16, 16);
        let e0 = gradient_energy(&f);
        for (mode, r) in [("box", 4.0), ("radial", 8.0), ("motion", 4.0)] {
            let out = run_fx(
                &f,
                &params_of(&[
                    ("mode", ParamValue::Str(mode.to_string())),
                    ("radius", ParamValue::Float(r)),
                    ("angle", ParamValue::Float(0.0)),
                ]),
                blur,
                "blur",
            );
            let e = gradient_energy(&out);
            assert!(e < e0, "{mode}: {e} vs {e0}");
        }
    }

    #[test]
    fn blur_motion_small_radius_is_identity() {
        // k = round(0.4) = 0 -> python's _motion returns the input.
        let f = noisy_frame(8, 8);
        let out = run_fx(
            &f,
            &params_of(&[
                ("mode", ParamValue::Str("motion".to_string())),
                ("radius", ParamValue::Float(0.4)),
                ("angle", ParamValue::Float(45.0)),
            ]),
            blur,
            "blur",
        );
        for (a, b) in f.data.iter().zip(out.data.iter()) {
            assert!((a - b).abs() < 1e-6, "{a} vs {b}");
        }
    }

    #[test]
    fn blur_unknown_mode_is_identity() {
        let f = noisy_frame(8, 8);
        let out = run_fx(
            &f,
            &params_of(&[
                ("mode", ParamValue::Str("sideways".to_string())),
                ("radius", ParamValue::Float(4.0)),
            ]),
            blur,
            "blur",
        );
        for (a, b) in f.data.iter().zip(out.data.iter()) {
            assert!((a - b).abs() < 1e-6, "{a} vs {b}");
        }
    }

    #[test]
    fn edges_sobel_detects_step_edge() {
        let f = step_frame();
        let out = run_fx(
            &f,
            &params_of(&[
                ("mode", ParamValue::Str("sobel".to_string())),
                ("threshold", ParamValue::Float(0.1)),
            ]),
            edges,
            "edges",
        );
        // flat areas are black after threshold.
        for y in 0..4 {
            assert_eq!(out.get(0, y, 0), 0.0);
            assert_eq!(out.get(2, y, 0), 0.0);
            assert_eq!(out.get(5, y, 0), 0.0);
            assert_eq!(out.get(7, y, 0), 0.0);
            // the edge columns are bright: gx = 4, mag = 4/sqrt(32).
            assert!(out.get(3, y, 0) > 0.5, "x=3: {}", out.get(3, y, 0));
            assert!(out.get(4, y, 0) > 0.5, "x=4: {}", out.get(4, y, 0));
            // all three channels carry the map.
            assert_eq!(out.get(3, y, 0), out.get(3, y, 1));
            assert_eq!(out.get(3, y, 0), out.get(3, y, 2));
        }
    }

    #[test]
    fn edges_threshold_cuts_weak_edges() {
        let f = step_frame();
        let out = run_fx(
            &f,
            &params_of(&[
                ("mode", ParamValue::Str("sobel".to_string())),
                ("threshold", ParamValue::Float(0.9)),
            ]),
            edges,
            "edges",
        );
        // 4/sqrt(32) ~= 0.707 < 0.9, so even the step is cut.
        for v in out.data.iter() {
            assert_eq!(*v, 0.0);
        }
    }

    #[test]
    fn edges_invert_flips_the_map() {
        let f = step_frame();
        let out = run_fx(
            &f,
            &params_of(&[
                ("mode", ParamValue::Str("sobel".to_string())),
                ("threshold", ParamValue::Float(0.1)),
                ("invert", ParamValue::Bool(true)),
            ]),
            edges,
            "edges",
        );
        // flat areas (0.0) become 1.0; the edge (~0.707) becomes ~0.293.
        assert_eq!(out.get(0, 0, 0), 1.0);
        assert!((out.get(3, 0, 0) - (1.0 - 4.0 / 32f32.sqrt())).abs() < 1e-5);
    }

    #[test]
    fn edges_laplacian_flat_is_black_and_deterministic() {
        let mut f = Frame::new(6, 6);
        f.fill(0.5);
        let p = params_of(&[("mode", ParamValue::Str("laplacian".to_string()))]);
        let out = run_fx(&f, &p, edges, "edges");
        for v in out.data.iter() {
            assert_eq!(*v, 0.0);
        }
        let out2 = run_fx(&f, &p, edges, "edges");
        assert_eq!(out.data, out2.data);
    }

    #[test]
    fn edges_all_modes_run_on_step() {
        let f = step_frame();
        for mode in ["sobel", "scharr", "prewitt", "roberts", "laplacian"] {
            let out = run_fx(
                &f,
                &params_of(&[
                    ("mode", ParamValue::Str(mode.to_string())),
                    ("threshold", ParamValue::Float(0.1)),
                ]),
                edges,
                "edges",
            );
            // some edge pixel is bright in every mode.
            assert!(
                out.data.iter().any(|&v| v > 0.1),
                "{mode} found no edge"
            );
        }
    }
}
