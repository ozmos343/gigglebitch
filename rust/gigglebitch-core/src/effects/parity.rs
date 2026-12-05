//! the glitché-parity effects (design §8, first build).
//!
//! these are new effects — they do not exist in the python engine,
//! so there is no python behaviour to port. the parameters below
//! are the rust build's definitions; they are recorded in
//! `primitives.json` (the registry) and in `PARAM_RANGES` in
//! `gigglebitch/dsl.py` with the same names, defaults and ranges.
//!
//! - grayscale: no params. desaturate by Rec.709 luminance.
//! - pixelate: `size` (int, default 8, 1–64) — downsample into
//!   blocks by taking one pixel per block, nearest-neighbour
//!   upsample (the design's description).
//! - rotate: `turns` (int, default 1, 0–3) — quarter-turns
//!   clockwise. a non-square image rotates to swapped dims and is
//!   resized back to the original shape with CatmullRom, the
//!   `fit_array` equivalent — the pipeline contract is
//!   same-shape-out.
//! - mirror: `axis` (enum horizontal|vertical, default
//!   horizontal) — a mirror fold: horizontal folds the left half
//!   onto the right (out[x] = in[min(x, w-1-x)]), vertical folds
//!   the top half onto the bottom.
//! - lcd: `copies` (int, default 3, 2–8), `offset` (float, default
//!   0.02, 0–0.2, % allowed) — multiple offset whole-image copies
//!   with colour shifts: copy i is rolled by
//!   (i - (copies-1)/2) * offset * w and its channels rotated by
//!   i mod 3, then all copies are averaged.
//! - polygon: `segments` (int, default 6, 3–12) — a kaleidoscope
//!   fold: the image is divided into `segments` angular wedges
//!   around the centre and each wedge is mirrored into the first.
//! - noise: `amount` (float, default 0.2, 0–1, % allowed) —
//!   uniform per-pixel, per-channel noise in [-amount, +amount],
//!   drawn from the aux stream. the `vhs` composite preset needs
//!   it.
//! - scan: `band` (int, default 48, 8–512 px), `length` (int,
//!   default 120, 0–512 px), `angle` (float, default 0, 0–360) —
//!   a swipe: a random horizontal band is smeared along `angle`
//!   by `length` px (shift-and-add, motion-blur style, confined
//!   to the band). this is the rust interpretation of glitché's
//!   scan (the map: "smears pixels along a swipe"); scanline /
//!   row_echo / channel_smear are adjacent, not the same.
//!
//! deferred (design §8): the 3D luminance family and liquify.
//! blocked on oz's screen recording, do not guess: burn, fill,
//! gradient, purple, color, and glitché's `blocks` preset (which
//! is unrelated to gigglebitch's blocks feature — never use the
//! bare word "blocks" for it).

use std::f64::consts::PI;

use rand::Rng;

use crate::effects::EffectCtx;
use crate::params::Params;
use crate::resize::resize_f32;
use crate::rng::StepRngExt;

/// copy the input frame into the output unchanged.
fn copy_input(ctx: &mut EffectCtx) {
    ctx.out.data.copy_from_slice(&ctx.input.data);
}

pub fn grayscale(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&[])?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    for y in 0..h {
        for x in 0..w {
            // Rec.709 luminance, same value in all 3 channels.
            let l = (0.2126 * ctx.input.get(x, y, 0) as f64
                + 0.7152 * ctx.input.get(x, y, 1) as f64
                + 0.0722 * ctx.input.get(x, y, 2) as f64) as f32;
            for c in 0..3 {
                ctx.out.set(x, y, c, l);
            }
        }
    }
    Ok(())
}

pub fn pixelate(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["size"])?;
    let size = params.i64("size", 8)?.max(1) as usize;
    let (w, h) = (ctx.input.w, ctx.input.h);
    for y in 0..h {
        for x in 0..w {
            // one pixel per size x size block — the block's
            // top-left pixel — nearest-neighbour upsampled.
            let (sx, sy) = ((x / size) * size, (y / size) * size);
            for c in 0..3 {
                ctx.out.set(x, y, c, ctx.input.get(sx, sy, c));
            }
        }
    }
    Ok(())
}

pub fn rotate(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["turns"])?;
    let turns = params.i64("turns", 1)?;
    let t = turns.rem_euclid(4);
    let (w, h) = (ctx.input.w, ctx.input.h);
    match t {
        0 => copy_input(ctx),
        2 => {
            // 180 degrees: same dims, no resize needed.
            for y in 0..h {
                for x in 0..w {
                    for c in 0..3 {
                        ctx.out.set(x, y, c, ctx.input.get(w - 1 - x, h - 1 - y, c));
                    }
                }
            }
        }
        1 | 3 => {
            // quarter-turn: the rotated frame has swapped dims
            // (h, w). dest(xd, yd) for a clockwise turn is
            // src(w-1-yd, xd); counter-clockwise (3 turns) is
            // src(yd, h-1-xd).
            let rot = ctx.scratch.frame(h, w);
            for yd in 0..w {
                for xd in 0..h {
                    let (sx, sy) = if t == 1 {
                        (w - 1 - yd, xd)
                    } else {
                        (yd, h - 1 - xd)
                    };
                    for c in 0..3 {
                        rot.set(xd, yd, c, ctx.input.get(sx, sy, c));
                    }
                }
            }
            if w == h {
                // square: no resize, the rotation is exact.
                ctx.out.data.copy_from_slice(&rot.data);
            } else {
                // pipeline contract is same-shape-out: resize the
                // swapped-dims frame back to (w, h) with
                // CatmullRom (the fit_array equivalent).
                let back = resize_f32(&rot.data, h, w, w, h);
                ctx.out.data.copy_from_slice(&back);
            }
        }
        _ => unreachable!("rem_euclid(4) is 0..4"),
    }
    Ok(())
}

pub fn mirror(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["axis"])?;
    let axis = params.string("axis", "horizontal")?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    match axis.as_str() {
        "horizontal" => {
            // fold the left half onto the right.
            for y in 0..h {
                for x in 0..w {
                    let sx = x.min(w - 1 - x);
                    for c in 0..3 {
                        ctx.out.set(x, y, c, ctx.input.get(sx, y, c));
                    }
                }
            }
        }
        "vertical" => {
            // fold the top half onto the bottom.
            for y in 0..h {
                for x in 0..w {
                    let sy = y.min(h - 1 - y);
                    for c in 0..3 {
                        ctx.out.set(x, y, c, ctx.input.get(x, sy, c));
                    }
                }
            }
        }
        _ => return Err(format!("unknown mirror axis {axis:?}")),
    }
    Ok(())
}

pub fn lcd(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["copies", "offset"])?;
    let copies = params.i64("copies", 3)?.max(1);
    let offset = params.f64("offset", 0.02)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    // copy i (0..copies) is the input rolled horizontally by
    // dx_i = round((i - (copies-1)/2) * offset * w) with wrap,
    // and its channels rotated by i mod 3: channel c of the copy
    // comes from channel (c+i)%3 of the input. out is the mean
    // of all copies — accumulate into out (zeroed first).
    ctx.out.fill(0.0);
    for i in 0..copies {
        let dx = ((i as f64 - (copies - 1) as f64 / 2.0) * offset * w as f64).round() as isize;
        let rot = (i % 3) as usize;
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    let src_c = (c + rot) % 3;
                    let v = ctx.input.get_wrap(x as isize - dx, y as isize, src_c);
                    let cur = ctx.out.get(x, y, c);
                    ctx.out.set(x, y, c, cur + v);
                }
            }
        }
    }
    let n = copies as f32;
    for v in ctx.out.data.iter_mut() {
        *v /= n;
    }
    Ok(())
}

pub fn polygon(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["segments"])?;
    let segments = params.i64("segments", 6)?.max(1);
    let (w, h) = (ctx.input.w, ctx.input.h);
    // kaleidoscope fold around the image centre.
    //
    // the fold math: for each pixel, take its polar coordinates
    // (r, theta) from the centre, with theta normalised to
    // [0, 2*pi). the circle is divided into `segments` wedges
    // of width wedge = 2*pi/segments. wedge k = floor(theta /
    // wedge) covers [k*wedge, (k+1)*wedge); the pixel's position
    // inside its wedge is phi = theta - k*wedge. even wedges
    // keep phi, odd wedges are mirrored (phi -> wedge - phi),
    // so every wedge maps onto the first wedge [0, wedge) —
    // adjacent wedges are mirror images of each other, which is
    // what makes the kaleidoscope seamless at the wedge seams.
    // the source pixel is then sampled at the same radius r and
    // the folded angle phi, nearest-neighbour (round to int
    // coords, edge-clamped). pixels at the centre have r = 0,
    // so the angle is irrelevant and they sample the centre.
    let wedge = 2.0 * PI / segments as f64;
    let cx = (w - 1) as f64 / 2.0;
    let cy = (h - 1) as f64 / 2.0;
    for y in 0..h {
        for x in 0..w {
            let dx = x as f64 - cx;
            let dy = y as f64 - cy;
            let r = dx.hypot(dy);
            let mut theta = dy.atan2(dx);
            if theta < 0.0 {
                theta += 2.0 * PI;
            }
            let k = (theta / wedge).floor() as i64;
            let mut phi = theta - k as f64 * wedge;
            if k % 2 != 0 {
                phi = wedge - phi;
            }
            let sx = (cx + r * phi.cos()).round() as isize;
            let sy = (cy + r * phi.sin()).round() as isize;
            let sxc = sx.clamp(0, w as isize - 1) as usize;
            let syc = sy.clamp(0, h as isize - 1) as usize;
            for c in 0..3 {
                ctx.out.set(x, y, c, ctx.input.get(sxc, syc, c));
            }
        }
    }
    Ok(())
}

pub fn noise(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["amount"])?;
    let amount = params.f64("amount", 0.2)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    for y in 0..h {
        for x in 0..w {
            for c in 0..3 {
                // uniform per-pixel, per-channel draw from the
                // aux stream: [0, 1) mapped to [-amount, +amount].
                // the pipeline clips the result to [0, 1].
                let u: f64 = ctx.aux.random();
                let n = ((u * 2.0 - 1.0) * amount) as f32;
                ctx.out.set(x, y, c, ctx.input.get(x, y, c) + n);
            }
        }
    }
    Ok(())
}

pub fn scan(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["band", "length", "angle"])?;
    let band = params.i64("band", 48)?.max(0) as usize;
    let length = params.i64("length", 120)?;
    let angle = params.f64("angle", 0.0)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    if length <= 0 {
        copy_input(ctx);
        return Ok(());
    }
    // the band starts at a random row (step rng), height `band`,
    // clipped to the image.
    let band_y = ctx.rng.randrange(0, h as i64) as usize;
    let band_end = (band_y + band).min(h);
    // within the band only, the motion-blur shift-and-add: the
    // mean of 2k+1 samples along the angle line, k = length,
    // edge-replicated reads. outside the band, out = input.
    let k = length;
    let th = angle.to_radians();
    let (dx, dy) = (th.cos(), th.sin());
    let n = (2 * k + 1) as f64;
    for y in 0..h {
        for x in 0..w {
            if y < band_y || y >= band_end {
                for c in 0..3 {
                    ctx.out.set(x, y, c, ctx.input.get(x, y, c));
                }
                continue;
            }
            for c in 0..3 {
                let mut acc = 0.0f64;
                for t in -k..=k {
                    let ox = (t as f64 * dx).round() as isize;
                    let oy = (t as f64 * dy).round() as isize;
                    acc += ctx
                        .input
                        .get_edge(x as isize + ox, y as isize + oy, c)
                        as f64;
                }
                ctx.out.set(x, y, c, (acc / n) as f32);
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

    /// a small frame with distinct values in every pixel/channel.
    fn distinct_frame(w: usize, h: usize) -> Frame {
        let mut f = Frame::new(w, h);
        for (i, v) in f.data.iter_mut().enumerate() {
            *v = ((i * 37 + 11) % 251) as f32 / 251.0;
        }
        f
    }

    fn mean(f: &Frame) -> f32 {
        f.data.iter().sum::<f32>() / f.data.len() as f32
    }

    #[test]
    fn grayscale_matches_rec709_and_has_equal_channels() {
        let f = distinct_frame(6, 5);
        let out = run_fx(&f, &Params::default(), grayscale, "grayscale");
        for y in 0..5 {
            for x in 0..6 {
                let l = 0.2126 * f.get(x, y, 0) as f64
                    + 0.7152 * f.get(x, y, 1) as f64
                    + 0.0722 * f.get(x, y, 2) as f64;
                assert!((out.get(x, y, 0) as f64 - l).abs() < 1e-6);
                assert_eq!(out.get(x, y, 0), out.get(x, y, 1));
                assert_eq!(out.get(x, y, 0), out.get(x, y, 2));
            }
        }
    }

    #[test]
    fn pixelate_size_one_is_identity() {
        let f = distinct_frame(6, 5);
        let out = run_fx(
            &f,
            &params_of(&[("size", ParamValue::Int(1))]),
            pixelate,
            "pixelate",
        );
        assert_eq!(f.data, out.data);
    }

    #[test]
    fn pixelate_samples_block_top_left() {
        let f = distinct_frame(4, 4);
        let out = run_fx(
            &f,
            &params_of(&[("size", ParamValue::Int(2))]),
            pixelate,
            "pixelate",
        );
        for c in 0..3 {
            assert_eq!(out.get(1, 0, c), f.get(0, 0, c));
            assert_eq!(out.get(3, 2, c), f.get(2, 2, c));
            assert_eq!(out.get(3, 3, c), f.get(2, 2, c));
            assert_eq!(out.get(0, 3, c), f.get(0, 2, c));
        }
    }

    #[test]
    fn rotate_four_turns_is_identity() {
        let f = distinct_frame(5, 3);
        let out = run_fx(
            &f,
            &params_of(&[("turns", ParamValue::Int(4))]),
            rotate,
            "rotate",
        );
        assert_eq!(f.data, out.data);
    }

    #[test]
    fn rotate_one_then_three_turns_is_identity_on_square() {
        let f = distinct_frame(4, 4);
        let once = run_fx(
            &f,
            &params_of(&[("turns", ParamValue::Int(1))]),
            rotate,
            "rotate",
        );
        let back = run_fx(
            &once,
            &params_of(&[("turns", ParamValue::Int(3))]),
            rotate,
            "rotate",
        );
        assert_eq!(f.data, back.data);
    }

    #[test]
    fn rotate_two_turns_is_180_degrees() {
        let f = distinct_frame(5, 3);
        let out = run_fx(
            &f,
            &params_of(&[("turns", ParamValue::Int(2))]),
            rotate,
            "rotate",
        );
        for c in 0..3 {
            assert_eq!(out.get(0, 0, c), f.get(4, 2, c));
            assert_eq!(out.get(4, 2, c), f.get(0, 0, c));
        }
    }

    #[test]
    fn rotate_one_turn_resizes_back_to_original_shape() {
        // non-square: the rotated frame is swapped dims, but the
        // output must be the original shape.
        let f = distinct_frame(6, 4);
        let out = run_fx(
            &f,
            &params_of(&[("turns", ParamValue::Int(1))]),
            rotate,
            "rotate",
        );
        assert_eq!((out.w, out.h), (6, 4));
    }

    #[test]
    fn mirror_folds_left_onto_right() {
        let f = distinct_frame(6, 4);
        let out = run_fx(
            &f,
            &params_of(&[("axis", ParamValue::Str("horizontal".to_string()))]),
            mirror,
            "mirror",
        );
        for y in 0..4 {
            for c in 0..3 {
                // left half unchanged, right half mirrors it.
                assert_eq!(out.get(0, y, c), f.get(0, y, c));
                assert_eq!(out.get(5, y, c), f.get(0, y, c));
                assert_eq!(out.get(4, y, c), f.get(1, y, c));
            }
        }
    }

    #[test]
    fn mirror_is_idempotent_not_identity() {
        // a fold is not an involution: folding twice gives the
        // same folded image, not the original. pin that.
        let f = distinct_frame(6, 4);
        let p = params_of(&[("axis", ParamValue::Str("horizontal".to_string()))]);
        let once = run_fx(&f, &p, mirror, "mirror");
        let twice = run_fx(&once, &p, mirror, "mirror");
        assert_eq!(once.data, twice.data);
        assert_ne!(f.data, once.data);
    }

    #[test]
    fn mirror_vertical_folds_top_onto_bottom() {
        let f = distinct_frame(4, 6);
        let out = run_fx(
            &f,
            &params_of(&[("axis", ParamValue::Str("vertical".to_string()))]),
            mirror,
            "mirror",
        );
        for x in 0..4 {
            for c in 0..3 {
                assert_eq!(out.get(x, 5, c), f.get(x, 0, c));
                assert_eq!(out.get(x, 0, c), f.get(x, 0, c));
            }
        }
    }

    #[test]
    fn lcd_differs_but_keeps_mean_brightness() {
        // a red ramp: channel rotation + rolls must change pixels,
        // but rolls and channel permutations preserve the mean.
        let mut f = Frame::new(16, 8);
        for y in 0..8 {
            for x in 0..16 {
                f.set(x, y, 0, x as f32 / 15.0);
                f.set(x, y, 1, 0.0);
                f.set(x, y, 2, 0.0);
            }
        }
        let out = run_fx(
            &f,
            &params_of(&[
                ("copies", ParamValue::Int(2)),
                ("offset", ParamValue::Float(0.02)),
            ]),
            lcd,
            "lcd",
        );
        let max_diff = f
            .data
            .iter()
            .zip(out.data.iter())
            .map(|(a, b)| (a - b).abs())
            .fold(0.0f32, f32::max);
        assert!(max_diff > 0.01, "lcd should change the image");
        assert!(
            (mean(&f) - mean(&out)).abs() < 1e-4,
            "mean {} vs {}",
            mean(&f),
            mean(&out)
        );
    }

    #[test]
    fn polygon_output_values_all_come_from_input() {
        let f = distinct_frame(9, 7);
        let out = run_fx(
            &f,
            &params_of(&[("segments", ParamValue::Int(6))]),
            polygon,
            "polygon",
        );
        // nearest sampling: every output value is verbatim an
        // input value.
        for &v in out.data.iter() {
            assert!(f.data.contains(&v), "output value {v} not in input");
        }
    }

    #[test]
    fn noise_amount_zero_is_identity() {
        let f = distinct_frame(6, 5);
        let out = run_fx(
            &f,
            &params_of(&[("amount", ParamValue::Float(0.0))]),
            noise,
            "noise",
        );
        assert_eq!(f.data, out.data);
    }

    #[test]
    fn noise_stays_within_amount_and_changes_pixels() {
        let mut f = Frame::new(8, 8);
        f.fill(0.5);
        let amount = 0.2f32;
        let out = run_fx(
            &f,
            &params_of(&[("amount", ParamValue::Float(amount as f64))]),
            noise,
            "noise",
        );
        let mut changed = false;
        for (a, b) in f.data.iter().zip(out.data.iter()) {
            assert!((*b - *a).abs() <= amount + 1e-6, "{b} vs {a}");
            if (b - a).abs() > 1e-6 {
                changed = true;
            }
        }
        assert!(changed, "noise should change pixels");
    }

    #[test]
    fn noise_is_deterministic_for_a_step() {
        let f = distinct_frame(6, 5);
        let p = params_of(&[("amount", ParamValue::Float(0.2))]);
        let a = run_fx(&f, &p, noise, "noise");
        let b = run_fx(&f, &p, noise, "noise");
        assert_eq!(a.data, b.data);
    }

    #[test]
    fn scan_length_zero_is_identity() {
        let f = distinct_frame(8, 8);
        let out = run_fx(
            &f,
            &params_of(&[
                ("band", ParamValue::Int(4)),
                ("length", ParamValue::Int(0)),
                ("angle", ParamValue::Float(30.0)),
            ]),
            scan,
            "scan",
        );
        assert_eq!(f.data, out.data);
    }

    #[test]
    fn scan_only_touches_its_band() {
        let f = distinct_frame(12, 16);
        let p = params_of(&[
            ("band", ParamValue::Int(4)),
            ("length", ParamValue::Int(3)),
            ("angle", ParamValue::Float(0.0)),
        ]);
        // replicate the band draw: the effect's first step-rng
        // draw is randrange(0, h).
        let mut probe = step_rng(343, 0, "scan");
        let band_y = probe.randrange(0, 16) as usize;
        let band_end = (band_y + 4).min(16);
        let out = run_fx(&f, &p, scan, "scan");
        for y in 0..16 {
            for x in 0..12 {
                for c in 0..3 {
                    if y < band_y || y >= band_end {
                        assert_eq!(out.get(x, y, c), f.get(x, y, c));
                    }
                }
            }
        }
        // and the band itself is smeared, not copied: a
        // horizontal smear of a varying row changes pixels.
        let mut band_changed = false;
        for y in band_y..band_end {
            for x in 0..12 {
                for c in 0..3 {
                    if (out.get(x, y, c) - f.get(x, y, c)).abs() > 1e-6 {
                        band_changed = true;
                    }
                }
            }
        }
        assert!(band_changed, "band should be smeared");
    }

    #[test]
    fn scan_is_deterministic() {
        let f = distinct_frame(12, 16);
        let p = params_of(&[
            ("band", ParamValue::Int(4)),
            ("length", ParamValue::Int(3)),
            ("angle", ParamValue::Float(45.0)),
        ]);
        let a = run_fx(&f, &p, scan, "scan");
        let b = run_fx(&f, &p, scan, "scan");
        assert_eq!(a.data, b.data);
    }
}
