pub mod wasm;

use async_trait::async_trait;

/// A scored backend candidate returned by an affinity plugin.
///
/// `cost` is added to the backend's active-load counter for the full lifetime
/// of the response, then automatically subtracted when the response ends.
pub struct InstanceScore {
    pub instance_id: u32,
    pub score: f64,
    pub cost: u64,
}

/// Cumulative timing of plugin calls. Counters and total nanoseconds; the
/// caller computes the average as `total_ns / count`. Returns zeros for
/// strategies that do not track timing.
#[derive(Default, Clone, Copy)]
pub struct PluginTiming {
    pub score_total_ns: u64,
    pub score_count: u64,
    pub event_total_ns: u64,
    pub event_count: u64,
}

/// Pluggable cache-affinity strategy.
#[async_trait]
pub trait AffinityStrategy: Send + Sync {
    /// Rank each backend for the incoming request.
    ///
    /// `instance_loads` is a slice of `(instance_id, active_cost)` pairs
    /// representing the current accumulated cost on each backend.
    /// Higher score = more preferred. The selected backend's `cost` is
    /// tracked while the response is in-flight.
    async fn score_instances(
        &self,
        headers: &[(String, String)],
        body: &[u8],
        instance_loads: &[(u32, u64)],
    ) -> Vec<InstanceScore>;

    /// Called when a raw event arrives from a backend transport.
    async fn on_backend_event(&self, instance_id: u32, payload: &[u8]);

    /// Cumulative time spent inside the plugin's `score_instances` and
    /// `on_backend_event` entry points. Default: no tracking.
    fn timing_snapshot(&self) -> PluginTiming {
        PluginTiming::default()
    }
}

/// Fallback strategy when no affinity plugin is configured: assigns score 1.0 and cost 1 to every backend,
/// giving uniform routing with request-count-based load tracking.
pub struct NoopAffinityStrategy;

#[async_trait]
impl AffinityStrategy for NoopAffinityStrategy {
    async fn score_instances(
        &self,
        _headers: &[(String, String)],
        _body: &[u8],
        instance_loads: &[(u32, u64)],
    ) -> Vec<InstanceScore> {
        instance_loads
            .iter()
            .map(|(id, _)| InstanceScore {
                instance_id: *id,
                score: 1.0,
                cost: 1,
            })
            .collect()
    }

    async fn on_backend_event(&self, _instance_id: u32, _payload: &[u8]) {}
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn noop_scores_all_backends_with_uniform_cost() {
        let strategy = NoopAffinityStrategy;
        let loads = vec![(0u32, 0u64), (1u32, 100u64), (2u32, 50u64)];
        let scores = strategy.score_instances(&[], b"", &loads).await;

        assert_eq!(scores.len(), 3);
        for (s, (id, _)) in scores.iter().zip(loads.iter()) {
            assert_eq!(s.instance_id, *id);
            assert_eq!(s.score, 1.0);
            assert_eq!(s.cost, 1);
        }
    }

    #[tokio::test]
    async fn noop_empty_backends_returns_empty() {
        let strategy = NoopAffinityStrategy;
        let scores = strategy.score_instances(&[], b"", &[]).await;
        assert!(scores.is_empty());
    }

    #[tokio::test]
    async fn noop_on_backend_event_does_not_panic() {
        let strategy = NoopAffinityStrategy;
        strategy.on_backend_event(42, b"some payload").await;
    }
}
