//! palette resolution helpers (design §1, palette.rs).
//!
//! a palette is a character string, darkest to brightest — the
//! ordering IS the meaning. the rust core receives resolved
//! character strings, never palette names (server.py substitutes
//! them before the boundary), except for `random`, which the core
//! picks per render from the builtin set below.
//!
//! reading modes, ported from `gigglebitch/filters/ascii.py`:
//! - ramp: the written order (today's behaviour).
//! - density: each glyph's ink is measured with the rust
//!   rasterizer and the set is sorted by it, so an alphabet orders
//!   itself. space always stays first; zero-ink glyphs are dropped
//!   with a warning.
//! - second: brightness picks a band of 3 characters, a second
//!   detector picks within it.
//! - bag: brightness sets the odds over the whole set (gaussian,
//!   sigma 0.2 of the palette length) and each glyph is drawn from
//!   that distribution. bag subsumes stochastic — bag wins, with a
//!   warning.

use crate::font::FontSet;
use crate::rng::StepRng;
use rand::Rng;

/// the 16 builtin palettes — the seed data from
/// `gigglebitch/filters/ascii.py` (also the store's system seed).
/// the rust core needs them for `palette="random"`, which the api
/// does not resolve.
pub const BUILTIN_PALETTES: [(&str, &str); 16] = [
    ("dense", " .:-=+*#%@"),
    ("sparse", "  ..::##@@"),
    ("brutal", " .#"),
    ("matrix", " .01"),
    ("baroque", " .·:;!|/\\(){}[]~@"),
    ("wet_socks", "  ~"),
    ("wet_socks_2", "   ~~~≈≈≋Ω"),
    ("liturgical", " .:;coO0@"),
    ("meat_printer", " ░▒▓█"),
    ("aphasia", "  ..??!!"),
    ("low_tide", "  ,.~≈≋@"),
    ("braille_fog", " ⠁⠃⠇⠧⠷⠿"),
    ("debt", "  .i1$€£"),
    ("static_litany", "  .:lILX#"),
    ("moth_ball", "  .oO0@"),
    ("phoneme_soup", "  əɪʊæɔŋʃ"),
];

pub fn builtin_palette(name: &str) -> Option<&'static str> {
    BUILTIN_PALETTES
        .iter()
        .find(|(n, _)| *n == name)
        .map(|(_, c)| *c)
}

/// bag mode: brightness-weighted gaussian over the palette, sigma
/// fixed at 0.2 of the palette length for v1.
pub const BAG_SIGMA: f64 = 0.2;
/// second mode: the brightness band is 3 characters wide, fixed.
pub const SECOND_BAND: usize = 3;

/// sort a palette string by measured ink, ascending, using the rust
/// rasterizer — so the ordering is self-consistent with the glyphs
/// the rust core actually draws. returns (ordered_chars,
/// dropped_chars). space always stays first (it means "draw
/// nothing" and is the legitimate darkest character). duplicates
/// collapse. non-space characters measuring zero ink are dropped:
/// the font cannot draw them, so keeping them would eat a slice of
/// the brightness range with blank glyphs.
pub fn density_order(chars: &str, fonts: &FontSet) -> (String, Vec<char>) {
    let mut seen: Vec<char> = Vec::new();
    for ch in chars.chars() {
        if !seen.contains(&ch) {
            seen.push(ch);
        }
    }
    let mut ordered = String::new();
    if seen.contains(&' ') {
        ordered.push(' ');
    }
    let rest: Vec<char> = seen.into_iter().filter(|&c| c != ' ').collect();
    let mut scored: Vec<(f32, usize, char)> = rest
        .iter()
        .enumerate()
        .map(|(i, &ch)| (fonts.ink_coverage(ch), i, ch))
        .collect();
    let dropped: Vec<char> = scored
        .iter()
        .filter(|(cov, _, _)| *cov <= 0.0)
        .map(|(_, _, ch)| *ch)
        .collect();
    scored.retain(|(cov, _, _)| *cov > 0.0);
    // sort by ink, ties by original string order.
    scored.sort_by(|a, b| {
        a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1.cmp(&b.1))
    });
    for (_, _, ch) in scored {
        ordered.push(ch);
    }
    (ordered, dropped)
}

/// glyph index for one cell, by palette mode. `v` is the brightness
/// value 0..1, `u` is the second-field value 0..1 (second mode
/// only). `stochastic` is the ascii `stochastic` flag. `rng` is
/// the aux stream — draws here never touch the step stream, so
/// enabling stochastic never reshuffles the other draws.
pub fn pick_index(
    v: f64,
    u: f64,
    chars: &[char],
    mode: &str,
    stochastic: bool,
    rng: &mut StepRng,
) -> usize {
    let n = chars.len();
    if n == 1 {
        return 0;
    }
    match mode {
        "bag" => {
            // brightness-weighted gaussian over the palette; any
            // character can appear, odds set by brightness.
            let mut cum = 0.0f64;
            let mut weights = Vec::with_capacity(n);
            for i in 0..n {
                let pos = i as f64 / (n - 1) as f64;
                let w = (-((pos - v).powi(2)) / (2.0 * BAG_SIGMA * BAG_SIGMA)).exp();
                weights.push(w);
                cum += w;
            }
            let draw = rng.random::<f64>() * cum;
            let mut acc = 0.0;
            for (i, w) in weights.iter().enumerate() {
                acc += w;
                if draw < acc {
                    return i;
                }
            }
            n - 1
        }
        "second" => {
            let centre = if stochastic {
                let nv = normal_sample(rng, v * (n - 1) as f64, 1.2);
                nv.clamp(0.0, (n - 1) as f64) as usize
            } else {
                ((v * (n - 1) as f64 + 0.5) as usize).min(n - 1)
            };
            let half = SECOND_BAND / 2;
            let lo = centre.saturating_sub(half);
            let hi = (centre + half).min(n - 1);
            let band: Vec<usize> = (lo..=hi).collect();
            if u < 1.0 / 3.0 {
                band[0]
            } else if u > 2.0 / 3.0 {
                band[band.len() - 1]
            } else {
                band[band.len() / 2]
            }
        }
        _ => {
            // ramp / density: the index math is the same, the
            // ordering is what differs.
            if stochastic {
                let nv = normal_sample(rng, v * (n - 1) as f64, 1.2);
                (nv.clamp(0.0, (n - 1) as f64) as usize).min(n - 1)
            } else {
                ((v * (n - 1) as f64 + 0.5) as usize).min(n - 1)
            }
        }
    }
}

/// one normal draw, Box-Muller, mean `mu`, sigma `sigma`.
/// python's `np_rng.normal(mu, sigma)` draws are f64; the rust
/// draws differ in value (different RNG) but match in shape.
pub fn normal_sample(rng: &mut StepRng, mu: f64, sigma: f64) -> f64 {
    let u1: f64 = rng.random();
    let u2: f64 = rng.random();
    let u1 = if u1 <= 0.0 { f64::MIN_POSITIVE } else { u1 };
    let z = (-2.0 * u1.ln()).sqrt() * (2.0 * std::f64::consts::PI * u2).cos();
    mu + sigma * z
}

/// one jitter draw in [-scale, +scale] with the given shape.
/// uniform is bounded by construction; triangular is bounded with
/// a centre bias; normal is sigma scale/2, clipped to the bound,
/// so the maximum displacement stays a guarantee rather than a
/// hope. ported from `_dist_sample` in ascii.py.
pub fn dist_sample(rng: &mut StepRng, dist: &str, scale: f64) -> f64 {
    if scale == 0.0 {
        return 0.0;
    }
    match dist {
        "triangular" => {
            // np.random.Generator.triangular(-scale, 0, scale).
            let u: f64 = rng.random();
            let left = -scale;
            let mode = 0.0;
            let right = scale;
            let fc = (mode - left) / (right - left);
            if u < fc {
                left + ((u * (right - left) * (mode - left)).sqrt())
            } else {
                right - (((1.0 - u) * (right - left) * (right - mode)).sqrt())
            }
        }
        "normal" => normal_sample(rng, 0.0, scale / 2.0).clamp(-scale, scale),
        _ => rng.random_range(-scale..scale),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn builtins_cover_the_registry_palettes() {
        // the 16 names in primitives.json's ascii palette values.
        for name in [
            "dense", "sparse", "brutal", "matrix", "baroque", "wet_socks",
            "wet_socks_2", "liturgical", "meat_printer", "aphasia",
            "low_tide", "braille_fog", "debt", "static_litany", "moth_ball",
            "phoneme_soup",
        ] {
            assert!(builtin_palette(name).is_some(), "missing {name}");
        }
    }

    #[test]
    fn every_builtin_palette_char_is_drawable() {
        // regression test for the braille_fog blackout: Mono
        // lacks Braille Patterns, so braille_fog rendered as pure
        // black until DejaVu Sans joined as a fallback. every
        // non-space character in every builtin palette must have
        // ink through the same rasterizer ascii draws with.
        let fonts = crate::font::fonts();
        for (name, chars) in BUILTIN_PALETTES {
            for ch in chars.chars() {
                if ch == ' ' {
                    continue;
                }
                assert!(
                    fonts.ink_coverage(ch) > 0.0,
                    "palette {name}: {ch:?} (U+{:04X}) has no ink",
                    ch as u32
                );
            }
        }
    }

    #[test]
    fn ramp_index_math() {
        let chars: Vec<char> = " .:-=+*#%@".chars().collect();
        let mut rng = crate::rng::step_rng(343, 0, "ascii");
        // v=0 -> first char, v=1 -> last, v=0.5 -> middle.
        assert_eq!(pick_index(0.0, 0.0, &chars, "ramp", false, &mut rng), 0);
        assert_eq!(
            pick_index(1.0, 0.0, &chars, "ramp", false, &mut rng),
            chars.len() - 1
        );
        assert_eq!(
            pick_index(0.5, 0.0, &chars, "ramp", false, &mut rng),
            5
        );
    }

    #[test]
    fn second_band_picks_within_three() {
        let chars: Vec<char> = " .:-=+*#%@".chars().collect();
        let mut rng = crate::rng::step_rng(343, 0, "ascii");
        // v=0.5 -> centre 5, band 4..=6.
        for u in [0.0, 0.5, 1.0] {
            let i = pick_index(0.5, u, &chars, "second", false, &mut rng);
            assert!((4..=6).contains(&i), "u={u} gave {i}");
        }
        // u < 1/3 -> first of the band, u > 2/3 -> last.
        assert_eq!(pick_index(0.5, 0.0, &chars, "second", false, &mut rng), 4);
        assert_eq!(pick_index(0.5, 1.0, &chars, "second", false, &mut rng), 6);
        assert_eq!(pick_index(0.5, 0.5, &chars, "second", false, &mut rng), 5);
    }

    #[test]
    fn bag_stays_in_range() {
        let chars: Vec<char> = " .:-=+*#%@".chars().collect();
        let mut rng = crate::rng::step_rng(343, 0, "ascii");
        for _ in 0..1000 {
            let i = pick_index(0.5, 0.0, &chars, "bag", false, &mut rng);
            assert!(i < chars.len());
        }
    }
}
