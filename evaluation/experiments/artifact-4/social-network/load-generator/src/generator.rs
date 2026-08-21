use std::time::{Duration, Instant};
use rand::SeedableRng;
use rand_distr::{Distribution, Zipf};

/// Precomputes all (intended_start, user_id) pairs for the benchmark.
/// t0 is the reference epoch shared with warmup_end in main.
pub fn generate_tokens(
    rate: f64,
    total: u64,
    num_users: u64,
    zipf_s: f64,
    t0: Instant,
) -> Vec<(Instant, u64)> {
    let interval_ns = (1_000_000_000.0 / rate) as u64;
    let mut rng = rand::rngs::SmallRng::seed_from_u64(42);
    let zipf = Zipf::new(num_users, zipf_s).expect("invalid Zipf parameters");

    (0..total)
        .map(|i| {
            let intended = t0 + Duration::from_nanos(i * interval_ns);
            let user_id = zipf.sample(&mut rng) as u64;
            (intended, user_id)
        })
        .collect()
}
