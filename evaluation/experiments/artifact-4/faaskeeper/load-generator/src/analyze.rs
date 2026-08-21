//! analysis.json: the FIFO verdict covers the system, the harness verdict covers the
//! generator's own schedule, and `fifo_exercised` counts the pairs the FIFO verdict ranged over.

use std::collections::BTreeMap;

use serde_json::{Value, json};

use crate::record::{Labels, Record};

/// Nearest-rank percentile over an already-sorted slice.
fn percentile(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return f64::NAN;
    }
    let k = ((p / 100.0 * sorted.len() as f64 + 0.5).round() as i64 - 1)
        .clamp(0, sorted.len() as i64 - 1) as usize;
    sorted[k]
}

fn stats(values: &mut Vec<f64>) -> Value {
    values.sort_by(|a, b| a.partial_cmp(b).unwrap());
    if values.is_empty() {
        return json!({});
    }
    json!({
        "p50": percentile(values, 50.0),
        "p90": percentile(values, 90.0),
        "p95": percentile(values, 95.0),
        "p99": percentile(values, 99.0),
        "min": values[0],
        "max": values[values.len() - 1],
        "mean": values.iter().sum::<f64>() / values.len() as f64,
    })
}

struct Grouped<'a>(BTreeMap<&'a str, Vec<&'a Record>>);

impl<'a> Grouped<'a> {
    fn by_session(records: &'a [Record]) -> Self {
        let mut map: BTreeMap<&str, Vec<&Record>> = BTreeMap::new();
        for record in records {
            map.entry(record.session_id.as_str()).or_default().push(record);
        }
        for group in map.values_mut() {
            group.sort_by_key(|r| r.seq);
        }
        Grouped(map)
    }
}

pub struct Analysis {
    pub json: Value,
    pub fifo_pass: bool,
}

pub fn analyze(labels: &Labels, records: &[Record], plan: &crate::config::Plan) -> Analysis {
    let grouped = Grouped::by_session(records);

    // start_ts is per request, taken as the backend begins it; exec_ts is one stamp per batch
    // and would make requests of the same batch compare equal.
    let ordered_on = if records.iter().any(|r| r.start_ts.is_some()) {
        "start_ts"
    } else {
        "complete_ts"
    };
    let key = |r: &Record| if ordered_on == "start_ts" { r.start_ts } else { r.complete_ts };

    let mut violations = Vec::new();
    let mut exercised = 0u64;
    for (session_id, group) in &grouped.0 {
        let mut previous: Option<(u64, f64)> = None;
        for record in group {
            if let (Some(ts), Some((prev_seq, prev_ts))) = (key(record), previous) {
                if ts < prev_ts {
                    let mut violation = serde_json::Map::new();
                    violation.insert("session_id".into(), json!(session_id));
                    violation.insert("seq".into(), json!(record.seq));
                    violation.insert("request_id".into(), json!(record.request_id));
                    violation.insert("previous_seq".into(), json!(prev_seq));
                    violation.insert(ordered_on.into(), json!(ts));
                    violation.insert(format!("previous_{ordered_on}"), json!(prev_ts));
                    violations.push(Value::Object(violation));
                }
            }
            if let Some(ts) = key(record) {
                previous = Some((record.seq, ts));
            }
        }
        // Concurrent with itself: dispatched before the previous one completed.
        for pair in group.windows(2) {
            if pair[0].complete_ts.is_none_or(|c| pair[1].submit_ts < c) {
                exercised += 1;
            }
        }
    }

    let mut latencies: Vec<f64> = records
        .iter()
        .filter(|r| r.succeeded())
        .filter_map(Record::latency_ms)
        .collect();
    let mut lags: Vec<f64> = records.iter().map(Record::dispatch_lag_ms).collect();

    let submit_min = records.iter().map(|r| r.submit_ts).fold(f64::MAX, f64::min);
    let complete_max = records
        .iter()
        .filter_map(|r| r.complete_ts)
        .fold(f64::MIN, f64::max);
    let window = if records.is_empty() || complete_max == f64::MIN {
        0.0
    } else {
        complete_max - submit_min
    };
    let successes = records.iter().filter(|r| r.succeeded()).count();

    let mut status_counts: BTreeMap<&str, usize> = BTreeMap::new();
    for record in records {
        *status_counts.entry(record.status.as_str()).or_default() += 1;
    }
    // Distributor arm: a reordering surfaces as this failure, not as an inverted timestamp.
    let not_committed = records
        .iter()
        .filter(|r| r.detail == "update_not_committed")
        .count();

    let lag_p99 = {
        let mut sorted = lags.clone();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap());
        percentile(&sorted, 99.0)
    };
    let harness_pass = lag_p99 < 50.0;

    let json = json!({
        "variant": labels.variant,
        "function": labels.function,
        "pull_mode": labels.pull_mode,
        "instances": labels.instances,
        "payload_size": labels.payload_size,
        "rate_offered": plan.mean_rate(),
        "profile": plan.profile.as_str(),
        "arrivals": plan.arrivals.as_str(),
        "amplitude": plan.amplitude,
        "period": plan.period,
        "rate_min": plan.mean_rate() * (1.0 - plan.amplitude),
        "rate_max": plan.mean_rate() * (1.0 + plan.amplitude),
        "sessions_configured": labels.sessions,
        "requests": records.len(),
        "requests_success": successes,
        "status_counts": status_counts,
        "update_not_committed": not_committed,
        "window_s": window,
        "throughput_rps": if window > 0.0 { successes as f64 / window } else { 0.0 },
        "latency_ms": stats(&mut latencies),
        "dispatch_lag_ms": stats(&mut lags),
        "harness_verdict": if harness_pass { "PASS" } else { "FAIL" },
        "fifo_verdict": if violations.is_empty() { "PASS" } else { "FAIL" },
        "fifo_ordered_on": ordered_on,
        "fifo_exercised": exercised > 0,
        "fifo_overlapping_pairs": exercised,
        "sessions": grouped.0.len(),
        "violations": violations,
    });

    Analysis {
        fifo_pass: violations.is_empty(),
        json,
    }
}
