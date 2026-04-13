//! KV-cache aware scheduler for vLLM.
//!
//! Starts an actix-web reverse proxy that routes OpenAI-compatible requests
//! to the vLLM worker with the longest matching KV-cache prefix.

use std::{sync::Arc, time::Duration};

use actix_web::{App, HttpServer, web};
use clap::{Parser, ValueEnum};
use log::info;
use tokio::signal;

use scheduler::{
    api::endpoints,
    cache_affinity::index::CacheIndex,
    routing::metrics::MetricsCollector,
    routing::{
        instance::Instance,
        routing::{self, DispatchMode, RoutingPolicy, ScalingConfig, State, spawn_executors},
    },
};

/// Routing policy determines how incoming requests are matched to instances
#[derive(Debug, Clone, ValueEnum)]
enum PolicyArg {
    /// KV-cache prefix-aware routing.
    Precise,
    /// Uniform random routing (baseline).
    Random,
    /// Load-aware routing (least loaded server).
    LoadAware,
}

/// CLI arguments.
#[derive(Parser, Debug)]
#[command(author, version, about = "KV-cache aware scheduler for vLLM")]
struct Args {
    /// vLLM worker addresses, e.g. `192.168.1.10` (one per worker).
    #[arg(short, long, required = true)]
    server_addrs: Vec<String>,

    /// Server port exposed by vLLM workers
    #[arg(long, default_value_t = 8000)]
    server_port: u16,

    /// URL path prefix for vLLM workers, e.g. `/api` if workers are at `http://192.168.1.10:8000/api`.
    #[arg(long, default_value = "/api")]
    server_prefix: String,

    /// Model id on HuggingFace Hub or absolute local path.
    /// Required when --policy=precise or --policy=load-aware.
    #[arg(
        long,
        required_if_eq("policy", "precise"),
        required_if_eq("policy", "load-aware")
    )]
    model: Option<String>,

    /// ZMQ SUB port (vLLM publishes KV events here).
    #[arg(long, default_value_t = 5557)]
    pub_port: u16,

    /// ZMQ REQ port (replay / history).
    #[arg(long, default_value_t = 5558)]
    replay_port: u16,

    /// HTTP port this proxy listens on.
    #[arg(long, default_value_t = 8080)]
    http_port: u16,

    /// PYTHONHASHSEED used by the vLLM process.
    /// Must be a fixed integer for hashes to be reproducible.
    /// Required when --policy=precise or --policy=pull.
    #[arg(long, required_if_eq("policy", "precise"))]
    python_hash_seed: Option<String>,

    /// KV block size — must match the vLLM `--block-size` setting.
    #[arg(long, default_value_t = 16)]
    kv_cache_block_size: usize,

    /// Max batch size for push scheduling (number of requests an Executor accumulates before pushing to Usagi).
    #[arg(long, default_value_t = 16)]
    push_batch_size: usize,

    /// Maximum time (ms) an Executor waits to accumulate a push batch in pull scheduling mode.
    #[arg(long, default_value_t = 100, visible_alias = "push-batch-timeout-ms")]
    push_batch_timeout_ms: u64,

    /// Max number of requests returned by GET /api/pull per call (pull batch size seen by Usagi).
    #[arg(long, default_value_t = 1)]
    pull_batch_size: usize,

    /// Routing policy: precise | random | load-aware
    #[arg(long, required = true)]
    policy: String,

    /// Dispatch mode: direct | push-pull (default: direct)
    #[arg(long, default_value = "direct")]
    mode: String,

    /// How often (seconds) to print per-instance cache stats.
    #[arg(long, default_value_t = 30)]
    summary_interval_secs: u64,

    /// Long-polling timeout (ms) for GET /api/pull when the queue is empty.
    #[arg(long, default_value_t = 5000)]
    pull_timeout_ms: u64,

    /// Random seed for load-balancing tie-breaking.
    #[arg(long, default_value_t = 42)]
    seed: u64,

    /// Load penalty for cache-aware and load-aware routing (how much to penalize servers with more active tokens).
    #[arg(long, default_value_t = 0.1)]
    load_penalty: f64,

    /// Enable per-request metrics collection (TTFT, latency, serving instance).
    #[arg(long, default_value_t = false)]
    metrics: bool,

    /// Directory where metrics CSV files are written (used with --metrics).
    #[arg(long, default_value = ".")]
    metrics_dir: String,

    /* Scaling options */
    /// Enable scaling mode, where the scheduler can automatically scale the number of vLLM worker instances up/down based on load.
    #[arg(long, default_value_t = false)]
    scaling: bool,

    /// Maximum number of active tokens per instance before it is considered overloaded.
    #[arg(long, default_value_t = 100_000)]
    max_tokens_per_instance: usize,

    /// Scale down threshold: if the average number of active tokens per instance falls below this fraction of max_tokens_per_instance, the scheduler can scale down (remove) an instance.
    #[arg(long, default_value_t = 0.2)]
    scale_down_threshold: f64,

    /// Number of instances that start as active for routing (rest are standby for scaling).
    /// Defaults to the total number of server_addrs (all active).
    #[arg(long)]
    initial_active: Option<usize>,
}

#[actix_web::main]
async fn main() -> std::io::Result<()> {
    env_logger::init();

    let args = Args::parse();

    let routing_policy = match args.policy.as_str() {
        "precise" => RoutingPolicy::PreciseRouting,
        "random" => RoutingPolicy::Random,
        "load-aware" => RoutingPolicy::LoadAwareRouting,
        _ => {
            eprintln!(
                "Invalid routing policy: {}. Valid values: precise, random, load-aware",
                args.policy
            );
            std::process::exit(1);
        }
    };

    let dispatch_mode = match args.mode.as_str() {
        "direct" => DispatchMode::DirectForwarding,
        "push-pull" => DispatchMode::PushPull,
        _ => {
            eprintln!(
                "Invalid dispatch mode: {}. Valid values: direct, push-pull",
                args.mode
            );
            std::process::exit(1);
        }
    };

    let server_ips = args.server_addrs;
    let server_addrs: Vec<String> = server_ips
        .clone()
        .into_iter()
        .map(|ip| format!("http://{}:{}{}", ip, args.server_port, args.server_prefix))
        .collect();

    // Build CacheIndex based on routing policy.
    let cache_index = match routing_policy {
        RoutingPolicy::Random => None,

        RoutingPolicy::LoadAwareRouting => {
            let model = args.model.as_deref().unwrap_or_else(|| {
                eprintln!("--model is required for load-aware routing");
                std::process::exit(1);
            });
            let index = CacheIndex::only_tokenizer(model).await.unwrap_or_else(|e| {
                eprintln!("Failed to initialize tokenizer for LoadAwareRouting: {e}");
                std::process::exit(1);
            });
            Some(index)
        }

        RoutingPolicy::PreciseRouting => {
            let model = args.model.as_deref().unwrap_or_else(|| {
                eprintln!("--model is required for precise routing");
                std::process::exit(1);
            });
            let seed = args.python_hash_seed.as_deref().unwrap_or_else(|| {
                eprintln!("--python-hash-seed is required for precise routing");
                std::process::exit(1);
            });

            let index = CacheIndex::new(model, args.kv_cache_block_size, seed)
                .await
                .unwrap_or_else(|e| {
                    eprintln!("Failed to initialize CacheIndex: {e}");
                    std::process::exit(1);
                });

            // Register one instance per worker address.
            let kv_metrics_dir = if args.metrics {
                Some(std::path::PathBuf::from(&args.metrics_dir))
            } else {
                None
            };
            for addr in &server_ips {
                let id = index
                    .add_instance(
                        addr,
                        args.pub_port,
                        args.replay_port,
                        "", // empty topic = subscribe to all
                        Some(args.summary_interval_secs),
                        kv_metrics_dir.clone(),
                    )
                    .await;
                info!("Registered instance {} -> {}", id, addr);
            }

            Some(index)
        }
    };

    // Build metrics collector (optional).
    let metrics = if args.metrics {
        let dir = std::path::Path::new(&args.metrics_dir);
        match MetricsCollector::new(dir) {
            Ok(m) => Some(std::sync::Arc::new(m)),
            Err(e) => {
                eprintln!("Failed to initialize metrics collector: {e}");
                std::process::exit(1);
            }
        }
    } else {
        None
    };

    // Build per-instance objects.
    let total = server_addrs.len();
    let initial_active = args.initial_active.unwrap_or(total).min(total).max(1);

    let instances: Vec<Arc<Instance>> = server_addrs
        .iter()
        .enumerate()
        .map(|(id, addr)| {
            let inst = match dispatch_mode {
                DispatchMode::PushPull => Instance::new_pushpull(
                    id,
                    addr.clone(),
                    args.push_batch_size,
                    args.pull_batch_size,
                ),
                DispatchMode::DirectForwarding => Instance::new_direct(id, addr.clone()),
            };
            Arc::new(inst)
        })
        .collect();

    let scaling = ScalingConfig {
        enabled: args.scaling,
        max_tokens_per_instance: args.max_tokens_per_instance,
        scale_down_threshold: args.scale_down_threshold,
    };

    // Build shared State.
    let state = web::Data::new(State::new(
        routing_policy,
        dispatch_mode,
        instances,
        initial_active,
        args.seed,
        args.load_penalty,
        args.kv_cache_block_size,
        cache_index,
        Duration::from_millis(args.pull_timeout_ms),
        metrics,
        scaling,
    ));

    // Spawn executor tasks for PushPull mode.
    let batch_timeout = Duration::from_millis(args.push_batch_timeout_ms);
    spawn_executors(&state, batch_timeout);

    // Start actix-web server.
    let http_port = args.http_port;
    let n_instances = state.n_instances();
    let server = HttpServer::new(move || {
        App::new()
            .app_data(state.clone())
            .service(endpoints::chat_completions_handler)
            .service(endpoints::completions_handler)
            .service(endpoints::models)
            .service(endpoints::health)
            .service(endpoints::pull_batch)
            .service(endpoints::complete_request)
            .service(endpoints::batch_complete)
            .configure(|cfg| routing::register_proxy_routes(cfg, n_instances))
    })
    .bind_auto_h2c(("0.0.0.0", http_port))?
    .tcp_nodelay(true)
    .max_connection_rate(1024)
    .max_connections(100_000)
    .keep_alive(Duration::from_secs(600))
    .run();

    let handle = server.handle();

    tokio::select! {
        result = server => { result?; }
        _ = signal::ctrl_c() => {
            info!("Ctrl-C received, shutting down...");
            handle.stop(true).await;
        }
    }

    info!("Server has shut down gracefully");
    Ok(())
}
