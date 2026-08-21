use std::sync::Arc;
use std::time::Duration;

use actix_web::{App, HttpServer, web};
use clap::Parser;
use log::info;
use magnet::{
    affinity::{NoopAffinityStrategy, wasm::WasmAffinityStrategy},
    api,
    routing::{executor::spawn_executors, state::AppState},
    transport,
    utils::{cli::Cli, config::Config},
};

mod allocator;

#[actix_web::main]
#[hotpath::main(percentiles = [50, 90, 95, 99, 100], report = "all")]
async fn main() -> anyhow::Result<()> {
    #[cfg(feature = "dhat-heap")]
    let _profiler = dhat::Profiler::new_heap();

    #[cfg(feature = "memory-profiling")]
    let _memory_profile_guard = magnet::affinity::wasm::start_memory_profiling();

    hotpath::tokio_runtime!();
    let cli = Cli::parse();

    let mut cfg = Config::from_file(&cli.config)?;
    cfg.apply_cli_overrides(&cli);
    cfg.validate()?;

    let log_level = cfg.log_level.as_deref().unwrap_or("info");
    unsafe { std::env::set_var("RUST_LOG", log_level) };
    env_logger::init();

    info!(
        "Config loaded: {} backend(s), mode={:?}, listen={}:{}",
        cfg.backends.len(),
        cfg.dispatch_mode,
        cfg.listen_addr,
        cfg.listen_port,
    );
    for (i, b) in cfg.backends.iter().enumerate() {
        info!(
            "  backend[{}]: {}{}",
            i,
            b.addr,
            b.name
                .as_deref()
                .map(|n| format!(" ({})", n))
                .unwrap_or_default()
        );
    }
    info!("  request_paths: {:?}", cfg.request_paths);
    info!("  max_body_size: {} bytes", cfg.max_body_size);
    if !cfg.passthrough_paths.is_empty() {
        info!("  passthrough_paths: {:?}", cfg.passthrough_paths);
    }
    if cfg.scaling.enabled {
        info!(
            "  scaling: enabled, scale_up={}, scale_down_threshold={:.2}, initial_active={:?}",
            cfg.scaling.scale_up_threshold,
            cfg.scaling.scale_down_threshold,
            cfg.scaling.initial_active,
        );
    }

    #[cfg(feature = "wasm-profiling")]
    let mut wasm_finalizer: Option<std::sync::Arc<WasmAffinityStrategy>> = None;

    let affinity: Arc<dyn magnet::affinity::AffinityStrategy> = match &cfg.plugin {
        Some(plugin) => {
            info!(
                "Loading affinity plugin: {} (pool_size={})",
                plugin.affinity_plugin, plugin.wasm_pool_size
            );
            let wasm = Arc::new(
                WasmAffinityStrategy::new(
                    &plugin.affinity_plugin,
                    plugin.wasm_pool_size,
                    plugin.affinity_plugin_timeout_ms,
                    &plugin.wasi_env,
                    &plugin.wasi_dirs,
                )
                .await?,
            );
            #[cfg(feature = "memory-profiling")]
            magnet::affinity::wasm::affinity_pool_init_completed();
            #[cfg(feature = "wasm-profiling")]
            {
                wasm_finalizer = Some(Arc::clone(&wasm));
            }
            wasm
        }
        None => {
            info!("No affinity plugin configured, using no-op strategy");
            Arc::new(NoopAffinityStrategy)
        }
    };

    let state = web::Data::new(AppState::from_config(&cfg, affinity));

    let batch_timeout = Duration::from_millis(cfg.push_batch_timeout_ms);
    spawn_executors(&state, batch_timeout);
    transport::start_transport(&cfg.event_transport, &state, &cfg.backends);

    let listen_host = cfg.listen_addr.clone();
    let listen_port = cfg.listen_port;
    info!("Starting server on {}:{}", listen_host, listen_port);

    let event_transport = cfg.event_transport.clone();
    let request_paths = cfg.request_paths.clone();
    let passthrough_paths = cfg.passthrough_paths.clone();
    let max_body_size = cfg.max_body_size;

    HttpServer::new(move || {
        let mut app = App::new()
            .app_data(state.clone())
            .app_data(web::PayloadConfig::default().limit(max_body_size))
            // Fixed-path scheduler endpoints (PushPull protocol).
            .service(api::endpoints::pull_batch)
            .service(api::endpoints::complete_request)
            .service(api::endpoints::batch_ready)
            .service(api::endpoints::health)
            .service(api::endpoints::metrics)
            .configure(|sc| transport::configure_routes(&event_transport, sc));

        // Register the scheduling handler on every configured request path.
        for path in &request_paths {
            app = app.route(path, web::post().to(api::endpoints::handle_request));
        }

        // Register passthrough handler on every configured passthrough path.
        for path in &passthrough_paths {
            app = app.route(path, web::route().to(api::endpoints::passthrough_handler));
        }

        app
    })
    .bind_auto_h2c((listen_host.as_str(), listen_port))?
    .tcp_nodelay(true)
    .max_connection_rate(1024)
    .max_connections(100_000)
    .keep_alive(Duration::from_secs(600))
    .run()
    .await?;

    #[cfg(feature = "wasm-profiling")]
    if let Some(wasm) = wasm_finalizer {
        wasm.finalize_profiles().await;
    }

    Ok(())
}
