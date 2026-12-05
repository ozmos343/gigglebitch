//! the glitch effects, second half (design §5). same conventions
//! as glitch1.rs — read `ctx.input`, write every pixel of
//! `ctx.out`, scratch from `ctx.scratch`, `ctx.rng` for
//! param-level draws, `ctx.aux` for per-pixel randomness,
//! `ctx.history` for the feedback ghost source (the state before
//! the previous layer, or None on the first step — fall back to
//! the input, exactly like the python fix).

use crate::effects::EffectCtx;
use crate::frame::Frame;
use crate::params::Params;
use crate::rng::{StepRng, StepRngExt};

/// a uniform draw that tolerates a zero-width range: python's
/// `rng.uniform(a, a)` returns a, but rust's `random_range(a..a)`
/// panics on the empty range. consume one draw (so the stream
/// position stays the same) and return a.
fn uniform_or_zero(rng: &mut StepRng, a: f64, b: f64) -> f64 {
    if a == b {
        let _ = rng.random_f64();
        a
    } else {
        rng.uniform(a, b)
    }
}

pub fn feedback(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["gens", "decay", "shift"])?;
    let gens = params.i64("gens", 3)?;
    let decay = params.f64("decay", 0.6)?;
    let shift = params.i64("shift", 4)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    // the ghost source is the state before the previous layer
    // (`ctx.history`), falling back to the input when there is no
    // earlier state — the decided fix (design §0). never the
    // input-as-ghost on later steps: that was the old self-ghost.
    let src: &Frame = match ctx.history {
        Some(hist) => hist,
        None => ctx.input,
    };
    // dx first, then dy — the same draw order as python.
    let dx = ctx.rng.randrange(-shift, shift + 1) as isize;
    let dy = ctx.rng.randrange(-shift, shift + 1) as isize;
    // acc starts as a copy of the input, in ctx.out.
    for y in 0..h {
        for x in 0..w {
            for c in 0..3 {
                ctx.out.set(x, y, c, ctx.input.get(x, y, c));
            }
        }
    }
    if gens <= 0 {
        return Ok(());
    }
    // the rolling ghost lives in the scratch frame; each generation
    // it rolls into the f32a plane and is copied back, so the next
    // generation rolls further (cumulative). the two buffers are
    // disjoint scratch fields, borrowed directly so both can be
    // held at once.
    ctx.scratch.frame(w, h);
    let n3 = w * h * 3;
    if ctx.scratch.f32a.len() < n3 {
        ctx.scratch.f32a.resize(n3, 0.0);
    }
    let ghost = ctx.scratch.frame.as_mut().unwrap();
    for y in 0..h {
        for x in 0..w {
            for c in 0..3 {
                ghost.set(x, y, c, src.get(x, y, c));
            }
        }
    }
    let tmp = &mut ctx.scratch.f32a[..n3];
    let mut op = 1.0f64;
    for _ in 0..gens {
        // ghost = roll(ghost, (dy, dx)) — toroidal, np.roll rule.
        for y in 0..h {
            for x in 0..w {
                let sx = (x as isize - dx).rem_euclid(w as isize) as usize;
                let sy = (y as isize - dy).rem_euclid(h as isize) as usize;
                for c in 0..3 {
                    tmp[(y * w + x) * 3 + c] = ghost.get(sx, sy, c);
                }
            }
        }
        // acc = acc * (1 - op*0.5) + ghost * (op*0.5).
        let keep = (1.0 - op * 0.5) as f32;
        let add = (op * 0.5) as f32;
        for i in 0..n3 {
            ctx.out.data[i] = ctx.out.data[i] * keep + tmp[i] * add;
        }
        // the rolled ghost becomes the ghost for the next gen.
        ghost.data.copy_from_slice(&tmp[..n3]);
        op *= decay;
    }
    Ok(())
}

pub fn sine_warp(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["amp", "wavelength"])?;
    let amp = params.f64("amp", 0.02)?;
    let wavelength = params.opt_f64("wavelength")?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    // python's `or`: a wavelength of 0.0 is falsy and draws.
    let lam = match wavelength {
        Some(v) if v != 0.0 => v,
        _ => ctx.rng.uniform(0.05, 0.3) * h as f64,
    };
    let phi = ctx.rng.uniform(0.0, 2.0 * std::f64::consts::PI);
    let a = amp * w as f64;
    // single pass, modular indexing, no per-row allocation:
    // out[y, x] = arr[y, x - disp[y]] with wrap.
    for y in 0..h {
        // int() truncates toward zero — rust `as i32` does too.
        let disp =
            (a * (2.0 * std::f64::consts::PI * y as f64 / lam + phi).sin()) as i32;
        for x in 0..w {
            let sx = (x as isize - disp as isize).rem_euclid(w as isize) as usize;
            for c in 0..3 {
                ctx.out.set(x, y, c, ctx.input.get(sx, y, c));
            }
        }
    }
    Ok(())
}

pub fn moire(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["amp", "freq", "angle"])?;
    let amp = params.f64("amp", 0.25)? as f32;
    let freq = params.opt_f64("freq")?;
    let angle = params.opt_f64("angle")?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    // python: `freq or uniform(...)` (0.0 is falsy and draws),
    // but `angle if angle is not None else uniform(...)` (0.0 is
    // a real angle). ported exactly.
    let f = match freq {
        Some(v) if v != 0.0 => v,
        _ => ctx.rng.uniform(0.35, 0.75),
    };
    let a = match angle {
        Some(v) => v,
        None => ctx.rng.uniform(0.0, std::f64::consts::PI),
    };
    let cos_a = a.cos();
    let sin_a = a.sin();
    let k = 2.0 * std::f64::consts::PI * f;
    // the sinusoid is computed per pixel on the fly from (x, y) —
    // no coordinate grids (39 MB in python). g is f32, as in
    // python's `.astype(np.float32)`; lum is the f64 mean rounded
    // back to f32; the rest of the arithmetic stays in f32.
    for y in 0..h {
        for x in 0..w {
            let g = (((k * (x as f64 * cos_a + y as f64 * sin_a)).sin() + 1.0) / 2.0)
                as f32;
            let lum = ctx.input.lum_f64(x, y) as f32;
            for c in 0..3 {
                let v = ctx.input.get(x, y, c);
                ctx.out
                    .set(x, y, c, v + amp * (g - 0.5) * (0.3 + lum));
            }
        }
    }
    Ok(())
}

/// streaming nearest-cell pass: for each pixel, loop over the
/// <=20 cell points and keep the argmin of squared distance.
/// holds only a label plane (u8) and a best-distance plane (f32)
/// — never the (h, w, cells) distance tensor (design §3.1).
/// points come from the aux stream: per cell, py in [0, h) then
/// px in [0, w), matching python's `random((cells, 2)) * [h, w]`.
fn voronoi_labels(
    aux: &mut crate::rng::StepRng,
    w: usize,
    h: usize,
    cells: usize,
    labels: &mut [u8],
    best: &mut [f32],
) {
    let mut pts = Vec::with_capacity(cells);
    for _ in 0..cells {
        let py = aux.random_f64() as f32 * h as f32;
        let px = aux.random_f64() as f32 * w as f32;
        pts.push((py, px));
    }
    for v in best.iter_mut() {
        *v = f32::INFINITY;
    }
    for y in 0..h {
        for x in 0..w {
            let i = y * w + x;
            let (yf, xf) = (y as f32, x as f32);
            let mut lab = 0u8;
            let mut bd = f32::INFINITY;
            for (ci, &(py, px)) in pts.iter().enumerate() {
                let dy = yf - py;
                let dx = xf - px;
                let d2 = dy * dy + dx * dx;
                if d2 < bd {
                    bd = d2;
                    lab = ci as u8;
                }
            }
            labels[i] = lab;
            best[i] = bd;
        }
    }
}

pub fn voronoi_shatter(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["cells", "max_shift"])?;
    let cells = params.i64("cells", 12)?;
    let max_shift = params.f64("max_shift", 0.06)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    let n = w * h;
    if cells <= 0 || n == 0 {
        // degenerate params: pass the input through.
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    ctx.out.set(x, y, c, ctx.input.get(x, y, c));
                }
            }
        }
        return Ok(());
    }
    let cells = cells as usize;
    if ctx.scratch.u8a.len() < n {
        ctx.scratch.u8a.resize(n, 0);
    }
    if ctx.scratch.f32a.len() < n {
        ctx.scratch.f32a.resize(n, 0.0);
    }
    let labels = &mut ctx.scratch.u8a[..n];
    let best = &mut ctx.scratch.f32a[..n];
    voronoi_labels(ctx.aux, w, h, cells, labels, best);
    // per cell, in cell order: draw its shift from the step rng
    // (after the points were drawn from aux), then write the
    // pixels whose nearest cell is i from the input rolled by
    // (dy, dx): out[p] = input.get_wrap(x - dx, y - dy, c).
    for i in 0..cells {
        // int() truncates toward zero — rust `as isize` does too.
        let dy = (uniform_or_zero(ctx.rng, -max_shift, max_shift) * h as f64) as isize;
        let dx = (uniform_or_zero(ctx.rng, -max_shift, max_shift) * w as f64) as isize;
        for y in 0..h {
            for x in 0..w {
                if labels[y * w + x] as usize == i {
                    let sx = (x as isize - dx).rem_euclid(w as isize) as usize;
                    let sy = (y as isize - dy).rem_euclid(h as isize) as usize;
                    for c in 0..3 {
                        ctx.out.set(x, y, c, ctx.input.get(sx, sy, c));
                    }
                }
            }
        }
    }
    Ok(())
}

pub fn automata(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["iterations", "thresh", "density", "mode"])?;
    let iterations = params.i64("iterations", 6)?;
    let thresh = params.f64("thresh", 0.5)?;
    let density = params.f64("density", 0.05)?;
    let mode = params.string("mode", "erode")?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    let n = w * h;
    if n == 0 {
        return Ok(());
    }
    // two bool planes from one scratch buffer, split in half and
    // alternated each Game of Life pass.
    let planes = ctx.scratch.boolplane(2 * n);
    let (mut cur, mut next) = planes.split_at_mut(n);
    // lum in f64 (the exact mean — a last-ulp difference flips
    // cells that then cascade through the iterations), grid =
    // lum > thresh, then the flip mask from the aux stream:
    // density is a TRUE flip probability (the old *0.1 is gone).
    for y in 0..h {
        for x in 0..w {
            let i = y * w + x;
            let mut g = ctx.input.lum_f64(x, y) > thresh;
            if ctx.aux.random_f64() < density {
                g = !g;
            }
            cur[i] = g;
        }
    }
    // Game of Life B3/S23, `iterations` passes. python's
    // neighbors() rolls the boolean grid 8 times, which WRAPS
    // toroidally — so the neighbour count wraps too.
    for _ in 0..iterations {
        for y in 0..h {
            for x in 0..w {
                let mut cnt = 0u8;
                for dy in -1isize..=1 {
                    for dx in -1isize..=1 {
                        if dy == 0 && dx == 0 {
                            continue;
                        }
                        let nx = (x as isize + dx).rem_euclid(w as isize) as usize;
                        let ny = (y as isize + dy).rem_euclid(h as isize) as usize;
                        if cur[ny * w + nx] {
                            cnt += 1;
                        }
                    }
                }
                let alive = cur[y * w + x];
                next[y * w + x] = (alive && (cnt == 2 || cnt == 3)) || (!alive && cnt == 3);
            }
        }
        std::mem::swap(&mut cur, &mut next);
    }
    // cur holds the final grid after the swaps.
    for y in 0..h {
        for x in 0..w {
            let mask = if cur[y * w + x] { 1.0f32 } else { 0.0f32 };
            for c in 0..3 {
                let v = ctx.input.get(x, y, c);
                // anything that is not "grow" behaves as erode,
                // exactly like python's `if mode == "grow" ...
                // else` fall-through.
                let out = if mode == "grow" {
                    (v + mask * (1.0 - v) * 0.8).clamp(0.0, 1.0)
                } else {
                    v * (1.0 - mask * 0.85)
                };
                ctx.out.set(x, y, c, out);
            }
        }
    }
    Ok(())
}

/// RGB -> HSV in f32, hue in [0, 1), saturation/value in [0, 1].
fn rgb_to_hsv(r: f32, g: f32, b: f32) -> (f32, f32, f32) {
    let max = r.max(g).max(b);
    let min = r.min(g).min(b);
    let c = max - min;
    let v = max;
    let s = if max == 0.0 { 0.0 } else { c / max };
    let h = if c == 0.0 {
        0.0
    } else if max == r {
        ((g - b) / c).rem_euclid(6.0) / 6.0
    } else if max == g {
        ((b - r) / c + 2.0) / 6.0
    } else {
        ((r - g) / c + 4.0) / 6.0
    };
    (h, s, v)
}

/// HSV -> RGB in f32, hue in [0, 1).
fn hsv_to_rgb(h: f32, s: f32, v: f32) -> (f32, f32, f32) {
    if s == 0.0 {
        return (v, v, v);
    }
    let hh = (h.rem_euclid(1.0) * 6.0).clamp(0.0, 5.999_999);
    let i = hh.floor() as i32;
    let f = hh - i as f32;
    let p = v * (1.0 - s);
    let q = v * (1.0 - s * f);
    let t = v * (1.0 - s * (1.0 - f));
    match i {
        0 => (v, t, p),
        1 => (q, v, p),
        2 => (p, v, t),
        3 => (p, q, v),
        4 => (t, p, v),
        _ => (v, p, q),
    }
}

pub fn chroma_drift(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["buckets", "drift"])?;
    let buckets = params.i64("buckets", 6)?;
    let drift = params.f64("drift", 0.5)?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    let buckets = buckets.max(1) as usize;
    // one random hue offset per bucket, from the step rng, in
    // bucket order — the bucket/offset rule is what must match.
    let mut offsets = Vec::with_capacity(buckets);
    for _ in 0..buckets {
        offsets.push(uniform_or_zero(ctx.rng, -drift, drift));
    }
    // DIVERGENCE, allowed by design §5: python goes through
    // u8-quantized HSV (Pillow converts to HSV in u8, so hue has
    // 256 steps) and back through u8. rust does the conversion in
    // f32 throughout — smoother, no quantization banding — and the
    // bucket/offset rule is unchanged.
    for y in 0..h {
        for x in 0..w {
            let r = ctx.input.get(x, y, 0);
            let g = ctx.input.get(x, y, 1);
            let b = ctx.input.get(x, y, 2);
            let (hue, s, v) = rgb_to_hsv(r, g, b);
            let bucket = ((hue * buckets as f32) as usize) % buckets;
            let hue2 = (hue as f64 + offsets[bucket]).rem_euclid(1.0) as f32;
            let (r2, g2, b2) = hsv_to_rgb(hue2, s, v);
            ctx.out.set(x, y, 0, r2);
            ctx.out.set(x, y, 1, g2);
            ctx.out.set(x, y, 2, b2);
        }
    }
    Ok(())
}

pub fn bit_plane(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["plane"])?;
    let plane = params.opt_i64("plane")?;
    // python: `plane if plane is not None else randrange(1, 7)`.
    let k = match plane {
        Some(v) => v,
        None => ctx.rng.randrange(1, 7),
    };
    let (w, h) = (ctx.input.w, ctx.input.h);
    for y in 0..h {
        for x in 0..w {
            // u = (clip(arr, 0, 1) * 255) truncated to u8, per
            // channel. note: python's u is (h, w, 3), so the
            // plane is per-channel too — each channel carries
            // its own bit, not one 2D plane broadcast across
            // channels.
            for c in 0..3 {
                let v = ctx.input.get(x, y, c);
                let u = (v.clamp(0.0, 1.0) * 255.0) as u8;
                let bit = ((u >> k) & 1) as f32;
                ctx.out.set(x, y, c, bit);
            }
        }
    }
    Ok(())
}

/// np.linspace(a, b, m)[i]: a + (b - a) * i / (m - 1); a single
/// point (m <= 1) is just a.
fn linspace(a: f64, b: f64, m: usize, i: usize) -> f64 {
    if m <= 1 {
        a
    } else {
        a + (b - a) * (i as f64) / ((m - 1) as f64)
    }
}

pub fn hist_kidnap(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(&["target"])?;
    let target = params.string("target", "ramp")?;
    let (w, h) = (ctx.input.w, ctx.input.h);
    let n = w * h;
    if n == 0 {
        return Ok(());
    }
    // the ramp target randomly reverses — a coin flip from the
    // step rng, drawn only for the ramp target (python draws it
    // in the ramp/else branch; flat and bimodal draw nothing).
    let reversed = if target != "flat" && target != "bimodal" {
        ctx.rng.coin(0.5)
    } else {
        false
    };
    // ref distribution value at rank r (computed on the fly, no
    // ref array): flat -> linspace(0, 1, n); bimodal ->
    // linspace(0, 0.35, half) ++ linspace(0.65, 1, n - half);
    // ramp -> linspace(0, 1, n), reversed when the coin said so.
    // an unknown target falls through to ramp, like python's
    // else branch.
    let half = n / 2;
    let ref_at = |r: usize| -> f64 {
        if target == "flat" {
            linspace(0.0, 1.0, n, r)
        } else if target == "bimodal" {
            if r < half {
                linspace(0.0, 0.35, half, r)
            } else {
                linspace(0.65, 1.0, n - half, r - half)
            }
        } else if reversed {
            linspace(0.0, 1.0, n, n - 1 - r)
        } else {
            linspace(0.0, 1.0, n, r)
        }
    };
    // one u32 permutation + one f32 plane (design §3.1): the
    // permutation is the stable rank order of the luminance
    // (lum in f64 — the exact mean is path-independent, and
    // argsort amplifies last-ulp differences, so f64 matters;
    // rust's sort_by is stable, so ties resolve by index, like
    // python's kind="stable"). the keys are read straight from
    // the input frame on each comparison — no sorted copy of
    // the frame is allocated.
    if ctx.scratch.u32a.len() < n {
        ctx.scratch.u32a.resize(n, 0);
    }
    if ctx.scratch.f32a.len() < n {
        ctx.scratch.f32a.resize(n, 0.0);
    }
    let perm = &mut ctx.scratch.u32a[..n];
    let scale = &mut ctx.scratch.f32a[..n];
    for (i, p) in perm.iter_mut().enumerate() {
        *p = i as u32;
    }
    let input = ctx.input;
    perm.sort_by(|&a, &b| {
        let la = input.lum_f64((a as usize) % w, (a as usize) / w);
        let lb = input.lum_f64((b as usize) % w, (b as usize) / w);
        la.partial_cmp(&lb)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    // scale[pixel] = ref(rank) / max(lum, 1e-4), in f32: the ref
    // value is f32, the division happens in f64 (numpy: f32
    // array / f64 array -> f64), then cast back to f32.
    for (r, &pix) in perm.iter().enumerate() {
        let p = pix as usize;
        let lum = input.lum_f64(p % w, p / w);
        let mapped = ref_at(r) as f32;
        scale[p] = ((mapped as f64) / lum.max(1e-4)) as f32;
    }
    for y in 0..h {
        for x in 0..w {
            let s = scale[y * w + x];
            for c in 0..3 {
                let v = ctx.input.get(x, y, c) * s;
                ctx.out.set(x, y, c, v.clamp(0.0, 1.0));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::frame::{Frame, Scratch};
    use crate::params::{ParamValue, Params};
    use crate::rng::{secondary_rng, step_rng, step_seed};
    use std::collections::HashMap;

    fn params_of(pairs: &[(&str, ParamValue)]) -> Params {
        let mut map = HashMap::new();
        for (k, v) in pairs {
            map.insert(k.to_string(), v.clone());
        }
        Params { map }
    }

    fn f(v: f64) -> ParamValue {
        ParamValue::Float(v)
    }
    fn i(v: i64) -> ParamValue {
        ParamValue::Int(v)
    }
    fn s(v: &str) -> ParamValue {
        ParamValue::Str(v.to_string())
    }

    /// run one effect with fresh RNGs (same seed every time) and
    /// an optional history frame; returns the output frame.
    fn run_once(
        name: &str,
        f: fn(&mut EffectCtx, &Params) -> Result<(), String>,
        input: &Frame,
        history: Option<&Frame>,
        params: &Params,
    ) -> Frame {
        let mut out = Frame::new(input.w, input.h);
        let mut scratch = Scratch::default();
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
            history,
            fonts,
            warnings: &mut warnings,
        };
        f(&mut ctx, params).unwrap();
        out
    }

    fn gradient_frame(w: usize, h: usize) -> Frame {
        let mut fr = Frame::new(w, h);
        for (idx, v) in fr.data.iter_mut().enumerate() {
            *v = ((idx as f32 * 0.037) % 0.97) + 0.01;
        }
        fr
    }

    fn grey_frame(w: usize, h: usize, v: f32) -> Frame {
        let mut fr = Frame::new(w, h);
        fr.data.fill(v);
        fr
    }

    #[test]
    fn determinism_per_effect() {
        let input = gradient_frame(24, 18);
        let hist = grey_frame(24, 18, 0.3);
        let cases: &[(
            &str,
            fn(&mut EffectCtx, &Params) -> Result<(), String>,
            Params,
        )] = &[
            ("feedback", feedback, Params::default()),
            ("sine_warp", sine_warp, Params::default()),
            ("moire", moire, Params::default()),
            ("voronoi_shatter", voronoi_shatter, Params::default()),
            ("automata", automata, Params::default()),
            ("chroma_drift", chroma_drift, Params::default()),
            ("bit_plane", bit_plane, Params::default()),
            ("hist_kidnap", hist_kidnap, Params::default()),
        ];
        for (name, f, p) in cases {
            let a = run_once(name, *f, &input, Some(&hist), p);
            let b = run_once(name, *f, &input, Some(&hist), p);
            assert_eq!(a.data, b.data, "{name} is not deterministic");
        }
    }

    #[test]
    fn unknown_params_are_rejected() {
        let input = grey_frame(4, 4, 0.5);
        let p = params_of(&[("nope", f(1.0))]);
        let mut out = Frame::new(4, 4);
        let mut scratch = Scratch::default();
        let mut rng = step_rng(343, 0, "feedback");
        let mut aux = secondary_rng(step_seed(343, 0, "feedback"), "aux");
        let mut jit = secondary_rng(step_seed(343, 0, "feedback"), "jitter");
        let mut warnings = Vec::new();
        let fonts = crate::font::fonts();
        let mut ctx = EffectCtx {
            input: &input,
            out: &mut out,
            scratch: &mut scratch,
            rng: &mut rng,
            aux: &mut aux,
            jit: &mut jit,
            history: None,
            fonts,
            warnings: &mut warnings,
        };
        assert!(feedback(&mut ctx, &p).is_err());
    }

    #[test]
    fn feedback_gens1_is_a_single_shifted_ghost_of_history() {
        // history: one bright marker pixel; input: all black.
        // gens=1: out = 0.5*input + 0.5*roll(history, (dy, dx)) —
        // a single bright pixel at the rolled position, value 0.5.
        let (w, h) = (8, 6);
        let input = grey_frame(w, h, 0.0);
        let mut hist = grey_frame(w, h, 0.0);
        hist.set(2, 3, 0, 1.0);
        hist.set(2, 3, 1, 1.0);
        hist.set(2, 3, 2, 1.0);
        let p = params_of(&[("gens", i(1)), ("decay", f(0.6)), ("shift", i(4))]);
        // replay the step rng's draws to find the shift.
        let mut probe = step_rng(343, 0, "feedback");
        let dx = probe.randrange(-4, 5) as isize;
        let dy = probe.randrange(-4, 5) as isize;
        let out = run_once("feedback", feedback, &input, Some(&hist), &p);
        let rx = (2isize + dx).rem_euclid(w as isize) as usize;
        let ry = (3isize + dy).rem_euclid(h as isize) as usize;
        let mut bright = 0;
        for y in 0..h {
            for x in 0..w {
                let v = out.get(x, y, 0);
                if (x, y) == (rx, ry) {
                    assert!((v - 0.5).abs() < 1e-6, "ghost at {x},{y} is {v}");
                    bright += 1;
                } else {
                    assert!(v.abs() < 1e-6, "unexpected value {v} at {x},{y}");
                }
            }
        }
        assert_eq!(bright, 1);
    }

    #[test]
    fn feedback_falls_back_to_input_without_history() {
        // no history: the ghost source is the input itself.
        // marker input, gens=1: out = 0.5*input + 0.5*roll(input);
        // the marker spot keeps 0.5 and the rolled spot gains 0.5.
        let (w, h) = (8, 6);
        let mut input = grey_frame(w, h, 0.0);
        input.set(2, 3, 0, 1.0);
        input.set(2, 3, 1, 1.0);
        input.set(2, 3, 2, 1.0);
        let p = params_of(&[("gens", i(1)), ("decay", f(0.6)), ("shift", i(4))]);
        let mut probe = step_rng(343, 0, "feedback");
        let dx = probe.randrange(-4, 5) as isize;
        let dy = probe.randrange(-4, 5) as isize;
        let out = run_once("feedback", feedback, &input, None, &p);
        let rx = (2isize + dx).rem_euclid(w as isize) as usize;
        let ry = (3isize + dy).rem_euclid(h as isize) as usize;
        let total: f32 = out.data.iter().sum();
        assert!((total - 3.0).abs() < 1e-5, "total {total}");
        assert!(out.get(2, 3, 0) >= 0.5 - 1e-6);
        assert!(out.get(rx, ry, 0) >= 0.5 - 1e-6);
    }

    #[test]
    fn sine_warp_amp_zero_is_identity() {
        let input = gradient_frame(16, 12);
        let p = params_of(&[("amp", f(0.0)), ("wavelength", f(40.0))]);
        let out = run_once("sine_warp", sine_warp, &input, None, &p);
        assert_eq!(out.data, input.data);
    }

    #[test]
    fn sine_warp_rolls_rows_by_the_sine_displacement() {
        // amp chosen so the displacement is visible; a constant
        // row pattern makes the roll checkable: each output row
        // must be a rotation of the input row.
        let input = gradient_frame(16, 12);
        let p = params_of(&[("amp", f(0.2)), ("wavelength", f(30.0))]);
        let out = run_once("sine_warp", sine_warp, &input, None, &p);
        for y in 0..12 {
            let mut in_row: Vec<f32> = (0..16).map(|x| input.get(x, y, 0)).collect();
            let out_row: Vec<f32> = (0..16).map(|x| out.get(x, y, 0)).collect();
            in_row.sort_by(|a, b| a.partial_cmp(b).unwrap());
            let mut sorted_out = out_row.clone();
            sorted_out.sort_by(|a, b| a.partial_cmp(b).unwrap());
            assert_eq!(in_row, sorted_out, "row {y} is not a roll of the input row");
        }
    }

    #[test]
    fn moire_amp_zero_is_identity() {
        let input = gradient_frame(16, 12);
        let p = params_of(&[("amp", f(0.0)), ("freq", f(0.5)), ("angle", f(1.0))]);
        let out = run_once("moire", moire, &input, None, &p);
        assert_eq!(out.data, input.data);
    }

    #[test]
    fn voronoi_produces_cells_shards() {
        // the label pass itself: every label in 0..cells, and
        // exactly `cells` distinct labels on a 64x64 frame.
        let (w, h, cells) = (64, 64, 4);
        let mut aux = secondary_rng(step_seed(343, 0, "voronoi_shatter"), "aux");
        let mut labels = vec![0u8; w * h];
        let mut best = vec![0f32; w * h];
        voronoi_labels(&mut aux, w, h, cells, &mut labels, &mut best);
        let mut seen = [false; 20];
        for &l in &labels {
            assert!((l as usize) < cells);
            seen[l as usize] = true;
        }
        let distinct = seen[..cells].iter().filter(|&&b| b).count();
        assert_eq!(distinct, cells, "expected {cells} shards, got {distinct}");
    }

    #[test]
    fn voronoi_output_only_copies_rolled_input_pixels() {
        // unique value per pixel (index in the red channel), so
        // every output value must be a value present in the input:
        // a shard is a rolled copy of the input, never new data.
        let (w, h) = (16, 16);
        let mut input = Frame::new(w, h);
        for y in 0..h {
            for x in 0..w {
                let idx = (y * w + x) as f32;
                input.set(x, y, 0, idx / 255.0);
                input.set(x, y, 1, 0.0);
                input.set(x, y, 2, 0.0);
            }
        }
        let p = params_of(&[("cells", i(6)), ("max_shift", f(0.06))]);
        let out = run_once("voronoi_shatter", voronoi_shatter, &input, None, &p);
        let mut present = [false; 256];
        for y in 0..h {
            for x in 0..w {
                present[(input.get(x, y, 0) * 255.0).round() as usize] = true;
            }
        }
        for y in 0..h {
            for x in 0..w {
                let v = (out.get(x, y, 0) * 255.0).round() as usize;
                assert!(present[v], "output value {v} at {x},{y} is not in the input");
                assert_eq!(out.get(x, y, 1), 0.0);
                assert_eq!(out.get(x, y, 2), 0.0);
            }
        }
    }

    #[test]
    fn voronoi_zero_max_shift_is_identity_not_a_panic() {
        // max_shift=0 draws uniform(0, 0) per cell — python
        // returns 0, rust's random_range panics on the empty
        // range, so the effect guards it. all shifts are 0, so
        // the output is the input.
        let input = gradient_frame(16, 16);
        let p = params_of(&[("cells", i(6)), ("max_shift", f(0.0))]);
        let out = run_once("voronoi_shatter", voronoi_shatter, &input, None, &p);
        assert_eq!(out.data, input.data);
    }

    #[test]
    fn automata_flips_about_density_fraction_of_cells() {
        // mid-grey, thresh 0.5: the grid starts all-false, the
        // flip turns ~density of the cells on, and one GoL pass
        // leaves alive exactly the cells with 3 live neighbours.
        // for p = 0.5 that is C(8,3)/2^8 = 56/256 ≈ 0.219 of the
        // cells; the density=0 run is the no-flip reference (its
        // output is the input, since an all-dead grid stays dead).
        let (w, h) = (48, 48);
        let input = grey_frame(w, h, 0.5);
        let flipped = run_once(
            "automata",
            automata,
            &input,
            None,
            &params_of(&[
                ("iterations", i(1)),
                ("thresh", f(0.5)),
                ("density", f(0.5)),
                ("mode", s("erode")),
            ]),
        );
        let plain = run_once(
            "automata",
            automata,
            &input,
            None,
            &params_of(&[
                ("iterations", i(1)),
                ("thresh", f(0.5)),
                ("density", f(0.0)),
                ("mode", s("erode")),
            ]),
        );
        assert_eq!(plain.data, input.data);
        let mut changed = 0usize;
        for y in 0..h {
            for x in 0..w {
                if (flipped.get(x, y, 0) - input.get(x, y, 0)).abs() > 0.1 {
                    changed += 1;
                }
            }
        }
        let frac = changed as f64 / (w * h) as f64;
        assert!(
            (0.15..0.30).contains(&frac),
            "changed fraction {frac:.3} is far from the expected ~0.219"
        );
    }

    #[test]
    fn chroma_drift_zero_drift_is_identity_and_grey_stays_grey() {
        let input = gradient_frame(16, 12);
        let p = params_of(&[("buckets", i(6)), ("drift", f(0.0))]);
        let out = run_once("chroma_drift", chroma_drift, &input, None, &p);
        for (a, b) in input.data.iter().zip(out.data.iter()) {
            assert!((a - b).abs() < 1e-4, "{a} vs {b}");
        }
        // a grey pixel has saturation 0, so no hue offset can
        // move it, whatever the drift.
        let grey = grey_frame(8, 8, 0.4);
        let p2 = params_of(&[("buckets", i(6)), ("drift", f(0.5))]);
        let out2 = run_once("chroma_drift", chroma_drift, &grey, None, &p2);
        assert_eq!(out2.data, grey.data);
    }

    #[test]
    fn bit_plane_output_is_zero_or_one_only() {
        let input = gradient_frame(16, 12);
        for k in 0..=7 {
            let p = params_of(&[("plane", i(k))]);
            let out = run_once("bit_plane", bit_plane, &input, None, &p);
            for v in &out.data {
                assert!(*v == 0.0 || *v == 1.0, "bit_plane produced {v}");
            }
        }
        // spot check: 0.5 -> u = 127 -> bit 0 is 1, bit 7 is 0.
        let one = grey_frame(1, 1, 0.5);
        let out0 = run_once(
            "bit_plane",
            bit_plane,
            &one,
            None,
            &params_of(&[("plane", i(0))]),
        );
        assert_eq!(out0.data, vec![1.0, 1.0, 1.0]);
        let out7 = run_once(
            "bit_plane",
            bit_plane,
            &one,
            None,
            &params_of(&[("plane", i(7))]),
        );
        assert_eq!(out7.data, vec![0.0, 0.0, 0.0]);
    }

    #[test]
    fn hist_kidnap_output_luminance_is_monotonic_in_input_rank() {
        // greyscale gradient with distinct luminances: the output
        // luminance must be non-decreasing in input-luminance
        // order (a brighter input pixel never maps darker).
        let (w, h) = (16, 16);
        let n = w * h;
        let mut input = Frame::new(w, h);
        for idx in 0..n {
            let v = (idx as f32 + 1.0) / (n as f32 + 1.0);
            input.data[idx * 3] = v;
            input.data[idx * 3 + 1] = v;
            input.data[idx * 3 + 2] = v;
        }
        // greyscale gradient with distinct luminances: the output
        // luminance must be monotonic in input-luminance order —
        // non-decreasing for flat/bimodal, and for ramp either
        // direction, since the coin flip may reverse the target
        // (a brighter input pixel never maps darker than a dimmer
        // one, up to that global reversal).
        for target in ["ramp", "flat", "bimodal"] {
            let p = params_of(&[("target", s(target))]);
            let out = run_once("hist_kidnap", hist_kidnap, &input, None, &p);
            let mut lums = Vec::with_capacity(n);
            for idx in 0..n {
                lums.push(out.lum_f64(idx % w, idx / w));
            }
            let eps = 1e-6;
            let non_dec = lums.windows(2).all(|w| w[1] + eps >= w[0]);
            let non_inc = lums.windows(2).all(|w| w[1] <= w[0] + eps);
            assert!(
                non_dec || non_inc,
                "{target}: output luminance is not monotonic in input rank"
            );
            if target != "ramp" {
                assert!(non_dec, "{target}: expected non-decreasing output luminance");
            }
        }
    }
}
