//! ascii and ghost_ascii (design §4.3, §5).
//!
//! glyph compositing from the native rust rasterizer (`font.rs`):
//! DejaVu Sans Mono, with the Noto Emoji variable font as the
//! fallback for characters DejaVu has no glyph for. per-cell
//! detector fields (`detectors.rs`), palette index math
//! (`palette.rs`: ramp / density / second / bag), jitter and
//! rotation from the dedicated `ctx.jit` stream.
//!
//! the hard parts, and where the python reference
//! (`gigglebitch/filters/ascii.py`) must be read closely:
//! - the glyph canvas is (cols*cell, rows*cell), then resized to
//!   (w, h) with NEAREST — a partial cell at the right/bottom edge
//!   is cropped by the resize, not drawn.
//! - the cell colour is the f64 mean of the cell's pixels, *255,
//!   truncated to int — per channel.
//! - jitter draws happen for every cell, including spaces, so
//!   changing the palette cannot reshuffle positions; the draws
//!   come from the dedicated jitter stream, separate from the
//!   stochastic-pick stream, so enabling jitter never changes
//!   which glyphs are picked.
//! - rotation renders the glyph onto a tile of 3*font_size and
//!   rotates it about its own centre; python uses bicubic
//!   resampling there, rust uses BILINEAR (the documented rust
//!   choice, design §4.3 — the exact resample kernel need not
//!   match Pillow's). the tile is premultiplied RGBA before the
//!   rotation so the bilinear pass cannot smear colour into
//!   transparent regions.
//! - ghost_ascii: base = arr * dim; mask = (glyph luminance sum
//!   > 0.02) * glyph_opacity; out = base*(1-mask) + glyphs*mask.
//!
//! placement notes (the parent calibrates these against Pillow
//! after integration):
//! - the glyph bitmap's top-left is placed with
//!   `Glyph::left_x` / `Glyph::top_y` for the Pillow anchor point,
//!   rounded to the nearest integer pixel (the same rounding
//!   `font.rs`' `ink_coverage` uses).
//! - the angle-0 stamp composites coverage alpha over the canvas
//!   with rounding to the nearest u8 level; Pillow's own blend
//!   rounds too, so this is the closest cheap match.
//! - the rotation centre is the tile's geometric centre
//!   (ts/2, ts/2); Pillow rotates about the image centre as well,
//!   and any half-pixel difference there is a calibration item,
//!   not a correctness one.

use crate::detectors;
use crate::effects::EffectCtx;
use crate::font::Glyph;
use crate::frame::Frame;
use crate::palette::{density_order, dist_sample, pick_index, BUILTIN_PALETTES};
use crate::params::Params;
use crate::rng::StepRngExt;

const ASCII_KNOWN: &[&str] = &[
    "palette",
    "palette_mode",
    "second_detector",
    "detector",
    "cell",
    "font_size",
    "color",
    "stochastic",
    "jitter",
    "jitter_dist",
    "rotation",
    "palette_chars",
    "palette_default_mode",
];

const GHOST_KNOWN: &[&str] = &[
    "palette",
    "palette_mode",
    "second_detector",
    "detector",
    "cell",
    "font_size",
    "dim",
    "glyph_opacity",
    "stochastic",
    "jitter",
    "jitter_dist",
    "rotation",
    "palette_chars",
    "palette_default_mode",
];

/// the resolved parameters for one ascii/ghost_ascii render:
/// palette characters (darkest first), the reading mode, the
/// detector names, the grid, and the jitter/rotation scales.
struct AsciiOpts {
    chars: Vec<char>,
    mode: String,
    detector: String,
    second_detector: String,
    cell: usize,
    fs: i64,
    color: bool,
    stochastic: bool,
    jitter: f64,
    jitter_dist: String,
    rotation: f64,
}

/// parse and validate the scalar params, resolve the palette
/// (pushing the density-drop / bag-ignores-stochastic warnings
/// into `ctx.warnings`, in python's words), and return the
/// render options. `default_palette` is "dense" for ascii and
/// "random" for ghost_ascii; `use_color_param` is false for
/// ghost_ascii, whose colour is always on.
fn resolve(ctx: &mut EffectCtx, params: &Params, default_palette: &str, use_color_param: bool) -> Result<AsciiOpts, String> {
    let palette = params.string("palette", default_palette)?;
    let palette_chars = params.opt_string("palette_chars")?;
    let palette_mode = params.opt_string("palette_mode")?;
    let palette_default_mode = params
        .opt_string("palette_default_mode")?
        .filter(|s| !s.is_empty());
    let detector = params.string("detector", "lightness")?;
    let second_detector = params.string("second_detector", "saturation")?;
    if second_detector != "saturation" && second_detector != "edges" {
        return Err(format!(
            "unknown second_detector {second_detector:?} — expected one of saturation, edges"
        ));
    }
    let cell = params.i64("cell", 10)?;
    if cell < 1 {
        return Err(format!("cell must be at least 1, got {cell}"));
    }
    let cell = cell as usize;
    let fs = match params.opt_i64("font_size")? {
        Some(v) if v > 0 => v,
        _ => (cell as f64 * 1.4) as i64,
    };
    let color = if use_color_param {
        params.bool("color", true)?
    } else {
        true
    };
    let stochastic = params.bool("stochastic", false)?;
    let jitter = params.f64("jitter", 0.0)?;
    if jitter < 0.0 {
        return Err(format!("jitter must be 0 or more, got {jitter}"));
    }
    let jitter_dist = params.string("jitter_dist", "uniform")?;
    if jitter_dist != "uniform" && jitter_dist != "normal" && jitter_dist != "triangular" {
        return Err(format!(
            "unknown jitter_dist {jitter_dist:?} — expected one of uniform, normal, triangular"
        ));
    }
    let rotation = params.f64("rotation", 0.0)?;
    if rotation < 0.0 {
        return Err(format!("rotation must be 0 or more, got {rotation}"));
    }

    // palette resolution, in python's order: resolved characters
    // first (used exactly as given), then "random", then the
    // builtin name. an unknown name is a hard error here — the
    // api guarantees resolution, so there is no silent fall back
    // to dense (python falls back, rust does not: design §0's
    // no-compat rule lets the rust core be strict where python
    // was forgiving).
    let chars_str = if let Some(pc) = palette_chars {
        pc
    } else if palette == "random" {
        let idx = ctx.rng.randrange_n(BUILTIN_PALETTES.len() as i64) as usize;
        BUILTIN_PALETTES[idx].1.to_string()
    } else if let Some(c) = crate::palette::builtin_palette(&palette) {
        c.to_string()
    } else {
        return Err(format!("unknown palette {palette:?}"));
    };
    if chars_str.is_empty() {
        return Err(format!("palette {palette:?} resolves to no characters"));
    }

    // effective mode: the line's mode, else the palette's saved
    // default, else ramp.
    let mode = palette_mode
        .or(palette_default_mode)
        .unwrap_or_else(|| "ramp".to_string());
    if mode != "ramp" && mode != "density" && mode != "second" && mode != "bag" {
        return Err(format!(
            "unknown palette_mode {mode:?} — expected one of ramp, density, second, bag"
        ));
    }

    let chars: Vec<char>;
    if mode == "density" {
        let (ordered, dropped) = density_order(&chars_str, ctx.fonts);
        if !dropped.is_empty() {
            ctx.warnings.push(format!(
                "density mode dropped {} the render font cannot draw: {} — they would draw blank",
                if dropped.len() == 1 {
                    "character"
                } else {
                    "characters"
                },
                dropped
                    .iter()
                    .map(|c| c.to_string())
                    .collect::<Vec<_>>()
                    .join(" ")
            ));
        }
        chars = ordered.chars().collect();
    } else {
        chars = chars_str.chars().collect();
        if mode == "bag" && stochastic {
            ctx.warnings.push(
                "palette_mode=bag ignores stochastic=true — bag already draws each glyph from a brightness-weighted distribution"
                    .to_string(),
            );
        }
    }
    if chars.is_empty() {
        return Err(format!(
            "palette {palette:?} resolves to no drawable characters"
        ));
    }

    Ok(AsciiOpts {
        chars,
        mode,
        detector,
        second_detector,
        cell,
        fs,
        color,
        stochastic,
        jitter,
        jitter_dist,
        rotation,
    })
}

/// per-cell means of a detector field: the field is measured
/// over the full input, then averaged over each cell×cell block
/// (clipped to the image bounds — in practice every cell is a
/// full block, since cols*cell <= w and rows*cell <= h).
fn cell_means(
    field: &[f32],
    w: usize,
    h: usize,
    cell: usize,
    cols: usize,
    rows: usize,
) -> Vec<f64> {
    let mut out = vec![0.0f64; cols * rows];
    for r in 0..rows {
        for c in 0..cols {
            let x0 = c * cell;
            let y0 = r * cell;
            let x1 = ((c + 1) * cell).min(w);
            let y1 = ((r + 1) * cell).min(h);
            let mut sum = 0.0f64;
            let mut n = 0usize;
            for y in y0..y1 {
                for x in x0..x1 {
                    sum += field[y * w + x] as f64;
                    n += 1;
                }
            }
            out[r * cols + c] = if n > 0 { sum / n as f64 } else { 0.0 };
        }
    }
    out
}

/// the cell colour: the f64 mean of the cell's input pixels per
/// channel, *255, truncated to int — python's
/// `tuple(int(x) for x in (px.mean(...) * 255))`.
fn cell_colour(input: &Frame, r: usize, c: usize, cell: usize) -> [u8; 3] {
    let (w, h) = (input.w, input.h);
    let x0 = c * cell;
    let y0 = r * cell;
    let x1 = ((c + 1) * cell).min(w);
    let y1 = ((r + 1) * cell).min(h);
    let mut sum = [0.0f64; 3];
    let mut n = 0.0f64;
    for y in y0..y1 {
        for x in x0..x1 {
            for ch in 0..3 {
                sum[ch] += input.get(x, y, ch) as f64;
            }
            n += 1.0;
        }
    }
    let mut col = [0u8; 3];
    for ch in 0..3 {
        col[ch] = ((sum[ch] / n * 255.0) as i64).clamp(0, 255) as u8;
    }
    col
}

/// stamp one glyph straight onto the u8 canvas at the Pillow
/// anchor point (anchor_x, anchor_y): the bitmap's top-left is
/// `left_x`/`top_y`, rounded to the nearest pixel. coverage
/// alpha-composites over the canvas (which starts black, and
/// glyphs may overlap from jitter): canvas = canvas*(1-a) +
/// colour*a, rounded to the nearest level.
fn stamp(
    canvas: &mut [u8],
    cw: usize,
    ch: usize,
    glyph: &Glyph,
    anchor_x: f64,
    anchor_y: f64,
    col: [u8; 3],
) {
    let left = glyph.left_x(anchor_x as f32).round() as i32;
    let top = glyph.top_y(anchor_y as f32).round() as i32;
    for gy in 0..glyph.height {
        let py = top + gy as i32;
        if py < 0 || py >= ch as i32 {
            continue;
        }
        for gx in 0..glyph.width {
            let a = glyph.coverage[gy * glyph.width + gx];
            if a == 0 {
                continue;
            }
            let px = left + gx as i32;
            if px < 0 || px >= cw as i32 {
                continue;
            }
            let af = a as f32 / 255.0;
            let k = (py as usize * cw + px as usize) * 3;
            for c in 0..3 {
                let v = canvas[k + c] as f32 * (1.0 - af) + col[c] as f32 * af;
                canvas[k + c] = v.round().clamp(0.0, 255.0) as u8;
            }
        }
    }
}

/// bilinear sample of a premultiplied-RGBA tile at (sx, sy);
/// outside the tile is transparent (0, 0, 0, 0).
fn sample_bilinear(tile: &[f32], ts: usize, sx: f64, sy: f64) -> (f32, f32, f32, f32) {
    let x0 = sx.floor() as i32;
    let y0 = sy.floor() as i32;
    let fx = (sx - x0 as f64) as f32;
    let fy = (sy - y0 as f64) as f32;
    let mut out = [0.0f32; 4];
    for j in 0..2 {
        for i in 0..2 {
            let tx = x0 + i;
            let ty = y0 + j;
            if tx < 0 || ty < 0 || tx >= ts as i32 || ty >= ts as i32 {
                continue;
            }
            let w = (if i == 0 { 1.0 - fx } else { fx }) * (if j == 0 { 1.0 - fy } else { fy });
            let k = (ty as usize * ts + tx as usize) * 4;
            for c in 0..4 {
                out[c] += tile[k + c] * w;
            }
        }
    }
    (out[0], out[1], out[2], out[3])
}

/// stamp one glyph rotated by `ang_deg` degrees. python renders
/// the glyph onto a (3*fs)x(3*fs) tile at anchor (fs, fs),
/// rotates the tile about its own centre with bicubic
/// resampling, and pastes it at (anchor - fs). rust does the
/// same shape with BILINEAR resampling (design §4.3: the exact
/// resample kernel need not match Pillow's) on a premultiplied
/// RGBA tile, so the bilinear pass cannot bleed colour into
/// transparent regions. the rotation direction matches Pillow's
/// `Image.rotate(angle)`: positive angles are counterclockwise
/// as seen on screen (y grows downward, so the forward map is
/// [[cos, sin], [-sin, cos]] and the sampler uses its inverse).
fn stamp_rotated(
    canvas: &mut [u8],
    cw: usize,
    ch: usize,
    glyph: &Glyph,
    anchor_x: f64,
    anchor_y: f64,
    ang_deg: f64,
    fs: i64,
    col: [u8; 3],
) {
    let ts = (fs * 3).max(1) as usize;
    // the tile, premultiplied RGBA: glyph at anchor (fs, fs),
    // colour with alpha = coverage.
    let mut tile = vec![0.0f32; ts * ts * 4];
    let left = glyph.left_x(fs as f32).round() as i32;
    let top = glyph.top_y(fs as f32).round() as i32;
    for gy in 0..glyph.height {
        let ty = top + gy as i32;
        if ty < 0 || ty >= ts as i32 {
            continue;
        }
        for gx in 0..glyph.width {
            let a = glyph.coverage[gy * glyph.width + gx];
            if a == 0 {
                continue;
            }
            let tx = left + gx as i32;
            if tx < 0 || tx >= ts as i32 {
                continue;
            }
            let af = a as f32 / 255.0;
            let k = (ty as usize * ts + tx as usize) * 4;
            tile[k] = col[0] as f32 * af;
            tile[k + 1] = col[1] as f32 * af;
            tile[k + 2] = col[2] as f32 * af;
            tile[k + 3] = af;
        }
    }
    // rotate about the tile's geometric centre; paste at
    // round(anchor - fs), exactly as python's paste does.
    let cx = ts as f64 / 2.0;
    let cy = ts as f64 / 2.0;
    let th = ang_deg.to_radians();
    let (cos, sin) = (th.cos(), th.sin());
    let px0 = (anchor_x - fs as f64).round() as i32;
    let py0 = (anchor_y - fs as f64).round() as i32;
    for oy in 0..ts {
        let py = py0 + oy as i32;
        if py < 0 || py >= ch as i32 {
            continue;
        }
        for ox in 0..ts {
            let px = px0 + ox as i32;
            if px < 0 || px >= cw as i32 {
                continue;
            }
            let dx = ox as f64 - cx;
            let dy = oy as f64 - cy;
            // inverse map: source = centre + M(-θ)·(p - centre).
            let sx = cx + cos * dx - sin * dy;
            let sy = cy + sin * dx + cos * dy;
            let (pr, pg, pb, pa) = sample_bilinear(&tile, ts, sx, sy);
            if pa <= 0.0 {
                continue;
            }
            let k = (py as usize * cw + px as usize) * 3;
            for (c, pv) in [pr, pg, pb].iter().enumerate() {
                let v = canvas[k + c] as f32 * (1.0 - pa) + pv;
                canvas[k + c] = v.round().clamp(0.0, 255.0) as u8;
            }
        }
    }
}

/// render the glyph canvas: a (cols*cell)x(rows*cell) u8 RGB
/// image, black background. returns the canvas plus its dims.
///
/// draw order is fixed for determinism: the palette-random pick
/// (step stream) already happened in `resolve`, before this
/// call; per cell, row-major, the glyph pick draws from the aux
/// stream, then the jitter draws (dx, dy, ang, in that order)
/// from the jit stream — for every cell, including spaces, so
/// changing the palette cannot reshuffle positions.
fn render_canvas(ctx: &mut EffectCtx, o: &AsciiOpts) -> Result<(Vec<u8>, usize, usize), String> {
    let input = ctx.input;
    let (w, h) = (input.w, input.h);
    let cell = o.cell;
    let cols = (w / cell).max(1);
    let rows = (h / cell).max(1);
    let cw = cols * cell;
    let chh = rows * cell;

    // the detector fields, measured over the full input and
    // averaged per cell. the scratch planes are borrowed only
    // long enough to reduce them to per-cell means.
    let n = w * h;
    let v_means = {
        let plane = ctx.scratch.plane(n);
        detectors::measure(&o.detector, input, plane)?;
        cell_means(plane, w, h, cell, cols, rows)
    };
    let u_means = if o.mode == "second" {
        let plane = ctx.scratch.plane(n);
        detectors::measure(&o.second_detector, input, plane)?;
        let mut m = cell_means(plane, w, h, cell, cols, rows);
        for v in m.iter_mut() {
            *v = v.clamp(0.0, 1.0);
        }
        m
    } else {
        vec![0.0; cols * rows]
    };

    let mut canvas = vec![0u8; cw * chh * 3];
    let jscale = o.jitter * cell as f64;
    let fs_f = o.fs as f32;
    for r in 0..rows {
        for c in 0..cols {
            let i = r * cols + c;
            let idx = pick_index(
                v_means[i],
                u_means[i],
                &o.chars,
                &o.mode,
                o.stochastic,
                &mut *ctx.aux,
            );
            let ch = o.chars[idx];
            // jitter draws happen for every cell, including
            // spaces, in dx, dy, ang order. `dist_sample`
            // draws nothing at scale 0, so calling it
            // unconditionally is exactly python's `if
            // jitter_on` gate: no draws are consumed when
            // jitter and rotation are both 0.
            let dx = dist_sample(&mut *ctx.jit, &o.jitter_dist, jscale);
            let dy = dist_sample(&mut *ctx.jit, &o.jitter_dist, jscale);
            let ang = dist_sample(&mut *ctx.jit, &o.jitter_dist, o.rotation);
            if ch == ' ' {
                continue;
            }
            let col = if o.color {
                cell_colour(input, r, c, cell)
            } else {
                [230, 230, 230]
            };
            let Some(glyph) = ctx.fonts.rasterize(ch, fs_f) else {
                continue;
            };
            if glyph.is_empty() {
                continue;
            }
            let ax = c as f64 * cell as f64 + dx;
            let ay = r as f64 * cell as f64 + dy;
            if ang == 0.0 {
                stamp(&mut canvas, cw, chh, &glyph, ax, ay, col);
            } else {
                stamp_rotated(&mut canvas, cw, chh, &glyph, ax, ay, ang, o.fs, col);
            }
        }
    }
    Ok((canvas, cw, chh))
}

/// the glyph canvas resized to (w, h) with NEAREST —
///
/// out[x, y] = canvas[x * cw / w, y * ch / h], integer math.
/// python uses `Image.NEAREST` here; the bicubic resize helper
/// is deliberately not used.
fn write_nearest(ctx: &mut EffectCtx, canvas: &[u8], cw: usize, ch: usize) {
    let (w, h) = (ctx.out.w, ctx.out.h);
    let out = &mut *ctx.out;
    for y in 0..h {
        let sy = y * ch / h;
        for x in 0..w {
            let sx = x * cw / w;
            let k = (sy * cw + sx) * 3;
            for c in 0..3 {
                out.set(x, y, c, canvas[k + c] as f32 / 255.0);
            }
        }
    }
}

pub fn ascii(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(ASCII_KNOWN)?;
    let opts = resolve(ctx, params, "dense", true)?;
    let (canvas, cw, ch) = render_canvas(ctx, &opts)?;
    write_nearest(ctx, &canvas, cw, ch);
    Ok(())
}

pub fn ghost_ascii(ctx: &mut EffectCtx, params: &Params) -> Result<(), String> {
    params.check_known(GHOST_KNOWN)?;
    let opts = resolve(ctx, params, "random", false)?;
    let dim = params.f64("dim", 0.35)?;
    let glyph_opacity = params.f64("glyph_opacity", 1.0)?;
    let (canvas, cw, ch) = render_canvas(ctx, &opts)?;
    // base = input * dim; mask = (glyph luminance sum > 0.02) *
    // glyph_opacity, per pixel, same for all channels;
    // out = base*(1-mask) + glyphs*mask. the glyphs are the
    // nearest-resized canvas as f32/255, sampled inline so no
    // intermediate frame is needed.
    let (w, h) = (ctx.input.w, ctx.input.h);
    let input = ctx.input;
    let out = &mut *ctx.out;
    for y in 0..h {
        let sy = y * ch / h;
        for x in 0..w {
            let sx = x * cw / w;
            let k = (sy * cw + sx) * 3;
            let g = [
                canvas[k] as f32 / 255.0,
                canvas[k + 1] as f32 / 255.0,
                canvas[k + 2] as f32 / 255.0,
            ];
            let mask = if g[0] + g[1] + g[2] > 0.02 {
                glyph_opacity as f32
            } else {
                0.0
            };
            for c in 0..3 {
                let base = input.get(x, y, c) * dim as f32;
                out.set(x, y, c, base * (1.0 - mask) + g[c] * mask);
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::effects::EffectCtx;
    use crate::font::fonts;
    use crate::frame::{Frame, Scratch};
    use crate::params::{ParamValue, Params};
    use crate::rng::{secondary_rng, step_rng, step_seed};
    use std::collections::HashMap;

    fn p(pairs: &[(&str, ParamValue)]) -> Params {
        let mut map = HashMap::new();
        for (k, v) in pairs {
            map.insert(k.to_string(), v.clone());
        }
        Params { map }
    }

    fn solid(w: usize, h: usize, r: f32, g: f32, b: f32) -> Frame {
        let mut f = Frame::new(w, h);
        for i in 0..w * h {
            f.data[i * 3] = r;
            f.data[i * 3 + 1] = g;
            f.data[i * 3 + 2] = b;
        }
        f
    }

    fn run(
        fx: fn(&mut EffectCtx, &Params) -> Result<(), String>,
        input: &Frame,
        params: &Params,
        seed: i64,
    ) -> Result<(Frame, Vec<String>), String> {
        let mut out = Frame::new(input.w, input.h);
        let mut scratch = Scratch::default();
        let mut warnings = Vec::new();
        let sseed = step_seed(seed, 0, "ascii");
        let mut rng = step_rng(seed, 0, "ascii");
        let mut aux = secondary_rng(sseed, "aux");
        let mut jit = secondary_rng(sseed, "jitter");
        let res = {
            let mut ctx = EffectCtx {
                input,
                out: &mut out,
                scratch: &mut scratch,
                rng: &mut rng,
                aux: &mut aux,
                jit: &mut jit,
                history: None,
                fonts: fonts(),
                warnings: &mut warnings,
            };
            fx(&mut ctx, params)
        };
        res.map(|()| (out, warnings))
    }

    fn quadrant_sums(f: &Frame, qw: usize, qh: usize) -> [f32; 4] {
        let mut sums = [0.0f32; 4];
        for y in 0..f.h {
            for x in 0..f.w {
                let q = (y / qh).min(1) * 2 + (x / qw).min(1);
                for c in 0..3 {
                    sums[q] += f.get(x, y, c);
                }
            }
        }
        sums
    }

    #[test]
    fn determinism_same_seed_same_output() {
        let input = solid(30, 20, 0.5, 0.5, 0.5);
        let params = p(&[
            ("palette_chars", ParamValue::Str(" .:-=+*#%@".into())),
            ("stochastic", ParamValue::Bool(true)),
            ("jitter", ParamValue::Float(0.5)),
            ("rotation", ParamValue::Float(20.0)),
        ]);
        let (a, _) = run(ascii, &input, &params, 42).unwrap();
        let (b, _) = run(ascii, &input, &params, 42).unwrap();
        assert_eq!(a.data, b.data);
        // and a different seed renders differently (the streams
        // actually move the output).
        let (c, _) = run(ascii, &input, &params, 43).unwrap();
        assert_ne!(a.data, c.data);
    }

    #[test]
    fn single_glyph_inks_every_cell() {
        // solid mid-grey, palette "#" only: every cell picks '#'.
        let input = solid(20, 20, 0.5, 0.5, 0.5);
        let params = p(&[
            ("palette_chars", ParamValue::Str("#".into())),
            ("cell", ParamValue::Int(10)),
        ]);
        let (out, _) = run(ascii, &input, &params, 7).unwrap();
        let sums = quadrant_sums(&out, 10, 10);
        for (i, s) in sums.iter().enumerate() {
            assert!(*s > 0.0, "quadrant {i} has no ink");
        }
        // the ink is the mid-grey cell colour, not white: the
        // brightest pixel is the cell colour (~0.5), not 1.0.
        let max = out.data.iter().fold(0.0f32, |m, &v| m.max(v));
        assert!(max > 0.3 && max < 0.7, "max pixel {max}");
    }

    #[test]
    fn density_mode_drops_undrawable_character_and_warns() {
        let input = solid(20, 20, 0.5, 0.5, 0.5);
        let params = p(&[
            ("palette_chars", ParamValue::Str("#\u{E000}".into())),
            ("palette_mode", ParamValue::Str("density".into())),
            ("cell", ParamValue::Int(10)),
        ]);
        let (out, warnings) = run(ascii, &input, &params, 7).unwrap();
        assert_eq!(warnings.len(), 1);
        assert_eq!(
            warnings[0],
            "density mode dropped character the render font cannot draw: \u{E000} — they would draw blank"
        );
        // the render still works: '#' survives the drop and inks.
        assert!(out.data.iter().any(|&v| v > 0.0));
    }

    #[test]
    fn bag_mode_with_stochastic_warns() {
        let input = solid(20, 20, 0.5, 0.5, 0.5);
        let params = p(&[
            ("palette_mode", ParamValue::Str("bag".into())),
            ("stochastic", ParamValue::Bool(true)),
        ]);
        let (_, warnings) = run(ascii, &input, &params, 7).unwrap();
        assert_eq!(warnings.len(), 1);
        assert_eq!(
            warnings[0],
            "palette_mode=bag ignores stochastic=true — bag already draws each glyph from a brightness-weighted distribution"
        );
    }

    #[test]
    fn ghost_with_zero_opacity_returns_input() {
        let input = solid(20, 20, 0.2, 0.4, 0.6);
        let params = p(&[
            ("dim", ParamValue::Float(1.0)),
            ("glyph_opacity", ParamValue::Float(0.0)),
        ]);
        let (out, _) = run(ghost_ascii, &input, &params, 7).unwrap();
        assert_eq!(out.data, input.data);
    }

    #[test]
    fn ghost_dims_the_base_where_there_is_no_glyph() {
        // palette " " only: no glyphs anywhere, so the whole
        // output is the dimmed input.
        let input = solid(20, 20, 0.4, 0.4, 0.4);
        let params = p(&[
            ("palette_chars", ParamValue::Str(" ".into())),
            ("dim", ParamValue::Float(0.5)),
            ("glyph_opacity", ParamValue::Float(1.0)),
        ]);
        let (out, _) = run(ghost_ascii, &input, &params, 7).unwrap();
        for &v in &out.data {
            assert!((v - 0.2).abs() < 1e-6, "expected 0.2, got {v}");
        }
    }

    #[test]
    fn whole_image_cell_draws_one_glyph() {
        let input = solid(20, 20, 0.5, 0.5, 0.5);
        let params = p(&[
            ("palette_chars", ParamValue::Str("#".into())),
            ("cell", ParamValue::Int(20)),
        ]);
        let (out, _) = run(ascii, &input, &params, 7).unwrap();
        let sum: f32 = out.data.iter().sum();
        assert!(sum > 0.0, "the single glyph drew nothing");
        // one '#' glyph: inked, but nowhere near the whole frame.
        assert!(sum < 20.0 * 20.0 * 3.0 * 0.9, "sum {sum}");
    }

    #[test]
    fn rotation_renders_and_changes_the_output() {
        let input = solid(20, 20, 0.5, 0.5, 0.5);
        let base_params = p(&[
            ("palette_chars", ParamValue::Str("#".into())),
            ("cell", ParamValue::Int(10)),
        ]);
        let rot_params = p(&[
            ("palette_chars", ParamValue::Str("#".into())),
            ("cell", ParamValue::Int(10)),
            ("rotation", ParamValue::Float(30.0)),
        ]);
        let (flat, _) = run(ascii, &input, &base_params, 7).unwrap();
        let (rot, _) = run(ascii, &input, &rot_params, 7).unwrap();
        assert!(rot.data.iter().any(|&v| v > 0.0), "rotated glyph drew nothing");
        assert_ne!(flat.data, rot.data);
        let (rot2, _) = run(ascii, &input, &rot_params, 7).unwrap();
        assert_eq!(rot.data, rot2.data);
    }

    #[test]
    fn second_mode_renders() {
        let mut input = solid(20, 20, 0.5, 0.5, 0.5);
        // a saturated corner so the second field varies.
        for y in 0..10 {
            for x in 0..10 {
                input.set(x, y, 0, 1.0);
                input.set(x, y, 1, 0.0);
                input.set(x, y, 2, 0.0);
            }
        }
        let params = p(&[
            ("palette_mode", ParamValue::Str("second".into())),
            ("cell", ParamValue::Int(10)),
        ]);
        let (out, _) = run(ascii, &input, &params, 7).unwrap();
        assert!(out.data.iter().any(|&v| v > 0.0));
    }

    #[test]
    fn unknown_palette_is_a_hard_error() {
        let input = solid(10, 10, 0.5, 0.5, 0.5);
        let params = p(&[("palette", ParamValue::Str("nope".into()))]);
        assert!(run(ascii, &input, &params, 7).is_err());
    }

    #[test]
    fn unknown_mode_is_a_hard_error() {
        let input = solid(10, 10, 0.5, 0.5, 0.5);
        let params = p(&[("palette_mode", ParamValue::Str("weird".into()))]);
        assert!(run(ascii, &input, &params, 7).is_err());
    }

    #[test]
    fn unknown_param_is_rejected() {
        let input = solid(10, 10, 0.5, 0.5, 0.5);
        let params = p(&[("bg", ParamValue::Str("black".into()))]);
        assert!(run(ascii, &input, &params, 7).is_err());
    }
}
