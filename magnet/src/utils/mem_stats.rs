#![cfg(feature = "memory-profiling")]

use std::sync::OnceLock;

use tikv_jemalloc_ctl::{epoch, epoch_mib, stats, stats::allocated_mib};

/// MIBs resolved once so each read skips the by-name mallctl lookup.
static MIBS: OnceLock<Option<(epoch_mib, allocated_mib)>> = OnceLock::new();

/// Current process heap in bytes as reported by jemalloc's `stats.allocated`.
///
/// Returns 0 if the stats are unavailable (e.g. jemalloc is not installed as
/// the global allocator, as when the `dhat-heap` feature takes precedence).
pub fn current_allocated() -> u64 {
    let Some((e, a)) = *MIBS.get_or_init(|| {
        let e = epoch::mib().ok()?;
        let a = stats::allocated::mib().ok()?;
        Some((e, a))
    }) else {
        return 0;
    };
    // jemalloc caches its stats; advancing the epoch refreshes them.
    if e.advance().is_err() {
        return 0;
    }
    a.read().map(|v| v as u64).unwrap_or(0)
}
