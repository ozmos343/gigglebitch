# rust core — glyph comparison samples + triage notes

rendered Dec 5, 2026, demo tower, 1200px, seed 343. `_py` is the
python engine (Pillow's default bitmap font on linux),
`_rs` is the rust core (DejaVu Sans Mono, fontdue; braille via
the DejaVu Sans fallback).

## what changed in the look

the font is the whole story. python drew with Pillow's default
bitmap font — tiny, thin, pixelly glyphs, the same face on every
linux machine but a different one (Menlo) on a mac. rust draws
with a bundled DejaVu Sans Mono, so the glyphs are identical on
every machine — and they are bigger, bolder, and actually legible
as letterforms. the ascii texture reads less like static and more
like type. whether that is better is oz's call — it is a taste
decision, not a bug, and it is allowed under the no-compat rule.

details:

- `matrix_funeral` shows it best: python's `0`/`1` are 5px
  smudges; rust's are round, bold, clearly `0` and `1`. same
  composition, same bright regions — the tower reads identically
  in both — but rust puts visibly more ink on the page.
- `apostle_static` (SSIM 0.922) is nearly identical: the ascii
  layer there is `detector edges` at `multiply 0.8`, so it only
  textures the edges — the font barely matters and both renders
  agree.
- `wet_socks` / `petri_elegy`: same story as matrix_funeral at
  lower contrast — the wet_socks `~` and ghost_ascii dense glyphs
  are bolder in rust, the compositions match.
- `density_dense`: the dense palette read in density mode — the
  ordering is measured with the rust rasterizer, so it is
  self-consistent by construction (python measured with Pillow's
  font, a different ordering). the two renders use different
  orders for the same palette; both are valid density readings.
- braille (`braille_fog`) rendered as pure black in rust until
  DejaVu Sans was added as a fallback — Mono lacks the whole
  Braille Patterns block. fixed in this build; see `fonts/FONTS.md`
  and the regression test in `palette.rs`
  (`every_builtin_palette_char_is_drawable`). the braille dots in
  rust come from proportional DejaVu Sans, not Mono — they read
  slightly narrower than a Mono glyph would.
- placement: glyph bitmaps are placed rounded to the nearest
  integer pixel; Pillow positions sub-pixel. a glyph can sit up to
  half a pixel off vs python, and edge coverage can differ by a
  level. invisible at these sizes.
- rotation: rust rotates the glyph tile with bilinear resampling,
  python with bicubic. same direction, same centre, marginally
  softer edges in rust.

## the triage (all 77, `triage.md`)

2/77 byte-identical (`damp_palindrome`, `meat_fax` — both render
pure black in both engines, so there is nothing to differ).
the rest diverge, SSIM 0.008–1.000, and the divergence is
dominated by RNG, not by broken effects:

- the worst cases all contain a 50/50 or wide-range draw early
  in the stack: `hist_kidnap target ramp` flips a coin to reverse
  the ramp (one engine reverses, the other doesn't — the image
  inverts, SSIM ~0, same family, see the `five_fathoms` pair),
  `automata mode grow`, wide `bands`/`blocks`/`window` ranges.
  the pairs in `pairs/` (worst 10) are all the same kind of image
  in both engines — same composition, same texture family —
  with different random draws landing differently.
- `mildew_sonata` (SSIM 1.000, PSNR 60.5) and `spectral_receipt`
  (SSIM 1.000, PSNR 49.6) are near-identical: their stacks are
  mostly deterministic effects, so the different RNGs barely move
  them.
- no preset renders black in rust that doesn't render black in
  python, no preset errors, no missing effect. the `pairs/`
  directory holds the worst 10 side by side.

## files

- `glyphs/` — 5 cases × python/rust: `apostle_static`,
  `wet_socks`, `matrix_funeral`, `petri_elegy`,
  `density_dense` (dense palette, density mode).
- `pairs/` — worst 10 presets by SSIM, python/rust.
- `triage.md` — the full ranked table (PSNR + uniform-window SSIM).
- `compare.py` — the script that produced the table (re-runnable).

## per-effect verdicts

see the build report. short version: all 29 effects green —
every shipped preset renders, deterministic within rust, and
the invariants hold (blend vectors byte-identical via invert,
automata flips ≈ density, voronoi shards == cells, double
invert == python double invert, feedback ghosts the previous
state). the only red flag found in integration was the braille
blackout, fixed by the Sans fallback above.
