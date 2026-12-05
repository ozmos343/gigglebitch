//! native font rasterization (design §4.3).
//!
//! the rust core rasterizes glyphs with `fontdue` and fonts bundled
//! in the repo: `fonts/DejaVuSansMono.ttf` (the render font),
//! `fonts/DejaVuSans.ttf` (the fallback for characters Mono has
//! no outline for — the Braille Patterns block is the known gap:
//! Mono lacks U+2800–U+28FF entirely, so the shipped `braille_fog`
//! palette rendered as pure black until Sans was added as a
//! fallback), and `fonts/NotoEmoji-VF.ttf` (the last resort for
//! emoji glyphs neither DejaVu face has). the bundled fonts make
//! glyphs identical on every machine — strictly better than the
//! python engine, which used Menlo on a mac and Pillow's default
//! bitmap font on linux.
//!
//! the cost, stated plainly: glyphs look different from today's
//! Pillow-default renders. allowed under the no-compat rule, but
//! the font choice is a taste decision oz should see — the
//! side-by-side samples are part of the build report.
//!
//! placement: fontdue's `Metrics` gives the bitmap's bounding box
//! relative to the rasterization origin (the baseline point):
//! `xmin` is the horizontal offset of the bitmap's left edge from
//! the origin, `ymin` is the vertical offset of the bitmap's top
//! edge from the baseline, in the same units as the pixel size,
//! with y growing downward from the baseline — i.e. the bitmap's
//! top-left lands at `(origin_x + xmin, origin_y + ymin)` when the
//! origin is the point Pillow's `draw.text((x, y))` uses with its
//! default anchor ("la": left, ascender — the ascender line is at
//! y). the placement is calibrated against Pillow + the same
//! DejaVu file in the ascii integration tests.
//!
//! a glyph no bundled font can draw rasterizes to an empty bitmap —
//! it draws blank, exactly as density mode already handles (the
//! character is dropped with a warning). tofu boxes are never
//! drawn.

use std::sync::OnceLock;

/// one rasterized glyph: an 8-bit coverage bitmap plus its metrics.
///
/// fontdue's `Metrics.ymin` is the offset of the bitmap's
/// BOTTOM-most edge from the baseline (y growing upward from the
/// baseline), so the bitmap's top edge sits `ymin + height` above
/// the baseline. Pillow's `draw.text((x, y))` uses the anchor
/// "la" by default — the ascender line is at y, i.e. the baseline
/// is at `y + ascent` — so the bitmap's top-left on screen is
/// `(x + xmin, y + ascent - (ymin + height))`. `top_y` / `left_x`
/// do that conversion; the placement is calibrated against Pillow
/// + the same DejaVu file in the ascii integration tests.
#[derive(Clone, Debug)]
pub struct Glyph {
    pub width: usize,
    pub height: usize,
    /// horizontal offset of the bitmap's left edge from the origin.
    pub xmin: i32,
    /// vertical offset of the bitmap's bottom edge from the baseline.
    pub ymin: i32,
    /// the producing font's ascent at the rasterized size.
    pub ascent: f32,
    /// coverage per pixel, 0..=255, row-major, top-down.
    pub coverage: Vec<u8>,
}

impl Glyph {
    pub fn is_empty(&self) -> bool {
        self.width == 0 || self.height == 0 || self.coverage.iter().all(|&c| c == 0)
    }

    /// screen x of the bitmap's left edge for a Pillow anchor (x, _).
    pub fn left_x(&self, anchor_x: f32) -> f32 {
        anchor_x + self.xmin as f32
    }

    /// screen y of the bitmap's top edge for a Pillow anchor (_, y).
    pub fn top_y(&self, anchor_y: f32) -> f32 {
        anchor_y + self.ascent - (self.ymin + self.height as i32) as f32
    }

    pub fn ink(&self) -> f32 {
        if self.coverage.is_empty() {
            return 0.0;
        }
        self.coverage.iter().map(|&c| c as f32 / 255.0).sum::<f32>()
            / self.coverage.len() as f32
    }
}

pub struct FontSet {
    mono_bytes: &'static [u8],
    sans_bytes: &'static [u8],
    emoji_bytes: &'static [u8],
    mono: OnceLock<fontdue::Font>,
    sans: OnceLock<Option<fontdue::Font>>,
    emoji: OnceLock<Option<fontdue::Font>>,
}

static FONTS: OnceLock<FontSet> = OnceLock::new();

/// the process-wide font set, loaded once. the fonts parse
/// LAZILY, on first use — parsing all three costs ~56 MB of heap
/// (measured Dec 5, 2026: Mono ~10 MB, Sans ~20 MB, Emoji ~26 MB),
/// and a render with no ascii effect must not pay any of it. the
/// parse happens inside the accessors below, so `fonts()` itself
/// is cheap and `pipeline.rs` can call it unconditionally. the
/// primary font (Mono) panics on a corrupt bundled file at first
/// use — a packaging bug, loud by design; the two fallbacks parse
/// to None on failure and their glyphs draw blank instead.
pub fn fonts() -> &'static FontSet {
    FONTS.get_or_init(|| {
        FontSet::load().expect("bundled fonts must parse — the crate ships them")
    })
}

impl FontSet {
    pub fn load() -> Result<Self, String> {
        // bytes only — nothing parses here. see the note on
        // fonts() above: parsing is per-font, on first use.
        Ok(FontSet {
            mono_bytes: include_bytes!("../fonts/DejaVuSansMono.ttf"),
            sans_bytes: include_bytes!("../fonts/DejaVuSans.ttf"),
            emoji_bytes: include_bytes!("../fonts/NotoEmoji-VF.ttf"),
            mono: OnceLock::new(),
            sans: OnceLock::new(),
            emoji: OnceLock::new(),
        })
    }

    /// the primary font, parsed on first use. a corrupt bundled
    /// file panics here — loud, at first ascii use, not silent.
    fn mono(&self) -> &fontdue::Font {
        self.mono.get_or_init(|| {
            fontdue::Font::from_bytes(self.mono_bytes, fontdue::FontSettings::default())
                .expect("bundled DejaVuSansMono.ttf must parse")
        })
    }

    /// the DejaVu Sans fallback, parsed on first use. None when
    /// the bundled file fails to parse — its glyphs draw blank.
    fn sans(&self) -> Option<&fontdue::Font> {
        self.sans
            .get_or_init(|| {
                fontdue::Font::from_bytes(self.sans_bytes, fontdue::FontSettings::default()).ok()
            })
            .as_ref()
    }

    /// the emoji fallback, parsed on first use. None when the
    /// bundled file fails to parse.
    fn emoji(&self) -> Option<&fontdue::Font> {
        self.emoji
            .get_or_init(|| {
                fontdue::Font::from_bytes(self.emoji_bytes, fontdue::FontSettings::default()).ok()
            })
            .as_ref()
    }

    /// rasterize one character at `px` pixel size. tries DejaVu
    /// Sans Mono first, then DejaVu Sans, then the emoji fallback.
    /// returns None when no bundled font has a glyph for the
    /// character — `has_glyph` is the check, not an empty bitmap:
    /// fontdue rasterizes an unmapped character as the .notdef box
    /// (which has ink), and drawing tofu is never acceptable. a
    /// real glyph with an empty bitmap (space) returns Some with
    /// no ink — the caller skips spaces.
    ///
    /// the fonts are checked one at a time, IN ORDER, and each
    /// accessor parses its font on first use — so a render whose
    /// glyphs are all in Mono never parses Sans or Emoji at all.
    /// (the naive version built an iterator chain over all three
    /// accessors, which evaluated — and parsed — all three fonts
    /// on the first rasterize of any render: ~46 MB of Sans +
    /// Emoji for an all-ASCII palette. measured Dec 5, 2026.)
    pub fn rasterize(&self, ch: char, px: f32) -> Option<Glyph> {
        let mono = self.mono();
        if mono.has_glyph(ch) {
            return Some(Self::rasterize_with(mono, ch, px));
        }
        if let Some(sans) = self.sans() {
            if sans.has_glyph(ch) {
                return Some(Self::rasterize_with(sans, ch, px));
            }
        }
        if let Some(emoji) = self.emoji() {
            if emoji.has_glyph(ch) {
                return Some(Self::rasterize_with(emoji, ch, px));
            }
        }
        None
    }

    /// rasterize `ch` with one already-chosen font.
    fn rasterize_with(font: &fontdue::Font, ch: char, px: f32) -> Glyph {
        let ascent = font
            .horizontal_line_metrics(px)
            .map(|m| m.ascent)
            .unwrap_or(px);
        let (metrics, bitmap) = font.rasterize(ch, px);
        Glyph {
            width: metrics.width,
            height: metrics.height,
            xmin: metrics.xmin,
            ymin: metrics.ymin,
            ascent,
            coverage: bitmap,
        }
    }

    /// does either font have a drawable glyph for this character?
    pub fn has_glyph(&self, ch: char) -> bool {
        self.rasterize(ch, 64.0).is_some()
    }

    /// fraction of a 64x64 bitmap the glyph covers, 0.0 to 1.0 —
    /// the density-mode ink measurement, done by the same
    /// rasterizer that draws, so the ordering stays
    /// self-consistent. mirrors the python rule (render at 64px,
    /// count the inked pixels): a glyph the font lacks measures
    /// 0.0.
    pub fn ink_coverage(&self, ch: char) -> f32 {
        let Some(g) = self.rasterize(ch, 64.0) else {
            return 0.0;
        };
        // place the glyph on a 64x64 canvas the way Pillow's
        // draw.text((0, 0)) does, then count inked pixels.
        let left = g.left_x(0.0);
        let top = g.top_y(0.0);
        let mut ink = 0usize;
        for row in 0..g.height {
            for col in 0..g.width {
                let x = (left + col as f32).round() as i32;
                let y = (top + row as f32).round() as i32;
                if (0..64).contains(&x) && (0..64).contains(&y) {
                    if g.coverage[row * g.width + col] > 5 {
                        ink += 1;
                    }
                }
            }
        }
        ink as f32 / (64.0 * 64.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fonts_load() {
        let f = FontSet::load().unwrap();
        assert!(f.has_glyph('A'));
        assert!(f.has_glyph('#'));
        // space has a glyph but no ink — it draws nothing.
        assert!(f.has_glyph(' '));
        assert_eq!(f.ink_coverage(' '), 0.0);
    }

    #[test]
    fn ascii_glyphs_have_ink() {
        let f = FontSet::load().unwrap();
        let dense = f.ink_coverage('#');
        let dot = f.ink_coverage('.');
        assert!(dense > dot, "# should be inkier than . ({dense} vs {dot})");
        assert!(dense > 0.0);
    }

    #[test]
    fn emoji_falls_back_to_the_emoji_font() {
        let f = FontSet::load().unwrap();
        // 😀 is not in DejaVu — it must come from the emoji font.
        assert!(f.has_glyph('😀'), "emoji fallback font did not rasterize 😀");
        assert!(f.ink_coverage('😀') > 0.0);
    }

    #[test]
    fn braille_falls_back_to_dejavu_sans() {
        let f = FontSet::load().unwrap();
        // U+2801 is absent from DejaVu Sans Mono entirely — it
        // must come from the proportional DejaVu Sans fallback,
        // or the shipped braille_fog palette renders black.
        assert!(f.has_glyph('⠁'), "sans fallback did not rasterize ⠁");
        assert!(f.ink_coverage('⠁') > 0.0);
        assert!(f.ink_coverage('⠿') > 0.0);
    }

    #[test]
    fn unmapped_character_measures_zero() {
        let f = FontSet::load().unwrap();
        // a private-use character neither font covers.
        assert_eq!(f.ink_coverage('\u{E000}'), 0.0);
    }
}
