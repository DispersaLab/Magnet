use clap::{Args, Parser, Subcommand, ValueEnum};

use crate::record::Fmt;

#[derive(Parser)]
#[command(
    name = "load-generator",
    about = "Open-loop, per-session load generator for the FaaSKeeper x Magnet experiment"
)]
pub struct Cli {
    #[command(subcommand)]
    pub command: Command,
}

#[derive(Subcommand)]
pub enum Command {
    /// Prepare the distributor arm's nodes: state-table item + user-storage object.
    Seed(SeedArgs),
    /// Run the measurement.
    Run(RunArgs),
}

#[derive(Copy, Clone, PartialEq, Eq, ValueEnum)]
pub enum Function {
    Writer,
    Distributor,
}

impl Function {
    pub fn as_str(&self) -> &'static str {
        match self {
            Function::Writer => "writer",
            Function::Distributor => "distributor",
        }
    }
}

#[derive(Copy, Clone, ValueEnum)]
pub enum PullLabel {
    Pushonly,
    Pullpush,
}

impl PullLabel {
    pub fn as_str(&self) -> &'static str {
        match self {
            PullLabel::Pushonly => "pushonly",
            PullLabel::Pullpush => "pullpush",
        }
    }
}

#[derive(Copy, Clone, PartialEq, Eq, ValueEnum)]
pub enum Profile {
    Constant,
    Sine,
}

impl Profile {
    pub fn as_str(&self) -> &'static str {
        match self {
            Profile::Constant => "constant",
            Profile::Sine => "sine",
        }
    }
}

#[derive(Copy, Clone, PartialEq, Eq, ValueEnum)]
pub enum Arrivals {
    Deterministic,
    Poisson,
}

impl Arrivals {
    pub fn as_str(&self) -> &'static str {
        match self {
            Arrivals::Deterministic => "deterministic",
            Arrivals::Poisson => "poisson",
        }
    }
}

/// Shared by both subcommands: with `--run-id` these fix the exact set of request ids.
#[derive(Args, Clone)]
pub struct Plan {
    /// Run identifier; must be identical for `seed` and `run` of the same run.
    #[arg(long)]
    pub run_id: String,

    #[arg(long, default_value_t = 4)]
    pub sessions: usize,

    /// Aggregate offered rate in req/s, split evenly across the sessions. Constant profile only.
    #[arg(long, default_value_t = 1.0)]
    pub rate: f64,

    #[arg(long, value_enum, default_value_t = Profile::Constant)]
    pub profile: Profile,

    #[arg(long, value_enum, default_value_t = Arrivals::Deterministic)]
    pub arrivals: Arrivals,

    /// Mean aggregate rate of the sine profile.
    #[arg(long, default_value_t = 0.0)]
    pub rate_mean: f64,

    /// Relative amplitude of the sine profile, 0 to 1.
    #[arg(long, default_value_t = 0.0)]
    pub amplitude: f64,

    /// Seconds per cycle of the sine profile.
    #[arg(long, default_value_t = 0.0)]
    pub period: f64,

    /// Cycles to run; the sine profile takes its length from this instead of --duration.
    #[arg(long, default_value_t = 0.0)]
    pub cycles: f64,

    /// Measurement window of the constant profile.
    #[arg(long, default_value_t = 30.0)]
    pub duration: f64,

    #[arg(long, default_value_t = 65536)]
    pub payload_size: usize,
}

impl Plan {
    pub fn session_id(&self, i: usize) -> String {
        format!("{}-sess-{:04}", self.run_id, i)
    }

    pub fn path(&self, i: usize) -> String {
        format!("/{}", self.session_id(i))
    }

    pub fn mean_rate(&self) -> f64 {
        match self.profile {
            Profile::Constant => self.rate,
            Profile::Sine => self.rate_mean,
        }
    }

    /// Measurement window; the sine profile takes it from cycles * period.
    pub fn window(&self) -> f64 {
        match self.profile {
            Profile::Constant => self.duration,
            Profile::Sine => self.cycles * self.period,
        }
    }

    pub fn describe(&self) -> String {
        match self.profile {
            Profile::Constant => format!("constant rate={}", Fmt(self.rate)),
            Profile::Sine => format!(
                "sine mean={} amplitude={} period={}s cycles={} ({}..{} req/s)",
                Fmt(self.rate_mean),
                Fmt(self.amplitude),
                Fmt(self.period),
                Fmt(self.cycles),
                Fmt(self.rate_mean * (1.0 - self.amplitude)),
                Fmt(self.rate_mean * (1.0 + self.amplitude)),
            ),
        }
    }

    pub fn validate(&self) -> anyhow::Result<()> {
        if self.sessions < 1 {
            anyhow::bail!("--sessions must be at least 1");
        }
        match self.profile {
            Profile::Constant => {
                if self.rate <= 0.0 {
                    anyhow::bail!("--rate must be positive");
                }
                if self.duration <= 0.0 {
                    anyhow::bail!("--duration must be positive");
                }
                if self.rate_mean > 0.0 || self.amplitude > 0.0 || self.period > 0.0
                    || self.cycles > 0.0
                {
                    anyhow::bail!(
                        "--rate-mean/--amplitude/--period/--cycles require --profile sine"
                    );
                }
            }
            Profile::Sine => {
                if self.rate_mean <= 0.0 {
                    anyhow::bail!("--rate-mean must be positive with --profile sine");
                }
                if !(0.0..=1.0).contains(&self.amplitude) {
                    anyhow::bail!("--amplitude must be between 0 and 1");
                }
                if self.period <= 0.0 {
                    anyhow::bail!("--period must be positive with --profile sine");
                }
                if self.cycles <= 0.0 {
                    anyhow::bail!("--cycles must be positive with --profile sine");
                }
            }
        }
        Ok(())
    }
}

#[derive(Args)]
pub struct RunArgs {
    #[arg(long, value_enum)]
    pub function: Function,

    #[arg(long, value_enum)]
    pub pull_label: PullLabel,

    #[arg(long)]
    pub scheduler_url: String,

    #[arg(long, default_value = "/request")]
    pub request_path: String,

    #[command(flatten)]
    pub plan: Plan,

    /// Backends configured in Magnet; recorded for labeling and the concurrency check.
    #[arg(long, default_value_t = 1)]
    pub instances: usize,

    /// First system counter assigned to a measured request (distributor arm).
    #[arg(long, default_value_t = 2)]
    pub counter_base: u64,

    /// How long to keep waiting for completions after the dispatch window closes.
    #[arg(long, default_value_t = 60.0)]
    pub drain_timeout: f64,

    /// Skip the writer arm's create_node phase.
    #[arg(long)]
    pub skip_setup: bool,

    /// Write the generated arrival offsets here and exit without sending anything.
    #[arg(long)]
    pub emit_schedule: Option<String>,

    #[arg(long)]
    pub out_dir: String,

    /// Recorded in summary.json only.
    #[arg(long, default_value = "dev")]
    pub deployment_name: String,

    #[arg(long, default_value = "us-east-1")]
    pub region: String,
}

#[derive(Args)]
pub struct SeedArgs {
    #[command(flatten)]
    pub plan: Plan,

    #[arg(long, default_value = "dev")]
    pub deployment_name: String,

    #[arg(long, default_value = "us-east-1")]
    pub region: String,

    /// Discovered from the deployment name when omitted.
    #[arg(long)]
    pub data_bucket: Option<String>,

    #[arg(long, default_value_t = 2)]
    pub counter_base: u64,

    /// Write the serialized node object here instead of touching AWS.
    #[arg(long)]
    pub emit_object: Option<String>,

    /// Write the generated arrival offsets here and exit without touching AWS.
    #[arg(long)]
    pub emit_schedule: Option<String>,

    /// How many nodes to seed at once.
    #[arg(long, default_value_t = 16)]
    pub concurrency: usize,
}
