use std::sync::Arc;
use std::time::{Duration, Instant};

use actix_web::{HttpRequest, HttpResponse, Responder, get, post, web};
use futures_util::StreamExt;
use log::{info, warn};
use serde_json::json;
use tokio::time::timeout;
use uuid::Uuid;

use crate::routing::instance::RequestRef;
use crate::routing::state::{AppState, GuardedStream, LatencyGuard};
use crate::utils::config::DispatchMode;
use crate::utils::http::get_or_create_client;

const HEALTH_CHECK_TIMEOUT: Duration = Duration::from_secs(2);

/// Main scheduling handler. Registered on each path in `cfg.request_paths`.
/// Not annotated with `#[post]` because the path is configured at runtime.
#[hotpath::measure]
pub async fn handle_request(
    req: HttpRequest,
    body: web::Bytes,
    state: web::Data<AppState>,
) -> impl Responder {
    // Extract the request id without building a full Value tree; serde ignores
    // unknown fields, so this only pulls out "id" when present.
    #[derive(serde::Deserialize)]
    struct IdField {
        id: Option<String>,
    }
    let id = serde_json::from_slice::<IdField>(&body)
        .ok()
        .and_then(|f| f.id)
        .unwrap_or_else(|| Uuid::new_v4().to_string());

    info!(
        "Request {}: received body ({} bytes)",
        id, body.len()
    );

    let headers: Vec<(String, String)> = req
        .headers()
        .iter()
        .filter_map(|(k, v)| v.to_str().ok().map(|v| (k.to_string(), v.to_string())))
        .collect();

    let t_stream = Instant::now();

    let (backend, cost) = match state.select_backend(&headers, &body).await {
        Some(pair) => pair,
        None => {
            return HttpResponse::ServiceUnavailable()
                .json(json!({ "error": "no backends configured" }));
        }
    };

    info!(
        "Request {}: dispatching to backend {} ({})",
        id, backend.id, backend.addr
    );

    let t_ttfb = Instant::now();

    match state.dispatch_mode {
        DispatchMode::Direct => {
            let path = backend.endpoint.as_deref().unwrap_or("/request");
            let url = format!("{}{}", backend.addr, path);
            let guard = state.track_load(backend.clone(), cost);

            match get_or_create_client()
                .post(&url)
                .content_type("application/json")
                .send_body(body)
                .await
            {
                Ok(resp) => {
                    let status = actix_web::http::StatusCode::from_u16(resp.status().as_u16())
                        .unwrap_or(actix_web::http::StatusCode::INTERNAL_SERVER_ERROR);
                    state.stats.add_ttfb(t_ttfb.elapsed().as_nanos() as u64);
                    state.stats.inc_request_ok();
                    backend.inc_requests_completed();
                    let latency = LatencyGuard {
                        t0: t_stream,
                        stats: Arc::clone(&state.stats),
                    };
                    HttpResponse::build(status).streaming(GuardedStream::new(resp, guard, latency))
                }
                Err(e) => {
                    warn!("Request {}: backend error: {}", id, e);
                    state.stats.inc_request_failed();
                    HttpResponse::BadGateway().json(json!({ "id": id, "error": e.to_string() }))
                }
            }
        }

        DispatchMode::PushPull => {
            let backend_id = backend.id;
            // Keep the body as a raw JSON fragment; it is forwarded verbatim and
            // re-parsed only inside the plugin, never as a Value tree here.
            let payload: Box<serde_json::value::RawValue> = match serde_json::from_slice(&body) {
                Ok(p) => p,
                Err(e) => {
                    warn!("Request {}: invalid JSON body: {}", id, e);
                    state.stats.inc_request_failed();
                    return HttpResponse::BadRequest()
                        .json(json!({ "id": id, "error": "invalid JSON body" }));
                }
            };
            let guard = state.track_load(backend.clone(), cost);
            let rx = state.enqueue(backend_id, id.clone(), payload).await;

            match rx.await {
                Ok(byte_rx) => {
                    let stream = tokio_stream::wrappers::ReceiverStream::new(byte_rx).map(
                        |r: Result<_, Box<dyn std::error::Error + Send + Sync>>| {
                            r.map_err(|e| actix_web::error::ErrorBadGateway(e.to_string()))
                        },
                    );
                    state.stats.add_ttfb(t_ttfb.elapsed().as_nanos() as u64);
                    state.stats.inc_request_ok();
                    backend.inc_requests_completed();
                    let latency = LatencyGuard {
                        t0: t_stream,
                        stats: Arc::clone(&state.stats),
                    };
                    HttpResponse::Ok().streaming(GuardedStream::new(stream, guard, latency))
                }
                Err(_) => {
                    warn!("Request {}: response channel closed unexpectedly", id);
                    state.stats.inc_request_failed();
                    HttpResponse::InternalServerError()
                        .json(json!({ "id": id, "error": "response channel closed" }))
                }
            }
        }
    }
}

/// Passthrough handler: proxies the request as-is to the first active backend,
/// using the original request path. Used for read-only endpoints like /v1/models
/// that any backend can serve without scheduling decisions.
/// TODO: Add some form of load balancing here.
#[hotpath::measure]
pub async fn passthrough_handler(
    req: HttpRequest,
    body: web::Bytes,
    state: web::Data<AppState>,
) -> impl Responder {
    let active = state.active_backends();
    let backend = match active.first() {
        Some(b) => b,
        None => {
            return HttpResponse::ServiceUnavailable()
                .json(json!({ "error": "no backends available" }));
        }
    };

    let path = req
        .uri()
        .path_and_query()
        .map(|pq| pq.as_str())
        .unwrap_or_else(|| req.uri().path());
    let url = format!("{}{}", backend.addr, path);

    let client = get_or_create_client();
    let mut fwd = match req.method().as_str() {
        "GET" => client.get(&url),
        "POST" => client.post(&url),
        "PUT" => client.put(&url),
        "DELETE" => client.delete(&url),
        "PATCH" => client.patch(&url),
        other => {
            warn!("passthrough: unsupported method {}", other);
            return HttpResponse::MethodNotAllowed().finish();
        }
    };

    for (k, v) in req.headers() {
        if let Ok(vs) = v.to_str() {
            fwd = fwd.insert_header((k.clone(), vs));
        }
    }

    match fwd.send_body(body).await {
        Ok(resp) => {
            let status = actix_web::http::StatusCode::from_u16(resp.status().as_u16())
                .unwrap_or(actix_web::http::StatusCode::INTERNAL_SERVER_ERROR);
            HttpResponse::build(status).streaming(resp)
        }
        Err(e) => {
            warn!("passthrough {}: backend error: {}", path, e);
            HttpResponse::BadGateway().json(json!({ "error": e.to_string() }))
        }
    }
}

// POST /api/pull/{backend_id}: called by backends in PushPull mode to retrieve pending requests.
#[hotpath::measure]
#[post("/api/pull/{backend_id}")]
pub async fn pull_batch(path: web::Path<usize>, state: web::Data<AppState>) -> impl Responder {
    let backend_id = path.into_inner();
    let max = match state.backends.get(backend_id) {
        Some(b) => b.pull_batch_size,
        None => return HttpResponse::NotFound().finish(),
    };

    let deadline = tokio::time::Instant::now() + state.pull_timeout;
    let mut batch = state.pull_batch(backend_id, max).await;

    while batch.is_empty() {
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        if remaining.is_zero() {
            return HttpResponse::NoContent().finish();
        }
        let wait_result = timeout(remaining, state.wait_for_request(backend_id)).await;
        if wait_result.is_err() {
            return HttpResponse::NoContent().finish();
        }
        batch = state.pull_batch(backend_id, max).await;
    }

    let out: Vec<RequestRef> = batch.iter().map(|r| r.as_wire()).collect();
    HttpResponse::Ok().json(out)
}

// POST /api/complete/{request_id}: called by backends to stream a response.
#[hotpath::measure]
#[post("/api/complete/{request_id}")]
pub async fn complete_request(
    req: HttpRequest,
    path: web::Path<String>,
    mut body: web::Payload,
    state: web::Data<AppState>,
) -> impl Responder {
    let request_id = path.into_inner();

    match req.headers().get("x-cache").and_then(|v| v.to_str().ok()) {
        Some(s) if s.eq_ignore_ascii_case("hit") => state.stats.inc_cache_hit(),
        Some(_) => state.stats.inc_cache_miss(),
        None => {}
    }

    let byte_tx = match state.start_response(&request_id) {
        Some(tx) => tx,
        None => {
            warn!("complete: unknown request_id '{}'", request_id);
            return HttpResponse::NotFound().finish();
        }
    };

    while let Some(chunk) = body.next().await {
        match chunk {
            Ok(b) => {
                if byte_tx.send(Ok(b)).await.is_err() {
                    warn!("complete {}: client disconnected mid-stream", request_id);
                    break;
                }
            }
            Err(e) => {
                let _ = byte_tx
                    .send(Err(Box::new(e) as Box<dyn std::error::Error + Send + Sync>))
                    .await;
                break;
            }
        }
    }

    HttpResponse::Ok().finish()
}

/// GET /health: checks liveness of all backends and returns aggregate status.
///
/// Each backend is probed at its configured `health_endpoint` (default `/health`).
/// Returns HTTP 200 with `{"status":"ok"}` when all active backends are healthy,
/// or HTTP 503 with `{"status":"degraded"}` otherwise.
#[hotpath::measure]
#[get("/health")]
pub async fn health(state: web::Data<AppState>) -> impl Responder {
    let n_active = state.n_active();
    let client = get_or_create_client();

    let mut checks = Vec::new();
    for (i, b) in state.backends.iter().enumerate() {
        let url = format!("{}{}", b.addr, b.health_endpoint);
        let client = client.clone();
        let id = b.id;
        let addr = b.addr.clone();
        let is_active = i < n_active;
        checks.push(async move {
            let result = timeout(HEALTH_CHECK_TIMEOUT, client.get(&url).send()).await;
            let healthy = matches!(result, Ok(Ok(ref r)) if r.status().is_success());
            (id, addr, is_active, healthy)
        });
    }

    let mut backend_statuses = Vec::new();
    let mut all_healthy = true;
    for check in checks {
        let (id, addr, is_active, healthy) = check.await;
        if is_active && !healthy {
            all_healthy = false;
        }
        backend_statuses.push(json!({
            "id": id,
            "addr": addr,
            "active": is_active,
            "healthy": healthy,
        }));
    }

    let body = json!({
        "status": if all_healthy { "ok" } else { "degraded" },
        "dispatch_mode": format!("{:?}", state.dispatch_mode).to_lowercase(),
        "active_backends": n_active,
        "total_backends": state.backends.len(),
        "backends": backend_statuses,
    });
    if all_healthy {
        HttpResponse::Ok().json(body)
    } else {
        HttpResponse::ServiceUnavailable().json(body)
    }
}

// GET /metrics: exposes scheduler-level counters (requests, cache hits/misses, active instances).
#[hotpath::measure]
#[get("/metrics")]
pub async fn metrics(state: web::Data<AppState>) -> impl Responder {
    let s = state.stats.snapshot();
    let requests_total = s.requests_ok + s.requests_failed;
    let cache_total = s.cache_hits + s.cache_misses;
    let hit_ratio = if cache_total > 0 {
        s.cache_hits as f64 / cache_total as f64 * 100.0
    } else {
        0.0
    };

    let per_backend: Vec<u64> = state
        .backends
        .iter()
        .map(|b| b.requests_completed())
        .collect();
    let n = per_backend.len() as f64;
    let total_completed: u64 = per_backend.iter().sum();
    let mean = if n > 0.0 {
        total_completed as f64 / n
    } else {
        0.0
    };
    let max = per_backend.iter().copied().max().unwrap_or(0) as f64;
    let load_imbalance_ratio = if mean > 0.0 { max / mean } else { 1.0 };

    let t = state.affinity.timing_snapshot();
    let score_avg_us = if t.score_count > 0 {
        (t.score_total_ns as f64 / t.score_count as f64) / 1_000.0
    } else {
        0.0
    };
    let event_avg_us = if t.event_count > 0 {
        (t.event_total_ns as f64 / t.event_count as f64) / 1_000.0
    } else {
        0.0
    };

    let ttfb_avg_us = if s.ttfb_count > 0 {
        (s.ttfb_total_ns as f64 / s.ttfb_count as f64) / 1_000.0
    } else {
        0.0
    };
    let service_time_avg_us = if s.stream_count > 0 {
        (s.stream_total_ns as f64 / s.stream_count as f64) / 1_000.0
    } else {
        0.0
    };

    HttpResponse::Ok().json(json!({
        "requests_total":             requests_total,
        "requests_ok":                s.requests_ok,
        "requests_failed":            s.requests_failed,
        "cache_hits":                 s.cache_hits,
        "cache_misses":               s.cache_misses,
        "cache_total":                cache_total,
        "cache_hit_ratio_pct":        hit_ratio,
        "active_instances":           s.active_instances,
        "per_backend_requests":       per_backend,
        "load_imbalance_ratio":       load_imbalance_ratio,
        "plugin_score_avg_us":        score_avg_us,
        "plugin_score_count":         t.score_count,
        "plugin_event_avg_us":        event_avg_us,
        "plugin_event_count":         t.event_count,
        "ttfb_avg_us":                ttfb_avg_us,
        "service_time_avg_us":        service_time_avg_us,
    }))
}

// POST /api/ready/{backend_id}: called by backends to signal readiness (PushPull mode).
#[hotpath::measure]
#[post("/api/ready/{backend_id}")]
pub async fn batch_ready(path: web::Path<usize>, state: web::Data<AppState>) -> impl Responder {
    let backend_id = path.into_inner();
    state.signal_ready(backend_id);
    HttpResponse::Ok().finish()
}
