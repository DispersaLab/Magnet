//! Per-request metrics collection.
//!
//! Records TTFT, total latency, and the serving instance for every completed
//! request into a CSV file.  The [`MetricsStream`] wrapper is placed around
//! the response byte-stream so that timings are derived from actual data
//! delivery, not from internal scheduler events.

use std::{
    fs::{File, OpenOptions},
    io::{BufWriter, Write},
    path::Path,
    pin::Pin,
    sync::{Arc, Mutex},
    task::{Context, Poll},
    time::{Instant, SystemTime, UNIX_EPOCH},
};

use actix_web::web::Bytes;
use log::{error, info};
use pin_project_lite::pin_project;
use tokio_stream::Stream;

/// Metrics Record
pub struct MetricsRecord {
    pub request_id: String,
    pub instance_id: usize,
    pub instance_addr: String,
    /// Unix epoch at the moment the request arrived at the scheduler (ms).
    pub timestamp_unix_ms: u128,
    /// Milliseconds from request arrival to first response byte.
    pub ttft_ms: f64,
    /// Milliseconds from request arrival to last response byte (or drop).
    pub latency_ms: f64,
}

/// Thread-safe, append-only CSV writer.
pub struct MetricsCollector {
    writer: Mutex<BufWriter<File>>,
}

impl MetricsCollector {
    /// Creates a new CSV file inside `dir` named
    /// `scheduler_metrics_<unix_ms>.csv` and writes the header row.
    pub fn new(dir: &Path) -> std::io::Result<Self> {
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis();
        let path = dir.join(format!("scheduler_metrics_{ts}.csv"));
        let file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&path)?;
        let mut writer = BufWriter::new(file);
        writeln!(
            writer,
            "request_id,instance_id,instance_addr,timestamp_unix_ms,ttft_ms,latency_ms"
        )?;
        writer.flush()?;
        info!("Metrics will be written to {}", path.display());
        Ok(Self {
            writer: Mutex::new(writer),
        })
    }

    pub fn record(&self, r: MetricsRecord) {
        match self.writer.lock() {
            Ok(mut w) => {
                if let Err(e) = writeln!(
                    w,
                    "{},{},{},{},{:.3},{:.3}",
                    r.request_id,
                    r.instance_id,
                    r.instance_addr,
                    r.timestamp_unix_ms,
                    r.ttft_ms,
                    r.latency_ms,
                ) {
                    error!("metrics write error: {e}");
                }
            }
            Err(e) => error!("metrics lock poisoned: {e}"),
        }
    }
}

pub struct MetricsContext {
    pub collector: Arc<MetricsCollector>,
    pub request_id: String,
    pub instance_id: usize,
    pub instance_addr: String,
    pub timestamp_unix_ms: u128,
    pub start: Instant,
}

/// Holds per-request timing state and records the final row on drop.
/// Kept as a plain (non-pinned) field inside [`MetricsStream`] so that
/// `pin_project_lite` does not conflict with the `Drop` impl.
struct MetricsOnDrop {
    ctx: Option<MetricsContext>,
    ttft_ms: Option<f64>,
    done: bool,
}

impl MetricsOnDrop {
    fn record_now(&mut self) {
        if self.done {
            return;
        }
        self.done = true;
        if let Some(ctx) = &self.ctx {
            let latency_ms = ctx.start.elapsed().as_secs_f64() * 1000.0;
            let ttft_ms = self.ttft_ms.unwrap_or(latency_ms);
            ctx.collector.record(MetricsRecord {
                request_id: ctx.request_id.clone(),
                instance_id: ctx.instance_id,
                instance_addr: ctx.instance_addr.clone(),
                timestamp_unix_ms: ctx.timestamp_unix_ms,
                ttft_ms,
                latency_ms,
            });
        }
    }
}

impl Drop for MetricsOnDrop {
    fn drop(&mut self) {
        // Fires when the stream is dropped before Poll::Ready(None) — i.e. the
        // client disconnected.  We record what we have so the row is still
        // present in the CSV.
        self.record_now();
    }
}

pin_project! {
    /// Wraps any `Stream<Item = Result<Bytes, E>>` and records TTFT and
    /// total latency per request.  When the inner `MetricsContext` is `None`
    /// this is a zero-overhead transparent pass-through.
    pub struct MetricsStream<S> {
        #[pin]
        inner: S,
        state: MetricsOnDrop,
    }
}

impl<S> MetricsStream<S> {
    pub fn new(inner: S, ctx: Option<MetricsContext>) -> Self {
        Self {
            inner,
            state: MetricsOnDrop {
                ctx,
                ttft_ms: None,
                done: false,
            },
        }
    }
}

impl<S, E> Stream for MetricsStream<S>
where
    S: Stream<Item = Result<Bytes, E>>,
{
    type Item = Result<Bytes, E>;

    fn poll_next(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        let this = self.project();
        let poll = this.inner.poll_next(cx);

        if this.state.ctx.is_none() {
            return poll;
        }

        // Record TTFT on the first non-empty successful chunk.
        if let Poll::Ready(Some(Ok(ref bytes))) = poll {
            if this.state.ttft_ms.is_none() && !bytes.is_empty() {
                let elapsed = this
                    .state
                    .ctx
                    .as_ref()
                    .unwrap()
                    .start
                    .elapsed()
                    .as_secs_f64()
                    * 1000.0;
                this.state.ttft_ms = Some(elapsed);
            }
        }

        // Record completion when the stream is exhausted; Drop handles early exit.
        if let Poll::Ready(None) = poll {
            this.state.record_now();
        }

        poll
    }
}
