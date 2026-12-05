//! detector fields — per-pixel measurements over a frame, as the
//! ascii effect's glyph picker reads them (design §5, detectors).
//! ported from `gigglebitch/detectors.py`, including the rules that
//! keep the fields stable:
//!
//! - lightness/darkness use the float64 mean (the mean of 3 float32
//!   values is exact in f64, so the field is bit-identical whatever
//!   SIMD path a machine dispatches).
//! - the `edges` detector is a forward difference with edge
//!   replication (`np.diff(..., prepend=...)`) — the prepend is what
//!   keeps the first row/column defined (their difference is 0).

use crate::frame::Frame;

/// measure a detector field into `out` (a plane of w*h f32s).
/// unknown names are rejected by the caller.
pub fn measure(name: &str, frame: &Frame, out: &mut [f32]) -> Result<(), String> {
    match name {
        "lightness" => Ok(lightness(frame, out)),
        "darkness" => Ok(darkness(frame, out)),
        "saturation" => Ok(saturation(frame, out)),
        "edges" => Ok(edges(frame, out)),
        _ => Err(format!("unknown detector {name:?}")),
    }
}

pub fn lightness(frame: &Frame, out: &mut [f32]) {
    for y in 0..frame.h {
        for x in 0..frame.w {
            out[y * frame.w + x] = frame.lum_f64(x, y) as f32;
        }
    }
}

pub fn darkness(frame: &Frame, out: &mut [f32]) {
    for y in 0..frame.h {
        for x in 0..frame.w {
            out[y * frame.w + x] = 1.0 - frame.lum_f64(x, y) as f32;
        }
    }
}

pub fn saturation(frame: &Frame, out: &mut [f32]) {
    for y in 0..frame.h {
        for x in 0..frame.w {
            let r = frame.get(x, y, 0);
            let g = frame.get(x, y, 1);
            let b = frame.get(x, y, 2);
            out[y * frame.w + x] = r.max(g).max(b) - r.min(g).min(b);
        }
    }
}

pub fn edges(frame: &Frame, out: &mut [f32]) {
    // forward differences with the first row/column prepended, so
    // gx[0] and gy[0] are 0 — the prepend rule, ported verbatim.
    let w = frame.w;
    let h = frame.h;
    let mut max_e = 1e-6f32;
    for y in 0..h {
        for x in 0..w {
            let g = frame.lum_f64(x, y) as f32;
            let gx = if x == 0 {
                0.0
            } else {
                (g - frame.lum_f64(x - 1, y) as f32).abs()
            };
            let gy = if y == 0 {
                0.0
            } else {
                (g - frame.lum_f64(x, y - 1) as f32).abs()
            };
            let e = gx + gy;
            if e > max_e {
                max_e = e;
            }
            out[y * w + x] = e;
        }
    }
    for v in out.iter_mut() {
        *v /= max_e;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn solid(w: usize, h: usize, r: f32, g: f32, b: f32) -> Frame {
        let mut f = Frame::new(w, h);
        for i in 0..w * h {
            f.data[i * 3] = r;
            f.data[i * 3 + 1] = g;
            f.data[i * 3 + 2] = b;
        }
        f
    }

    #[test]
    fn lightness_is_the_mean() {
        let f = solid(2, 1, 0.2, 0.4, 0.6);
        let mut out = vec![0.0; 2];
        lightness(&f, &mut out);
        assert!((out[0] - 0.4).abs() < 1e-6);
    }

    #[test]
    fn darkness_inverts() {
        let f = solid(1, 1, 0.2, 0.4, 0.6);
        let mut out = vec![0.0; 1];
        darkness(&f, &mut out);
        assert!((out[0] - 0.6).abs() < 1e-6);
    }

    #[test]
    fn edges_first_row_and_column_are_zero() {
        // a step edge in the middle: the first row/column measure 0.
        let mut f = Frame::new(4, 4);
        for y in 0..4 {
            for x in 0..4 {
                let v = if x >= 2 { 1.0 } else { 0.0 };
                f.set(x, y, 0, v);
                f.set(x, y, 1, v);
                f.set(x, y, 2, v);
            }
        }
        let mut out = vec![0.0; 16];
        edges(&f, &mut out);
        assert_eq!(out[0], 0.0); // first row
        assert_eq!(out[4], 0.0); // first column, second row
        assert!(out[6] > 0.0); // on the edge
    }
}
