//! JPEG encode/decode for `jpeg_corrupt` (design §5, §10).
//!
//! the python engine encodes with Pillow/libjpeg-turbo at
//! quality=92 and decodes with Pillow. the rust core uses the
//! `image` crate's codec (zune-jpeg decode, jpeg-encoder encode)
//! at the same quality. the bytes differ, so corruption offsets
//! land in different places — behaviour must match (hits × 1–3
//! random bytes, same window rule `[400, len-300)`), bytes need
//! not. the fallback (return the input unchanged on decode
//! failure) must be exact.

/// encode RGB u8 bytes as JPEG at quality 92.
pub fn jpeg_encode(rgb: &[u8], width: u32, height: u32) -> Result<Vec<u8>, String> {
    let mut buf: Vec<u8> = Vec::new();
    let mut enc = image::codecs::jpeg::JpegEncoder::new_with_quality(&mut buf, 92);
    enc.encode(rgb, width, height, image::ExtendedColorType::Rgb8)
        .map_err(|e| format!("jpeg encode failed: {e}"))?;
    Ok(buf)
}

/// decode JPEG bytes to RGB u8 bytes plus dimensions.
pub fn jpeg_decode(bytes: &[u8]) -> Result<(Vec<u8>, u32, u32), String> {
    let img = image::load_from_memory_with_format(bytes, image::ImageFormat::Jpeg)
        .map_err(|e| format!("jpeg decode failed: {e}"))?;
    let rgb = img.to_rgb8();
    let (w, h) = rgb.dimensions();
    Ok((rgb.into_raw(), w, h))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encode_decode_roundtrip() {
        // a small gradient — must survive a 92-quality round trip
        // at close to the original values (lossy, so approximate).
        let w = 32u32;
        let h = 24u32;
        let mut rgb = Vec::new();
        for y in 0..h {
            for x in 0..w {
                rgb.push((x * 8) as u8);
                rgb.push((y * 10) as u8);
                rgb.push(128u8);
            }
        }
        let enc = jpeg_encode(&rgb, w, h).unwrap();
        assert!(enc.len() > 400, "encoded jpeg is {} bytes", enc.len());
        let (dec, dw, dh) = jpeg_decode(&enc).unwrap();
        assert_eq!((dw, dh), (w, h));
        assert_eq!(dec.len(), rgb.len());
        // average absolute error should be small at quality 92.
        let err: f64 = rgb
            .iter()
            .zip(dec.iter())
            .map(|(a, b)| (*a as f64 - *b as f64).abs())
            .sum::<f64>()
            / rgb.len() as f64;
        assert!(err < 8.0, "mean abs error {err}");
    }

    #[test]
    fn corrupt_bytes_fail_decode_sometimes_and_the_fallback_holds() {
        // corrupting the middle of the stream usually still decodes
        // (jpeg is resilient) or fails cleanly — either way the
        // decoder must not panic and must report an error, never
        // garbage dimensions.
        let w = 64u32;
        let h = 48u32;
        let rgb = vec![200u8; (w * h * 3) as usize];
        let enc = jpeg_encode(&rgb, w, h).unwrap();
        let mut bad = enc.clone();
        for i in 400..(enc.len() - 300).min(500) {
            bad[i] = 0;
        }
        match jpeg_decode(&bad) {
            Ok((dec, dw, dh)) => {
                assert_eq!((dw, dh), (w, h));
                assert_eq!(dec.len(), rgb.len());
            }
            Err(_) => { /* the fallback path — also fine */ }
        }
    }
}
