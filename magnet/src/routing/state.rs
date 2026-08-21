use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use bytes::Bytes;
use dashmap::DashMap;
use log::info;
use tokio::sync::{mpsc, oneshot};
use tokio_stream::Stream;

use crate::affinity::AffinityStrategy;
use crate::routing::instance::{BackendState, QueuedRequest};
use crate::utils::config::{BackendConfig, Config, DispatchMode, ScalingConfig};
use crate::utils::stats::Stats;

/// RAII guard that holds the active cost for a single in-flight request.
///
/// Created by `AppState::track_load`; automatically subtracts the cost from
/// the backend's `active_cost` counter when dropped — i.e. when the response
/// stream ends or is aborted by the client.
pub struct LoadCostGuard {
    backend: Arc<BackendState>,
    cost: u64,
}

impl Drop for LoadCostGuard {
    fn drop(&mut self) {
        self.backend.sub_cost(self.cost);
    }
}

/// RAII guard that records the full end-to-end stream latency when dropped.
pub struct LatencyGuard {
    pub t0: Instant,
    pub stats: Arc<Stats>,
}

impl Drop for LatencyGuard {
    fn drop(&mut self) {
        self.stats
            .add_stream_latency(self.t0.elapsed().as_nanos() as u64);
    }
}

/// A stream that carries a `LoadCostGuard` and a `LatencyGuard`.
///
/// Both guards are dropped when the stream is exhausted or when this struct
/// is dropped, whichever happens first.
pub struct GuardedStream<S> {
    inner: Pin<Box<S>>,
    _guard: LoadCostGuard,
    _latency: LatencyGuard,
}

impl<S> GuardedStream<S> {
    pub fn new(inner: S, guard: LoadCostGuard, latency: LatencyGuard) -> Self {
        Self {
            inner: Box::pin(inner),
            _guard: guard,
            _latency: latency,
        }
    }
}

impl<S: Stream> Stream for GuardedStream<S> {
    type Item = S::Item;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        self.inner.as_mut().poll_next(cx)
    }
}

/// Global application state: backend list, affinity strategy, pending PushPull responses, etc.
pub struct AppState {
    pub backends: Vec<Arc<BackendState>>,
    pub dispatch_mode: DispatchMode,
    pub pull_timeout: Duration,
    pub affinity: Arc<dyn AffinityStrategy>,
    pub stats: Arc<Stats>,
    /// Number of backends currently active for routing (scaling support).
    /// Backends [0..active_count] are active; backends [active_count..] are standby.
    active_count: AtomicUsize,
    scaling: ScalingConfig,

    /// Pending PushPull responses: request_id → sender that delivers the byte stream.
    pending: DashMap<
        String,
        oneshot::Sender<mpsc::Receiver<Result<Bytes, Box<dyn std::error::Error + Send + Sync>>>>,
    >,
}

#[hotpath::measure_all]
impl AppState {
    pub fn from_config(cfg: &Config, affinity: Arc<dyn AffinityStrategy>) -> Self {
        let backends: Vec<Arc<BackendState>> = cfg
            .backends
            .iter()
            .map(|b: &BackendConfig| {
                BackendState::new(
                    b.addr.clone(),
                    b.name.clone(),
                    b.endpoint.clone(),
                    b.push_endpoint.clone(),
                    b.health_endpoint.clone(),
                    cfg.push_batch_size,
                    cfg.pull_batch_size,
                )
            })
            .collect();

        let n_total = backends.len();
        let initial_active = cfg
            .scaling
            .initial_active
            .unwrap_or(n_total)
            .max(if n_total > 0 { 1 } else { 0 })
            .min(n_total);

        let stats = Arc::new(Stats::new());
        stats.set_active_instances(initial_active as u64);

        info!(
            "AppState initialized: {} total backends, {} initially active, scaling={}",
            n_total, initial_active, cfg.scaling.enabled
        );

        Self {
            backends,
            dispatch_mode: cfg.dispatch_mode.clone(),
            pull_timeout: Duration::from_millis(cfg.pull_timeout_ms),
            affinity,
            stats,
            active_count: AtomicUsize::new(initial_active),
            scaling: cfg.scaling.clone(),
            pending: DashMap::new(),
        }
    }

    /// Number of backends currently active for routing.
    pub fn n_active(&self) -> usize {
        self.active_count.load(Ordering::Relaxed)
    }

    /// Slice of currently active backends (indices 0..n_active).
    pub fn active_backends(&self) -> &[Arc<BackendState>] {
        let n = self.n_active();
        &self.backends[..n]
    }

    /// Evaluate load and adjust active_count if scaling is enabled.
    ///
    /// Scale-up: all active backends have active_cost >= scale_up_threshold
    ///           AND standby backends exist → activate the next backend.
    /// Scale-down: average active_cost across all active backends is below
    ///             scale_down_threshold * scale_up_threshold AND active > 1
    ///             → deactivate the last active backend (highest index).
    ///
    /// Called at the start of every routing decision.
    pub fn maybe_update_scaling(&self) {
        if !self.scaling.enabled || self.backends.is_empty() {
            return;
        }

        let n_active = self.n_active();
        let n_total = self.backends.len();
        let max_cost = self.scaling.scale_up_threshold;
        let threshold = self.scaling.scale_down_threshold;

        // Scale UP: all active backends saturated and standby capacity exists.
        if n_active < n_total {
            let all_saturated = self.backends[..n_active]
                .iter()
                .all(|b| b.active_cost() >= max_cost);
            if all_saturated {
                let new_n = (n_active + 1).min(n_total);
                self.active_count.store(new_n, Ordering::Relaxed);
                self.stats.set_active_instances(new_n as u64);
                info!(
                    "Scaling UP: {} -> {} active backends (all {} saturated >= {} cost, activating backend {})",
                    n_active,
                    new_n,
                    n_active,
                    max_cost,
                    new_n - 1
                );
                return;
            }
        }

        // Scale DOWN: average cost across active backends below threshold.
        if n_active > 1 {
            let avg_cost: f64 = self.backends[..n_active]
                .iter()
                .map(|b| b.active_cost() as f64)
                .sum::<f64>()
                / n_active as f64;
            let down_threshold = threshold * max_cost as f64;
            if avg_cost < down_threshold {
                let new_n = n_active - 1;
                self.active_count.store(new_n, Ordering::Relaxed);
                self.stats.set_active_instances(new_n as u64);
                info!(
                    "Scaling DOWN: {} -> {} active backends (avg cost {:.0} < threshold {:.0}, deactivating backend {})",
                    n_active,
                    new_n,
                    avg_cost,
                    down_threshold,
                    n_active - 1
                );
            }
        }
    }

    /// Select the best backend for an incoming request.
    ///
    /// Runs scaling check first, then scores active backends via the affinity strategy.
    /// Returns `(backend, cost)` where `cost` is the plugin-defined value;
    /// pass it immediately to `track_load` to start tracking.
    pub async fn select_backend(
        &self,
        headers: &[(String, String)],
        body: &[u8],
    ) -> Option<(&Arc<BackendState>, u64)> {
        self.maybe_update_scaling();

        let active = self.active_backends();
        if active.is_empty() {
            return None;
        }

        let loads: Vec<(u32, u64)> = active
            .iter()
            .map(|b| (b.id as u32, b.active_cost()))
            .collect();

        let scores = self.affinity.score_instances(headers, body, &loads).await;

        let best = scores
            .into_iter()
            .filter(|s| (s.instance_id as usize) < active.len())
            .max_by(|a, b| {
                a.score
                    .partial_cmp(&b.score)
                    .unwrap_or(std::cmp::Ordering::Equal)
            });

        let (idx, cost) = match best {
            Some(s) => (s.instance_id as usize, s.cost),
            None => {
                // Fallback: least loaded active backend.
                let idx = active
                    .iter()
                    .enumerate()
                    .min_by_key(|(_, b)| b.active_cost())
                    .map(|(i, _)| i)
                    .unwrap_or(0);
                (idx, 1)
            }
        };

        active.get(idx).map(|b| (b, cost))
    }

    /// Increment the backend's active cost and return a RAII guard.
    ///
    /// Keep the guard alive for the duration of the response stream; it
    /// decrements the cost automatically when dropped.
    pub fn track_load(&self, backend: Arc<BackendState>, cost: u64) -> LoadCostGuard {
        backend.add_cost(cost);
        LoadCostGuard { backend, cost }
    }

    /// Enqueue a request for PushPull dispatch.
    ///
    /// Returns a receiver that yields the byte stream produced by `start_response()`.
    pub async fn enqueue(
        &self,
        backend_id: usize,
        request_id: String,
        payload: Box<serde_json::value::RawValue>,
    ) -> oneshot::Receiver<mpsc::Receiver<Result<Bytes, Box<dyn std::error::Error + Send + Sync>>>>
    {
        let (tx, rx) = oneshot::channel();
        self.pending.insert(request_id.clone(), tx);

        if let Some(b) = self.backends.get(backend_id) {
            b.enqueue(QueuedRequest {
                request_id,
                payload,
            })
            .await;
        }

        rx
    }

    /// Called by `POST /complete/{request_id}`.
    pub fn start_response(
        &self,
        request_id: &str,
    ) -> Option<mpsc::Sender<Result<Bytes, Box<dyn std::error::Error + Send + Sync>>>> {
        let (_, tx) = self.pending.remove(request_id)?;
        let (byte_tx, byte_rx) = mpsc::channel(64);
        let _ = tx.send(byte_rx);
        Some(byte_tx)
    }

    /// Called by `POST /ready/{backend_id}`.
    pub fn signal_ready(&self, backend_id: usize) {
        if let Some(b) = self.backends.get(backend_id) {
            b.signal_ready();
        }
    }

    /// Called by `POST /pull/{backend_id}`.
    pub async fn pull_batch(&self, backend_id: usize, max: usize) -> Vec<QueuedRequest> {
        match self.backends.get(backend_id) {
            Some(b) => b.pull_batch(max).await,
            None => vec![],
        }
    }

    pub fn active_load(&self, backend_id: usize) -> u64 {
        self.backends
            .get(backend_id)
            .map(|b| b.active_cost())
            .unwrap_or(0)
    }

    /// Long-poll helper: wait until at least one request is enqueued for the given backend.
    pub async fn wait_for_request(&self, backend_id: usize) {
        if let Some(b) = self.backends.get(backend_id) {
            b.notify_enqueued.notified().await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::affinity::{InstanceScore, NoopAffinityStrategy};
    use crate::utils::config::{
        BackendConfig, Config, DispatchMode, EventTransportConfig, ScalingConfig,
    };
    use async_trait::async_trait;

    fn make_config(n: usize, mode: DispatchMode) -> Config {
        Config {
            listen_addr: "0.0.0.0".to_string(),
            listen_port: 8080,
            backends: (0..n)
                .map(|i| BackendConfig {
                    addr: format!("http://backend{i}"),
                    name: None,
                    endpoint: Some("/process".to_string()),
                    push_endpoint: None,
                    zmq_pub_addr: None,
                    zmq_replay_addr: None,
                    health_endpoint: None,
                })
                .collect(),
            plugin: None,
            dispatch_mode: mode,
            push_batch_size: 4,
            push_batch_timeout_ms: 100,
            pull_batch_size: 1,
            pull_timeout_ms: 5000,
            log_level: None,
            event_transport: EventTransportConfig::None,
            request_paths: vec!["/request".to_string()],
            passthrough_paths: vec![],
            scaling: ScalingConfig::default(),
            max_body_size: 64 * 1024 * 1024,
        }
    }

    fn make_state(n: usize) -> AppState {
        AppState::from_config(
            &make_config(n, DispatchMode::Direct),
            Arc::new(NoopAffinityStrategy),
        )
    }

    #[tokio::test]
    async fn select_backend_empty_returns_none() {
        let state = make_state(0);
        assert!(state.select_backend(&[], b"").await.is_none());
    }

    #[tokio::test]
    async fn select_backend_single_always_returns_it() {
        let state = make_state(1);
        let result = state.select_backend(&[], b"body").await;
        assert!(result.is_some());
    }

    #[tokio::test]
    async fn select_backend_picks_least_loaded_on_fallback() {
        struct EmptyAffinity;
        #[async_trait]
        impl AffinityStrategy for EmptyAffinity {
            async fn score_instances(
                &self,
                _: &[(String, String)],
                _: &[u8],
                _: &[(u32, u64)],
            ) -> Vec<InstanceScore> {
                vec![]
            }
            async fn on_backend_event(&self, _: u32, _: &[u8]) {}
        }

        let cfg = make_config(2, DispatchMode::Direct);
        let state = AppState::from_config(&cfg, Arc::new(EmptyAffinity));

        state.backends[0].add_cost(10);

        let (backend, _cost) = state.select_backend(&[], b"").await.unwrap();
        assert_eq!(backend.addr, "http://backend1");
    }

    #[test]
    fn load_cost_guard_decrements_on_drop() {
        let state = make_state(1);
        let b = state.backends[0].clone();
        assert_eq!(b.active_cost(), 0);

        {
            let _guard = state.track_load(b.clone(), 7);
            assert_eq!(b.active_cost(), 7);
        }
        assert_eq!(b.active_cost(), 0);
    }

    #[test]
    fn multiple_guards_accumulate_and_release() {
        let state = make_state(1);
        let b = state.backends[0].clone();

        let g1 = state.track_load(b.clone(), 3);
        let g2 = state.track_load(b.clone(), 5);
        assert_eq!(b.active_cost(), 8);

        drop(g1);
        assert_eq!(b.active_cost(), 5);
        drop(g2);
        assert_eq!(b.active_cost(), 0);
    }

    #[test]
    fn scaling_up_activates_next_backend() {
        let mut cfg = make_config(3, DispatchMode::Direct);
        cfg.scaling = ScalingConfig {
            enabled: true,
            scale_up_threshold: 100,
            scale_down_threshold: 0.2,
            initial_active: Some(1),
        };
        let state = AppState::from_config(&cfg, Arc::new(NoopAffinityStrategy));
        assert_eq!(state.n_active(), 1);

        state.backends[0].add_cost(100);
        state.maybe_update_scaling();

        assert_eq!(state.n_active(), 2);
    }

    #[test]
    fn scaling_down_removes_last_backend() {
        let mut cfg = make_config(3, DispatchMode::Direct);
        cfg.scaling = ScalingConfig {
            enabled: true,
            scale_up_threshold: 100,
            scale_down_threshold: 0.5,
            initial_active: Some(3),
        };
        let state = AppState::from_config(&cfg, Arc::new(NoopAffinityStrategy));
        assert_eq!(state.n_active(), 3);

        // All backends idle → avg cost = 0 < 0.5 * 100 = 50.
        state.maybe_update_scaling();
        assert_eq!(state.n_active(), 2);
    }

    #[test]
    fn scaling_disabled_does_not_change_count() {
        let mut cfg = make_config(3, DispatchMode::Direct);
        cfg.scaling = ScalingConfig {
            enabled: false,
            scale_up_threshold: 100,
            scale_down_threshold: 0.5,
            initial_active: Some(1),
        };
        let state = AppState::from_config(&cfg, Arc::new(NoopAffinityStrategy));
        state.backends[0].add_cost(1000);
        state.maybe_update_scaling();
        assert_eq!(state.n_active(), 1);
    }

    #[test]
    fn scaling_not_triggered_if_only_some_backends_saturated() {
        let mut cfg = make_config(3, DispatchMode::Direct);
        cfg.scaling = ScalingConfig {
            enabled: true,
            scale_up_threshold: 100,
            scale_down_threshold: 0.2,
            initial_active: Some(2),
        };
        let state = AppState::from_config(&cfg, Arc::new(NoopAffinityStrategy));
        // Only backend 0 saturated, backend 1 is not → should NOT scale up.
        state.backends[0].add_cost(100);
        state.maybe_update_scaling();
        assert_eq!(state.n_active(), 2);
    }
}
