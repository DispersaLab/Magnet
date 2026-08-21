//! One row per request, plus the wall-clock anchor the timestamps are expressed on.

use std::time::{Instant, SystemTime, UNIX_EPOCH};

use anyhow::Result;

pub const CSV_FIELDS: [&str; 19] = [
    "variant",
    "function",
    "pull_mode",
    "instances",
    "payload_size",
    "rate",
    "sessions",
    "session_id",
    "seq",
    "request_id",
    "due_ts",
    "submit_ts",
    "complete_ts",
    "exec_ts",
    "start_ts",
    "latency_ms",
    "dispatch_lag_ms",
    "status",
    "detail",
];

/// Wall-clock timestamps derived from a monotonic clock anchored once at t0.
#[derive(Copy, Clone)]
pub struct Clock {
    pub t0: Instant,
    pub t0_wall: f64,
}

impl Clock {
    pub fn start() -> Self {
        Clock {
            t0: Instant::now(),
            t0_wall: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs_f64(),
        }
    }

    pub fn wall(&self, at: Instant) -> f64 {
        self.t0_wall + at.duration_since(self.t0).as_secs_f64()
    }

    pub fn now(&self) -> f64 {
        self.wall(Instant::now())
    }
}

#[derive(Clone)]
pub struct Labels {
    pub variant: String,
    pub function: String,
    pub pull_mode: String,
    pub instances: usize,
    pub payload_size: usize,
    pub rate: f64,
    pub sessions: usize,
}

pub struct Record {
    pub session_id: String,
    pub seq: u64,
    pub request_id: String,
    pub due_ts: f64,
    pub submit_ts: f64,
    pub complete_ts: Option<f64>,
    pub exec_ts: Option<f64>,
    pub start_ts: Option<f64>,
    pub status: String,
    pub detail: String,
}

impl Record {
    pub fn latency_ms(&self) -> Option<f64> {
        self.complete_ts.map(|c| (c - self.submit_ts) * 1000.0)
    }

    pub fn dispatch_lag_ms(&self) -> f64 {
        (self.submit_ts - self.due_ts) * 1000.0
    }

    pub fn succeeded(&self) -> bool {
        self.status == "success"
    }

    fn row(&self, l: &Labels) -> [String; 19] {
        [
            l.variant.clone(),
            l.function.clone(),
            l.pull_mode.clone(),
            l.instances.to_string(),
            l.payload_size.to_string(),
            Fmt(l.rate).to_string(),
            l.sessions.to_string(),
            self.session_id.clone(),
            self.seq.to_string(),
            self.request_id.clone(),
            format!("{:.6}", self.due_ts),
            format!("{:.6}", self.submit_ts),
            self.complete_ts.map(|v| format!("{v:.6}")).unwrap_or_default(),
            self.exec_ts.map(|v| format!("{v:.6}")).unwrap_or_default(),
            self.start_ts.map(|v| format!("{v:.6}")).unwrap_or_default(),
            self.latency_ms().map(|v| format!("{v:.3}")).unwrap_or_default(),
            format!("{:.3}", self.dispatch_lag_ms()),
            self.status.clone(),
            self.detail.clone(),
        ]
    }
}

/// Printf `%g`-alike: `50` and `0.5`, not `50.000000`.
pub struct Fmt(pub f64);

impl std::fmt::Display for Fmt {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if self.0.fract() == 0.0 {
            write!(f, "{}", self.0 as i64)
        } else {
            write!(f, "{}", self.0)
        }
    }
}

pub fn write_csv(path: &str, labels: &Labels, records: &[Record]) -> Result<()> {
    let mut writer = csv::Writer::from_path(path)?;
    writer.write_record(CSV_FIELDS)?;
    for record in records {
        writer.write_record(record.row(labels))?;
    }
    writer.flush()?;
    Ok(())
}
