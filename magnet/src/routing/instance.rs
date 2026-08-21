use std::collections::VecDeque;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use tokio::sync::{Mutex, Notify};

static NEXT_ID: AtomicU32 = AtomicU32::new(0);

/// A request that has been accepted and is waiting to be dispatched to a backend.
///
/// The payload is kept as a raw, already-validated JSON fragment so it can be
/// forwarded to backends verbatim without re-parsing or re-serializing the body.
pub struct QueuedRequest {
    pub request_id: String,
    pub payload: Box<serde_json::value::RawValue>,
}

/// Borrowed, serializable view of a queued request used to build push/pull
/// response bodies without rebuilding a `serde_json::Value` tree.
#[derive(serde::Serialize)]
pub struct RequestRef<'a> {
    pub request_id: &'a str,
    pub payload: &'a serde_json::value::RawValue,
}

impl QueuedRequest {
    pub fn as_wire(&self) -> RequestRef<'_> {
        RequestRef {
            request_id: &self.request_id,
            payload: &self.payload,
        }
    }
}

/// Per-backend state: queue, batch parameters, inter-task notification handles,
/// and the accumulated active cost of all in-flight requests.
pub struct BackendState {
    pub id: usize,
    pub addr: String,
    pub name: Option<String>,
    /// Forwarding path for Direct mode (e.g. `/process`). Set from `BackendConfig::endpoint`.
    pub endpoint: Option<String>,
    /// Push path for PushPull mode. Defaults to `/push`.
    pub push_endpoint: String,
    /// Health check path for GET /health probing. Defaults to `/health`.
    /// For vLLM/Usagi backends use `/v1/health`.
    pub health_endpoint: String,
    pub queue: Mutex<VecDeque<QueuedRequest>>,
    pub notify_enqueued: Arc<Notify>,
    pub notify_ready: Arc<Notify>,
    pub push_batch_size: usize,
    pub pull_batch_size: usize,
    /// Sum of the plugin-defined costs of all in-flight requests on this backend.
    /// Incremented when a request is dispatched; decremented via LoadCostGuard
    /// when the response stream ends.
    active_cost: AtomicU64,
    /// Total requests successfully completed by this backend.
    requests_completed: AtomicU64,
}

#[hotpath::measure_all]
impl BackendState {
    pub fn new(
        addr: String,
        name: Option<String>,
        endpoint: Option<String>,
        push_endpoint: Option<String>,
        health_endpoint: Option<String>,
        push_batch_size: usize,
        pull_batch_size: usize,
    ) -> Arc<Self> {
        let id = NEXT_ID.fetch_add(1, Ordering::Relaxed) as usize;
        Arc::new(Self {
            id,
            addr,
            name,
            endpoint,
            push_endpoint: push_endpoint.unwrap_or_else(|| "/push".to_string()),
            health_endpoint: health_endpoint.unwrap_or_else(|| "/health".to_string()),
            queue: Mutex::new(VecDeque::new()),
            notify_enqueued: Arc::new(Notify::new()),
            notify_ready: Arc::new(Notify::new()),
            push_batch_size,
            pull_batch_size,
            active_cost: AtomicU64::new(0),
            requests_completed: AtomicU64::new(0),
        })
    }

    pub fn active_cost(&self) -> u64 {
        self.active_cost.load(Ordering::Relaxed)
    }

    pub fn add_cost(&self, cost: u64) {
        self.active_cost.fetch_add(cost, Ordering::Relaxed);
    }

    pub fn sub_cost(&self, cost: u64) {
        self.active_cost.fetch_sub(cost, Ordering::Relaxed);
    }

    pub fn inc_requests_completed(&self) {
        self.requests_completed.fetch_add(1, Ordering::Relaxed);
    }

    pub fn requests_completed(&self) -> u64 {
        self.requests_completed.load(Ordering::Relaxed)
    }

    pub async fn enqueue(&self, req: QueuedRequest) {
        self.queue.lock().await.push_back(req);
        self.notify_enqueued.notify_one();
    }

    pub async fn pull_batch(&self, max: usize) -> Vec<QueuedRequest> {
        let mut q = self.queue.lock().await;
        let n = max.min(q.len());
        q.drain(..n).collect()
    }

    /// Re-insert a batch at the front of the queue, preserving original FIFO order.
    /// Used by the executor to recover requests when a push to the backend fails.
    pub async fn prepend_batch(&self, items: Vec<QueuedRequest>) {
        if items.is_empty() {
            return;
        }
        let mut q = self.queue.lock().await;
        for item in items.into_iter().rev() {
            q.push_front(item);
        }
        self.notify_enqueued.notify_one();
    }

    pub fn signal_ready(&self) {
        self.notify_ready.notify_one();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_backend() -> Arc<BackendState> {
        BackendState::new(
            "http://localhost:9000".to_string(),
            None,
            Some("/process".to_string()),
            None,
            None,
            4,
            2,
        )
    }

    fn req(id: &str) -> QueuedRequest {
        QueuedRequest {
            request_id: id.to_string(),
            payload: serde_json::value::RawValue::from_string("null".to_string()).unwrap(),
        }
    }

    #[tokio::test]
    async fn enqueue_pull_fifo_order() {
        let b = make_backend();
        b.enqueue(req("a")).await;
        b.enqueue(req("b")).await;
        b.enqueue(req("c")).await;
        let batch = b.pull_batch(3).await;
        let ids: Vec<_> = batch.iter().map(|r| r.request_id.as_str()).collect();
        assert_eq!(ids, ["a", "b", "c"]);
    }

    #[tokio::test]
    async fn pull_batch_respects_max() {
        let b = make_backend();
        for id in ["x", "y", "z"] {
            b.enqueue(req(id)).await;
        }
        let batch = b.pull_batch(2).await;
        assert_eq!(batch.len(), 2);
        assert_eq!(batch[0].request_id, "x");
        assert_eq!(batch[1].request_id, "y");
    }

    #[tokio::test]
    async fn prepend_batch_restores_fifo_order() {
        let b = make_backend();
        b.enqueue(req("c")).await;
        b.enqueue(req("d")).await;

        // Simulate: "a" and "b" were pulled and the push failed
        let failed = vec![req("a"), req("b")];
        b.prepend_batch(failed).await;

        let batch = b.pull_batch(4).await;
        let ids: Vec<_> = batch.iter().map(|r| r.request_id.as_str()).collect();
        assert_eq!(ids, ["a", "b", "c", "d"]);
    }

    #[tokio::test]
    async fn prepend_empty_batch_is_noop() {
        let b = make_backend();
        b.enqueue(req("only")).await;
        b.prepend_batch(vec![]).await;
        let batch = b.pull_batch(10).await;
        assert_eq!(batch.len(), 1);
        assert_eq!(batch[0].request_id, "only");
    }

    #[test]
    fn active_cost_add_sub() {
        let b = make_backend();
        assert_eq!(b.active_cost(), 0);
        b.add_cost(5);
        b.add_cost(3);
        assert_eq!(b.active_cost(), 8);
        b.sub_cost(3);
        assert_eq!(b.active_cost(), 5);
    }
}
