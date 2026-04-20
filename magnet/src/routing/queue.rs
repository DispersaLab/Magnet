use actix_web::web::Bytes;
use std::collections::VecDeque;
use tokio::sync::{mpsc, oneshot};

pub type RequestId = String;

pub struct QueuedRequest {
    pub request_id: RequestId,
    pub payload: serde_json::Value,
    /// Consecutive KV-cache blocks matched at routing time for the selected instance.
    pub kv_score: usize,
    /// Total number of input tokens in the request prompt.
    pub total_input_tokens: usize,
}

pub type ResponseReceiver = mpsc::Receiver<Result<Bytes, Box<dyn std::error::Error + Send + Sync>>>;

/// Oneshot sender used to deliver a `ResponseReceiver` to a waiting client handler.
pub type ResponseSender = oneshot::Sender<ResponseReceiver>;

pub struct InstanceQueue {
    queue: VecDeque<QueuedRequest>,
}

impl InstanceQueue {
    pub fn new() -> Self {
        Self {
            queue: VecDeque::new(),
        }
    }

    pub fn push(&mut self, request: QueuedRequest) {
        self.queue.push_back(request);
    }

    pub fn pull(&mut self) -> Option<QueuedRequest> {
        self.queue.pop_front()
    }

    pub fn pull_batch(&mut self, max: usize) -> Vec<QueuedRequest> {
        let n = max.min(self.queue.len());
        self.queue.drain(..n).collect()
    }

    pub fn is_empty(&self) -> bool {
        self.queue.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn make_req(id: &str) -> QueuedRequest {
        QueuedRequest {
            request_id: id.to_string(),
            payload: json!({"id": id}),
            kv_score: 0,
            total_input_tokens: 0,
        }
    }

    #[test]
    fn instance_queue_fifo_order() {
        let mut q = InstanceQueue::new();
        q.push(make_req("a"));
        q.push(make_req("b"));
        q.push(make_req("c"));

        assert_eq!(q.pull().unwrap().request_id, "a");
        assert_eq!(q.pull().unwrap().request_id, "b");
        assert_eq!(q.pull().unwrap().request_id, "c");
        assert!(q.pull().is_none());
    }

    #[test]
    fn instance_queue_is_empty() {
        let mut q = InstanceQueue::new();
        assert!(q.is_empty());
        q.push(make_req("x"));
        assert!(!q.is_empty());
        q.pull();
        assert!(q.is_empty());
    }

    #[test]
    fn instance_queue_pull_batch_respects_max() {
        let mut q = InstanceQueue::new();
        for i in 0..5 {
            q.push(make_req(&i.to_string()));
        }

        let batch = q.pull_batch(3);
        assert_eq!(batch.len(), 3);
        assert_eq!(batch[0].request_id, "0");
        assert_eq!(batch[2].request_id, "2");
        // remaining 2 items still in queue
        assert_eq!(q.pull_batch(10).len(), 2);
        assert!(q.is_empty());
    }

    #[test]
    fn instance_queue_pull_batch_larger_than_queue() {
        let mut q = InstanceQueue::new();
        q.push(make_req("a"));
        q.push(make_req("b"));

        let batch = q.pull_batch(100);
        assert_eq!(batch.len(), 2);
        assert!(q.is_empty());
    }
}
