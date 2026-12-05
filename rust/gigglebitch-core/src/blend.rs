//! the 20 blends — Photoshop's suite, defined by formula (W3C
//! compositing / Photoshop definitions), not by python behaviour.
//! ported exactly from `gigglebitch/blend.py`, including the guards:
//! color dodge `n >= 1 -> 1`, color burn `n <= 0 -> 0`, divide
//! `n == 0 -> 1` (0/0 is 1 too), soft light's `D(b)` branch at
//! 0.25, hard mix thresholded at 0.5.
//!
//! blends are the one place where the formulas are a spec, so they
//! get a numeric gate: the 41 known-answer vectors from
//! test_blends.py are the rust acceptance test (see tests/ and
//! test_rust.py). opacity composes as
//! `base * (1 - op) + mixed * op`, clipped to [0, 1].

use crate::frame::Frame;

/// apply one blend formula to a single channel value (b = base,
/// n = new). the result is NOT clipped here — the caller clips,
/// exactly like python's `Blend.__call__` (which clips `mixed`
/// before compositing with opacity).
pub fn blend_apply(name: &str, b: f32, n: f32) -> f32 {
    match name {
        "normal" => n,
        "multiply" => b * n,
        "screen" => 1.0 - (1.0 - b) * (1.0 - n),
        "overlay" => {
            if b < 0.5 {
                2.0 * b * n
            } else {
                1.0 - 2.0 * (1.0 - b) * (1.0 - n)
            }
        }
        "difference" => (b - n).abs(),
        "add" => b + n,
        "hard_light" => {
            if n < 0.5 {
                2.0 * b * n
            } else {
                1.0 - 2.0 * (1.0 - b) * (1.0 - n)
            }
        }
        "darken" => b.min(n),
        "lighten" => b.max(n),
        "color_dodge" => color_dodge(b, n),
        "color_burn" => color_burn(b, n),
        "linear_burn" => b + n - 1.0,
        "soft_light" => soft_light(b, n),
        "vivid_light" => vivid_light(b, n),
        "linear_light" => b + 2.0 * n - 1.0,
        "pin_light" => {
            if n < 0.5 {
                b.min(2.0 * n)
            } else {
                b.max(2.0 * n - 1.0)
            }
        }
        "hard_mix" => {
            if vivid_light(b, n) < 0.5 {
                0.0
            } else {
                1.0
            }
        }
        "exclusion" => b + n - 2.0 * b * n,
        "subtract" => b - n,
        "divide" => {
            if n == 0.0 {
                1.0
            } else {
                b / n
            }
        }
        _ => n, // unknown blend names are rejected at the boundary,
                // never here — this arm is unreachable in practice.
    }
}

fn color_dodge(b: f32, n: f32) -> f32 {
    if n >= 1.0 {
        1.0
    } else {
        b / (1.0 - n)
    }
}

fn color_burn(b: f32, n: f32) -> f32 {
    if n <= 0.0 {
        0.0
    } else {
        1.0 - (1.0 - b) / n
    }
}

fn vivid_light(b: f32, n: f32) -> f32 {
    if n < 0.5 {
        color_burn(b, 2.0 * n)
    } else {
        color_dodge(b, 2.0 * n - 1.0)
    }
}

fn soft_light(b: f32, n: f32) -> f32 {
    // W3C D(b): ((16b - 12)b + 4)b below 0.25, sqrt(b) at/above.
    let d = if b <= 0.25 {
        ((16.0 * b - 12.0) * b + 4.0) * b
    } else {
        b.max(0.0).sqrt()
    };
    if n <= 0.5 {
        b - (1.0 - 2.0 * n) * b * (1.0 - b)
    } else {
        b + (2.0 * n - 1.0) * (d - b)
    }
}

/// the 20 blend names, in the registry's order.
pub const BLEND_NAMES: [&str; 20] = [
    "normal",
    "multiply",
    "screen",
    "overlay",
    "difference",
    "add",
    "hard_light",
    "darken",
    "lighten",
    "color_dodge",
    "color_burn",
    "linear_burn",
    "soft_light",
    "vivid_light",
    "linear_light",
    "pin_light",
    "hard_mix",
    "exclusion",
    "subtract",
    "divide",
];

pub fn is_blend(name: &str) -> bool {
    BLEND_NAMES.contains(&name)
}

/// blend `new` into `base` with `opacity`, writing the result into
/// `new` in place — the pipeline's per-layer composite. mirrors
/// python's `Blend.__call__`: `mixed` is clipped to [0, 1], then
/// `base * (1 - op) + mixed * op`. the result is a convex combo of
/// [0, 1] values, so it stays in [0, 1] without a second clip.
pub fn blend_into(base: &Frame, new: &mut Frame, name: &str, opacity: f32) {
    debug_assert_eq!((base.w, base.h), (new.w, new.h));
    if opacity == 0.0 {
        // opacity 0 returns the base untouched.
        new.data.copy_from_slice(&base.data);
        return;
    }
    for i in 0..base.data.len() {
        let mixed = blend_apply(name, base.data[i], new.data[i]).clamp(0.0, 1.0);
        new.data[i] = base.data[i] * (1.0 - opacity) + mixed * opacity;
    }
}

/// blend `new` into `base` with `opacity`, writing the result into
/// a third frame `out` — the block-exit composite, where the result
/// must land in a buffer that is neither the base nor the group
/// result (the group result is still needed as the next op's
/// history). same formula as `blend_into`.
pub fn blend_frames(base: &Frame, new: &Frame, out: &mut Frame, name: &str, opacity: f32) {
    debug_assert_eq!((base.w, base.h), (new.w, new.h));
    debug_assert_eq!((base.w, base.h), (out.w, out.h));
    if opacity == 0.0 {
        out.data.copy_from_slice(&base.data);
        return;
    }
    for i in 0..base.data.len() {
        let mixed = blend_apply(name, base.data[i], new.data[i]).clamp(0.0, 1.0);
        out.data[i] = base.data[i] * (1.0 - opacity) + mixed * opacity;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// the 41 known-answer vectors from test_blends.py, hand-computed
    /// from the W3C / Photoshop definitions. the rust acceptance test.
    const VECTORS: [(&str, f32, f32, f32); 41] = [
        ("darken", 0.2, 0.7, 0.2),
        ("darken", 0.8, 0.3, 0.3),
        ("lighten", 0.2, 0.7, 0.7),
        ("lighten", 0.8, 0.3, 0.8),
        ("color_dodge", 0.5, 0.5, 1.0),
        ("color_dodge", 0.25, 0.5, 0.5),
        ("color_dodge", 0.5, 0.0, 0.5),
        ("color_dodge", 0.5, 1.0, 1.0),
        ("color_dodge", 0.0, 0.9, 0.0),
        ("color_burn", 0.5, 0.5, 0.0),
        ("color_burn", 0.75, 0.5, 0.5),
        ("color_burn", 0.5, 0.0, 0.0),
        ("color_burn", 0.5, 1.0, 0.5),
        ("color_burn", 1.0, 0.2, 1.0),
        ("linear_burn", 0.6, 0.7, 0.3),
        ("soft_light", 0.5, 0.5, 0.5),
        ("soft_light", 0.25, 0.25, 0.15625),
        ("soft_light", 0.5, 1.0, 0.7071067811865476),
        ("soft_light", 0.1, 0.9, 0.2568),
        ("vivid_light", 0.5, 0.25, 0.0),
        ("vivid_light", 0.5, 0.75, 1.0),
        ("vivid_light", 0.5, 0.5, 0.5),
        ("vivid_light", 0.9, 0.4, 0.875),
        ("linear_light", 0.5, 0.75, 1.0),
        ("linear_light", 0.5, 0.25, 0.0),
        ("linear_light", 0.3, 0.6, 0.5),
        ("pin_light", 0.3, 0.2, 0.3),
        ("pin_light", 0.3, 0.7, 0.4),
        ("pin_light", 0.8, 0.2, 0.4),
        ("pin_light", 0.1, 0.8, 0.6),
        ("hard_mix", 0.5, 0.75, 1.0),
        ("hard_mix", 0.5, 0.25, 0.0),
        ("hard_mix", 0.9, 0.4, 1.0),
        ("hard_mix", 0.1, 0.4, 0.0),
        ("exclusion", 0.5, 0.5, 0.5),
        ("exclusion", 0.2, 0.7, 0.62),
        ("exclusion", 0.0, 0.0, 0.0),
        ("exclusion", 1.0, 1.0, 0.0),
        ("subtract", 0.7, 0.3, 0.4),
        ("divide", 0.5, 0.5, 1.0),
        ("divide", 0.25, 0.5, 0.5),
    ];

    #[test]
    fn known_vectors() {
        for (name, b, s, exp) in VECTORS {
            let got = blend_apply(name, b, s);
            assert!(
                (got - exp).abs() < 1e-6,
                "{name}({b}, {s}) = {got}, expected {exp}"
            );
        }
    }

    #[test]
    fn clipping_and_divide_by_zero() {
        // through blend_into (which clips like __call__): out-of-range
        // lands on 0/1, divide-by-zero is 1, never NaN/inf.
        let cases = [
            ("linear_burn", 0.2, 0.3, 0.0),
            ("subtract", 0.2, 0.5, 0.0),
            ("divide", 0.9, 0.3, 1.0),
            ("divide", 0.5, 0.0, 1.0),
            ("divide", 0.0, 0.0, 1.0),
            ("add", 0.8, 0.5, 1.0),
        ];
        for (name, b, s, exp) in cases {
            let base = Frame {
                w: 1,
                h: 1,
                data: vec![b, b, b],
            };
            let mut new = Frame {
                w: 1,
                h: 1,
                data: vec![s, s, s],
            };
            blend_into(&base, &mut new, name, 1.0);
            assert!(
                (new.data[0] - exp).abs() < 1e-6,
                "{name}({b}, {s}) = {}, expected {exp}",
                new.data[0]
            );
        }
    }

    #[test]
    fn grid_sweep_finite() {
        for name in BLEND_NAMES {
            for bi in 0..=10 {
                for si in 0..=10 {
                    let b = bi as f32 / 10.0;
                    let s = si as f32 / 10.0;
                    let v = blend_apply(name, b, s);
                    assert!(v.is_finite(), "{name}({b}, {s}) not finite");
                }
            }
        }
    }

    #[test]
    fn opacity_zero_returns_base_untouched() {
        let base = Frame {
            w: 1,
            h: 1,
            data: vec![0.3, 0.3, 0.3],
        };
        let mut new = Frame {
            w: 1,
            h: 1,
            data: vec![0.8, 0.8, 0.8],
        };
        blend_into(&base, &mut new, "soft_light", 0.0);
        assert_eq!(new.data, vec![0.3, 0.3, 0.3]);
    }
}
