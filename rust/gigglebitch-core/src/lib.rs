//! pyo3 bindings for gigglebitch-core (design §2).
//!
//! one function, one render per call, no per-pixel callbacks —
//! the whole pipeline runs in rust per render. the GIL is released
//! during the render so concurrent renders can run on multiple
//! cores (FastAPI already runs renders in a thread pool).
//!
//! the call:
//!
//! ```python
//! pixels, warnings = gigglebitch_core.render(
//!     image_u8,   # RGB, width*height*3, row-major, u8
//!     width, height,
//!     steps,      # flat, already compiled by dsl.py
//!     seed,       # one seed; per-step seeds derive inside rust
//!     glyph_atlas,  # accepted and ignored — the core rasterizes
//!                   # natively with a bundled font (design §4.3),
//!                   # so no atlas ever crosses the boundary
//! )
//! ```
//!
//! the return is a `(pixels, warnings)` tuple. the design's §2
//! says the render returns bytes; the warnings ride along because
//! the python engine surfaces density-mode dropped glyphs (and
//! bag-ignores-stochastic) through `fx.last_palette_warnings`,
//! and the rust core is the only place that knows which glyphs
//! its font could not draw. the shim unpacks the tuple and stashes
//! the warnings on the pipeline's ascii steps, exactly like the
//! python engine records them during its render.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub use crate::blend::BLEND_NAMES;
pub use crate::effects::EFFECT_NAMES;
pub use crate::frame::Frame;
pub use crate::jpeg::jpeg_encode;
pub use crate::params::Step;
pub use crate::pipeline::{render_pixels, render_pixels_with_preview, RenderResult, RENDER_CANCELLED};
pub use crate::resize::resize_rgb;

mod blend;
mod detectors;
mod effects;
mod font;
mod frame;
mod jpeg;
mod palette;
mod params;
mod pipeline;
mod resize;
mod rng;

// (BLEND_NAMES, EFFECT_NAMES, Step, render_pixels and
// RenderResult are imported as `pub use` above, so the standalone
// renderer binary reads them as gigglebitch_core::BLEND_NAMES
// etc. the pyo3 surface below is unchanged.)

/// one render. `steps` is a list of dicts, built by the python
/// shim from a compiled Pipeline — see params.rs for the shape.
#[pyfunction]
#[pyo3(signature = (image_u8, width, height, steps, seed, glyph_atlas=None))]
fn render(
    py: Python<'_>,
    image_u8: Vec<u8>,
    width: usize,
    height: usize,
    steps: Vec<Step>,
    seed: i64,
    glyph_atlas: Option<PyObject>,
) -> PyResult<(Vec<u8>, Vec<String>)> {
    // native font rasterization — the atlas is unused, but the
    // parameter stays in the signature so the boundary matches the
    // design's shape (§2).
    let _ = glyph_atlas;
    let result = py.allow_threads(|| render_pixels(&image_u8, width, height, &steps, seed));
    match result {
        Ok(r) => Ok((r.pixels, r.warnings)),
        Err(e) => Err(PyValueError::new_err(e)),
    }
}

/// the effect names this core implements — the registry conformance
/// check in test_rust.py compares this against primitives.json.
#[pyfunction]
fn effect_names() -> Vec<&'static str> {
    EFFECT_NAMES.to_vec()
}

/// the 20 blend names.
#[pyfunction]
fn blend_names() -> Vec<&'static str> {
    crate::blend::BLEND_NAMES.to_vec()
}

#[pymodule]
fn gigglebitch_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(render, m)?)?;
    m.add_function(wrap_pyfunction!(effect_names, m)?)?;
    m.add_function(wrap_pyfunction!(blend_names, m)?)?;
    Ok(())
}
