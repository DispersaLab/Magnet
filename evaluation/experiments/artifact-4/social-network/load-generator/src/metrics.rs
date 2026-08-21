use anyhow::anyhow;
use hdrhistogram::Histogram;
use hdrhistogram::serialization::V2DeflateSerializer;
use hdrhistogram::serialization::interval_log::{IntervalLogWriterBuilder, Tag};
use serde::Deserialize;
use std::fs::{File, create_dir_all};
use std::path::Path;
use std::time::{Duration, SystemTime};
use std::fs::OpenOptions;
use std::io::Write;

#[derive(Deserialize, Default)]
pub struct SchedulerMetrics {
    pub cache_hits: Option<u64>,
    pub cache_misses: Option<u64>,
    pub cache_total: Option<u64>,
    pub cache_hit_ratio_pct: Option<f64>,
    pub load_imbalance_ratio: Option<f64>,
    pub requests_ok: Option<u64>,
    pub requests_failed: Option<u64>,
    pub plugin_score_avg_us: Option<f64>,
    pub plugin_score_count: Option<u64>,
    pub plugin_event_avg_us: Option<f64>,
    pub plugin_event_count: Option<u64>,
    pub ttfb_avg_us: Option<f64>,
    pub service_time_avg_us: Option<f64>,
}

pub struct Metrics {
    pub flow:       Histogram<u64>,
    pub timeline:   Histogram<u64>,
    pub post:       Histogram<u64>,
    pub image:      Histogram<u64>,
    pub errors:     u64,
    pub flows:      u64,
    pub bytes_sent: u64,
    pub bytes_recv: u64,
}

impl Metrics {
    pub fn new() -> Self {
        let make = || Histogram::<u64>::new_with_bounds(1, 60_000_000, 3).unwrap();
        Metrics {
            flow:       make(),
            timeline:   make(),
            post:       make(),
            image:      make(),
            errors:     0,
            flows:      0,
            bytes_sent: 0,
            bytes_recv: 0,
        }
    }

    pub fn merge(&mut self, other: &Metrics) {
        self.flow.add(&other.flow).unwrap();
        self.timeline.add(&other.timeline).unwrap();
        self.post.add(&other.post).unwrap();
        self.image.add(&other.image).unwrap();
        self.errors     += other.errors;
        self.flows      += other.flows;
        self.bytes_sent += other.bytes_sent;
        self.bytes_recv += other.bytes_recv;
    }
}

pub fn us_to_ms(us: u64) -> f64 {
    us as f64 / 1000.0
}

pub fn print_report(
    cfg: &crate::config::Config,
    m: &Metrics,
    elapsed_s: f64,
    sm: &SchedulerMetrics,
) {
    let sep = "─".repeat(56);
    println!("{sep}");
    println!(
        "  Experiment : {}   Rate: {} flow/s   Duration: {}s",
        cfg.experiment, cfg.rate as u64, cfg.duration
    );
    println!("{sep}");
    println!("  Throughput");
    println!(
        "    Flows completed : {}   Actual rate: {:.1} flow/s",
        m.flows,
        m.flows as f64 / elapsed_s
    );
    println!("    Errors          : {}", m.errors);
    if let (Some(ok), Some(fail)) = (sm.requests_ok, sm.requests_failed) {
        println!("    Scheduler reqs  : {} ok  {} failed", ok, fail);
    }

    println!();
    println!("  Flow latency (CO-corrected, timeline→posts→media)");
    println!(
        "    mean / p50  : {:.1} / {:.1} ms",
        us_to_ms(m.flow.mean() as u64),
        us_to_ms(m.flow.value_at_quantile(0.50))
    );
    println!(
        "    p75 / p90   : {:.1} / {:.1} ms",
        us_to_ms(m.flow.value_at_quantile(0.75)),
        us_to_ms(m.flow.value_at_quantile(0.90))
    );
    println!(
        "    p99 / p99.9 : {:.1} / {:.1} ms",
        us_to_ms(m.flow.value_at_quantile(0.99)),
        us_to_ms(m.flow.value_at_quantile(0.999))
    );

    println!();
    println!("  Phase latency (per-request, actual)");
    println!(
        "    Timeline  mean/p50/p99 : {:7.1} / {:7.1} / {:7.1} ms",
        us_to_ms(m.timeline.mean() as u64),
        us_to_ms(m.timeline.value_at_quantile(0.50)),
        us_to_ms(m.timeline.value_at_quantile(0.99))
    );
    println!(
        "    Get Post  mean/p50/p99 : {:7.1} / {:7.1} / {:7.1} ms",
        us_to_ms(m.post.mean() as u64),
        us_to_ms(m.post.value_at_quantile(0.50)),
        us_to_ms(m.post.value_at_quantile(0.99))
    );
    println!(
        "    Get Media mean/p50/p99 : {:7.1} / {:7.1} / {:7.1} ms",
        us_to_ms(m.image.mean() as u64),
        us_to_ms(m.image.value_at_quantile(0.50)),
        us_to_ms(m.image.value_at_quantile(0.99))
    );

    println!();
    println!("  Data transfer");
    println!(
        "    Sent     : {:.2} MB   ({:.1} KB/flow avg)",
        m.bytes_sent as f64 / 1_048_576.0,
        m.bytes_sent as f64 / 1024.0 / m.flows.max(1) as f64,
    );
    println!(
        "    Received : {:.2} MB   ({:.1} KB/flow avg)",
        m.bytes_recv as f64 / 1_048_576.0,
        m.bytes_recv as f64 / 1024.0 / m.flows.max(1) as f64,
    );

    if let (Some(ratio), Some(hits), Some(total), Some(misses)) = (
        sm.cache_hit_ratio_pct, sm.cache_hits, sm.cache_total, sm.cache_misses,
    ) {
        println!();
        println!("  Cache (from scheduler /metrics)");
        println!("    Hit ratio : {:.2}%  ({} hits / {} misses / {} total)", ratio, hits, misses, total);
    }

    if let Some(imb) = sm.load_imbalance_ratio {
        println!();
        println!("  Load distribution");
        println!("    Imbalance : {:.3}", imb);
    }

    if sm.plugin_score_avg_us.is_some() || sm.ttfb_avg_us.is_some() {
        println!();
        println!("  Scheduler internals");
        if let (Some(avg), Some(cnt)) = (sm.plugin_score_avg_us, sm.plugin_score_count) {
            println!("    Plugin score : {:.2} µs avg  ({} calls)", avg, cnt);
        }
        if let (Some(avg), Some(cnt)) = (sm.plugin_event_avg_us, sm.plugin_event_count) {
            println!("    Plugin event : {:.2} µs avg  ({} calls)", avg, cnt);
        }
        if let Some(ttfb) = sm.ttfb_avg_us {
            println!("    TTFB         : {:.2} µs avg", ttfb);
        }
        if let Some(st) = sm.service_time_avg_us {
            println!("    Service time : {:.2} µs avg", st);
        }
    }

    println!("{sep}");
}

pub fn write_csv(
    path: &str,
    cfg: &crate::config::Config,
    m: &Metrics,
    elapsed_s: f64,
    sm: &SchedulerMetrics,
    cache_capacity: &str,
    run_id: &str,
) -> anyhow::Result<()> {
    let file_exists = std::path::Path::new(path).exists();
    let mut f = OpenOptions::new().create(true).append(true).open(path)?;

    if !file_exists {
        writeln!(
            f,
            "experiment,cache_capacity,rate_target,duration,flows,actual_rate,errors,\
             flow_mean_ms,flow_p50_ms,flow_p75_ms,flow_p90_ms,flow_p99_ms,flow_p999_ms,\
             timeline_mean_ms,timeline_p50_ms,timeline_p99_ms,\
             post_mean_ms,post_p50_ms,post_p99_ms,\
             image_mean_ms,image_p50_ms,image_p99_ms,\
             bytes_sent_mb,bytes_recv_mb,\
             cache_hit_ratio_pct,cache_hits,cache_misses,cache_total,\
             load_imbalance,requests_ok,requests_failed,\
             plugin_score_avg_us,plugin_score_count,\
             plugin_event_avg_us,plugin_event_count,\
             ttfb_avg_us,service_time_avg_us,run_id"
        )?;
    }

    writeln!(
        f,
        "{},{},{},{},{},{:.1},{},\
         {:.1},{:.1},{:.1},{:.1},{:.1},{:.1},\
         {:.1},{:.1},{:.1},\
         {:.1},{:.1},{:.1},\
         {:.1},{:.1},{:.1},\
         {:.2},{:.2},\
         {},{},{},{},\
         {:.3},{},{},\
         {:.2},{},{:.2},{},{:.2},{:.2},{}",
        cfg.experiment,
        cache_capacity,
        cfg.rate as u64,
        cfg.duration,
        m.flows,
        m.flows as f64 / elapsed_s,
        m.errors,
        us_to_ms(m.flow.mean() as u64),
        us_to_ms(m.flow.value_at_quantile(0.50)),
        us_to_ms(m.flow.value_at_quantile(0.75)),
        us_to_ms(m.flow.value_at_quantile(0.90)),
        us_to_ms(m.flow.value_at_quantile(0.99)),
        us_to_ms(m.flow.value_at_quantile(0.999)),
        us_to_ms(m.timeline.mean() as u64),
        us_to_ms(m.timeline.value_at_quantile(0.50)),
        us_to_ms(m.timeline.value_at_quantile(0.99)),
        us_to_ms(m.post.mean() as u64),
        us_to_ms(m.post.value_at_quantile(0.50)),
        us_to_ms(m.post.value_at_quantile(0.99)),
        us_to_ms(m.image.mean() as u64),
        us_to_ms(m.image.value_at_quantile(0.50)),
        us_to_ms(m.image.value_at_quantile(0.99)),
        m.bytes_sent as f64 / 1_048_576.0,
        m.bytes_recv as f64 / 1_048_576.0,
        sm.cache_hit_ratio_pct.map(|v| format!("{:.2}", v)).unwrap_or_default(),
        sm.cache_hits.map(|v| v.to_string()).unwrap_or_default(),
        sm.cache_misses.map(|v| v.to_string()).unwrap_or_default(),
        sm.cache_total.map(|v| v.to_string()).unwrap_or_default(),
        sm.load_imbalance_ratio.unwrap_or(0.0),
        sm.requests_ok.map(|v| v.to_string()).unwrap_or_default(),
        sm.requests_failed.map(|v| v.to_string()).unwrap_or_default(),
        sm.plugin_score_avg_us.unwrap_or(0.0),
        sm.plugin_score_count.map(|v| v.to_string()).unwrap_or_default(),
        sm.plugin_event_avg_us.unwrap_or(0.0),
        sm.plugin_event_count.map(|v| v.to_string()).unwrap_or_default(),
        sm.ttfb_avg_us.unwrap_or(0.0),
        sm.service_time_avg_us.unwrap_or(0.0),
        run_id,
    )?;

    Ok(())
}

/// Write the run's histograms as an HDR interval log, one tagged entry per metric.
pub fn write_histogram_log(
    path: &str,
    m: &Metrics,
    start: SystemTime,
    duration: Duration,
) -> anyhow::Result<()> {
    if let Some(dir) = Path::new(path).parent() {
        create_dir_all(dir)?;
    }
    let mut file = File::create(path)?;
    let mut serializer = V2DeflateSerializer::new();
    let mut builder = IntervalLogWriterBuilder::new();
    builder.with_start_time(start);
    let mut writer = builder.begin_log_with(&mut file, &mut serializer)?;

    for (tag, hist) in [
        ("flow", &m.flow),
        ("timeline", &m.timeline),
        ("post", &m.post),
        ("image", &m.image),
    ] {
        writer
            .write_histogram(hist, Duration::ZERO, duration, Tag::new(tag))
            .map_err(|e| anyhow!("writing {tag} histogram: {e:?}"))?;
    }

    Ok(())
}
