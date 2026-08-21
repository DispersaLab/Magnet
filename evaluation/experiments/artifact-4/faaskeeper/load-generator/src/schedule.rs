//! Arrival schedule, generated in full before t0.

use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};

use crate::config::{Arrivals, Plan, Profile};

const SEED: u64 = 42;
const BUCKET_S: f64 = 1.0;

pub struct Schedule {
    pub offsets: Vec<f64>,
    pub sessions: usize,
}

impl Schedule {
    pub fn build(plan: &Plan) -> Self {
        let buckets = rate_buckets(plan);
        let offsets = match plan.arrivals {
            Arrivals::Deterministic => deterministic(&buckets, plan.window()),
            Arrivals::Poisson => poisson(&buckets, plan.window()),
        };
        Schedule { offsets, sessions: plan.sessions }
    }

    pub fn total(&self) -> u64 {
        self.offsets.len() as u64
    }

    pub fn requests_for_session(&self, index: usize) -> u64 {
        self.for_session(index).len() as u64
    }

    pub fn for_session(&self, index: usize) -> Vec<f64> {
        self.offsets
            .iter()
            .skip(index)
            .step_by(self.sessions)
            .copied()
            .collect()
    }
}

pub fn write(path: &str, schedule: &Schedule) -> std::io::Result<()> {
    let mut out = String::new();
    for offset in &schedule.offsets {
        out.push_str(&format!("{offset:.9}\n"));
    }
    std::fs::write(path, out)
}

pub fn lambda_at(plan: &Plan, t: f64) -> f64 {
    match plan.profile {
        Profile::Constant => plan.rate,
        Profile::Sine => {
            plan.rate_mean
                * (1.0 - plan.amplitude * (std::f64::consts::TAU * t / plan.period).cos())
        }
    }
}

fn rate_buckets(plan: &Plan) -> Vec<f64> {
    let n = (plan.window() / BUCKET_S).ceil().max(1.0) as usize;
    (0..n)
        .map(|j| lambda_at(plan, (j as f64 + 0.5) * BUCKET_S).max(0.0))
        .collect()
}

fn deterministic(buckets: &[f64], duration: f64) -> Vec<f64> {
    let mut offsets = Vec::new();
    let mut carry = 0.0;
    let mut next = 0.0;
    for (j, &lambda) in buckets.iter().enumerate() {
        let start = j as f64 * BUCKET_S;
        let end = (start + BUCKET_S).min(duration);
        if end <= start || lambda <= 0.0 {
            continue;
        }
        let mass = carry + lambda * (end - start);
        while next < mass {
            offsets.push(start + (next - carry) / lambda);
            next += 1.0;
        }
        carry = mass;
    }
    offsets.retain(|&t| t < duration);
    offsets
}

fn poisson(buckets: &[f64], duration: f64) -> Vec<f64> {
    let mut rng = StdRng::seed_from_u64(SEED);
    let mut offsets = Vec::new();
    let mut t: f64 = 0.0;
    for (j, &lambda) in buckets.iter().enumerate() {
        let start = j as f64 * BUCKET_S;
        let end = (start + BUCKET_S).min(duration);
        t = t.max(start);
        if end <= start || lambda <= 0.0 {
            continue;
        }
        loop {
            let u: f64 = rng.random();
            t += -(1.0 - u).ln() / lambda;
            if t >= end {
                t = end;
                break;
            }
            offsets.push(t);
        }
    }
    offsets.retain(|&t| t < duration);
    offsets
}
