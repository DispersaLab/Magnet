use actix_web::{HttpResponse, Responder, post, web};
use log::info;

use crate::routing::state::AppState;

/// Receive a backend event via HTTP POST.
/// The backend calls POST /event/{backend_id} with a JSON payload
/// (e.g. {"type":"evicted","media_ids":[...]} or {"type":"cached","media_ids":[...]}).
#[post("/event/{backend_id}")]
pub async fn backend_event(
    path: web::Path<usize>,
    body: web::Bytes,
    state: web::Data<AppState>,
) -> impl Responder {
    let backend_idx = path.into_inner();
    let instance_id = match state.backends.get(backend_idx) {
        Some(b) => b.id as u32,
        None => return HttpResponse::NotFound().finish(),
    };
    let event_type = serde_json::from_slice::<serde_json::Value>(&body)
        .ok()
        .and_then(|v| v.get("event").and_then(|e| e.as_str()).map(str::to_owned))
        .unwrap_or_else(|| format!("{} bytes", body.len()));
    info!(
        "cache event: backend={} instance={} event={}",
        backend_idx, instance_id, event_type
    );

    state.affinity.on_backend_event(instance_id, &body).await;
    HttpResponse::Ok().finish()
}
