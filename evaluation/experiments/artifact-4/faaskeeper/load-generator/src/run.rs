//! The measurement: one worker per session, each on its own h2 connection.
//!
//! Open loop: a worker sends at its scheduled deadline regardless of outstanding requests.
//! No semaphore, no bounded channel, no await on a completion between the deadline and the send.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use bytes::Bytes;
use serde_json::json;
use tokio::sync::mpsc::{self, UnboundedSender};
use tokio::time::sleep_until;

use crate::analyze;
use crate::client::{self, Completion, Sender, Target};
use crate::config::{Function, RunArgs};
use crate::payload;
use crate::record::{Clock, Fmt, Labels, Record};
use crate::schedule::{self, Schedule};

/// The generator kept its own schedule if it was never later than this.
const LAG_BUDGET_MS: f64 = 50.0;

pub const EXIT_FAILED_REQUESTS: i32 = 1;
pub const EXIT_FIFO_VIOLATION: i32 = 2;

struct Session {
    id: String,
    path: String,
}

struct Worker {
    session: Session,
    sender: Sender,
    url: String,
    data_b64: Arc<String>,
    function: Function,
    offsets: Vec<f64>,
    counter: Arc<AtomicU64>,
    blocked: Arc<AtomicU64>,
    clock: Clock,
    deadline: Instant,
    tx: UnboundedSender<Record>,
}

impl Worker {
    async fn run(mut self) {
        let lock_timestamp = self.clock.t0_wall as i64;

        for (seq, offset) in std::mem::take(&mut self.offsets).into_iter().enumerate() {
            let seq = seq as u64;
            sleep_until((self.clock.t0 + Duration::from_secs_f64(offset)).into()).await;

            let request_id = format!("{}-{seq:06}", self.session.id);
            let event = match self.function {
                Function::Writer => payload::write_event(
                    &request_id,
                    &self.session.id,
                    &self.session.path,
                    &self.data_b64,
                    false,
                ),
                Function::Distributor => payload::distributor_event(
                    &request_id,
                    &self.session.id,
                    &self.session.path,
                    &self.data_b64,
                    self.counter.fetch_add(1, Ordering::Relaxed),
                    lock_timestamp,
                ),
            };
            let body = Bytes::from(serde_json::to_vec(&event).expect("serializing the event"));

            let request = match client::build(&self.url, body) {
                Ok(request) => request,
                Err(e) => {
                    self.abandon(seq, &request_id, offset, e.to_string());
                    continue;
                }
            };
            if self.sender.is_closed() {
                self.blocked.fetch_add(1, Ordering::Relaxed);
                self.abandon(seq, &request_id, offset, "connection closed".into());
                continue;
            }

            // send_request enqueues synchronously, so stream ids follow this loop's order.
            let submit_ts = self.clock.now();
            let response = self.sender.send_request(request);

            let mut record = Record {
                session_id: self.session.id.clone(),
                seq,
                request_id,
                due_ts: self.clock.t0_wall + offset,
                submit_ts,
                complete_ts: None,
                exec_ts: None,
                start_ts: None,
                status: String::new(),
                detail: String::new(),
            };
            let (clock, deadline, tx) = (self.clock, self.deadline, self.tx.clone());

            tokio::spawn(async move {
                let completion = match tokio::time::timeout_at(deadline.into(), response).await {
                    Ok(Ok(response)) => client::read_completion(response).await,
                    Ok(Err(e)) => Completion::error(e.to_string()),
                    Err(_) => Completion {
                        status: "timeout".into(),
                        detail: "still outstanding at the drain cutoff".into(),
                        exec_ts: None,
                        start_ts: None,
                    },
                };
                if completion.status != "timeout" {
                    record.complete_ts = Some(clock.now());
                }
                record.exec_ts = completion.exec_ts;
                record.start_ts = completion.start_ts;
                record.status = completion.status;
                record.detail = completion.detail;
                let _ = tx.send(record);
            });
        }
    }

    /// Record a request that could not be handed to the connection.
    fn abandon(&self, seq: u64, request_id: &str, offset: f64, detail: String) {
        let now = self.clock.now();
        let _ = self.tx.send(Record {
            session_id: self.session.id.clone(),
            seq,
            request_id: request_id.to_string(),
            due_ts: self.clock.t0_wall + offset,
            submit_ts: now,
            complete_ts: Some(now),
            exec_ts: None,
            start_ts: None,
            status: "error".into(),
            detail,
        });
    }
}

/// Sequential: CreateNodeExecutor locks the parent, so parallel creates under one root contend.
async fn setup_writer(
    sessions: &[Session],
    senders: &mut [Sender],
    url: &str,
    data_b64: &str,
) -> Result<()> {
    for (session, sender) in sessions.iter().zip(senders.iter_mut()) {
        let event = payload::write_event(
            &format!("{}-setup", session.id),
            &session.id,
            &session.path,
            data_b64,
            true,
        );
        let completion =
            client::round_trip(sender, url, Bytes::from(serde_json::to_vec(&event)?))
                .await
                .with_context(|| format!("setup create_node for {}", session.path))?;
        if completion.status != "success" {
            anyhow::bail!(
                "setup create_node failed for {}: {} {}",
                session.path,
                completion.status,
                completion.detail
            );
        }
    }
    Ok(())
}

pub async fn main(args: RunArgs) -> Result<i32> {
    args.plan.validate()?;
    let plan = args.plan.clone();
    let schedule = Schedule::build(&plan);

    if let Some(path) = &args.emit_schedule {
        schedule::write(path, &schedule)?;
        println!("[load-generator] {} offset(s) -> {path}", schedule.total());
        return Ok(0);
    }

    let target = Target::parse(&args.scheduler_url)?;
    let url = target.url(&args.request_path);
    std::fs::create_dir_all(&args.out_dir)?;

    let planned = schedule.total();
    let data_b64 = Arc::new(payload::encode(&payload::random_data(plan.payload_size)));

    let sessions: Vec<Session> = (0..plan.sessions)
        .map(|i| Session {
            id: plan.session_id(i),
            path: plan.path(i),
        })
        .collect();

    println!(
        "[load-generator] {} pull={} {} arrivals={} sessions={} duration={}s payload={}B",
        args.function.as_str(),
        args.pull_label.as_str(),
        plan.describe(),
        plan.arrivals.as_str(),
        plan.sessions,
        Fmt(plan.window()),
        plan.payload_size,
    );
    println!(
        "[load-generator] {planned} request(s) over {} session(s), opening as many h2c connection(s)",
        plan.sessions
    );

    // Connect before t0: the first dispatch must not pay a handshake.
    let mut senders = Vec::with_capacity(plan.sessions);
    for _ in 0..plan.sessions {
        senders.push(client::connect(&target).await?);
    }
    if !client::health(&mut senders[0], &target.url("/health")).await {
        eprintln!("[load-generator] warning: /health did not answer 200; continuing anyway");
    }

    if !args.skip_setup && args.function == Function::Writer {
        println!("[load-generator] setup: creating {} node(s)", plan.sessions);
        setup_writer(&sessions, &mut senders, &url, &data_b64).await?;
    }

    let counter = Arc::new(AtomicU64::new(args.counter_base));
    let blocked = Arc::new(AtomicU64::new(0));
    let (tx, mut rx) = mpsc::unbounded_channel();

    let clock = Clock::start();
    let deadline = clock.t0 + Duration::from_secs_f64(plan.window() + args.drain_timeout);

    let workers: Vec<_> = sessions
        .into_iter()
        .zip(senders)
        .enumerate()
        .map(|(index, (session, sender))| {
            tokio::spawn(
                Worker {
                    session,
                    sender,
                    url: url.clone(),
                    data_b64: Arc::clone(&data_b64),
                    function: args.function,
                    offsets: schedule.for_session(index),
                    counter: Arc::clone(&counter),
                    blocked: Arc::clone(&blocked),
                    clock,
                    deadline,
                    tx: tx.clone(),
                }
                .run(),
            )
        })
        .collect();
    drop(tx);

    // Bounded by the drain deadline; needs no timeout of its own.
    let collector = tokio::spawn(async move {
        let mut records = Vec::with_capacity(planned as usize);
        while let Some(record) = rx.recv().await {
            records.push(record);
        }
        records
    });

    for worker in workers {
        worker.await?;
    }
    let mut records = collector.await?;
    records.sort_by(|a, b| (&a.session_id, a.seq).cmp(&(&b.session_id, b.seq)));

    write_outputs(&args, &records, clock, blocked.load(Ordering::Relaxed), planned)
}

fn write_outputs(
    args: &RunArgs,
    records: &[Record],
    clock: Clock,
    blocked: u64,
    planned: u64,
) -> Result<i32> {
    let plan = &args.plan;
    let labels = Labels {
        variant: format!("{}-{}", args.function.as_str(), args.pull_label.as_str()),
        function: args.function.as_str().to_string(),
        pull_mode: args.pull_label.as_str().to_string(),
        instances: args.instances,
        payload_size: plan.payload_size,
        rate: plan.mean_rate(),
        sessions: plan.sessions,
    };

    let csv_path = format!("{}/requests.csv", args.out_dir);
    crate::record::write_csv(&csv_path, &labels, records)?;

    let analysis = analyze::analyze(&labels, records, plan);
    std::fs::write(
        format!("{}/analysis.json", args.out_dir),
        serde_json::to_vec_pretty(&analysis.json)?,
    )?;

    let successes = records.iter().filter(|r| r.succeeded()).count();
    let outstanding = records.iter().filter(|r| r.status == "timeout").count();
    let window = analysis.json["window_s"].as_f64().unwrap_or(0.0);
    let throughput = analysis.json["throughput_rps"].as_f64().unwrap_or(0.0);
    let lag_p99 = analysis.json["dispatch_lag_ms"]["p99"].as_f64().unwrap_or(f64::NAN);

    let summary = json!({
        "variant": labels.variant,
        "function": labels.function,
        "pull_mode": labels.pull_mode,
        "instances": args.instances,
        "rate_offered": plan.mean_rate(),
        "rate_per_session": plan.mean_rate() / plan.sessions as f64,
        "profile": plan.profile.as_str(),
        "arrivals": plan.arrivals.as_str(),
        "amplitude": plan.amplitude,
        "period": plan.period,
        "duration": plan.window(),
        "payload_size": plan.payload_size,
        "sessions": plan.sessions,
        "requests_planned": planned,
        "requests_completed": records.len(),
        "requests_success": successes,
        "requests_failed": records.len() - successes,
        "requests_outstanding_at_cutoff": outstanding,
        "dispatch_blocked_count": blocked,
        "dispatch_lag_p99_ms": lag_p99,
        "fifo_exercised": analysis.json["fifo_exercised"],
        "window_s": window,
        "throughput_rps": throughput,
        "run_start_ts": clock.t0_wall,
        "run_end_ts": clock.now(),
        "run_id": plan.run_id,
        "scheduler_url": args.scheduler_url,
        "deployment_name": args.deployment_name,
        "region": args.region,
        "csv": csv_path,
    });
    std::fs::write(
        format!("{}/summary.json", args.out_dir),
        serde_json::to_vec_pretty(&summary)?,
    )?;

    let latency = &analysis.json["latency_ms"];
    let get = |v: &serde_json::Value| v.as_f64().unwrap_or(f64::NAN);
    println!(
        "[load-generator] {}/{} succeeded, {throughput:.2} req/s over {window:.1}s",
        successes,
        records.len()
    );
    println!(
        "[load-generator] latency ms  p50={:.1} p90={:.1} p99={:.1}",
        get(&latency["p50"]),
        get(&latency["p90"]),
        get(&latency["p99"])
    );
    println!(
        "[load-generator] fifo {} ({} violation(s), {})",
        analysis.json["fifo_verdict"].as_str().unwrap_or("?"),
        analysis.json["violations"].as_array().map(Vec::len).unwrap_or(0),
        if analysis.json["fifo_exercised"] == json!(true) {
            "exercised"
        } else {
            "NOT exercised: no session was ever concurrent with itself"
        }
    );
    println!(
        "[load-generator] harness {} (dispatch lag p99 {lag_p99:.1}ms, budget {LAG_BUDGET_MS:.0}ms)",
        analysis.json["harness_verdict"].as_str().unwrap_or("?")
    );
    if outstanding > 0 {
        println!("[load-generator] {outstanding} request(s) still outstanding at the drain cutoff");
    }
    println!("  {csv_path}");
    println!("  {}/summary.json", args.out_dir);

    if successes != records.len() || records.is_empty() {
        return Ok(EXIT_FAILED_REQUESTS);
    }
    if !analysis.fifo_pass {
        return Ok(EXIT_FIFO_VIOLATION);
    }
    Ok(0)
}
