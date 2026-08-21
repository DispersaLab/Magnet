use clap::Parser;

#[derive(Parser, Clone, Debug)]
#[command(name = "load-generator", about = "Open-loop load generator for the social-network benchmark")]
pub struct Config {
    #[arg(long, default_value = "http://127.0.0.1:8085")]
    pub scheduler_url: String,

    #[arg(long, default_value_t = 100.0)]
    pub rate: f64,

    #[arg(long, default_value_t = 60)]
    pub duration: u64,

    /// Max concurrent flows
    #[arg(long, default_value_t = 50)]
    pub connections: usize,

    #[arg(long, default_value_t = 962)]
    pub users: u64,

    #[arg(long, default_value_t = 0.9)]
    pub zipf_s: f64,

    /// Warmup seconds (sent but not measured)
    #[arg(long, default_value_t = 0)]
    pub warmup: u64,

    /// Posts fetched per timeline request
    #[arg(long, default_value_t = 10)]
    pub timeline_size: usize,

    /// Append CSV results to this file
    #[arg(long)]
    pub output: Option<String>,

    #[arg(long, default_value = "unnamed")]
    pub experiment: String,
}
