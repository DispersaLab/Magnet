mod config;
mod flow;
mod generator;
mod metrics;

use anyhow::Result;
use clap::Parser;
use metrics::Metrics;
use reqwest::Client;

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::Semaphore;

#[tokio::main(flavor = "multi_thread")]
async fn main() -> Result<()> {
    let cfg = config::Config::parse();

    let client = Arc::new(
        Client::builder()
            .pool_max_idle_per_host(cfg.connections + 10)
            .timeout(Duration::from_secs(120))
            .build()?,
    );

    let total_flows = ((cfg.warmup + cfg.duration) as f64 * cfg.rate).ceil() as u64;

    println!(
        "[load-generator] experiment={} rate={} dur={}s warmup={}s connections={} users={} zipf_s={}",
        cfg.experiment, cfg.rate as u64, cfg.duration, cfg.warmup,
        cfg.connections, cfg.users, cfg.zipf_s
    );
    println!("[load-generator] target: {}/request", cfg.scheduler_url);
    println!();

    // t0 is the shared reference epoch for both token scheduling and warmup detection.
    let t0 = Instant::now();
    let warmup_end = t0 + Duration::from_secs(cfg.warmup);

    // Wall-clock id for this process invocation, so repeated runs of the same
    // (experiment, cache_capacity) can be told apart in the appended CSV.
    let run_id = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs()
        .to_string();

    let tokens = generator::generate_tokens(cfg.rate, total_flows, cfg.users, cfg.zipf_s, t0);

    let semaphore = Arc::new(Semaphore::new(cfg.connections));
    let scheduler_url = Arc::new(cfg.scheduler_url.clone());
    let timeline_size = cfg.timeline_size;

    let progress_ok  = Arc::new(AtomicU64::new(0));
    let progress_err = Arc::new(AtomicU64::new(0));

    // Progress printer: prints throughput every 5 seconds
    let prog_ok  = Arc::clone(&progress_ok);
    let prog_err = Arc::clone(&progress_err);
    let warmup_secs = cfg.warmup;
    let progress_handle = tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(5));
        interval.tick().await; // skip the immediate first tick
        let mut prev_ok: u64 = 0;
        let mut prev_err: u64 = 0;
        let mut elapsed_intervals: u64 = 0;
        loop {
            interval.tick().await;
            elapsed_intervals += 1;
            let ok  = prog_ok.load(Ordering::Relaxed);
            let err = prog_err.load(Ordering::Relaxed);
            let delta_ok  = ok.saturating_sub(prev_ok);
            let delta_err = err.saturating_sub(prev_err);
            let in_warmup = elapsed_intervals * 5 <= warmup_secs;
            let label = if in_warmup { "warmup" } else { "bench " };
            eprintln!(
                "[load-generator] [{label}] +{delta_ok} ok  +{delta_err} err  \
                 ({} ok/s)  total: {ok} ok {err} err",
                delta_ok / 5
            );
            prev_ok  = ok;
            prev_err = err;
        }
    });

    let shared_metrics = Arc::new(Mutex::new(Metrics::new()));

    // Spawn one task per flow. Each task sleeps until its scheduled time,
    // then acquires a semaphore slot, then executes the full flow.
    let handles: Vec<_> = tokens
        .into_iter()
        .map(|(intended_start, user_id)| {
            let client       = Arc::clone(&client);
            let semaphore    = Arc::clone(&semaphore);
            let url          = Arc::clone(&scheduler_url);
            let prog_ok      = Arc::clone(&progress_ok);
            let prog_err     = Arc::clone(&progress_err);
            let metrics_ref  = Arc::clone(&shared_metrics);

            tokio::spawn(async move {
                // Wait until the open-loop scheduled time.
                let now = Instant::now();
                if intended_start > now {
                    tokio::time::sleep(intended_start - now).await;
                }

                // Limit max concurrent flows.
                let _permit = semaphore.acquire_owned().await.unwrap();

                let in_warmup = intended_start < warmup_end;

                match flow::execute_flow(&client, &url, user_id, timeline_size).await {
                    Ok(result) => {
                        prog_ok.fetch_add(1, Ordering::Relaxed);
                        if !in_warmup {
                            // CO-corrected flow latency: time from intended start to completion.
                            let flow_us = intended_start.elapsed().as_micros() as u64;
                            let mut m = metrics_ref.lock().unwrap();
                            m.timeline.record(result.timeline_us).unwrap_or(());
                            for &us in &result.post_us {
                                m.post.record(us).unwrap_or(());
                            }
                            for &us in &result.image_us {
                                m.image.record(us).unwrap_or(());
                            }
                            m.flow.record(flow_us).unwrap_or(());
                            m.flows      += 1;
                            m.bytes_sent += result.bytes_sent;
                            m.bytes_recv += result.bytes_recv;
                        }
                    }
                    Err(e) => {
                        let n = prog_err.fetch_add(1, Ordering::Relaxed) + 1;
                        if n <= 20 {
                            eprintln!("[load-generator] flow error #{n}: {e}");
                        }
                        if !in_warmup {
                            metrics_ref.lock().unwrap().errors += 1;
                        }
                    }
                }
            })
        })
        .collect();

    // Wait for all tasks, but no longer than duration + 30s grace period.
    let deadline = tokio::time::Instant::from_std(
        t0 + Duration::from_secs(cfg.warmup + cfg.duration + 30),
    );
    for handle in handles {
        if tokio::time::timeout_at(deadline, handle).await.is_err() {
            break;
        }
    }
    progress_handle.abort();

    let elapsed = t0.elapsed().as_secs_f64();

    // Fetch scheduler /metrics.
    let sm = fetch_scheduler_metrics(&client, &cfg.scheduler_url).await;

    let m = shared_metrics.lock().unwrap();
    metrics::print_report(&cfg, &m, elapsed - cfg.warmup as f64, &sm);

    if let Some(path) = &cfg.output {
        let cache_capacity = std::env::var("CACHE_CAPACITY").unwrap_or_default();
        let window = elapsed - cfg.warmup as f64;
        metrics::write_csv(path, &cfg, &m, window, &sm, &cache_capacity, &run_id)?;
        println!("[load-generator] results appended to {path}");

        let hist_path = std::path::Path::new(path)
            .parent()
            .unwrap_or_else(|| std::path::Path::new("."))
            .join("hist")
            .join(format!("{}_{}_{}.hlog", cfg.experiment, cache_capacity, run_id));
        let hist_path = hist_path.to_string_lossy().into_owned();
        metrics::write_histogram_log(
            &hist_path,
            &m,
            std::time::SystemTime::now() - Duration::from_secs_f64(window),
            Duration::from_secs_f64(window),
        )?;
        println!("[load-generator] histograms written to {hist_path}");
    }

    Ok(())
}

async fn fetch_scheduler_metrics(client: &Client, base_url: &str) -> metrics::SchedulerMetrics {
    let url = format!("{base_url}/metrics");
    match client.get(&url).send().await {
        Ok(resp) if resp.status().is_success() => {
            resp.json::<metrics::SchedulerMetrics>().await.unwrap_or_default()
        }
        _ => metrics::SchedulerMetrics::default(),
    }
}
