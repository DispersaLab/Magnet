use std::sync::atomic::{AtomicU64, Ordering};

pub struct Stats {
    pub requests_ok: AtomicU64,
    pub requests_failed: AtomicU64,
    pub cache_hits: AtomicU64,
    pub cache_misses: AtomicU64,
    pub active_instances: AtomicU64,
    /// Time from after select_backend to when the backend starts /complete (first byte).
    pub ttfb_total_ns: AtomicU64,
    pub ttfb_count: AtomicU64,
    /// Time from the start of handle_request to when the full response stream ends.
    pub stream_total_ns: AtomicU64,
    pub stream_count: AtomicU64,
}

impl Stats {
    pub fn new() -> Self {
        Self {
            requests_ok: AtomicU64::new(0),
            requests_failed: AtomicU64::new(0),
            cache_hits: AtomicU64::new(0),
            cache_misses: AtomicU64::new(0),
            active_instances: AtomicU64::new(0),
            ttfb_total_ns: AtomicU64::new(0),
            ttfb_count: AtomicU64::new(0),
            stream_total_ns: AtomicU64::new(0),
            stream_count: AtomicU64::new(0),
        }
    }

    pub fn inc_request_ok(&self) {
        self.requests_ok.fetch_add(1, Ordering::Relaxed);
    }

    pub fn inc_request_failed(&self) {
        self.requests_failed.fetch_add(1, Ordering::Relaxed);
    }

    pub fn inc_cache_hit(&self) {
        self.cache_hits.fetch_add(1, Ordering::Relaxed);
    }

    pub fn inc_cache_miss(&self) {
        self.cache_misses.fetch_add(1, Ordering::Relaxed);
    }

    pub fn set_active_instances(&self, n: u64) {
        self.active_instances.store(n, Ordering::Relaxed);
    }

    pub fn add_ttfb(&self, ns: u64) {
        self.ttfb_total_ns.fetch_add(ns, Ordering::Relaxed);
        self.ttfb_count.fetch_add(1, Ordering::Relaxed);
    }

    pub fn add_stream_latency(&self, ns: u64) {
        self.stream_total_ns.fetch_add(ns, Ordering::Relaxed);
        self.stream_count.fetch_add(1, Ordering::Relaxed);
    }

    pub fn snapshot(&self) -> StatsSnapshot {
        StatsSnapshot {
            requests_ok: self.requests_ok.load(Ordering::Relaxed),
            requests_failed: self.requests_failed.load(Ordering::Relaxed),
            cache_hits: self.cache_hits.load(Ordering::Relaxed),
            cache_misses: self.cache_misses.load(Ordering::Relaxed),
            active_instances: self.active_instances.load(Ordering::Relaxed),
            ttfb_total_ns: self.ttfb_total_ns.load(Ordering::Relaxed),
            ttfb_count: self.ttfb_count.load(Ordering::Relaxed),
            stream_total_ns: self.stream_total_ns.load(Ordering::Relaxed),
            stream_count: self.stream_count.load(Ordering::Relaxed),
        }
    }
}

pub struct StatsSnapshot {
    pub requests_ok: u64,
    pub requests_failed: u64,
    pub cache_hits: u64,
    pub cache_misses: u64,
    pub active_instances: u64,
    pub ttfb_total_ns: u64,
    pub ttfb_count: u64,
    pub stream_total_ns: u64,
    pub stream_count: u64,
}
