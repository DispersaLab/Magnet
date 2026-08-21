use clap::{Parser, ValueEnum};

#[derive(Parser, Debug)]
#[command(name = "magnet", about = "Generic affinity-aware HTTP proxy")]
pub struct Cli {
    /// Path to the YAML configuration file.
    #[arg(short, long, default_value = "config.yaml")]
    pub config: String,

    /// Override listen address / host (e.g. 0.0.0.0).
    #[arg(short, long)]
    pub listen: Option<String>,

    /// Override listen port (e.g. 8085).
    #[arg(long)]
    pub listen_port: Option<u16>,

    /// Backend addresses. Repeatable: -b http://h1:8000 -b http://h2:8000.
    /// If specified at least once, replaces the backends from the config file.
    #[arg(short, long)]
    pub backend: Vec<String>,

    /// Endpoint path used by the executor in Direct mode (default: /request).
    /// Applied to all backends added via --backend.
    #[arg(long)]
    pub endpoint: Option<String>,

    /// Push endpoint path used by the executor in PushPull mode (default: /push).
    /// Applied to all backends added via --backend.
    #[arg(long)]
    pub push_endpoint: Option<String>,

    /// Override dispatch mode.
    #[arg(long, value_enum)]
    pub mode: Option<DispatchModeArg>,

    /// Override push batch size (push-pull mode).
    #[arg(long)]
    pub push_batch_size: Option<usize>,

    /// Override push batch timeout in milliseconds (push-pull mode).
    #[arg(long)]
    pub push_batch_timeout_ms: Option<u64>,

    /// Override pull batch size (push-pull mode).
    #[arg(long)]
    pub pull_batch_size: Option<usize>,

    /// Override long-poll timeout in milliseconds (push-pull mode).
    #[arg(long)]
    pub pull_timeout_ms: Option<u64>,

    /// Override log level (error | warn | info | debug | trace).
    #[arg(long)]
    pub log_level: Option<String>,

    /// HTTP path(s) that trigger the scheduling/routing logic. Repeatable.
    /// If specified at least once, replaces the request_paths from the config file.
    /// Example: --request-path /v1/completions --request-path /v1/chat/completions
    #[arg(long)]
    pub request_path: Vec<String>,

    /// HTTP path(s) proxied directly to the first active backend without scheduling.
    /// Repeatable. Example: --passthrough-path /v1/models
    #[arg(long)]
    pub passthrough_path: Vec<String>,

    /// Enable auto-scaling (scale backends up/down based on active cost).
    #[arg(long, default_value_t = false)]
    pub scaling_enabled: bool,

    /// Cost threshold per backend for scale-up. When all active backends reach this
    /// threshold, a new backend is activated. (Default: 100000)
    #[arg(long)]
    pub scale_up_threshold: Option<u64>,

    /// Scale-down fraction threshold. Scale down when average cost across active
    /// backends falls below scale_down_threshold * scale_up_threshold. (Default: 0.2)
    #[arg(long)]
    pub scale_down_threshold: Option<f64>,

    /// Number of backends active at startup. Defaults to all configured backends.
    #[arg(long)]
    pub initial_active: Option<usize>,

    /// Override the maximum HTTP request body size in bytes (default: 67108864 = 64 MiB).
    /// Raises the actix-web payload limit so large prompts are not rejected with HTTP 413.
    #[arg(long)]
    pub max_body_size: Option<usize>,

    /// Default ZMQ PUB port for KV-cache events (used when event_transport = zmq).
    /// For each backend, connect SUB to {backend_host}:{zmq_pub_port}. (Default: 5557)
    #[arg(long)]
    pub zmq_pub_port: Option<u16>,

    /// Default ZMQ REQ port for event replay on startup (used when event_transport = zmq).
    /// If not set, no replay is performed. (Default: disabled)
    #[arg(long)]
    pub zmq_replay_port: Option<u16>,
}

#[derive(ValueEnum, Clone, Debug)]
pub enum DispatchModeArg {
    Direct,
    PushPull,
}
