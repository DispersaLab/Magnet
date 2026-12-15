use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use clap::Parser;
use csv::Writer;
use futures::StreamExt;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::Semaphore;

// --- CLI ---

#[derive(Parser)]
#[command(about = "Trace-based load generator for OpenAI-compatible LLM endpoints")]
struct Args {
    /// Path to trace file (trace_conv.json format)
    #[arg(long)]
    trace: PathBuf,

    /// Base URL of the vLLM server (e.g. http://host:8000)
    #[arg(long)]
    url: String,

    /// Model name as registered in vLLM
    #[arg(long)]
    model: String,

    /// Maximum number of concurrent in-flight requests (0 = unlimited)
    #[arg(long, default_value = "64")]
    max_concurrency: usize,

    /// Limit number of requests to replay (default: all)
    #[arg(long)]
    limit: Option<usize>,

    /// Output directory for CSV files
    #[arg(long, default_value = "results")]
    output: PathBuf,
}

// --- TRACE FORMAT ---

#[derive(Deserialize)]
struct TraceEntry {
    timestamp: String,
    data: TraceData,
}

#[derive(Deserialize)]
struct TraceData {
    prompt: String,
    generated_tokens: u32,
}

// --- OUTPUT ---

#[derive(Serialize)]
struct RequestRecord {
    request_id: usize,
    scheduled_offset_s: f64,
    send_delay_ms: f64, // time from scheduled to actual send (includes semaphore wait)
    ttft_ms: Option<f64>,
    latency_ms: f64,
    avg_itl_ms: Option<f64>,
    tpot_ms: Option<f64>,
    output_tokens: u32,
    error: String,
    prompt_tokens: Option<u64>,
    cached_tokens: Option<u64>,
}

// --- HELPERS ---

/// Parse "HH:MM:SS.ffffff" -> seconds as f64
fn parse_timestamp(ts: &str) -> f64 {
    let parts: Vec<&str> = ts.splitn(3, ':').collect();
    if parts.len() != 3 {
        return 0.0;
    }
    let h: f64 = parts[0].parse().unwrap_or(0.0);
    let m: f64 = parts[1].parse().unwrap_or(0.0);
    let s: f64 = parts[2].parse().unwrap_or(0.0);
    h * 3600.0 + m * 60.0 + s
}

fn mean(v: &[f64]) -> f64 {
    if v.is_empty() {
        return 0.0;
    }
    v.iter().sum::<f64>() / v.len() as f64
}

fn percentile(v: &mut Vec<f64>, p: f64) -> f64 {
    if v.is_empty() {
        return 0.0;
    }
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let idx = ((v.len() as f64 - 1.0) * p / 100.0).round() as usize;
    v[idx.min(v.len() - 1)]
}

// --- REQUEST ---

async fn send_request(
    client: Arc<reqwest::Client>,
    semaphore: Arc<Semaphore>,
    base_url: Arc<String>,
    model: Arc<String>,
    prompt: String,
    max_tokens: u32,
    request_id: usize,
    offset_s: f64,
    t0: Instant,
) -> RequestRecord {
    // Wait until scheduled time
    let target = Duration::from_secs_f64(offset_s);
    let elapsed = t0.elapsed();
    if target > elapsed {
        tokio::time::sleep(target - elapsed).await;
    }

    // Acquire concurrency slot
    let _permit = semaphore.acquire_owned().await.unwrap();
    let send_at = Instant::now();

    let send_delay_ms = (send_at.duration_since(t0).as_secs_f64() - offset_s).max(0.0) * 1000.0;

    let payload = serde_json::json!({
        "model": model.as_str(),
        "prompt": prompt,
        "max_tokens": max_tokens,
        "stream": true,
        "stream_options": {"include_usage": true}
    });

    let url = format!("{}/v1/completions", base_url);

    let mut first_token_at: Option<Instant> = None;
    let mut token_times: Vec<Instant> = Vec::new();
    let mut output_tokens: u32 = 0;
    let mut prompt_tokens = None;
    let mut cached_tokens = None;
    let mut error = String::new();

    match client.post(&url).json(&payload).send().await {
        Err(e) => {
            error = e.to_string();
        }
        Ok(resp) => {
            if !resp.status().is_success() {
                error = format!("HTTP {}", resp.status());
            } else {
                let mut buf: Vec<u8> = Vec::new();
                let mut stream = resp.bytes_stream();

                'outer: loop {
                    match stream.next().await {
                        None => break,
                        Some(Err(e)) => {
                            error = e.to_string();
                            break;
                        }
                        Some(Ok(bytes)) => {
                            buf.extend_from_slice(&bytes);

                            let mut consumed = 0;
                            while let Some(rel_pos) = buf[consumed..].iter().position(|&b| b == b'\n') {
                                let end = consumed + rel_pos;
                                let line = std::str::from_utf8(&buf[consumed..end])
                                    .unwrap_or("")
                                    .trim();
                                consumed = end + 1;

                                if !line.starts_with("data: ") {
                                    continue;
                                }
                                let data_str = &line[6..];
                                if data_str == "[DONE]" {
                                    break 'outer;
                                }

                                if let Ok(v) = serde_json::from_str::<Value>(data_str) {
                                    // Usagi sends usage in every chunk as a running total.
                                    // Update output_tokens each time; the last value is the final count.
                                    if let Some(usage) = v.get("usage").filter(|u| !u.is_null()) {
                                        if let Some(pt) = usage.get("prompt_tokens").and_then(Value::as_u64) {
                                            prompt_tokens = Some(pt);
                                        }
                                        if let Some(ct) = usage
                                            .pointer("/prompt_tokens_details/cached_tokens")
                                            .and_then(Value::as_u64)
                                        {
                                            cached_tokens = Some(ct);
                                        }
                                        if let Some(ct) = usage
                                            .get("completion_tokens")
                                            .and_then(Value::as_u64)
                                        {
                                            output_tokens = ct as u32;
                                        }
                                    }

                                    // Token content (incremental delta text for this chunk)
                                    let text = v
                                        .get("choices")
                                        .and_then(Value::as_array)
                                        .and_then(|a| a.first())
                                        .and_then(|c| c.get("text"))
                                        .and_then(Value::as_str)
                                        .unwrap_or("");

                                    if !text.is_empty() {
                                        let now = Instant::now();
                                        if first_token_at.is_none() {
                                            first_token_at = Some(now);
                                        }
                                        token_times.push(now);
                                    }
                                }
                            }
                            buf = buf[consumed..].to_vec();
                        }
                    }
                }
            }
        }
    }

    let end_at = Instant::now();
    let latency_ms = end_at.duration_since(send_at).as_secs_f64() * 1000.0;

    let ttft_ms = first_token_at
        .map(|t| t.duration_since(send_at).as_secs_f64() * 1000.0);

    // ITL: inter-token intervals
    let itls_ms: Vec<f64> = token_times
        .windows(2)
        .map(|w| w[1].duration_since(w[0]).as_secs_f64() * 1000.0)
        .collect();
    let avg_itl_ms = if itls_ms.is_empty() {
        None
    } else {
        Some(mean(&itls_ms))
    };

    // TPOT: decode time / (output_tokens - 1), i.e. excluding prefill
    if output_tokens == 0 {
        output_tokens = token_times.len() as u32;
    }
    let tpot_ms = if let Some(ftt) = first_token_at {
        if output_tokens > 1 {
            Some(
                end_at.duration_since(ftt).as_secs_f64() * 1000.0
                    / (output_tokens - 1) as f64,
            )
        } else {
            None
        }
    } else {
        None
    };

    RequestRecord {
        request_id,
        scheduled_offset_s: offset_s,
        send_delay_ms,
        ttft_ms,
        latency_ms,
        avg_itl_ms,
        tpot_ms,
        output_tokens,
        error,
        prompt_tokens,
        cached_tokens,
    }
}

// --- MAIN ---

#[tokio::main]
async fn main() -> Result<()> {
    let args = Args::parse();

    // Load and parse trace
    let raw_data = std::fs::read_to_string(&args.trace)
        .with_context(|| format!("Cannot read {:?}", args.trace))?;
    let raw: Vec<Value> = serde_json::from_str(&raw_data)?;

    let entries: Vec<TraceEntry> = raw
        .into_iter()
        .skip(1) // skip header {"Content-Type": "application/json"}
        .filter_map(|v| serde_json::from_value(v).ok())
        .collect();

    let entries = match args.limit {
        Some(n) => entries.into_iter().take(n).collect::<Vec<_>>(),
        None => entries,
    };

    println!("Replaying {} requests from trace", entries.len());
    println!("Target: {}", args.url);
    println!("Model:  {}", args.model);
    println!("Max concurrency: {}", args.max_concurrency);

    let client = Arc::new(
        reqwest::Client::builder()
            .timeout(Duration::from_secs(600))
            .build()?,
    );
    let concurrency = if args.max_concurrency == 0 {
        Semaphore::MAX_PERMITS
    } else {
        args.max_concurrency
    };
    let semaphore = Arc::new(Semaphore::new(concurrency));
    let base_url = Arc::new(args.url.trim_end_matches('/').to_string());
    let model = Arc::new(args.model.clone());

    let t0 = Instant::now();

    // Spawn all tasks — each waits for its scheduled time before proceeding
    let handles: Vec<_> = entries
        .into_iter()
        .enumerate()
        .map(|(i, entry)| {
            let offset_s = parse_timestamp(&entry.timestamp);
            tokio::spawn(send_request(
                Arc::clone(&client),
                Arc::clone(&semaphore),
                Arc::clone(&base_url),
                Arc::clone(&model),
                entry.data.prompt,
                entry.data.generated_tokens,
                i,
                offset_s,
                t0,
            ))
        })
        .collect();

    let mut results: Vec<RequestRecord> = Vec::with_capacity(handles.len());
    for handle in handles {
        results.push(handle.await?);
    }
    results.sort_by_key(|r| r.request_id);

    let total_duration = t0.elapsed().as_secs_f64();

    // Write per-request CSV
    std::fs::create_dir_all(&args.output)?;
    let req_path = args.output.join("requests.csv");
    {
        let mut wtr = Writer::from_path(&req_path)?;
        for r in &results {
            wtr.serialize(r)?;
        }
        wtr.flush()?;
    }

    // Aggregate
    let successful: Vec<&RequestRecord> = results.iter().filter(|r| r.error.is_empty()).collect();
    let n_total = results.len();
    let n_success = successful.len();
    let n_errors = n_total - n_success;

    let mut ttfts: Vec<f64> = successful.iter().filter_map(|r| r.ttft_ms).collect();
    let mut latencies: Vec<f64> = successful.iter().map(|r| r.latency_ms).collect();
    let itls: Vec<f64> = successful.iter().filter_map(|r| r.avg_itl_ms).collect();
    let mut tpots: Vec<f64> = successful.iter().filter_map(|r| r.tpot_ms).collect();
    let total_tokens: u64 = successful.iter().map(|r| r.output_tokens as u64).sum();

    let rps = n_success as f64 / total_duration;
    let tps = total_tokens as f64 / total_duration;

    let (cache_metrics_requests, cache_prompt_tokens, cache_cached_tokens) = successful
        .iter()
        .filter_map(|r| r.prompt_tokens.zip(r.cached_tokens))
        .filter(|&(prompt, cached)| prompt > 0 && cached <= prompt)
        .fold((0usize, 0u64, 0u64), |(n, p, c), (prompt, cached)| {
            (n + 1, p + prompt, c + cached)
        });
    let cache_hit_ratio = (cache_prompt_tokens > 0)
        .then(|| cache_cached_tokens as f64 / cache_prompt_tokens as f64);

    let summary: Vec<(&str, String)> = vec![
        ("n_total",          n_total.to_string()),
        ("n_success",        n_success.to_string()),
        ("n_errors",         n_errors.to_string()),
        ("duration_s",       format!("{:.3}", total_duration)),
        ("rps",              format!("{:.4}", rps)),
        ("tokens_per_s",     format!("{:.4}", tps)),
        ("ttft_mean_ms",     format!("{:.3}", mean(&ttfts))),
        ("ttft_p50_ms",      format!("{:.3}", percentile(&mut ttfts, 50.0))),
        ("ttft_p90_ms",      format!("{:.3}", percentile(&mut ttfts, 90.0))),
        ("ttft_p99_ms",      format!("{:.3}", percentile(&mut ttfts, 99.0))),
        ("latency_mean_ms",  format!("{:.3}", mean(&latencies))),
        ("latency_p50_ms",   format!("{:.3}", percentile(&mut latencies, 50.0))),
        ("latency_p90_ms",   format!("{:.3}", percentile(&mut latencies, 90.0))),
        ("latency_p99_ms",   format!("{:.3}", percentile(&mut latencies, 99.0))),
        ("itl_mean_ms",      format!("{:.3}", mean(&itls))),
        ("tpot_mean_ms",     format!("{:.3}", mean(&tpots))),
        ("tpot_p50_ms",      format!("{:.3}", percentile(&mut tpots, 50.0))),
        ("tpot_p90_ms",      format!("{:.3}", percentile(&mut tpots, 90.0))),
        ("tpot_p99_ms",      format!("{:.3}", percentile(&mut tpots, 99.0))),
        ("cache_metrics_requests", cache_metrics_requests.to_string()),
        ("cache_hit_ratio", cache_hit_ratio
            .map(|v| format!("{v:.6}"))
            .unwrap_or_default()),
    ];

    let sum_path = args.output.join("summary.csv");
    {
        let mut wtr = Writer::from_path(&sum_path)?;
        wtr.write_record(summary.iter().map(|(k, _)| *k))?;
        wtr.write_record(summary.iter().map(|(_, v)| v.as_str()))?;
        wtr.flush()?;
    }

    // Print summary
    println!("\n{}", "=".repeat(60));
    println!("RESULTS");
    println!("{}", "=".repeat(60));
    println!("  Total:      {}  |  Success: {}  |  Errors: {}", n_total, n_success, n_errors);
    println!("  Duration:   {:.2}s", total_duration);
    println!("  Throughput: {:.2} req/s  |  {:.1} tok/s", rps, tps);
    if let Some(ratio) = cache_hit_ratio {
        println!(
            "  Cache hit:  {:.2}% of prompt tokens (metrics for {}/{} successful requests)",
            ratio * 100.0, cache_metrics_requests, n_success,
        );
    } else {
        println!("  Cache hit:  N/A (no cache metrics)");
    }
    if !ttfts.is_empty() {
        println!(
            "  TTFT (ms):  mean={:.1}  p50={:.1}  p90={:.1}  p99={:.1}",
            mean(&ttfts),
            percentile(&mut ttfts, 50.0),
            percentile(&mut ttfts, 90.0),
            percentile(&mut ttfts, 99.0),
        );
    }
    if !latencies.is_empty() {
        println!(
            "  Lat  (ms):  mean={:.1}  p50={:.1}  p90={:.1}  p99={:.1}",
            mean(&latencies),
            percentile(&mut latencies, 50.0),
            percentile(&mut latencies, 90.0),
            percentile(&mut latencies, 99.0),
        );
    }
    if !tpots.is_empty() {
        println!(
            "  TPOT (ms):  mean={:.1}  p50={:.1}  p90={:.1}  p99={:.1}",
            mean(&tpots),
            percentile(&mut tpots, 50.0),
            percentile(&mut tpots, 90.0),
            percentile(&mut tpots, 99.0),
        );
    }
    println!();
    println!("  Per-request: {:?}", req_path);
    println!("  Summary:     {:?}", sum_path);

    Ok(())
}
