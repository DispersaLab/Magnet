pub mod http;
pub mod poll;
pub mod zmq;

use std::time::Duration;

use actix_web::web;
use actix_web::web::ServiceConfig;

use crate::routing::state::AppState;
use crate::utils::config::{BackendConfig, EventTransportConfig};

/// Register HTTP routes needed by the chosen transport.
/// Only `Http` adds a route; other transports use background tasks or nothing.
pub fn configure_routes(transport: &EventTransportConfig, cfg: &mut ServiceConfig) {
    if let EventTransportConfig::Http = transport {
        cfg.service(http::backend_event);
    }
}

/// Spawn background tasks for Poll/Zmq transports.
/// Http and None transports need no background work here.
pub fn start_transport(
    transport: &EventTransportConfig,
    state: &web::Data<AppState>,
    backend_configs: &[BackendConfig],
) {
    match transport {
        EventTransportConfig::Poll { interval_ms } => {
            poll::spawn(*interval_ms, state);
        }
        EventTransportConfig::Zmq {
            pub_port,
            replay_port,
            connect_timeout_ms,
            max_retries,
        } => {
            zmq::spawn(
                &state.backends,
                backend_configs,
                *pub_port,
                *replay_port,
                Duration::from_millis(*connect_timeout_ms),
                *max_retries,
                state.affinity.clone(),
            );
        }
        EventTransportConfig::Http | EventTransportConfig::None => {}
    }
}
