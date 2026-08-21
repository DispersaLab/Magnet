use std::sync::Arc;
use std::time::{Duration, Instant};

use actix_web::web;
use log::{info, warn};

use crate::routing::instance::{BackendState, RequestRef};
use crate::routing::state::AppState;
use crate::utils::http::get_or_create_client;

const PUSH_RETRY_DELAY: Duration = Duration::from_millis(500);

// Borrow the queued requests directly; RawValue payloads are emitted
// verbatim, so no JSON tree is rebuilt and no payload is re-parsed.
#[derive(serde::Serialize)]
struct PushBatch<'a> {
    instance_id: usize,
    requests: Vec<RequestRef<'a>>,
}

#[hotpath::measure]
pub fn spawn_executors(state: &web::Data<AppState>, batch_timeout: Duration) {
    for backend in &state.backends {
        let backend = backend.clone();
        let state = state.clone();
        actix_web::rt::spawn(run_executor(backend, state, batch_timeout));
    }
}

#[hotpath::measure]
async fn run_executor(
    backend: Arc<BackendState>,
    state: web::Data<AppState>,
    batch_timeout: Duration,
) {
    let push_url = format!("{}{}", backend.addr, backend.push_endpoint);
    let client = get_or_create_client();

    loop {
        // Only sleep on an empty queue: notify_one collapses N enqueues into one permit,
        // so a backlog larger than a batch would be stranded here.
        if backend.queue.lock().await.is_empty() {
            backend.notify_enqueued.notified().await;
        }

        let deadline = Instant::now() + batch_timeout;
        let mut batch = vec![];

        loop {
            let want = backend.push_batch_size.saturating_sub(batch.len());
            batch.extend(backend.pull_batch(want).await);

            if batch.len() >= backend.push_batch_size || Instant::now() >= deadline {
                break;
            }

            tokio::select! {
                _ = backend.notify_enqueued.notified() => {}
                _ = tokio::time::sleep_until(deadline.into()) => break,
            }
        }

        if batch.is_empty() {
            continue;
        }

        let body = PushBatch {
            instance_id: backend.id,
            requests: batch.iter().map(|r| r.as_wire()).collect(),
        };

        info!(
            "Executor {}: pushing {} request(s) to {}",
            backend.id,
            batch.len(),
            push_url
        );

        // FIXME: Here we wait a response from the backend. In certain cases, i.e. AWS Lambda,
        // the answer is tied to the lifetime of the function. Hence, it can takes a long time
        // and hit the timeout of the HTTP client. 
        match client.post(&push_url).send_json(&body).await {
            Ok(mut resp) if resp.status().is_success() => {
                let _ = resp.body().await; // drain body so the connection returns to the pool
                info!("Executor {}: batch accepted", backend.id);
            }
            Ok(resp) => {
                warn!(
                    "Executor {}: backend returned {}, re-enqueueing {} request(s)",
                    backend.id,
                    resp.status(),
                    batch.len()
                );
                backend.prepend_batch(batch).await;
                tokio::time::sleep(PUSH_RETRY_DELAY).await;
                continue;
            }
            Err(e) => {
                warn!(
                    "Executor {}: push failed ({}), re-enqueueing {} request(s)",
                    backend.id,
                    e,
                    batch.len()
                );
                backend.prepend_batch(batch).await;
                tokio::time::sleep(PUSH_RETRY_DELAY).await;
                continue;
            }
        }

        // Wait for the backend to signal it has finished processing the batch.
        let _ = &state; // keep state alive
        backend.notify_ready.notified().await;

        info!(
            "Executor {}: backend ready, starting next cycle",
            backend.id
        );
    }
}
