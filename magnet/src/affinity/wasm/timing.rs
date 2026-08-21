use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

use crate::affinity::PluginTiming;

/// Monotonic stopwatch bound to the two atomic counters it will update.
pub(super) struct Stopwatch<'a> {
    start: Instant,
    total_ns: &'a AtomicU64,
    count: &'a AtomicU64,
}

impl<'a> Stopwatch<'a> {
    fn start(total_ns: &'a AtomicU64, count: &'a AtomicU64) -> Self {
        Self {
            start: Instant::now(),
            total_ns,
            count,
        }
    }

    pub(super) fn end(self) {
        let elapsed = self.start.elapsed().as_nanos() as u64;
        self.total_ns.fetch_add(elapsed, Ordering::Relaxed);
        self.count.fetch_add(1, Ordering::Relaxed);
    }
}

pub(super) struct PluginStats {
    score_total_ns: AtomicU64,
    score_count: AtomicU64,
    event_total_ns: AtomicU64,
    event_count: AtomicU64,
}

impl PluginStats {
    pub(super) fn new() -> Self {
        Self {
            score_total_ns: AtomicU64::new(0),
            score_count: AtomicU64::new(0),
            event_total_ns: AtomicU64::new(0),
            event_count: AtomicU64::new(0),
        }
    }

    pub(super) fn start_score(&self) -> Stopwatch<'_> {
        Stopwatch::start(&self.score_total_ns, &self.score_count)
    }

    pub(super) fn start_event(&self) -> Stopwatch<'_> {
        Stopwatch::start(&self.event_total_ns, &self.event_count)
    }

    pub(super) fn snapshot(&self) -> PluginTiming {
        PluginTiming {
            score_total_ns: self.score_total_ns.load(Ordering::Relaxed),
            score_count: self.score_count.load(Ordering::Relaxed),
            event_total_ns: self.event_total_ns.load(Ordering::Relaxed),
            event_count: self.event_count.load(Ordering::Relaxed),
        }
    }
}
