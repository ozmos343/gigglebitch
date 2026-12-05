# composite presets (rust build, design §8)

`vhs` and `glitch` are glitché composite presets — bundles of
existing effects, not new effects. they live here, not in
`data/presets/`, and are NOT seeded into the global preset store
yet:

- `vhs` uses `noise`, which exists only in the rust core. seeding
  it would break the python path and the 77-preset tests.
- `glitch` happens to use only python effects, but it ships with
  this build as one unit — the count stays 77 until cutover so
  the baseline and the test assertions don't churn mid-build.

both seed into the global store at cutover (the `vhs`/`glitch`
names are free — no shipped preset uses them). until then they
are verified through rust only: `compile_dsl` + `run_pipeline`
with `GIGGLE_RUST_CORE=1` (see `test_rust.py` — the composite
check is part of the rust build's verification, not the suite).

- `vhs`: scanline + chroma_drift + noise + sine_warp (wobble) —
  the map's recipe (`glitche-parity-map-2026-12-05.md`).
- `glitch`: block_displace + channel_shift + feedback — the
  map's recipe for glitché's glitch (no one-step composite there,
  these three compose into it).
