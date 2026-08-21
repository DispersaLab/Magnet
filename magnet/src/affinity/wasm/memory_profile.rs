#![cfg(feature = "memory-profiling")]

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use crate::utils::mem_stats;

/// Set once, right after the affinity WASM pool finishes initializing (called
/// from main.rs via `affinity::wasm::affinity_pool_init_completed`). Stored as
/// an `Instant` so it can be placed on the same timeline as `timeline`'s
/// `timestamp_ms` (both are relative to the sampler's own start) — this lets
/// external tooling split the timeline into "pool init" vs "steady state"
/// samples.
static POOL_INIT_COMPLETED: OnceLock<Instant> = OnceLock::new();

/// Marks the moment WASM pool initialization completed. Call once; later
/// calls are no-ops (logged).
pub(super) fn affinity_pool_init_completed() {
    if POOL_INIT_COMPLETED.set(Instant::now()).is_err() {
        log::warn!("affinity_pool_init_completed() called more than once; ignoring");
    }
}

/// Size/insert/delete counters for the shared HostData store, plus a
/// timestamped heap timeline sampled periodically (see `spawn_memory_sampler`)
/// so `peak_allocated_bytes` can be placed in time instead of being a single
/// unlabelled number. Shared across pool slots via Arc, like `kv: Kv`.
pub(super) struct HostDataStats {
    current_bytes: AtomicU64,
    peak_bytes: AtomicU64,
    peak_allocated_bytes: AtomicU64,
    inserts: AtomicU64,
    deletes: AtomicU64,
    /// (timestamp_ms since sampler start, allocated_bytes).
    timeline: std::sync::Mutex<Vec<(u64, u64)>>,
}

impl HostDataStats {
    pub(super) fn new() -> Self {
        Self {
            current_bytes: AtomicU64::new(0),
            peak_bytes: AtomicU64::new(0),
            peak_allocated_bytes: AtomicU64::new(0),
            inserts: AtomicU64::new(0),
            deletes: AtomicU64::new(0),
            timeline: std::sync::Mutex::new(Vec::new()),
        }
    }

    pub(super) fn record_insert(&self, old_size: usize, new_size: usize) {
        let current = if new_size >= old_size {
            self.current_bytes
                .fetch_add((new_size - old_size) as u64, Ordering::Relaxed)
                + (new_size - old_size) as u64
        } else {
            self.current_bytes
                .fetch_sub((old_size - new_size) as u64, Ordering::Relaxed)
                - (old_size - new_size) as u64
        };
        self.peak_bytes.fetch_max(current, Ordering::Relaxed);
        self.inserts.fetch_add(1, Ordering::Relaxed);
    }

    pub(super) fn record_delete(&self, size: usize) {
        self.current_bytes.fetch_sub(size as u64, Ordering::Relaxed);
        self.deletes.fetch_add(1, Ordering::Relaxed);
    }
}

/// Samples jemalloc's `current_allocated()` into `stats.timeline` every
/// `MEMORY_PROFILE_SAMPLE_INTERVAL_MS` (default 200) instead of on every
/// insert/delete, so the peak can be placed in time. Returns the task's abort
/// handle plus the interval and start time (unix ms) for `HostDataStatsDump`.
pub(super) fn spawn_memory_sampler(
    stats: Arc<HostDataStats>,
) -> (tokio::task::AbortHandle, Instant, u64, u64) {
    let interval_ms: u64 = std::env::var("MEMORY_PROFILE_SAMPLE_INTERVAL_MS")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(200);
    let start = Instant::now();
    let start_unix_ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);
    let handle = tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_millis(interval_ms.max(1)));
        loop {
            tick.tick().await;
            let allocated = mem_stats::current_allocated();
            stats
                .peak_allocated_bytes
                .fetch_max(allocated, Ordering::Relaxed);
            stats
                .timeline
                .lock()
                .unwrap()
                .push((start.elapsed().as_millis() as u64, allocated));
        }
    });
    (handle.abort_handle(), start, interval_ms, start_unix_ms)
}

/// Best-effort peak RSS (`VmHWM`) from `/proc/self/status`. `None` if
/// unavailable (e.g. non-Linux).
fn read_vm_hwm() -> Option<u64> {
    let status = std::fs::read_to_string("/proc/self/status").ok()?;
    for line in status.lines() {
        if let Some(rest) = line.strip_prefix("VmHWM:") {
            let kb: u64 = rest.trim().trim_end_matches(" kB").trim().parse().ok()?;
            return Some(kb * 1024);
        }
    }
    None
}

static HOST_DATA_STATS: OnceLock<Arc<HostDataStats>> = OnceLock::new();

/// Starts memory profiling for the whole process: creates the shared
/// `HostDataStats` singleton (if not already created) and spawns its
/// periodic sampler. Call once, as the very first thing in `main()` — before
/// this, `HostDataStats` doesn't exist yet, so the timeline (and hence the
/// `affinity_pool_init_completed()` marker) covers the whole process
/// lifetime, not just steady state after the WASM pool is built. The
/// returned `HostDataStatsDump` must be held until process shutdown (its
/// `Drop` impl writes `hostdata-profiling.json`).
pub(super) fn start() -> HostDataStatsDump {
    let stats = Arc::clone(HOST_DATA_STATS.get_or_init(|| Arc::new(HostDataStats::new())));
    let (sampler, sampler_start, sample_interval_ms, start_unix_ms) =
        spawn_memory_sampler(Arc::clone(&stats));
    HostDataStatsDump {
        stats,
        output_dir: std::env::var_os("MEMORY_PROFILE_OUTPUT_DIR").map(PathBuf::from),
        sampler,
        sampler_start,
        sample_interval_ms,
        start_unix_ms,
    }
}

/// Returns the shared `HostDataStats` instance used for KV-store byte
/// tracking, lazily creating it (without a sampler) if `start()` hasn't run
/// yet — a defensive fallback; in practice `start()` always runs first, from
/// `main()`, before any WASM pool is built.
pub(super) fn stats() -> Arc<HostDataStats> {
    Arc::clone(HOST_DATA_STATS.get_or_init(|| Arc::new(HostDataStats::new())))
}

/// Dumps the HostData stats as `hostdata-profiling.json` on Drop (process
/// shutdown). Independent from the `wasm-profiling` guest-profile dump.
pub struct HostDataStatsDump {
    pub(super) stats: Arc<HostDataStats>,
    pub(super) output_dir: Option<PathBuf>,
    pub(super) sampler: tokio::task::AbortHandle,
    pub(super) sampler_start: Instant,
    pub(super) sample_interval_ms: u64,
    pub(super) start_unix_ms: u64,
}

impl Drop for HostDataStatsDump {
    fn drop(&mut self) {
        self.sampler.abort();
        let Some(ref dir) = self.output_dir else {
            return;
        };
        let timeline: Vec<_> = self
            .stats
            .timeline
            .lock()
            .unwrap()
            .iter()
            .map(|(ts, bytes)| serde_json::json!({"timestamp_ms": ts, "allocated_bytes": bytes}))
            .collect();
        let pool_init_completed_offset_ms: Option<u64> = POOL_INIT_COMPLETED
            .get()
            .map(|t| t.duration_since(self.sampler_start).as_millis() as u64);

        let path = dir.join("hostdata-profiling.json");
        let body = serde_json::json!({
            "current_bytes": self.stats.current_bytes.load(Ordering::Relaxed),
            "peak_bytes": self.stats.peak_bytes.load(Ordering::Relaxed),
            "peak_allocated_bytes": self.stats.peak_allocated_bytes.load(Ordering::Relaxed),
            "inserts": self.stats.inserts.load(Ordering::Relaxed),
            "deletes": self.stats.deletes.load(Ordering::Relaxed),
            "vm_hwm_bytes": read_vm_hwm(),
            "sample_interval_ms": self.sample_interval_ms,
            "start_unix_ms": self.start_unix_ms,
            "pool_init_completed_offset_ms": pool_init_completed_offset_ms,
            "timeline": timeline,
        });
        match std::fs::write(&path, body.to_string()) {
            Ok(()) => log::info!("HostData profiling stats written: {}", path.display()),
            Err(e) => log::error!(
                "Cannot write HostData profiling stats {}: {e}",
                path.display()
            ),
        }
    }
}
