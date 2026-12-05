//! image resizing — the `fit_array` equivalent for the two
//! effects that change shape (radial blur's rescaled taps, rotate's
//! resize-back).
//!
//! python's `fit_array` resizes through Pillow with no explicit
//! resample argument; Pillow's default resample for `resize` is
//! bicubic. the rust equivalent is the `image` crate's
//! `FilterType::CatmullRom` (≈ bicubic). no compat requirement,
//! but the choice is deliberate, not accidental (design §10).

use image::{imageops::FilterType, ImageBuffer, Rgb};

/// resize an RGB u8 frame to (nw, nh) with CatmullRom (≈ bicubic).
pub fn resize_rgb(rgb: &[u8], w: u32, h: u32, nw: u32, nh: u32) -> Vec<u8> {
    let img: ImageBuffer<Rgb<u8>, Vec<u8>> =
        ImageBuffer::from_raw(w, h, rgb.to_vec()).expect("rgb buffer matches dims");
    let out = image::imageops::resize(&img, nw, nh, FilterType::CatmullRom);
    out.into_raw()
}

/// resize an f32 frame (values in [0, 1]) to (nw, nh): convert to
/// u8, resize, convert back. the u8 round trip is what the python
/// path does too (`fit_array` goes through a u8 Pillow image).
pub fn resize_f32(data: &[f32], w: usize, h: usize, nw: usize, nh: usize) -> Vec<f32> {
    let u8buf: Vec<u8> = data.iter().map(|&v| (v.clamp(0.0, 1.0) * 255.0) as u8).collect();
    let out = resize_rgb(&u8buf, w as u32, h as u32, nw as u32, nh as u32);
    out.iter().map(|&b| b as f32 / 255.0).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resize_identity_is_close() {
        let w = 8u32;
        let h = 6u32;
        let rgb: Vec<u8> = (0..w * h * 3).map(|i| (i % 256) as u8).collect();
        let out = resize_rgb(&rgb, w, h, w, h);
        // bicubic at the same size is near-identity (edge pixels
        // may differ by a level or two).
        let max_err = rgb
            .iter()
            .zip(out.iter())
            .map(|(a, b)| (*a as i32 - *b as i32).abs())
            .max()
            .unwrap();
        assert!(max_err <= 4, "max err {max_err}");
    }
}
