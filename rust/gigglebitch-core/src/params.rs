//! the data that crosses the pyo3 boundary (design §2).
//!
//! a `Step` is plain data, built by the python shim
//! (`gigglebitch/_rust.py`) from a compiled `Pipeline`: effect
//! name, resolved params (ranges already rolled by dsl.py, palette
//! chars already substituted by server.py), blend name, opacity,
//! step index, plus the block ops. per-step seeds are derived
//! inside rust from (seed, index, effect_name) — python's `hash()`
//! and `PYTHONHASHSEED=0` disappear from the rust path entirely.

use std::collections::HashMap;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::blend::is_blend;

/// one parameter value, as JSON would carry it. bool is checked
/// before int on extraction — python bools are ints, and an int
/// param must never silently read `True` as 1.
#[derive(Clone, Debug, PartialEq)]
pub enum ParamValue {
    Float(f64),
    Int(i64),
    Str(String),
    Bool(bool),
    Null,
}

impl<'py> FromPyObject<'py> for ParamValue {
    fn extract_bound(obj: &Bound<'py, PyAny>) -> PyResult<Self> {
        if obj.is_none() {
            return Ok(ParamValue::Null);
        }
        if let Ok(b) = obj.extract::<bool>() {
            return Ok(ParamValue::Bool(b));
        }
        if let Ok(i) = obj.extract::<i64>() {
            return Ok(ParamValue::Int(i));
        }
        if let Ok(f) = obj.extract::<f64>() {
            return Ok(ParamValue::Float(f));
        }
        if let Ok(s) = obj.extract::<String>() {
            return Ok(ParamValue::Str(s));
        }
        Err(PyValueError::new_err(format!(
            "unsupported parameter value: {obj:?}"
        )))
    }
}

impl ParamValue {
    pub fn as_f64(&self) -> Option<f64> {
        match self {
            ParamValue::Float(f) => Some(*f),
            ParamValue::Int(i) => Some(*i as f64),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            ParamValue::Int(i) => Some(*i),
            ParamValue::Float(f) if f.fract() == 0.0 => Some(*f as i64),
            _ => None,
        }
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            ParamValue::Str(s) => Some(s),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            ParamValue::Bool(b) => Some(*b),
            _ => None,
        }
    }

    pub fn is_null(&self) -> bool {
        matches!(self, ParamValue::Null)
    }
}

/// the resolved parameters of one effect step, plus the two
/// palette-resolution extras the api sets on ascii steps
/// (`palette_chars`, `palette_default_mode`).
#[derive(Clone, Debug, Default)]
pub struct Params {
    pub map: HashMap<String, ParamValue>,
}

impl Params {
    pub fn get(&self, name: &str) -> Option<&ParamValue> {
        self.map.get(name)
    }

    /// unknown parameter names are rejected, not silently ignored
    /// (design §6.1 registry conformance).
    pub fn check_known(&self, known: &[&str]) -> Result<(), String> {
        for key in self.map.keys() {
            if !known.contains(&key.as_str()) {
                return Err(format!("unknown parameter {key:?}"));
            }
        }
        Ok(())
    }

    pub fn f64(&self, name: &str, default: f64) -> Result<f64, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(default),
            Some(v) => v.as_f64().ok_or_else(|| {
                format!("parameter {name:?} must be a number, got {v:?}")
            }),
        }
    }

    /// an optional float: None when the parameter is absent or null
    /// (the effect draws it from the RNG, as the python engine does
    /// for `freq`, `angle`, `wavelength`).
    pub fn opt_f64(&self, name: &str) -> Result<Option<f64>, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(None),
            Some(v) => v
                .as_f64()
                .map(Some)
                .ok_or_else(|| format!("parameter {name:?} must be a number, got {v:?}")),
        }
    }

    pub fn i64(&self, name: &str, default: i64) -> Result<i64, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(default),
            Some(v) => v.as_i64().ok_or_else(|| {
                format!("parameter {name:?} must be a whole number, got {v:?}")
            }),
        }
    }

    pub fn opt_i64(&self, name: &str) -> Result<Option<i64>, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(None),
            Some(v) => v
                .as_i64()
                .map(Some)
                .ok_or_else(|| {
                    format!("parameter {name:?} must be a whole number, got {v:?}")
                }),
        }
    }

    pub fn string(&self, name: &str, default: &str) -> Result<String, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(default.to_string()),
            Some(v) => v.as_str().map(str::to_string).ok_or_else(|| {
                format!("parameter {name:?} must be a string, got {v:?}")
            }),
        }
    }

    pub fn opt_string(&self, name: &str) -> Result<Option<String>, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(None),
            Some(v) => v.as_str().map(|s| Some(s.to_string())).ok_or_else(|| {
                format!("parameter {name:?} must be a string, got {v:?}")
            }),
        }
    }

    pub fn bool(&self, name: &str, default: bool) -> Result<bool, String> {
        match self.map.get(name) {
            None | Some(ParamValue::Null) => Ok(default),
            Some(v) => v.as_bool().ok_or_else(|| {
                format!("parameter {name:?} must be true or false, got {v:?}")
            }),
        }
    }

}

/// one step of the flat, already-compiled pipeline.
#[derive(Clone, Debug)]
pub enum Step {
    /// a real effect layer: name, resolved params, blend, opacity,
    /// and the fx-step index (for seed derivation — enter/exit ops
    /// consume no index, exactly like the python pipeline).
    Fx {
        effect: String,
        params: Params,
        blend: String,
        opacity: f32,
        index: usize,
    },
    /// a block entry — push a frozen copy of the accumulator.
    Enter,
    /// a block exit — pop the base and blend the group result back
    /// into it with the reference line's blend and opacity.
    Exit { blend: String, opacity: f32 },
}

impl<'py> FromPyObject<'py> for Step {
    fn extract_bound(obj: &Bound<'py, PyAny>) -> PyResult<Self> {
        let d = obj
            .downcast::<PyDict>()
            .map_err(|_| PyValueError::new_err("a step must be a dict"))?;
        let op: String = d
            .get_item("op")?
            .ok_or_else(|| PyValueError::new_err("a step needs 'op'"))?
            .extract()?;
        match op.as_str() {
            "enter" => Ok(Step::Enter),
            "exit" => {
                let blend = get_str(d, "blend", "normal")?;
                check_blend(&blend)?;
                let opacity = get_f64(d, "opacity", 1.0)? as f32;
                Ok(Step::Exit { blend, opacity })
            }
            "effect" => {
                let effect = get_str(d, "effect", "")?;
                if effect.is_empty() {
                    return Err(PyValueError::new_err("an effect step needs 'effect'"));
                }
                let params = get_params(d)?;
                let blend = get_str(d, "blend", "normal")?;
                check_blend(&blend)?;
                let opacity = get_f64(d, "opacity", 1.0)? as f32;
                let index = get_usize(d, "index", 0)?;
                Ok(Step::Fx {
                    effect,
                    params,
                    blend,
                    opacity,
                    index,
                })
            }
            other => Err(PyValueError::new_err(format!("unknown step op {other:?}"))),
        }
    }
}

fn check_blend(blend: &str) -> PyResult<()> {
    if is_blend(blend) {
        Ok(())
    } else {
        Err(PyValueError::new_err(format!("unknown blend {blend:?}")))
    }
}

fn get_str(d: &Bound<PyDict>, key: &str, default: &str) -> PyResult<String> {
    match d.get_item(key)? {
        None => Ok(default.to_string()),
        Some(v) => v.extract::<String>(),
    }
}

fn get_f64(d: &Bound<PyDict>, key: &str, default: f64) -> PyResult<f64> {
    match d.get_item(key)? {
        None => Ok(default),
        Some(v) => v.extract::<f64>(),
    }
}

fn get_usize(d: &Bound<PyDict>, key: &str, default: usize) -> PyResult<usize> {
    match d.get_item(key)? {
        None => Ok(default),
        Some(v) => v.extract::<usize>(),
    }
}

fn get_params(d: &Bound<PyDict>) -> PyResult<Params> {
    let mut map = HashMap::new();
    if let Some(p) = d.get_item("params")? {
        let pd = p
            .downcast::<PyDict>()
            .map_err(|_| PyValueError::new_err("'params' must be a dict"))?;
        for (k, v) in pd.iter() {
            let key: String = k.extract()?;
            let val: ParamValue = v.extract()?;
            map.insert(key, val);
        }
    }
    Ok(Params { map })
}
