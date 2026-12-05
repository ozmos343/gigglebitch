# bundled fonts

the rust core rasterizes glyphs natively (design §4.3) with fonts
bundled in the repo, so glyphs are identical on every machine —
unlike the python engine, which used Menlo on a mac and Pillow's
default bitmap font on linux.

- `DejaVuSansMono.ttf` — the ascii/ghost_ascii render font. OFL /
  permissive DejaVu licence, see `LICENSE-dejavu.txt` (debian
  copyright file for fonts-dejavu-core). source: the system
  fonts-dejavu-core package
  (`/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf`).
- `DejaVuSans.ttf` — fallback for characters Mono has no outline
  for. the known gap is Braille Patterns (U+2800–U+28FF): Mono
  lacks the whole block, so the shipped `braille_fog` palette
  rendered as pure black until Sans was added as a fallback (found
  in integration, Dec 5, 2026). same family, same licence, same
  source package. only reached when Mono has no glyph, so Mono
  glyphs are never displaced; the Sans glyphs render
  proportionally, which is fine for symbols Mono cannot draw at
  all.
- `NotoEmoji-VF.ttf` — fallback font for emoji glyphs, used when
  DejaVu has no glyph for a character (an emoji palette on ascii).
  monochrome outlines, NOT colour emoji — glyphs render in the
  cell colour like any other glyph. SIL OFL 1.1, see `OFL.txt`.
  source: google/fonts, ofl/notoemoji (`NotoEmoji[wght].ttf`,
  variable font; fontdue uses the default instance).

glyphs will look different from the python engine's Pillow-default
renders — allowed under the no-compat rule (oz, Dec 5, 2026).
side-by-side comparison samples live in
`~/workspace/gigglebitch-api/rust-core-samples/` (see the rust
build report). if the font choice is wrong, it is a one-line
change: swap the file, re-render, compare.
