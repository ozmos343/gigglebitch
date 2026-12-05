//! the glitch effects, first half (design §5).
//!
//! each function ports one python effect from
//! `gigglebitch/filters/glitch.py` — behaviour, not bits. the
//! python file is the reference; read it before implementing.
//! conventions for every function here:
//! - read from `ctx.input`, write every pixel of `ctx.out`.
//! - `ctx.rng` is the per-step stream (param-level draws, in the
//!   same order python draws them); `ctx.aux` is the secondary
//!   stream (per-pixel randomness); `ctx.jit` is ascii-only.
//! - use `ctx.scratch` for temporaries, never allocate a frame.
//! - rolls wrap (np.roll); `roll_frame` in effects.rs does a
//!   full-frame toroidal roll.
//! - validate params with `params.check_known(&[...])` first, so
//!   an unknown param errors instead of being ignored.

use crate::effects::EffectCtx;
use crate::frame::Scratch;
use crate::jpeg::{jpeg_decode, jpeg_encode};
use crate::params::Params;
use crate::rng::StepRngExt;

pub fn channel_shift(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["amount"])?;
    let amount = params.f64("amount", 0.02)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    for c in 0..3 {
        // dx drawn before dy, per channel, c = 0, 1, 2 — the
        // python order. `as isize` truncates toward zero like
        // python's int().
        let dx = (ctx.rng.uniform(-amount, amount) * w as f64) as isize;
        let dy = (ctx.rng.uniform(-amount, amount) * h as f64 * 0.3) as isize;
        // rolls are from the ORIGINAL arr, not from out.
        for y in 0..h {
            for x in 0..w {
                let v = ctx.input.get_wrap(x as isize - dx, y as isize - dy, c);
                ctx.out.set(x, y, c, v);
            }
        }
    }
    Ok(())
}

pub fn scanline(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["bands"])?;
    let bands = params.i64("bands", 12)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    ctx.out.copy_from_frame(ctx.input);
    for _ in 0..bands {
        let y = ctx.rng.randrange_n(h as i64) as usize;
        let bh = ctx.rng.randrange(1, (h as i64 / 30).max(2)) as usize;
        let shift = (ctx.rng.uniform(-0.15, 0.15) * w as f64) as isize;
        if shift == 0 {
            continue; // a roll by 0 is a no-op
        }
        // rolls are cumulative on the CURRENT out, band by band;
        // each row is copied to scratch first so the in-row shift
        // never reads a pixel it already overwrote.
        let y_end = (y + bh).min(h);
        for yy in y..y_end {
            let row = ctx.scratch.plane(w * 3);
            for x in 0..w {
                for c in 0..3 {
                    row[x * 3 + c] = ctx.out.get(x, yy, c);
                }
            }
            for x in 0..w {
                let sx = (x as isize - shift).rem_euclid(w as isize) as usize;
                for c in 0..3 {
                    let v = row[sx * 3 + c];
                    ctx.out.set(x, yy, c, v);
                }
            }
        }
    }
    Ok(())
}

pub fn pixel_sort(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["thresh", "axis"])?;
    let thresh = params.opt_f64("thresh")?;
    let axis = params.string("axis", "col")?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    let n = w * h * 3;
    // u8 first, exactly like python: (clip(arr, 0, 1) * 255) as u8.
    {
        let img = ctx.scratch.u8plane(n);
        for (i, v) in ctx.input.data.iter().enumerate() {
            img[i] = (v.clamp(0.0, 1.0) * 255.0) as u8;
        }
    }
    // the threshold draw happens only when thresh is unset, and
    // before the step draw — the python order.
    let t = match thresh {
        Some(t) => t,
        None => ctx.rng.uniform(80.0, 180.0),
    };
    let step = ctx.rng.randrange(1, 4) as usize;
    // the output is the u8 image as f32/255, with the sorted runs
    // rearranged on top of it.
    {
        let img = ctx.scratch.u8plane(n);
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    ctx.out.set(x, y, c, img[(y * w + x) * 3 + c] as f32 / 255.0);
                }
            }
        }
    }
    // scratch, sized up front: the u8 image, two u32 lanes (the
    // run positions in original order, and the same positions
    // sorted by luminance), and an f32 gather buffer for the
    // sorted pixels. destructuring the scratch gives three
    // disjoint borrows at once.
    let m = w.max(h);
    ctx.scratch.u8plane(n);
    ctx.scratch.u32plane(2 * m);
    ctx.scratch.plane(m * 3);
    let Scratch { u8a, u32a, f32a, .. } = &mut *ctx.scratch;
    let img: &[u8] = &u8a[..n];
    let (pos, rest) = u32a.split_at_mut(m);
    let ord = &mut rest[..m];
    let gather: &mut [f32] = &mut f32a[..m * 3];
    // luminance is the u8 mean, as f64 in python; comparing the
    // u8 sums orders identically and is exact.
    let lum_sum = |img: &[u8], x: usize, y: usize| -> u32 {
        let b = (y * w + x) * 3;
        img[b] as u32 + img[b + 1] as u32 + img[b + 2] as u32
    };
    if axis == "col" {
        for x in (0..w).step_by(step) {
            let mut count = 0usize;
            for y in 0..h {
                if lum_sum(img, x, y) as f64 / 3.0 > t {
                    pos[count] = y as u32;
                    count += 1;
                }
            }
            if count > 8 {
                ord[..count].copy_from_slice(&pos[..count]);
                // stable: ties resolve by index, as python's
                // kind="stable" argsort.
                ord[..count].sort_by(|&a, &b| {
                    lum_sum(img, x, a as usize).cmp(&lum_sum(img, x, b as usize))
                });
                for (i, &row) in ord[..count].iter().enumerate() {
                    let b = (row as usize * w + x) * 3;
                    gather[i * 3] = img[b] as f32;
                    gather[i * 3 + 1] = img[b + 1] as f32;
                    gather[i * 3 + 2] = img[b + 2] as f32;
                }
                // destination pos[i] (original order) takes the
                // pixel from ord[i] (sorted order) — pixels move
                // whole, all 3 channels together.
                for i in 0..count {
                    let row = pos[i] as usize;
                    for c in 0..3 {
                        ctx.out.set(x, row, c, gather[i * 3 + c] / 255.0);
                    }
                }
            }
        }
    } else {
        for y in (0..h).step_by(step) {
            let mut count = 0usize;
            for x in 0..w {
                if lum_sum(img, x, y) as f64 / 3.0 > t {
                    pos[count] = x as u32;
                    count += 1;
                }
            }
            if count > 8 {
                ord[..count].copy_from_slice(&pos[..count]);
                ord[..count].sort_by(|&a, &b| {
                    lum_sum(img, a as usize, y).cmp(&lum_sum(img, b as usize, y))
                });
                for (i, &col) in ord[..count].iter().enumerate() {
                    let b = (y * w + col as usize) * 3;
                    gather[i * 3] = img[b] as f32;
                    gather[i * 3 + 1] = img[b + 1] as f32;
                    gather[i * 3 + 2] = img[b + 2] as f32;
                }
                for i in 0..count {
                    let col = pos[i] as usize;
                    for c in 0..3 {
                        ctx.out.set(col, y, c, gather[i * 3 + c] / 255.0);
                    }
                }
            }
        }
    }
    Ok(())
}

pub fn block_displace(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["blocks"])?;
    let blocks = params.i64("blocks", 8)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    ctx.out.copy_from_frame(ctx.input);
    for _ in 0..blocks {
        let bw = ctx.rng.randrange((w as i64 / 20).max(2), (w as i64 / 4).max(3));
        let bh = ctx.rng.randrange((h as i64 / 40).max(2), (h as i64 / 8).max(3));
        // degenerate case (tiny images): no room to place a block
        // this size — python would raise on randrange(0, <=0), so
        // skip the iteration instead of drawing out of range.
        if w as i64 - bw <= 0 || h as i64 - bh <= 0 {
            continue;
        }
        let x = ctx.rng.randrange(0, w as i64 - bw) as usize;
        let y = ctx.rng.randrange(0, h as i64 - bh) as usize;
        let nx = ctx.rng.randrange(0, w as i64 - bw) as usize;
        let ny = ctx.rng.randrange(0, h as i64 - bh) as usize;
        let (bw, bh) = (bw as usize, bh as usize);
        // reads are from the CURRENT out (copies may be of
        // already-displaced content); the source block is staged
        // in scratch so overlapping source/target rects are safe.
        let blk = ctx.scratch.plane(bw * bh * 3);
        for yy in 0..bh {
            for xx in 0..bw {
                for c in 0..3 {
                    blk[(yy * bw + xx) * 3 + c] = ctx.out.get(x + xx, y + yy, c);
                }
            }
        }
        for yy in 0..bh {
            for xx in 0..bw {
                for c in 0..3 {
                    let v = blk[(yy * bw + xx) * 3 + c];
                    ctx.out.set(nx + xx, ny + yy, c, v);
                }
            }
        }
    }
    Ok(())
}

pub fn jpeg_corrupt(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["hits"])?;
    let hits = params.i64("hits", 12)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    let rgb = {
        let buf = ctx.scratch.u8plane(w * h * 3);
        for (i, v) in ctx.input.data.iter().enumerate() {
            buf[i] = (v.clamp(0.0, 1.0) * 255.0) as u8;
        }
        match jpeg_encode(&buf[..], w as u32, h as u32) {
            Ok(bytes) => bytes,
            Err(_) => {
                ctx.out.copy_from_frame(ctx.input);
                return Ok(());
            }
        }
    };
    // the count draw happens before the window check, as in python
    // (range(hits * randrange(1, 4)) is evaluated first).
    let n_hits = hits * ctx.rng.randrange(1, 4);
    let len = rgb.len() as i64;
    if len - 300 <= 400 {
        // the jpeg is too small for the corruption window — the
        // input comes back unchanged.
        ctx.out.copy_from_frame(ctx.input);
        return Ok(());
    }
    let mut data = rgb;
    for _ in 0..n_hits {
        let i = ctx.rng.randrange(400, len - 300) as usize;
        data[i] = ctx.rng.randrange_n(256) as u8;
    }
    match jpeg_decode(&data) {
        Ok((dec, dw, dh)) if dw as usize == w && dh as usize == h => {
            for (i, b) in dec.iter().enumerate() {
                ctx.out.data[i] = *b as f32 / 255.0;
            }
            Ok(())
        }
        // decode failure (or a size surprise): the exact fallback
        // is the input unchanged.
        _ => {
            ctx.out.copy_from_frame(ctx.input);
            Ok(())
        }
    }
}

/// sliding-window maximum over one line with wrap: out[i] is the
/// max of line[i], line[i-1], ..., line[i-w+1], indices modulo
/// the line length. a deque (ring buffer in `deque`, capacity at
/// least w) makes it one pass, no per-iteration allocation.
/// requires w <= line.len(); the caller shortcuts w > len to the
/// line max, where the window covers the whole line anyway.
fn sliding_max_wrap(line: &[f32], w: usize, out: &mut [f32], deque: &mut [u32]) {
    let n = line.len();
    let cap = deque.len();
    let at = |j: usize| line[j % n];
    let mut head = 0usize;
    let mut len = 0usize;
    for j in 0..2 * n {
        let v = at(j);
        while len > 0 {
            let back = deque[(head + len - 1) % cap];
            if at(back as usize) <= v {
                len -= 1;
            } else {
                break;
            }
        }
        deque[(head + len) % cap] = j as u32;
        len += 1;
        if deque[head] as i64 <= j as i64 - w as i64 {
            head = (head + 1) % cap;
            len -= 1;
        }
        if j >= n {
            out[j - n] = at(deque[head] as usize);
        }
    }
}

/// uniform-kernel convolution, np.convolve mode="same": the
/// kernel is centred on each output pixel and the edges are
/// ZERO-padded (not wrapped). output[i] is the mean of
/// line[i+s-w+1 .. i+s] with s=(w-1)/2 — for odd w that is the
/// symmetric window [i-(w-1)/2, i+(w-1)/2]; for even w it is
/// [i-w/2, i+w/2-1], one left of symmetric, which is numpy's
/// rule (verified against np.convolve Dec 5, 2026 — the earlier
/// comment here claimed [i-(w/2-1), i+w/2], which is wrong; the
/// code always implemented the numpy window). one sliding sum,
/// O(n), in float64 so the accumulation order is fixed and
/// dispatch-independent.
fn sliding_mean_same(line: &[f32], w: usize, out: &mut [f32]) {
    let n = line.len();
    let s = (w - 1) / 2;
    let mut lo = s as i64 - w as i64 + 1;
    let mut hi = s as i64;
    let mut sum: f64 = 0.0;
    for j in lo.max(0)..=hi.min(n as i64 - 1) {
        sum += line[j as usize] as f64;
    }
    for i in 0..n {
        out[i] = (sum / w as f64) as f32;
        if lo >= 0 && lo < n as i64 {
            sum -= line[lo as usize] as f64;
        }
        lo += 1;
        hi += 1;
        if hi >= 0 && hi < n as i64 {
            sum += line[hi as usize] as f64;
        }
    }
}

pub fn channel_smear(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["window", "mode", "channel", "axis"])?;
    let window = params.i64("window", 40)?;
    let mode = params.string("mode", "max")?;
    let channel = params.opt_i64("channel")?;
    let axis = params.string("axis", "col")?;
    let c = match channel {
        Some(c) => {
            if !(0..3).contains(&c) {
                return Err(format!("channel_smear channel {c} is out of range 0..2"));
            }
            c as usize
        }
        None => ctx.rng.randrange_n(3) as usize,
    };
    let w = window.max(2) as usize; // python: w = max(2, window)
    let (iw, ih) = (ctx.input.w, ctx.input.h);
    // every other channel passes through untouched.
    ctx.out.copy_from_frame(ctx.input);
    // scratch, sized up front: one line buffer, one output
    // buffer, and the deque ring for max mode.
    let m = iw.max(ih);
    ctx.scratch.plane(m);
    ctx.scratch.plane_b(m);
    ctx.scratch.u32plane(m);
    let Scratch { f32a, f32b, u32a, .. } = &mut *ctx.scratch;
    let line: &mut [f32] = &mut f32a[..m];
    let sm: &mut [f32] = &mut f32b[..m];
    let deque: &mut [u32] = &mut u32a[..m];
    let mean = mode == "mean"; // anything else is max, as in python
    if axis == "col" {
        for x in 0..iw {
            for y in 0..ih {
                line[y] = ctx.input.get(x, y, c);
            }
            smear_line(line, ih, w, sm, deque, mean);
            for y in 0..ih {
                ctx.out.set(x, y, c, sm[y]);
            }
        }
    } else {
        for y in 0..ih {
            for x in 0..iw {
                line[x] = ctx.input.get(x, y, c);
            }
            smear_line(line, iw, w, sm, deque, mean);
            for x in 0..iw {
                ctx.out.set(x, y, c, sm[x]);
            }
        }
    }
    Ok(())
}

/// one line of channel_smear: max mode is the trailing wrapped
/// window, mean mode the zero-padded uniform convolution.
fn smear_line(line: &mut [f32], n: usize, w: usize, sm: &mut [f32], deque: &mut [u32], mean: bool) {
    let line = &line[..n];
    let sm = &mut sm[..n];
    if mean {
        sliding_mean_same(line, w, sm);
    } else if w >= n {
        // the window covers the whole line (possibly several
        // times over) — the max is the line max everywhere.
        let mx = line.iter().fold(f32::NEG_INFINITY, |a, &b| a.max(b));
        sm.fill(mx);
    } else {
        sliding_max_wrap(line, w, sm, deque);
    }
}

const BAYER: [[f32; 4]; 4] = [
    [0.0, 8.0, 2.0, 10.0],
    [12.0, 4.0, 14.0, 6.0],
    [3.0, 11.0, 1.0, 9.0],
    [15.0, 7.0, 13.0, 5.0],
];

pub fn dither(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["levels", "per_channel"])?;
    let levels = params.i64("levels", 4)?;
    let per_channel = params.bool("per_channel", true)?;
    let l = levels.max(2) as f32; // python: L = max(2, levels)
    let (w, h) = (ctx.input.w, ctx.input.h);
    for c in 0..3 {
        // the roll draw happens per channel, and only when
        // per_channel — python's `randrange(4) if per_channel
        // else 0` draws nothing when false.
        let roll = if per_channel { ctx.rng.randrange_n(4) } else { 0 };
        for y in 0..h {
            // np.roll along axis 0 (rows) by `roll`.
            let brow = (y as i64 - roll).rem_euclid(4) as usize;
            for x in 0..w {
                let t = BAYER[brow][x % 4] / 16.0;
                let v = ctx.input.get(x, y, c);
                let q = (v * (l - 1.0) + (t - 0.5)).floor() / (l - 1.0);
                ctx.out.set(x, y, c, q.clamp(0.0, 1.0));
            }
        }
    }
    Ok(())
}

pub fn row_echo(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["echoes", "max_gap"])?;
    let echoes = params.i64("echoes", 6)?;
    let max_gap = params.i64("max_gap", 60)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    ctx.out.copy_from_frame(ctx.input);
    for _ in 0..echoes {
        let y = ctx.rng.randrange_n(h as i64) as usize;
        let k = ctx.rng.randrange(1, max_gap + 1) as usize;
        let n = ctx.rng.randrange(1, 4) as usize;
        for j in 1..=n {
            let dest = y + j * k;
            if dest < h {
                // out[y] is read FRESH each time — it may have
                // been overwritten by an earlier echo.
                for x in 0..w {
                    for c in 0..3 {
                        let v = ctx.out.get(x, y, c);
                        ctx.out.set(x, dest, c, v);
                    }
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::frame::Frame;
    use crate::params::{ParamValue, Params};
    use crate::rng::{secondary_rng, step_rng, step_seed};
    use std::collections::HashMap;

    type Effect = fn(&mut EffectCtx, &Params) -> Result<(), String>;

    fn params_of(pairs: &[(&str, ParamValue)]) -> Params {
        Params {
            map: pairs
                .iter()
                .map(|(k, v)| (k.to_string(), v.clone()))
                .collect::<HashMap<String, ParamValue>>(),
        }
    }

    fn run_result(effect: Effect, name: &str, input: &Frame, params: &Params) -> Result<Frame, String> {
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
        effect(&mut ctx, params)?;
        Ok(out)
    }

    fn run(effect: Effect, name: &str, input: &Frame, params: &Params) -> Frame {
        run_result(effect, name, input, params).unwrap()
    }

    /// a varied frame: values spread over the whole [0, 1] range.
    fn test_frame(w: usize, h: usize) -> Frame {
        let mut f = Frame::new(w, h);
        for (i, v) in f.data.iter_mut().enumerate() {
            *v = ((i * 37 + 11) % 251) as f32 / 255.0;
        }
        f
    }

    const ALL: [(&str, Effect); 8] = [
        ("channel_shift", channel_shift),
        ("scanline", scanline),
        ("pixel_sort", pixel_sort),
        ("block_displace", block_displace),
        ("jpeg_corrupt", jpeg_corrupt),
        ("channel_smear", channel_smear),
        ("dither", dither),
        ("row_echo", row_echo),
    ];

    #[test]
    fn all_eight_are_deterministic() {
        let input = test_frame(64, 48);
        for (name, f) in ALL {
            let a = run(f, name, &input, &Params::default());
            let b = run(f, name, &input, &Params::default());
            assert_eq!(a.data, b.data, "{name} is not deterministic");
        }
    }

    #[test]
    fn unknown_params_are_rejected() {
        let input = test_frame(16, 16);
        let bad = params_of(&[("bogus", ParamValue::Int(1))]);
        for (name, f) in ALL {
            assert!(
                run_result(f, name, &input, &bad).is_err(),
                "{name} accepted an unknown param"
            );
        }
    }

    #[test]
    fn channel_shift_preserves_each_channel_multiset() {
        let input = test_frame(64, 48);
        let params = params_of(&[("amount", ParamValue::Float(0.5))]);
        let out = run(channel_shift, "channel_shift", &input, &params);
        for c in 0..3 {
            let mut a = Vec::new();
            let mut b = Vec::new();
            for y in 0..48 {
                for x in 0..64 {
                    a.push(input.get(x, y, c).to_bits());
                    b.push(out.get(x, y, c).to_bits());
                }
            }
            a.sort_unstable();
            b.sort_unstable();
            assert_eq!(a, b, "channel {c} multiset changed");
        }
        assert_ne!(out.data, input.data, "a 0.5 shift should move something");
    }

    #[test]
    fn scanline_preserves_each_row_multiset() {
        let input = test_frame(64, 48);
        let out = run(scanline, "scanline", &input, &Params::default());
        for y in 0..48 {
            let mut a = Vec::new();
            let mut b = Vec::new();
            for x in 0..64 {
                for c in 0..3 {
                    a.push(input.get(x, y, c).to_bits());
                    b.push(out.get(x, y, c).to_bits());
                }
            }
            a.sort_unstable();
            b.sort_unstable();
            assert_eq!(a, b, "row {y} multiset changed");
        }
        assert_ne!(out.data, input.data, "12 bands should move something");
    }

    #[test]
    fn pixel_sort_sorts_each_run_above_threshold() {
        // build the input from exact u8 bytes so the output u8
        // values can be recovered exactly.
        let mut bytes = Vec::new();
        for i in 0..(48 * 32 * 3) {
            bytes.push(((i * 37 + 11) % 251) as u8);
        }
        let input = Frame::from_u8(48, 32, &bytes).unwrap();
        let params = params_of(&[("thresh", ParamValue::Float(100.0))]);
        let out = run(pixel_sort, "pixel_sort", &input, &params);
        let u8_at = |f: &Frame, x: usize, y: usize, c: usize| -> u8 {
            (f.get(x, y, c) * 255.0).round() as u8
        };
        let lum = |f: &Frame, x: usize, y: usize| -> u32 {
            u8_at(f, x, y, 0) as u32 + u8_at(f, x, y, 1) as u32 + u8_at(f, x, y, 2) as u32
        };
        // the whole-frame pixel multiset is preserved (sorting
        // only permutes within a column).
        let mut a: Vec<u32> = input.data.iter().map(|v| v.to_bits()).collect();
        let mut b: Vec<u32> = out.data.iter().map(|v| v.to_bits()).collect();
        a.sort_unstable();
        b.sort_unstable();
        assert_eq!(a, b, "pixel_sort must preserve the pixel multiset");
        // every column is either sorted above the threshold or
        // untouched, and at least one column is sorted.
        let mut sorted_cols = 0;
        for x in 0..48 {
            let run: Vec<u32> = (0..32).filter(|&y| lum(&out, x, y) > 300).map(|y| lum(&out, x, y)).collect();
            let is_sorted = run.windows(2).all(|w| w[0] <= w[1]);
            if is_sorted && run.len() > 8 {
                sorted_cols += 1;
            } else {
                for y in 0..32 {
                    for c in 0..3 {
                        assert_eq!(
                            u8_at(&out, x, y, c),
                            u8_at(&input, x, y, c),
                            "column {x} is neither sorted nor unchanged"
                        );
                    }
                }
            }
        }
        assert!(sorted_cols > 0, "no column was sorted");
    }

    #[test]
    fn block_displace_moves_blocks_but_introduces_no_new_values() {
        let input = test_frame(64, 48);
        let params = params_of(&[("blocks", ParamValue::Int(32))]);
        let out = run(block_displace, "block_displace", &input, &params);
        assert_ne!(out.data, input.data, "32 blocks should move something");
        // a block copy OVERWRITES its target, so the multiset is
        // not preserved (source pixels are duplicated, target
        // pixels are lost) — but no value can appear that was not
        // already in the input.
        let in_set: std::collections::HashSet<u32> =
            input.data.iter().map(|v| v.to_bits()).collect();
        assert!(
            out.data.iter().all(|v| in_set.contains(&v.to_bits())),
            "block_displace introduced a value not in the input"
        );
    }

    #[test]
    fn jpeg_corrupt_tiny_image_returns_input_unchanged() {
        let input = test_frame(4, 4);
        let params = params_of(&[("hits", ParamValue::Int(12))]);
        let out = run(jpeg_corrupt, "jpeg_corrupt", &input, &params);
        assert_eq!(out.data, input.data, "a 4x4 jpeg is too small for the window");
    }

    #[test]
    fn jpeg_corrupt_heavy_hits_still_renders() {
        let input = test_frame(64, 48);
        let params = params_of(&[("hits", ParamValue::Int(100))]);
        let out = run(jpeg_corrupt, "jpeg_corrupt", &input, &params);
        assert_eq!((out.w, out.h), (input.w, input.h));
        assert!(out.data.iter().all(|v| v.is_finite()));
    }

    #[test]
    fn channel_smear_max_never_decreases() {
        let input = test_frame(64, 48);
        let params = params_of(&[
            ("window", ParamValue::Int(10)),
            ("mode", ParamValue::Str("max".into())),
            ("channel", ParamValue::Int(1)),
            ("axis", ParamValue::Str("row".into())),
        ]);
        let out = run(channel_smear, "channel_smear", &input, &params);
        for y in 0..48 {
            for x in 0..64 {
                assert!(
                    out.get(x, y, 1) >= input.get(x, y, 1),
                    "max smear decreased a pixel at ({x}, {y})"
                );
                assert_eq!(out.get(x, y, 0), input.get(x, y, 0));
                assert_eq!(out.get(x, y, 2), input.get(x, y, 2));
            }
        }
    }

    #[test]
    fn channel_smear_mean_is_a_zero_padded_average() {
        // a constant channel: interior pixels keep the value
        // (window fully inside), edge pixels drop (zero padding).
        let mut input = Frame::new(32, 16);
        input.fill(1.0);
        let params = params_of(&[
            ("window", ParamValue::Int(5)),
            ("mode", ParamValue::Str("mean".into())),
            ("channel", ParamValue::Int(0)),
            ("axis", ParamValue::Str("row".into())),
        ]);
        let out = run(channel_smear, "channel_smear", &input, &params);
        for y in 0..16 {
            for x in 2..30 {
                assert_eq!(out.get(x, y, 0), 1.0, "interior mean of 1s is 1");
            }
            assert!(out.get(0, y, 0) < 1.0, "edge pixel must drop (zero padding)");
            assert!(out.get(31, y, 0) < 1.0, "edge pixel must drop (zero padding)");
        }
    }

    #[test]
    fn channel_smear_max_matches_a_naive_window() {
        // the deque maximum against a brute-force trailing window.
        let input = test_frame(37, 11);
        let params = params_of(&[
            ("window", ParamValue::Int(9)),
            ("mode", ParamValue::Str("max".into())),
            ("channel", ParamValue::Int(2)),
            ("axis", ParamValue::Str("col".into())),
        ]);
        let out = run(channel_smear, "channel_smear", &input, &params);
        for x in 0..37 {
            for y in 0..11 {
                let mut mx = f32::NEG_INFINITY;
                for k in 0..9 {
                    let yy = (y as isize - k as isize).rem_euclid(11) as usize;
                    mx = mx.max(input.get(x, yy, 2));
                }
                assert_eq!(out.get(x, y, 2), mx, "deque max wrong at ({x}, {y})");
            }
        }
    }

    #[test]
    fn dither_has_at_most_levels_distinct_values_per_channel() {
        let input = test_frame(64, 48);
        let params = params_of(&[("levels", ParamValue::Int(4))]);
        let out = run(dither, "dither", &input, &params);
        for c in 0..3 {
            let mut vals = Vec::new();
            for y in 0..48 {
                for x in 0..64 {
                    vals.push(out.get(x, y, c).to_bits());
                }
            }
            vals.sort_unstable();
            vals.dedup();
            assert!(
                vals.len() <= 4,
                "channel {c} has {} distinct values, expected at most 4",
                vals.len()
            );
        }
    }

    #[test]
    fn row_echo_only_copies_whole_rows() {
        let input = test_frame(64, 32);
        let params = params_of(&[
            ("echoes", ParamValue::Int(30)),
            ("max_gap", ParamValue::Int(5)),
        ]);
        let out = run(row_echo, "row_echo", &input, &params);
        for y in 0..32 {
            let found = (0..32).any(|sy| {
                (0..64).all(|x| (0..3).all(|c| input.get(x, sy, c) == out.get(x, y, c)))
            });
            assert!(found, "output row {y} is not a copy of any input row");
        }
        assert_ne!(out.data, input.data, "30 echoes should copy something");
    }
}
