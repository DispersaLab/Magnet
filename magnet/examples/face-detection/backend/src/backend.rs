use std::collections::VecDeque;
use std::sync::Arc;

use base64::Engine;
use base64::engine::general_purpose;
use bytes::Bytes;
use futures_util::stream::{FuturesUnordered, StreamExt};
use log::{error, info, warn};
use serde::Deserialize;
use serde_json::Value;

use crate::fd;

#[derive(Deserialize, Debug)]
pub struct PushRequest {
    pub request_id: String,
    pub payload: Value,
}

#[derive(Deserialize, Debug)]
pub struct PushBatch {
    pub instance_id: usize,
    pub requests: Vec<PushRequest>,
}

/// Shared backend configuration & HTTP client.
pub struct BackendState {
    pub scheduler_url: String,
    pub pull_enabled: bool,
    pub max_in_flight: usize,
    pub model_path: String,
    pub client: reqwest::Client,
}

impl BackendState {
    pub fn new(
        scheduler_url: String,
        pull_enabled: bool,
        max_in_flight: usize,
        model_path: String,
    ) -> Arc<Self> {
        Arc::new(Self {
            scheduler_url: scheduler_url.trim_end_matches('/').to_string(),
            pull_enabled,
            max_in_flight,
            model_path,
            client: reqwest::Client::builder()
                .build()
                .expect("failed to build HTTP client"),
        })
    }
}

/// Process a single request and stream the PNG result back to the scheduler
/// via POST /complete/{request_id}.
async fn process_and_complete(req: PushRequest, state: Arc<BackendState>) {
    let complete_url = format!("{}/api/complete/{}", state.scheduler_url, req.request_id);

    let image_bytes = match extract_image(&req.payload) {
        Ok(b) => b,
        Err(e) => {
            error!("request {}: bad payload: {}", req.request_id, e);
            let _ = state
                .client
                .post(&complete_url)
                .body(format!("error: {}", e))
                .send()
                .await;
            return;
        }
    };

    let model_path = state.model_path.clone();
    let request_id_for_log = req.request_id.clone();

    let result =
        tokio::task::spawn_blocking(move || fd::face_detector(&model_path, image_bytes)).await;

    let output: Vec<u8> = match result {
        Ok(Ok(png)) => {
            info!(
                "request {}: detection done ({} bytes)",
                request_id_for_log,
                png.len()
            );
            png
        }
        Ok(Err(e)) => {
            error!("request {}: detection failed: {}", request_id_for_log, e);
            format!("error: {}", e).into_bytes()
        }
        Err(e) => {
            error!("request {}: task panicked: {}", request_id_for_log, e);
            format!("error: task panicked: {}", e).into_bytes()
        }
    };

    if let Err(e) = state
        .client
        .post(&complete_url)
        .header("content-type", "application/octet-stream")
        .body(Bytes::from(output))
        .send()
        .await
    {
        warn!(
            "request {}: failed to POST /complete: {}",
            request_id_for_log, e
        );
    }
}

fn extract_image(payload: &Value) -> anyhow::Result<Vec<u8>> {
    let s = payload
        .get("image")
        .and_then(|v| v.as_str())
        .ok_or_else(|| anyhow::anyhow!("missing 'image' (base64) field in payload"))?;
    let decoded = general_purpose::STANDARD.decode(s.trim())?;
    Ok(decoded)
}

/// POST /pull/{instance_id} on the scheduler. Returns None on 204, Some(vec) otherwise.
async fn pull_batch(
    state: &Arc<BackendState>,
    instance_id: usize,
) -> anyhow::Result<Option<Vec<PushRequest>>> {
    let url = format!("{}/api/pull/{}", state.scheduler_url, instance_id);
    let resp = state.client.post(&url).send().await?;

    if resp.status().as_u16() == 204 {
        return Ok(None);
    }
    resp.error_for_status_ref()?;
    let reqs: Vec<PushRequest> = resp.json().await?;
    Ok(Some(reqs))
}

/// POST /ready/{instance_id} — signals the scheduler we can take another batch.
async fn signal_ready(state: &Arc<BackendState>, instance_id: usize) {
    let url = format!("{}/api/ready/{}", state.scheduler_url, instance_id);
    match state.client.post(&url).send().await {
        Ok(r) => {
            if !r.status().is_success() {
                warn!("ready: scheduler returned status {}", r.status());
            }
        }
        Err(e) => error!("ready: failed to POST /ready: {}", e),
    }
}

/// Run a full batch lifecycle.
///
/// If `pull_enabled`, keeps draining the scheduler's per-instance queue (respecting
/// `max_in_flight`) until POST /pull returns 204 *and* all tasks finished. Then
/// posts /ready.
pub async fn run_batch(initial: PushBatch, state: Arc<BackendState>) {
    info!(
        "batch: received {} request(s) for instance {}",
        initial.requests.len(),
        initial.instance_id
    );

    let instance_id = initial.instance_id;
    let max_in_flight = state.max_in_flight;
    let pull_enabled = state.pull_enabled;

    let mut pending: VecDeque<PushRequest> = VecDeque::from(initial.requests);
    let mut in_flight: FuturesUnordered<tokio::task::JoinHandle<()>> = FuturesUnordered::new();

    if pull_enabled {
        let mut pull_task: Option<
            tokio::task::JoinHandle<anyhow::Result<Option<Vec<PushRequest>>>>,
        > = None;

        loop {
            // 1. Spawn from pending up to max_in_flight
            while !pending.is_empty() && (max_in_flight == 0 || in_flight.len() < max_in_flight) {
                let req = pending.pop_front().unwrap();
                let s = state.clone();
                in_flight.push(tokio::spawn(process_and_complete(req, s)));
            }

            // 2. Start a pull if we have capacity and no pull currently running
            if pull_task.is_none() && (max_in_flight == 0 || in_flight.len() < max_in_flight) {
                let s = state.clone();
                pull_task = Some(tokio::spawn(
                    async move { pull_batch(&s, instance_id).await },
                ));
            }

            // Nothing to wait on → batch finished
            if in_flight.is_empty() && pull_task.is_none() && pending.is_empty() {
                break;
            }

            // 3. Race in-flight vs pull
            tokio::select! {
                finished = in_flight.next(), if !in_flight.is_empty() => {
                    if let Some(Err(e)) = finished {
                        warn!("in-flight task joined with error: {}", e);
                    }
                }
                pull_res = async { pull_task.as_mut().unwrap().await }, if pull_task.is_some() => {
                    pull_task = None;
                    match pull_res {
                        Ok(Ok(Some(reqs))) => {
                            info!("pull: got {} request(s)", reqs.len());
                            pending.extend(reqs);
                        }
                        Ok(Ok(None)) => {
                            // 204: queue empty.
                            if in_flight.is_empty() && pending.is_empty() {
                                break;
                            }
                        }
                        Ok(Err(e)) => {
                            warn!("pull: HTTP error: {}", e);
                            if in_flight.is_empty() && pending.is_empty() {
                                break;
                            }
                        }
                        Err(e) => {
                            error!("pull: task panicked: {}", e);
                        }
                    }
                }
            }
        }
    } else {
        // Push-only: just process the initial batch.
        while let Some(req) = pending.pop_front() {
            // Respect max_in_flight by blocking here until a slot frees up.
            while max_in_flight != 0 && in_flight.len() >= max_in_flight {
                if let Some(Err(e)) = in_flight.next().await {
                    warn!("in-flight task joined with error: {}", e);
                }
            }
            let s = state.clone();
            in_flight.push(tokio::spawn(process_and_complete(req, s)));
        }
        while let Some(res) = in_flight.next().await {
            if let Err(e) = res {
                warn!("in-flight task joined with error: {}", e);
            }
        }
    }

    info!("batch: all requests processed, signalling ready");
    signal_ready(&state, instance_id).await;
}
