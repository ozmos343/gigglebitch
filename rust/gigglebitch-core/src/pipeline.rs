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

use std::sync::atomic::{AtomicBool, Ordering};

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
#[derive(Debug)]
pub struct RenderResult {
    pub pixels: Vec<u8>,
    pub warnings: Vec<String>,
}

/// the error string a render returns when it was abandoned
/// mid-flight — the sidecar's session-token mechanism sets the
/// flag (spec: render-session-token §2) and the pipeline checks
/// it at each hook point. the sidecar matches on this exact
/// string to tell a cancelled render from a failed one, so no
/// effect may produce it: effect errors are always prefixed
/// with the effect name, and the pipeline's own errors are
/// different strings.
pub const RENDER_CANCELLED: &str = "render cancelled";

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
///
/// `preview` is an optional observation-only hook: after each fx
/// op and after each block-exit op it receives the emission index
/// (0-based, one per emitted frame) and the current accumulator
/// frame — the post-blend state, what the canvas would show if
/// the render stopped there. it borrows the frame read-only, so
/// it cannot change the final pixels; the sidecar's streaming
/// preview hangs its downscale + JPEG encode off this hook. enter
/// ops do not emit: the canvas is unchanged by entering a block.
pub fn render_pixels(
    image_u8: &[u8],
    width: usize,
    height: usize,
    steps: &[Step],
    seed: i64,
) -> Result<RenderResult, String> {
    render_pixels_with_preview(image_u8, width, height, steps, seed, None, None)
}

/// the same render, with the per-layer preview hook attached.
/// `render_pixels` is this with `preview = None`.
///
/// `cancel` is the session-token cancellation flag (spec:
/// render-session-token §2): when set, the render aborts at the
/// next hook point — after the current fx op or block exit — and
/// returns `Err(RENDER_CANCELLED)`. the check runs whether or
/// not a preview hook is attached, so a buffered /render aborts
/// the same way a streamed /preview does. `None` means no
/// cancellation (the in-process and python paths never cancel).
/// the granularity is between layers, never mid-effect (§3 of
/// the spec: a single slow layer still runs to completion).
pub fn render_pixels_with_preview(
    image_u8: &[u8],
    width: usize,
    height: usize,
    steps: &[Step],
    seed: i64,
    mut preview: Option<&mut dyn FnMut(usize, &Frame)>,
    cancel: Option<&AtomicBool>,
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
    // emission index: one per frame the hook sees, in order.
    let mut emitted: usize = 0;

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
                // post-blend state, after the block resolved.
                if let Some(p) = preview.as_mut() {
                    p(emitted, &cur);
                    emitted += 1;
                }
                // cancellation is checked at each hook point, hook
                // or no hook — a buffered render aborts here too.
                if cancel.map_or(false, |c| c.load(Ordering::Relaxed)) {
                    return Err(RENDER_CANCELLED.to_string());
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
                // post-blend state, after this layer landed.
                if let Some(p) = preview.as_mut() {
                    p(emitted, &cur);
                    emitted += 1;
                }
                if cancel.map_or(false, |c| c.load(Ordering::Relaxed)) {
                    return Err(RENDER_CANCELLED.to_string());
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::params::{Params, Step};
    use std::collections::HashMap;

    fn steps_fx(n: usize) -> Vec<Step> {
        (0..n)
            .map(|i| Step::Fx {
                effect: "invert".to_string(),
                params: Params { map: HashMap::new() },
                blend: "normal".to_string(),
                opacity: 1.0,
                index: i,
            })
            .collect()
    }

    #[test]
    fn preview_hook_emits_once_per_fx_and_exit_and_moves_no_pixel() {
        // 4x3 image, two fx layers wrapped in a block: enter, fx,
        // fx, exit -> 3 emissions (fx, fx, exit), none for enter.
        let w = 4usize;
        let h = 3usize;
        let img: Vec<u8> = (0..w * h * 3).map(|i| (i % 251) as u8).collect();
        let mut steps = vec![Step::Enter];
        steps.extend(steps_fx(2));
        steps.push(Step::Exit {
            blend: "normal".to_string(),
            opacity: 1.0,
        });
        let plain = render_pixels(&img, w, h, &steps, 343).unwrap();
        let mut seen: Vec<(usize, Vec<u8>)> = Vec::new();
        let mut hook = |i: usize, f: &Frame| seen.push((i, f.to_u8_trunc()));
        let hooked = render_pixels_with_preview(&img, w, h, &steps, 343, Some(&mut hook), None)
            .unwrap();
        assert_eq!(hooked.pixels, plain.pixels, "hook moved a pixel");
        assert_eq!(hooked.warnings, plain.warnings);
        assert_eq!(
            seen.iter().map(|(i, _)| *i).collect::<Vec<_>>(),
            vec![0, 1, 2],
            "one frame per fx op plus one per block exit, in order"
        );
        // the last emitted frame IS the final render.
        assert_eq!(seen.last().unwrap().1, plain.pixels);
        // and the first emission is the post-first-layer state:
        // invert once from the source.
        let once: Vec<u8> = img.iter().map(|b| 255 - b).collect();
        assert_eq!(seen[0].1, once);
    }

    #[test]
    fn preview_hook_none_is_plain_render() {
        let w = 2usize;
        let h = 2usize;
        let img = vec![10u8, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120];
        let steps = steps_fx(1);
        let a = render_pixels(&img, w, h, &steps, 343).unwrap();
        let b =
            render_pixels_with_preview(&img, w, h, &steps, 343, None, None).unwrap();
        assert_eq!(a.pixels, b.pixels);
    }

    #[test]
    fn cancel_flag_aborts_at_the_next_hook_point() {
        // the flag is set from inside the hook, after the first
        // emission: the render must stop there, not run the
        // remaining layers to completion.
        let w = 4usize;
        let h = 3usize;
        let img: Vec<u8> = (0..w * h * 3).map(|i| (i % 251) as u8).collect();
        let steps = steps_fx(4);
        let flag = AtomicBool::new(false);
        let flag_ref = &flag;
        let mut hook = move |_i: usize, _f: &Frame| {
            flag_ref.store(true, Ordering::Relaxed);
        };
        let err = render_pixels_with_preview(
            &img, w, h, &steps, 343, Some(&mut hook), Some(&flag),
        )
        .unwrap_err();
        assert_eq!(err, RENDER_CANCELLED);
    }

    #[test]
    fn cancel_flag_aborts_without_a_hook() {
        // the check runs at the hook points even when no preview
        // hook is attached — a buffered /render aborts too.
        let w = 4usize;
        let h = 3usize;
        let img: Vec<u8> = (0..w * h * 3).map(|i| (i % 251) as u8).collect();
        let steps = steps_fx(4);
        let flag = AtomicBool::new(true);
        let err = render_pixels_with_preview(&img, w, h, &steps, 343, None, Some(&flag))
            .unwrap_err();
        assert_eq!(err, RENDER_CANCELLED);
    }

    #[test]
    fn cancel_flag_unset_renders_to_completion() {
        let w = 4usize;
        let h = 3usize;
        let img: Vec<u8> = (0..w * h * 3).map(|i| (i % 251) as u8).collect();
        let steps = steps_fx(2);
        let flag = AtomicBool::new(false);
        let out =
            render_pixels_with_preview(&img, w, h, &steps, 343, None, Some(&flag))
                .unwrap();
        assert_eq!(out.pixels, render_pixels(&img, w, h, &steps, 343).unwrap().pixels);
    }
}
