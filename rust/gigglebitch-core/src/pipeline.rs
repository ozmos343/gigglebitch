//! the render pipeline (design §3, §9).
//!
//! two frame buffers ping-pong (`cur` / `alt`); nothing else
//! allocates per layer. an effect writes into `alt`, the blend
//! composites into `alt` in place, and the buffers swap. history
//! is one optional f32 snapshot; block bases live on a snapshot
//! stack, one frame per open block.
//!
//! history, exactly — the python engine keeps a 2-entry deque and
//! `feedback` reads `history[-2]`, the state before the previous
//! layer (the input of the previous op). the rust pipeline keeps
//! that with buffer rotation instead of copies: after each fx or
//! exit op, the old input buffer (now in `alt` after the swap) is
//! swapped into `hist`. so before op k runs, `hist` holds the
//! input of op k-1 — which IS `history[-2]` — and `feedback`
//! reads it. no frame is copied for history at all; the swap is
//! free. `enter` ops do not touch history (python does not append
//! on enter either). the first op has no earlier state, so
//! `feedback` as the first step falls back to its input, exactly
//! like python's `len(history) < 2` fallback.
//!
//! the pipeline clips each effect's output to [0, 1] before the
//! blend (python's `np.clip(new, 0, 1)`), and the blend clips its
//! mixed value — so the accumulator stays in [0, 1] throughout.
//! effects must return the input shape; `ascii` does its own
//! nearest-neighbour resize internally, and `rotate` resizes back
//! after rotating (the python `fit_array` step is a no-op for
//! same-shape effects, so there is no separate fit pass here).

use crate::blend::{blend_frames, blend_into};
use crate::effects::{apply_effect, EffectCtx};
use crate::font::fonts;
use crate::frame::{Frame, Scratch};
use crate::params::Step;
use crate::rng::{secondary_rng, step_rng, step_seed};

/// the result of a render: u8 RGB bytes plus the warnings the
/// render produced (density-mode dropped glyphs, bag ignoring
/// stochastic) — the python shim surfaces them as
/// `fx.last_palette_warnings`, exactly like the python engine.
pub struct RenderResult {
    pub pixels: Vec<u8>,
    pub warnings: Vec<String>,
}

/// does this step list need history? only `feedback` reads it.
fn needs_history(steps: &[Step]) -> bool {
    steps.iter().any(|s| match s {
        Step::Fx { effect, .. } => effect == "feedback",
        _ => false,
    })
}

/// render one image through the flat step list. pure rust — the
/// pyo3 wrapper in lib.rs is a thin shell over this, so `cargo
/// test` exercises the real pipeline without python.
pub fn render_pixels(
    image_u8: &[u8],
    width: usize,
    height: usize,
    steps: &[Step],
    seed: i64,
) -> Result<RenderResult, String> {
    let mut cur = Frame::from_u8(width, height, image_u8)?;
    let mut alt = Frame::new(width, height);
    let mut scratch = Scratch::default();
    let mut hist: Option<Frame> = if needs_history(steps) {
        Some(Frame::new(width, height))
    } else {
        None
    };
    let mut hist_valid = false;
    let mut snapshots: Vec<Frame> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();
    let font_set = fonts();

    for step in steps {
        match step {
            Step::Enter => {
                // a frozen copy of the canvas as it was before the
                // block started — the block's base. one frame per
                // open block; nesting depth is the bound.
                snapshots.push(cur.clone());
            }
            Step::Exit { blend, opacity } => {
                let base = snapshots
                    .pop()
                    .ok_or_else(|| "block exit with no open block".to_string())?;
                // blend the group result (cur) into the base, into
                // alt; then cur = blended, alt = group result.
                blend_frames(&base, &cur, &mut alt, blend, *opacity);
                std::mem::swap(&mut cur, &mut alt);
                // the exit op's input (the group result) is now in
                // alt — rotate it into history, as python's
                // post-exit history.append does.
                if let Some(h) = hist.as_mut() {
                    std::mem::swap(&mut alt, h);
                    hist_valid = true;
                }
            }
            Step::Fx {
                effect,
                params,
                blend,
                opacity,
                index,
            } => {
                let sseed = step_seed(seed, *index, effect);
                let mut rng = step_rng(seed, *index, effect);
                let mut aux = secondary_rng(sseed, "aux");
                let mut jit = secondary_rng(sseed, "jitter");
                let history = if hist_valid {
                    hist.as_ref()
                } else {
                    None
                };
                {
                    let mut ctx = EffectCtx {
                        input: &cur,
                        out: &mut alt,
                        scratch: &mut scratch,
                        rng: &mut rng,
                        aux: &mut aux,
                        jit: &mut jit,
                        history,
                        fonts: font_set,
                        warnings: &mut warnings,
                    };
                    apply_effect(effect, &mut ctx, params)
                        .map_err(|e| format!("{effect} (step {index}): {e}"))?;
                }
                // python clips the effect output before the blend.
                alt.clip_in_place();
                blend_into(&cur, &mut alt, blend, *opacity);
                std::mem::swap(&mut cur, &mut alt);
                // the fx op's input is now in alt — rotate it into
                // history for the next op's feedback.
                if let Some(h) = hist.as_mut() {
                    std::mem::swap(&mut alt, h);
                    hist_valid = true;
                }
            }
        }
    }

    // warnings de-duplicated in order, like collect_dsl_warnings.
    let mut seen = Vec::new();
    warnings.retain(|w| {
        if seen.contains(w) {
            false
        } else {
            seen.push(w.clone());
            true
        }
    });

    Ok(RenderResult {
        pixels: cur.to_u8_trunc(),
        warnings,
    })
}
