use std::collections::HashMap;

use serde::Deserialize;

use super::cli::{Cli, DispatchModeArg};

#[derive(Debug, Deserialize, Clone)]
pub struct Config {
    #[serde(default = "defaults::listen_addr")]
    pub listen_addr: String,
    #[serde(default = "defaults::listen_port")]
    pub listen_port: u16,
    #[serde(default)]
    pub backends: Vec<BackendConfig>,
    pub plugin: Option<PluginConfig>,
    #[serde(default)]
    pub dispatch_mode: DispatchMode,
    #[serde(default = "defaults::push_batch_size")]
    pub push_batch_size: usize,
    #[serde(default = "defaults::push_batch_timeout_ms")]
    pub push_batch_timeout_ms: u64,
    #[serde(default = "defaults::pull_batch_size")]
    pub pull_batch_size: usize,
    #[serde(default = "defaults::pull_timeout_ms")]
    pub pull_timeout_ms: u64,
    #[serde(default = "defaults::log_level")]
    pub log_level: Option<String>,
    #[serde(default)]
    pub event_transport: EventTransportConfig,
    /// One or more HTTP paths that trigger the scheduling/routing logic.
    /// All listed paths are registered and handled identically.
    /// Default: `["/request"]`
    #[serde(default = "defaults::request_paths")]
    pub request_paths: Vec<String>,
    /// HTTP paths proxied directly to the first active backend without scheduling.
    /// Useful for read-only endpoints like `/v1/models` that any backend can serve.
    #[serde(default)]
    pub passthrough_paths: Vec<String>,
    #[serde(default)]
    pub scaling: ScalingConfig,
    /// Maximum allowed HTTP request body size in bytes.
    #[serde(default = "defaults::max_body_size")]
    pub max_body_size: usize,
}

#[derive(Debug, Deserialize, Clone)]
pub struct PluginConfig {
    /// Path to a WASM component implementing the `affinity-plugin` world.
    /// If absent, magnet uses the built-in no-op strategy (uniform routing).
    pub affinity_plugin: String,
    /// Number of concurrent WASM plugin instances. Defaults to 1.
    #[serde(default = "defaults::wasm_pool_size")]
    pub wasm_pool_size: usize,
    /// Maximum allowed execution time for the affinity plugin in milliseconds.
    /// If set to 0, no timeout is applied. Defaults to 5000 ms.
    #[serde(default = "defaults::affinity_plugin_timeout_ms")]
    pub affinity_plugin_timeout_ms: u64,
    /// Environment variables injected into the WASM plugin's WASI context.
    /// Used to pass plugin-specific configuration (e.g. tokenizer paths, block size).
    #[serde(default)]
    pub wasi_env: HashMap<String, String>,
    /// Host filesystem directories to preopen in the WASM plugin's WASI context.
    /// Keys are host-side absolute paths; values are the guest paths the plugin sees.
    /// Required for plugins that read files (e.g. a tokenizer model on NFS).
    /// Example: { "/scratch/cache/model": "/scratch/cache/model" }
    #[serde(default)]
    pub wasi_dirs: HashMap<String, String>,
}

#[derive(Debug, Deserialize, Clone)]
pub struct BackendConfig {
    pub addr: String,
    pub name: Option<String>,
    /// Path to forward requests to in Direct mode (e.g. `/process`). Required when
    /// `dispatch_mode = direct`; validated by `Config::validate()`.
    pub endpoint: Option<String>,
    /// Endpoint the executor pushes batches to in PushPull mode. Defaults to `/push`.
    pub push_endpoint: Option<String>,
    /// ZMQ PUB address for KV-cache events (e.g. `tcp://vllm-host:5557`).
    /// Overrides the global `pub_port` in the Zmq transport config for this backend.
    pub zmq_pub_addr: Option<String>,
    /// ZMQ REQ address for event replay (e.g. `tcp://vllm-host:5558`).
    /// Overrides the global `replay_port` in the Zmq transport config for this backend.
    pub zmq_replay_addr: Option<String>,
    /// HTTP path used by GET /health to check this backend's liveness.
    /// Defaults to `/health`. For vLLM/Usagi backends use `/v1/health`.
    pub health_endpoint: Option<String>,
}

/// Auto-scaling configuration. Disabled by default.
#[derive(Debug, Deserialize, Clone, Default)]
#[serde(default)]
pub struct ScalingConfig {
    /// Enable auto-scaling. Default: false.
    pub enabled: bool,
    /// Cost threshold above which an instance is considered saturated.
    /// When all active instances reach this threshold, a new instance is activated.
    /// Default: 100_000.
    #[serde(default = "defaults::scale_up_threshold")]
    pub scale_up_threshold: u64,
    /// Scale down when average active cost across all active instances falls below
    /// `scale_down_threshold * scale_up_threshold`. Default: 0.2.
    #[serde(default = "defaults::scale_down_threshold")]
    pub scale_down_threshold: f64,
    /// Number of backends active at startup. Defaults to all configured backends.
    pub initial_active: Option<usize>,
}

#[derive(Debug, Deserialize, Clone, Default, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum DispatchMode {
    #[default]
    Direct,
    PushPull,
}

/// How the scheduler receives events from backends (e.g. cache eviction notifications).
#[derive(Debug, Deserialize, Clone, Default)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum EventTransportConfig {
    /// Backends call POST /event/{backend_id} on the scheduler.
    Http,
    /// Scheduler polls GET /events on each backend at a fixed interval.
    Poll {
        #[serde(default = "defaults::poll_interval_ms")]
        interval_ms: u64,
    },
    /// Scheduler connects a ZMQ SUB socket to each backend and receives cache events.
    /// Supports an optional REQ replay socket to recover missed events on startup.
    /// Per-backend addresses are configured in BackendConfig (zmq_pub_addr / zmq_replay_addr).
    /// If a backend has no per-backend address, the global pub_port / replay_port are used
    /// combined with the backend's hostname extracted from its addr URL.
    Zmq {
        /// Default ZMQ PUB port for backends without an explicit zmq_pub_addr. Default: 5557.
        #[serde(default = "defaults::zmq_pub_port")]
        pub_port: u16,
        /// Default ZMQ REQ port for replay. None means no replay on startup. Default: None.
        #[serde(default)]
        replay_port: Option<u16>,
        /// Connect timeout applied to both the SUB (live) and REQ (replay) ZMQ sockets,
        /// in milliseconds. Default: 60000 (60s).
        #[serde(default = "defaults::zmq_connect_timeout_ms")]
        connect_timeout_ms: u64,
        /// Max connect attempts for both the SUB and the startup replay socket.
        /// 0 means retry forever (with capped exponential backoff). Default: 0.
        #[serde(default)]
        max_retries: u32,
    },
    /// No event transport; on_backend_event is never called.
    #[default]
    None,
}

impl Config {
    pub fn from_file(path: &str) -> anyhow::Result<Self> {
        let content = std::fs::read_to_string(path)
            .map_err(|e| anyhow::anyhow!("cannot read config file '{}': {}", path, e))?;
        let cfg: Config = serde_yaml::from_str(&content)
            .map_err(|e| anyhow::anyhow!("invalid YAML in '{}': {}", path, e))?;
        Ok(cfg)
    }

    /// Call after `apply_cli_overrides`. Returns an error if the config is inconsistent.
    pub fn validate(&self) -> anyhow::Result<()> {
        if self.dispatch_mode == DispatchMode::Direct {
            for (i, b) in self.backends.iter().enumerate() {
                if b.endpoint.is_none() {
                    anyhow::bail!(
                        "backend[{}] ({:?}) requires an 'endpoint' field in Direct mode",
                        i,
                        b.addr
                    );
                }
            }
        }
        if self.request_paths.is_empty() {
            anyhow::bail!("request_paths must contain at least one path");
        }
        Ok(())
    }

    pub fn apply_cli_overrides(&mut self, cli: &Cli) {
        if let Some(addr) = &cli.listen {
            self.listen_addr = addr.clone();
        }
        if let Some(port) = cli.listen_port {
            self.listen_port = port;
        }
        if !cli.backend.is_empty() {
            self.backends = cli
                .backend
                .iter()
                .map(|addr| BackendConfig {
                    addr: addr.clone(),
                    name: None,
                    endpoint: cli.endpoint.clone(),
                    push_endpoint: cli.push_endpoint.clone(),
                    zmq_pub_addr: None,
                    zmq_replay_addr: None,
                    health_endpoint: None,
                })
                .collect();
        }
        if let Some(mode) = &cli.mode {
            self.dispatch_mode = match mode {
                DispatchModeArg::Direct => DispatchMode::Direct,
                DispatchModeArg::PushPull => DispatchMode::PushPull,
            };
        }
        if let Some(v) = cli.push_batch_size {
            self.push_batch_size = v;
        }
        if let Some(v) = cli.push_batch_timeout_ms {
            self.push_batch_timeout_ms = v;
        }
        if let Some(v) = cli.pull_batch_size {
            self.pull_batch_size = v;
        }
        if let Some(v) = cli.pull_timeout_ms {
            self.pull_timeout_ms = v;
        }
        if let Some(level) = &cli.log_level {
            self.log_level = Some(level.clone());
        }
        if !cli.request_path.is_empty() {
            self.request_paths = cli.request_path.clone();
        }
        if !cli.passthrough_path.is_empty() {
            self.passthrough_paths = cli.passthrough_path.clone();
        }
        if cli.scaling_enabled {
            self.scaling.enabled = true;
        }
        if let Some(v) = cli.scale_up_threshold {
            self.scaling.scale_up_threshold = v;
        }
        if let Some(v) = cli.scale_down_threshold {
            self.scaling.scale_down_threshold = v;
        }
        if let Some(v) = cli.initial_active {
            self.scaling.initial_active = Some(v);
        }
        // ZMQ port overrides
        if let Some(pub_port) = cli.zmq_pub_port {
            if let EventTransportConfig::Zmq {
                pub_port: ref mut p,
                ..
            } = self.event_transport
            {
                *p = pub_port;
            } else {
                self.event_transport = EventTransportConfig::Zmq {
                    pub_port,
                    replay_port: cli.zmq_replay_port,
                    connect_timeout_ms: defaults::zmq_connect_timeout_ms(),
                    max_retries: 0,
                };
            }
        }
        if let Some(replay_port) = cli.zmq_replay_port {
            if let EventTransportConfig::Zmq {
                replay_port: ref mut r,
                ..
            } = self.event_transport
            {
                *r = Some(replay_port);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::utils::cli::{Cli, DispatchModeArg};

    fn backend(addr: &str, endpoint: Option<&str>) -> BackendConfig {
        BackendConfig {
            addr: addr.to_string(),
            name: None,
            endpoint: endpoint.map(str::to_string),
            push_endpoint: None,
            zmq_pub_addr: None,
            zmq_replay_addr: None,
            health_endpoint: None,
        }
    }

    fn base_config(mode: DispatchMode, backends: Vec<BackendConfig>) -> Config {
        Config {
            listen_addr: "0.0.0.0".to_string(),
            listen_port: 8080,
            backends,
            plugin: None,
            dispatch_mode: mode,
            push_batch_size: 4,
            push_batch_timeout_ms: 100,
            pull_batch_size: 1,
            pull_timeout_ms: 5000,
            log_level: None,
            event_transport: EventTransportConfig::default(),
            request_paths: vec!["/request".to_string()],
            passthrough_paths: vec![],
            scaling: ScalingConfig::default(),
            max_body_size: defaults::max_body_size(),
        }
    }

    #[test]
    fn validate_direct_without_endpoint_fails() {
        let cfg = base_config(DispatchMode::Direct, vec![backend("http://b", None)]);
        assert!(cfg.validate().is_err());
    }

    #[test]
    fn validate_direct_with_endpoint_passes() {
        let cfg = base_config(
            DispatchMode::Direct,
            vec![backend("http://b", Some("/run"))],
        );
        assert!(cfg.validate().is_ok());
    }

    #[test]
    fn validate_pushpull_without_endpoint_passes() {
        let cfg = base_config(DispatchMode::PushPull, vec![backend("http://b", None)]);
        assert!(cfg.validate().is_ok());
    }

    #[test]
    fn validate_empty_backends_always_passes() {
        for mode in [DispatchMode::Direct, DispatchMode::PushPull] {
            let cfg = base_config(mode, vec![]);
            assert!(cfg.validate().is_ok());
        }
    }

    #[test]
    fn validate_empty_request_paths_fails() {
        let mut cfg = base_config(
            DispatchMode::Direct,
            vec![backend("http://b", Some("/run"))],
        );
        cfg.request_paths = vec![];
        assert!(cfg.validate().is_err());
    }

    fn empty_cli() -> Cli {
        Cli {
            config: "config.yaml".to_string(),
            listen: None,
            listen_port: None,
            backend: vec![],
            mode: None,
            push_batch_size: None,
            push_batch_timeout_ms: None,
            pull_batch_size: None,
            pull_timeout_ms: None,
            log_level: None,
            request_path: vec![],
            passthrough_path: vec![],
            scaling_enabled: false,
            scale_up_threshold: None,
            scale_down_threshold: None,
            initial_active: None,
            zmq_pub_port: None,
            zmq_replay_port: None,
            endpoint: None,
            push_endpoint: None,
            max_body_size: None,
        }
    }

    #[test]
    fn apply_cli_overrides_listen_addr() {
        let mut cfg = base_config(DispatchMode::Direct, vec![]);
        let mut cli = empty_cli();
        cli.listen = Some("127.0.0.1".to_string());
        cli.listen_port = Some(3000);
        cfg.apply_cli_overrides(&cli);
        assert_eq!(cfg.listen_addr, "127.0.0.1");
        assert_eq!(cfg.listen_port, 3000);
    }

    #[test]
    fn apply_cli_overrides_mode() {
        let mut cfg = base_config(DispatchMode::Direct, vec![]);
        let mut cli = empty_cli();
        cli.mode = Some(DispatchModeArg::PushPull);
        cfg.apply_cli_overrides(&cli);
        assert_eq!(cfg.dispatch_mode, DispatchMode::PushPull);
    }

    #[test]
    fn apply_cli_overrides_backends_replaces_all() {
        let mut cfg = base_config(
            DispatchMode::Direct,
            vec![backend("http://old", Some("/x"))],
        );
        let mut cli = empty_cli();
        cli.backend = vec!["http://new1".to_string(), "http://new2".to_string()];
        cfg.apply_cli_overrides(&cli);
        assert_eq!(cfg.backends.len(), 2);
        assert_eq!(cfg.backends[0].addr, "http://new1");
        assert_eq!(cfg.backends[1].addr, "http://new2");
    }

    #[test]
    fn apply_cli_empty_overrides_changes_nothing() {
        let mut cfg = base_config(DispatchMode::Direct, vec![backend("http://x", Some("/p"))]);
        cfg.apply_cli_overrides(&empty_cli());
        assert_eq!(cfg.listen_addr, "0.0.0.0");
        assert_eq!(cfg.listen_port, 8080);
        assert_eq!(cfg.dispatch_mode, DispatchMode::Direct);
        assert_eq!(cfg.backends.len(), 1);
    }

    #[test]
    fn apply_cli_request_paths_override() {
        let mut cfg = base_config(DispatchMode::Direct, vec![]);
        let mut cli = empty_cli();
        cli.request_path = vec![
            "/v1/completions".to_string(),
            "/v1/chat/completions".to_string(),
        ];
        cfg.apply_cli_overrides(&cli);
        assert_eq!(
            cfg.request_paths,
            vec!["/v1/completions", "/v1/chat/completions"]
        );
    }

    #[test]
    fn apply_cli_scaling_override() {
        let mut cfg = base_config(DispatchMode::Direct, vec![]);
        let mut cli = empty_cli();
        cli.scaling_enabled = true;
        cli.scale_up_threshold = Some(50_000);
        cfg.apply_cli_overrides(&cli);
        assert!(cfg.scaling.enabled);
        assert_eq!(cfg.scaling.scale_up_threshold, 50_000);
    }
}

mod defaults {
    pub fn wasm_pool_size() -> usize {
        1
    }

    pub fn listen_addr() -> String {
        "0.0.0.0".to_string()
    }

    pub fn listen_port() -> u16 {
        8080
    }
    pub fn push_batch_size() -> usize {
        16
    }
    pub fn push_batch_timeout_ms() -> u64 {
        100
    }
    pub fn pull_batch_size() -> usize {
        1
    }
    pub fn pull_timeout_ms() -> u64 {
        5000
    }

    pub fn max_body_size() -> usize {
        64 * 1024 * 1024
    }

    pub fn log_level() -> Option<String> {
        Some("info".to_string())
    }

    pub fn affinity_plugin_timeout_ms() -> u64 {
        5000
    }

    pub fn poll_interval_ms() -> u64 {
        1000
    }

    pub fn request_paths() -> Vec<String> {
        vec!["/request".to_string()]
    }

    pub fn scale_up_threshold() -> u64 {
        100_000
    }

    pub fn scale_down_threshold() -> f64 {
        0.2
    }

    pub fn zmq_pub_port() -> u16 {
        5557
    }

    pub fn zmq_connect_timeout_ms() -> u64 {
        60_000
    }
}
