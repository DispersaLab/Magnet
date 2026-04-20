use log::{error, info, warn};
use std::sync::Arc;
use std::time::Duration;
use tokio::time::Instant;

use crate::{
    api::models::push::{PushBatch, PushRequest},
    routing::instance::Instance,
};

pub async fn run_executor(instance: Arc<Instance>, batch_timeout: Duration) {
    let id = instance.id;
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(300))
        .build()
        .expect("failed to build reqwest client");

    let handles = instance
        .handles
        .as_ref()
        .expect("run_executor called on instance without PushPull handles");

    let notify_enqueued = handles.notify_enqueued.clone();
    let notify_ready = handles.notify_ready.clone();
    let push_batch_size = instance.push_batch_size;

    info!(
        "Executor {}: started (timeout={}ms, push_batch={})",
        id,
        batch_timeout.as_millis(),
        push_batch_size,
    );

    loop {
        // Wait for at least one item.
        notify_enqueued.notified().await;

        let deadline = Instant::now() + batch_timeout;
        let mut batch = Vec::with_capacity(push_batch_size);

        loop {
            let drained = instance.pull_batch(push_batch_size - batch.len());
            batch.extend(drained);

            if batch.len() >= push_batch_size || Instant::now() >= deadline {
                break;
            }

            tokio::select! {
                _ = notify_enqueued.notified() => {}
                _ = tokio::time::sleep_until(deadline) => break,
            }
        }

        if batch.is_empty() {
            continue;
        }

        info!("Executor {}: pushing batch of {} requests", id, batch.len());

        let push_body = PushBatch {
            instance_id: id,
            requests: batch
                .into_iter()
                .map(|r| PushRequest {
                    request_id: r.request_id,
                    payload: r.payload,
                    kv_score: r.kv_score,
                    total_input_tokens: r.total_input_tokens,
                })
                .collect(),
        };

        let url = format!("{}/push", instance.server_addr);

        match client.post(&url).json(&push_body).send().await {
            Ok(resp) if resp.status().is_success() => {
                info!("Executor {}: batch accepted by Usagi", id);
            }
            Ok(resp) => {
                warn!("Executor {}: Usagi returned {}", id, resp.status());
                continue;
            }
            Err(e) => {
                error!("Executor {}: push failed: {}", id, e);
                continue;
            }
        }

        notify_ready.notified().await;
        info!("Executor {}: Usagi ready, starting next cycle", id);
    }
}
