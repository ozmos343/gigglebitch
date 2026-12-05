//! a frame: one f32 RGB image, row-major, interleaved, values in [0, 1].
//!
//! the pipeline owns its frames and ping-pongs between two of them
//! (see pipeline.rs); effects borrow `&Frame` and write into a
//! `&mut Frame` the pipeline hands them. no effect owns a frame and
//! no effect returns a freshly allocated one — that is the whole
//! point of the rewrite (design §3).

#[derive(Clone, Debug)]
pub struct Frame {
    pub w: usize,
    pub h: usize,
    /// RGB interleaved, `data[(y * w + x) * 3 + c]`, f32 in [0, 1].
    pub data: Vec<f32>,
}

impl Frame {
    pub fn new(w: usize, h: usize) -> Self {
        Frame {
            w,
            h,
            data: vec![0.0; w * h * 3],
        }
    }

    pub fn from_u8(w: usize, h: usize, bytes: &[u8]) -> Result<Self, String> {
        if bytes.len() != w * h * 3 {
            return Err(format!(
                "image bytes are {} long, expected {} ({}x{} RGB)",
                bytes.len(),
                w * h * 3,
                w,
                h
            ));
        }
        let data: Vec<f32> = bytes.iter().map(|&b| b as f32 / 255.0).collect();
        Ok(Frame { w, h, data })
    }

    /// f32 -> u8 with truncation toward zero, matching numpy's
    /// `astype(np.uint8)` — the one place where matching the python
    /// conversion exactly is free, so it is done (design §2).
    pub fn to_u8_trunc(&self) -> Vec<u8> {
        self.data
            .iter()
            .map(|&v| (v.clamp(0.0, 1.0) * 255.0) as u8)
            .collect()
    }

    #[inline]
    pub fn idx(&self, x: usize, y: usize, c: usize) -> usize {
        (y * self.w + x) * 3 + c
    }

    #[inline]
    pub fn get(&self, x: usize, y: usize, c: usize) -> f32 {
        self.data[self.idx(x, y, c)]
    }

    #[inline]
    pub fn set(&mut self, x: usize, y: usize, c: usize, v: f32) {
        let i = self.idx(x, y, c);
        self.data[i] = v;
    }

    pub fn fill(&mut self, v: f32) {
        self.data.fill(v);
    }

    /// copy another frame's contents into this one (same dims).
    /// used for the block snapshot stack's frozen copies.
    pub fn copy_from_frame(&mut self, other: &Frame) {
        debug_assert_eq!((self.w, self.h), (other.w, other.h));
        self.data.copy_from_slice(&other.data);
    }

    pub fn clip_in_place(&mut self) {
        for v in self.data.iter_mut() {
            *v = v.clamp(0.0, 1.0);
        }
    }

    /// toroidal (wrapping) read — the `np.roll` rule: content that
    /// rolls off one edge comes back on the other.
    #[inline]
    pub fn get_wrap(&self, x: isize, y: isize, c: usize) -> f32 {
        let w = self.w as isize;
        let h = self.h as isize;
        let xx = x.rem_euclid(w) as usize;
        let yy = y.rem_euclid(h) as usize;
        self.get(xx, yy, c)
    }

    /// edge-replicated read — out-of-bounds reads clamp to the edge.
    #[inline]
    pub fn get_edge(&self, x: isize, y: isize, c: usize) -> f32 {
        let xx = x.clamp(0, self.w as isize - 1) as usize;
        let yy = y.clamp(0, self.h as isize - 1) as usize;
        self.get(xx, yy, c)
    }

    /// luminance of one pixel in f64 — the exact mean, matching the
    /// python engine's float64-mean rule (the mean of 3 float32
    /// values is exact in f64, so sort keys and thresholds are
    /// bit-identical whatever SIMD path a machine dispatches).
    #[inline]
    pub fn lum_f64(&self, x: usize, y: usize) -> f64 {
        (self.get(x, y, 0) as f64 + self.get(x, y, 1) as f64 + self.get(x, y, 2) as f64)
            / 3.0
    }
}

/// reusable scratch buffers owned by the pipeline. effects that need
/// a temporary plane or frame borrow one of these instead of
/// allocating — capacity only grows, so steady-state allocation is
/// zero. `plane(n)` hands out a slice of exactly n f32s.
#[derive(Default, Debug)]
pub struct Scratch {
    pub frame: Option<Frame>,
    pub f32a: Vec<f32>,
    pub f32b: Vec<f32>,
    pub u8a: Vec<u8>,
    pub u32a: Vec<u32>,
    pub boola: Vec<bool>,
}

impl Scratch {
    pub fn plane(&mut self, n: usize) -> &mut [f32] {
        if self.f32a.len() < n {
            self.f32a.resize(n, 0.0);
        }
        &mut self.f32a[..n]
    }

    pub fn plane_b(&mut self, n: usize) -> &mut [f32] {
        if self.f32b.len() < n {
            self.f32b.resize(n, 0.0);
        }
        &mut self.f32b[..n]
    }

    pub fn u8plane(&mut self, n: usize) -> &mut [u8] {
        if self.u8a.len() < n {
            self.u8a.resize(n, 0);
        }
        &mut self.u8a[..n]
    }

    pub fn u32plane(&mut self, n: usize) -> &mut [u32] {
        if self.u32a.len() < n {
            self.u32a.resize(n, 0);
        }
        &mut self.u32a[..n]
    }

    pub fn boolplane(&mut self, n: usize) -> &mut [bool] {
        if self.boola.len() < n {
            self.boola.resize(n, false);
        }
        &mut self.boola[..n]
    }

    /// a full RGB scratch frame, sized to the render.
    pub fn frame(&mut self, w: usize, h: usize) -> &mut Frame {
        let needs_new = match &self.frame {
            Some(f) => f.w != w || f.h != h,
            None => true,
        };
        if needs_new {
            self.frame = Some(Frame::new(w, h));
        }
        self.frame.as_mut().unwrap()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn u8_roundtrip_truncates_like_numpy() {
        // 0.5 * 255 = 127.5 -> numpy astype truncates to 127.
        let mut f = Frame::new(1, 1);
        f.data = vec![0.5, 0.999, 0.0];
        assert_eq!(f.to_u8_trunc(), vec![127, 254, 0]);
    }

    #[test]
    fn wrap_reads_roll_off_the_edge() {
        let mut f = Frame::new(3, 1);
        f.data = vec![1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0];
        assert_eq!(f.get_wrap(-1, 0, 0), 0.0); // x=-1 wraps to x=2, channel 0
        assert_eq!(f.get_wrap(3, 0, 0), 1.0); // x=3 wraps to x=0, channel 0
        assert_eq!(f.get_wrap(4, 0, 1), 1.0); // x=4 wraps to x=1, channel 1
    }
}
