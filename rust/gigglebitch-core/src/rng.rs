//! deterministic per-step RNG (design §4.2).
//!
//! determinism is required **within** the rust engine only: the
//! same seed + the same DSL must produce the same rust render every
//! time, in every process. it is not required across engines, so
//! there is no need to replicate CPython's Mersenne Twister,
//! numpy's PCG64, or python's `hash()` seed derivation — none of
//! those are built here.
//!
//! the scheme, fixed and documented (changing it changes renders,
//! so a change needs a baseline note):
//!
//! - per-step seed: `xxhash64("seed | step_index | effect_name")`
//!   with a fixed hasher seed of 0. xxhash is stable across
//!   processes and platforms.
//! - per-step RNG: ChaCha8 seeded from that u64. one stream per
//!   step, consumed in a fixed order by the effect.
//! - secondary streams: effects that draw from a second stream in
//!   python (voronoi, automata, ascii's stochastic / jitter
//!   streams) get a Rust RNG seeded from
//!   `xxhash64(step_seed_bytes || "aux")` (or `"jitter"` for the
//!   ascii jitter stream). the secondary seed is a pure function
//!   of the step seed, never of a draw — so the streams are
//!   independent and reproducible.
//! - range rolls are rolled by the python parser before the
//!   boundary and arrive as resolved numbers; the rust core never
//!   rolls a range.

use rand::Rng;
use rand::SeedableRng;
use rand_chacha::ChaCha8Rng;
use xxhash_rust::xxh64::xxh64;

pub type StepRng = ChaCha8Rng;

/// the per-step seed for (seed, index, effect_name).
pub fn step_seed(seed: i64, index: usize, effect_name: &str) -> u64 {
    xxh64(format!("{seed}|{index}|{effect_name}").as_bytes(), 0)
}

/// the per-step RNG for one effect step.
pub fn step_rng(seed: i64, index: usize, effect_name: &str) -> StepRng {
    ChaCha8Rng::seed_from_u64(step_seed(seed, index, effect_name))
}

/// a secondary stream, derived from a step seed. `label` is "aux"
/// for the general secondary stream and "jitter" for ascii's
/// jitter stream — a different label is a different stream.
pub fn secondary_rng(step_seed_value: u64, label: &str) -> StepRng {
    let mut input = step_seed_value.to_le_bytes().to_vec();
    input.extend_from_slice(label.as_bytes());
    ChaCha8Rng::seed_from_u64(xxh64(&input, 0))
}

/// helpers over a step RNG, mirroring the python draws in shape
/// (uniform in [a, b), randrange ints, coin flips). the values
/// differ from python's — different RNG, allowed — but the
/// distributions match.

pub trait StepRngExt {
    /// uniform float in [a, b).
    fn uniform(&mut self, a: f64, b: f64) -> f64;
    /// uniform int in [lo, hi) — python's `randrange(lo, hi)`.
    fn randrange(&mut self, lo: i64, hi: i64) -> i64;
    /// uniform int in [0, n) — python's `randrange(n)`.
    fn randrange_n(&mut self, n: i64) -> i64;
    /// uniform float in [0, 1) — python's `random()`.
    fn random_f64(&mut self) -> f64;
    /// coin flip with probability p — python's `random() < p`.
    fn coin(&mut self, p: f64) -> bool;
}

impl StepRngExt for StepRng {
    fn uniform(&mut self, a: f64, b: f64) -> f64 {
        // python's random.uniform(a, a) returns a (it still draws
        // once); rand's random_range(a..a) panics on the empty
        // range. zero-width draws are reachable: channel_shift
        // amount=0, chroma_drift drift=0, voronoi max_shift=0.
        // consume one draw to keep the stream position identical
        // to python's, then return a.
        if a == b {
            let _ = self.random::<f64>();
            return a;
        }
        // python also tolerates a > b (result in (b, a]); rand
        // does not. no caller passes a > b today, but swap rather
        // than panic.
        if a > b {
            return self.random_range(b..a);
        }
        self.random_range(a..b)
    }

    fn randrange(&mut self, lo: i64, hi: i64) -> i64 {
        debug_assert!(hi > lo, "randrange needs hi > lo");
        self.random_range(lo..hi)
    }

    fn randrange_n(&mut self, n: i64) -> i64 {
        debug_assert!(n > 0, "randrange needs n > 0");
        self.random_range(0..n)
    }

    fn random_f64(&mut self) -> f64 {
        self.random::<f64>()
    }

    fn coin(&mut self, p: f64) -> bool {
        self.random::<f64>() < p
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn step_seed_is_stable_and_distinct() {
        let a = step_seed(343, 0, "scanline");
        let b = step_seed(343, 0, "scanline");
        assert_eq!(a, b);
        assert_ne!(a, step_seed(343, 1, "scanline"));
        assert_ne!(a, step_seed(343, 0, "ascii"));
        assert_ne!(a, step_seed(344, 0, "scanline"));
    }

    #[test]
    fn secondary_streams_differ_from_each_other_and_the_step() {
        let s = step_seed(343, 0, "ascii");
        let mut main = step_rng(343, 0, "ascii");
        let mut aux = secondary_rng(s, "aux");
        let mut jit = secondary_rng(s, "jitter");
        let a: f64 = main.random();
        let b: f64 = aux.random();
        let c: f64 = jit.random();
        assert_ne!(a, b);
        assert_ne!(a, c);
        assert_ne!(b, c);
        // and stable across constructions
        let mut aux2 = secondary_rng(s, "aux");
        let b2: f64 = aux2.random();
        assert_eq!(b, b2);
    }

    #[test]
    fn randrange_stays_in_range() {
        let mut r = step_rng(343, 2, "scanline");
        for _ in 0..1000 {
            let v = r.randrange(1, 4);
            assert!((1..4).contains(&v));
            let u = r.uniform(-0.15, 0.15);
            assert!((-0.15..0.15).contains(&u));
        }
    }

    #[test]
    fn uniform_zero_width_returns_the_value() {
        // python's uniform(a, a) is a; rand's random_range(a..a)
        // panics. the zero-width draw is reachable from real
        // params (channel_shift amount=0, drift=0, max_shift=0).
        let mut r = step_rng(343, 0, "channel_shift");
        assert_eq!(r.uniform(0.0, 0.0), 0.0);
        assert_eq!(r.uniform(0.5, 0.5), 0.5);
        // and the draw is consumed: the next draw differs from a
        // fresh stream's first draw.
        let mut fresh = step_rng(343, 0, "channel_shift");
        let first: f64 = fresh.random();
        let after: f64 = r.random();
        assert_ne!(first, after);
    }
}
