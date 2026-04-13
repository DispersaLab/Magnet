use actix_web::{Error, HttpResponse, get, post, rt::time::sleep, web};
use log::{error, info, warn};
use tokio::time::timeout;
use tokio_stream::StreamExt;

use crate::{
    api::models::openai::{ChatCompletionRequest, CompletionRequest},
    routing::routing::{
        DispatchMode, MAX_RETRIES, RETRY_DELAY, State, get_or_create_client, proxy_handler,
    },
};

#[get("/api/v1/models")]
async fn models(state: web::Data<State>) -> Result<HttpResponse, Error> {
    let idx = state.random_server_idx();
    let server_url = &state.instances[idx].server_addr;
    let client = get_or_create_client();
    let url = format!("{}/v1/models", server_url);

    let response = {
        let mut last_response = None;
        for attempt in 0..=MAX_RETRIES {
            let res = client.get(&url).send().await;

            let should_break = match &res {
                Ok(resp) => {
                    let status = resp.status();
                    if status.is_success() || status.is_client_error() {
                        true
                    } else {
                        warn!(
                            "Attempt {}/{}: Request to {} failed with status code {}",
                            attempt + 1,
                            MAX_RETRIES + 1,
                            url,
                            status
                        );
                        false
                    }
                }
                Err(e) => {
                    warn!(
                        "Attempt {}/{}: Failed to send request to {}: {}",
                        attempt + 1,
                        MAX_RETRIES + 1,
                        url,
                        e
                    );
                    false
                }
            };

            last_response = Some(res);

            if should_break || attempt == MAX_RETRIES {
                break;
            }

            sleep(RETRY_DELAY).await;
        }

        last_response.unwrap()
    };

    match response {
        Ok(resp) => {
            let status = resp.status();
            let mut client_resp = HttpResponse::build(status);

            for (name, value) in resp.headers().iter() {
                match name.as_str() {
                    // Hop-by-Hop Headers (RFC 7230)
                    "connection"
                    | "keep-alive"
                    | "proxy-authenticate"
                    | "proxy-authorization"
                    | "te"
                    | "trailer"
                    | "transfer-encoding"
                    | "upgrade" => {
                        continue;
                    }

                    "content-length" => {
                        continue;
                    }

                    "content-encoding" => {
                        continue;
                    }

                    _ => {
                        client_resp.insert_header((name.clone(), value.clone()));
                    }
                }
            }

            Ok(client_resp.streaming(resp))
        }
        Err(e) => match e {
            awc::error::SendRequestError::Timeout => {
                error!("Request to {} timed out", url);
                Ok(HttpResponse::GatewayTimeout().finish())
            }
            _ => {
                error!("Failed to send request to {}: {}", url, e);
                Ok(HttpResponse::ServiceUnavailable().finish())
            }
        },
    }
}

#[get("/api/health")]
async fn health(state: web::Data<State>) -> Result<HttpResponse, Error> {
    // Check health in all servers
    for instance in &state.instances {
        let client = get_or_create_client();

        let url = format!("{}/v1/health", instance.server_addr);
        let response = client.get(&url).send().await;

        match response {
            Ok(resp) => {
                if resp.status().is_success() {
                    continue;
                } else {
                    return Ok(HttpResponse::ServiceUnavailable().finish());
                }
            }
            Err(_) => {
                return Ok(HttpResponse::ServiceUnavailable().finish());
            }
        }
    }

    Ok(HttpResponse::Ok().finish())
}

// Handler for /v1/chat/completions
#[post("/api/v1/chat/completions")]
async fn chat_completions_handler(
    body: web::Json<ChatCompletionRequest>,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    proxy_handler(body, state, "/v1/chat/completions").await
}

// Handler for /v1/completions
#[post("/api/v1/completions")]
async fn completions_handler(
    body: web::Json<CompletionRequest>,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    proxy_handler(body, state, "/v1/completions").await
}

#[get("/api/pull/{instance_id}")]
async fn pull_batch(
    path: web::Path<usize>,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    let instance_id = path.into_inner();

    if !matches!(state.dispatch_mode, DispatchMode::PushPull) {
        return Err(actix_web::error::ErrorInternalServerError(
            "Pull scheduling not enabled",
        ));
    }

    let max = state
        .instances
        .get(instance_id)
        .map(|i| i.pull_batch_size)
        .unwrap_or(1);
    let mut batch = state.pull_batch(instance_id, max).await;

    // Dummy long polling
    if batch.is_empty() {
        // Todo: put max timeout as param from args
        let _ = timeout(state.pull_timeout, state.wait_for_request(instance_id)).await;
        batch = state.pull_batch(instance_id, max).await;
    }

    if batch.is_empty() {
        // Queue is empty. Do NOT signal the Executor yet — Usagi will call
        // POST /api/ready only when the queue is empty AND all in-flight
        // requests have completed. Both conditions must hold simultaneously.
        return Ok(HttpResponse::NoContent().finish());
    }

    info!(
        "Instance {} pulled batch of {} requests",
        instance_id,
        batch.len()
    );
    let json: Vec<serde_json::Value> = batch
        .into_iter()
        .map(|r| {
            serde_json::json!({
                "request_id":   r.request_id,
                "payload":      r.payload,
                "kv_score":     r.kv_score,
                "total_input_tokens": r.total_input_tokens,
            })
        })
        .collect();
    Ok(HttpResponse::Ok().json(json))
}

/// Usagi calls this to stream back the response for a completed request.
/// Works for both single-pull and batch-push modes.
#[post("/api/complete/{request_id}")]
async fn complete_request(
    path: web::Path<String>,
    mut body: web::Payload,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    let request_id = path.into_inner();

    if !matches!(state.dispatch_mode, DispatchMode::PushPull) {
        return Err(actix_web::error::ErrorInternalServerError(
            "Pull scheduling not enabled",
        ));
    }

    let byte_tx = state.start_response(&request_id).await.ok_or_else(|| {
        actix_web::error::ErrorNotFound(format!("Unknown request_id: {}", request_id))
    })?;

    info!("Streaming response for {} from Usagi to client", request_id);

    while let Some(chunk) = body.next().await {
        if byte_tx
            .send(chunk.map_err(|e| Box::new(e) as Box<dyn std::error::Error + Send + Sync>))
            .await
            .is_err()
        {
            warn!("Client disconnected mid-stream for {}", request_id);
            break;
        }
    }
    Ok(HttpResponse::Ok().finish())
}

/// Called by Usagi when SCHEDULER_PULL=false (push-only mode) to signal
/// that the batch is complete. Mirrors what the 204 on /pull does in hybrid mode.
#[post("/api/ready/{instance_id}")]
async fn batch_complete(
    path: web::Path<usize>,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    let instance_id = path.into_inner();

    if !matches!(state.dispatch_mode, DispatchMode::PushPull) {
        return Err(actix_web::error::ErrorInternalServerError(
            "Pull scheduling not enabled",
        ));
    }

    if instance_id >= state.n_instances() {
        return Ok(HttpResponse::BadRequest().finish());
    }

    state.signal_ready(instance_id);
    info!("Instance {}: batch_complete called!", instance_id);
    Ok(HttpResponse::Ok().finish())
}
