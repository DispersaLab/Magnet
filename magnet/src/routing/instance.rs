use std::sync::{
    Arc, Mutex,
    atomic::{AtomicUsize, Ordering},
};
use tokio::sync::Notify;

use crate::routing::queue::{InstanceQueue, QueuedRequest};

pub struct InstanceHandles {
    pub notify_enqueued: Arc<Notify>,
    pub notify_ready: Arc<Notify>,
}

pub struct Instance {
    pub id: usize,
    pub server_addr: String,
    pub active_tokens: AtomicUsize,
    /// Request queue — Some only in PushPull dispatch mode.
    pub queue: Option<Mutex<InstanceQueue>>,
    /// Notification handles — Some only in PushPull dispatch mode.
    pub handles: Option<InstanceHandles>,
    pub push_batch_size: usize,
    pub pull_batch_size: usize,
}

impl Instance {
    /// Create an instance for DirectForwarding mode (no queue).
    pub fn new_direct(id: usize, server_addr: String) -> Self {
        Self {
            id,
            server_addr,
            active_tokens: AtomicUsize::new(0),
            queue: None,
            handles: None,
            push_batch_size: 0,
            pull_batch_size: 0,
        }
    }

    /// Create an instance for PushPull mode (with queue and notification handles).
    pub fn new_pushpull(
        id: usize,
        server_addr: String,
        push_batch_size: usize,
        pull_batch_size: usize,
    ) -> Self {
        let notify_enqueued = Arc::new(Notify::new());
        let notify_ready = Arc::new(Notify::new());
        Self {
            id,
            server_addr,
            active_tokens: AtomicUsize::new(0),
            queue: Some(Mutex::new(InstanceQueue::new())),
            handles: Some(InstanceHandles {
                notify_enqueued,
                notify_ready,
            }),
            push_batch_size,
            pull_batch_size,
        }
    }

    pub fn active_token_count(&self) -> usize {
        self.active_tokens.load(Ordering::Relaxed)
    }

    /// Enqueue a request and notify the executor.
    pub fn enqueue_request(&self, request: QueuedRequest) {
        if let (Some(q), Some(h)) = (&self.queue, &self.handles) {
            q.lock().unwrap().push(request);
            h.notify_enqueued.notify_one();
        }
    }

    /// Pull up to `max` requests from the queue.
    pub fn pull_batch(&self, max: usize) -> Vec<QueuedRequest> {
        if let Some(q) = &self.queue {
            q.lock().unwrap().pull_batch(max)
        } else {
            vec![]
        }
    }

    /// Pull a single request from the queue.
    pub fn pull_one(&self) -> Option<QueuedRequest> {
        if let Some(q) = &self.queue {
            q.lock().unwrap().pull()
        } else {
            None
        }
    }

    pub fn is_queue_empty(&self) -> bool {
        self.queue
            .as_ref()
            .map(|q| q.lock().unwrap().is_empty())
            .unwrap_or(true)
    }

    /// Signal the executor that Usagi is ready for the next batch.
    pub fn signal_ready(&self) {
        if let Some(h) = &self.handles {
            h.notify_ready.notify_one();
        }
    }

    /// Suspend until at least one request is enqueued.
    pub async fn wait_for_enqueued(&self) {
        if let Some(h) = &self.handles {
            h.notify_enqueued.notified().await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn make_instance() -> Instance {
        Instance::new_pushpull(0, "http://localhost:8000".to_string(), 16, 1)
    }

    fn make_req(id: &str) -> QueuedRequest {
        QueuedRequest {
            request_id: id.to_string(),
            payload: json!({"id": id}),
            kv_score: 0,
            total_input_tokens: 0,
        }
    }

    #[test]
    fn enqueue_and_pull_roundtrip() {
        let inst = make_instance();
        inst.enqueue_request(make_req("req-1"));
        let pulled = inst.pull_one().unwrap();
        assert_eq!(pulled.request_id, "req-1");
        assert!(inst.pull_one().is_none());
        assert!(inst.is_queue_empty());
    }

    #[test]
    fn direct_mode_has_no_queue() {
        let inst = Instance::new_direct(0, "http://localhost:8000".to_string());
        assert_eq!(inst.pull_batch(10).len(), 0);
        assert!(inst.pull_one().is_none());
        assert!(inst.is_queue_empty());
    }

    #[test]
    fn pull_batch_fifo_and_max() {
        let inst = make_instance();
        for i in 0..4u32 {
            inst.enqueue_request(make_req(&i.to_string()));
        }
        let batch = inst.pull_batch(2);
        assert_eq!(batch.len(), 2);
        assert_eq!(batch[0].request_id, "0");
        assert_eq!(batch[1].request_id, "1");
        // 2 remain
        let rest = inst.pull_batch(10);
        assert_eq!(rest.len(), 2);
        assert!(inst.is_queue_empty());
    }

    #[tokio::test]
    async fn start_response_delivers_channel() {
        use actix_web::web::Bytes;
        use dashmap::DashMap;
        use tokio::sync::{mpsc, oneshot};

        // Mirror State::enqueue / State::start_response logic at unit level.
        type ByteResult = Result<Bytes, Box<dyn std::error::Error + Send + Sync>>;
        let pending: DashMap<String, oneshot::Sender<mpsc::Receiver<ByteResult>>> = DashMap::new();

        let req_id = "req-abc".to_string();
        let (tx, rx) = oneshot::channel();
        pending.insert(req_id.clone(), tx);

        // start_response logic
        let (_, client_tx) = pending.remove(&req_id).unwrap();
        let (byte_tx, byte_rx) = mpsc::channel(64);
        let _ = client_tx.send(byte_rx);

        // Client side: receive the byte channel
        let mut byte_rx = rx.await.unwrap();
        byte_tx.send(Ok(Bytes::from("hello"))).await.unwrap();
        let received = byte_rx.recv().await.unwrap().unwrap();
        assert_eq!(received, Bytes::from("hello"));
    }
}
