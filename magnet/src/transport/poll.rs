use std::time::Duration;

use actix_web::web;
use log::{debug, warn};

use crate::routing::state::AppState;
use crate::utils::http::get_or_create_client;

/// Spawn one polling task per backend.
/// Each task calls GET /events on its backend every `interval_ms` milliseconds
/// and forwards the response bytes to `affinity.on_backend_event`.
pub fn spawn(interval_ms: u64, state: &web::Data<AppState>) {
    let interval = Duration::from_millis(interval_ms);
    for backend in &state.backends {
        let backend = backend.clone();
        let state = state.clone();
        actix_web::rt::spawn(async move {
            let client = get_or_create_client();
            let url = format!("{}/events", backend.addr);
            loop {
                tokio::time::sleep(interval).await;
                match client.get(&url).send().await {
                    Ok(mut resp) if resp.status().is_success() => match resp.body().await {
                        Ok(body) if !body.is_empty() => {
                            state
                                .affinity
                                .on_backend_event(backend.id as u32, &body)
                                .await;
                        }
                        _ => {}
                    },
                    Ok(_) => debug!("poll: no events from {}", backend.addr),
                    Err(e) => warn!("poll: error polling {}: {}", backend.addr, e),
                }
            }
        });
    }
}
