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

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use tokio_stream::StreamExt;

    fn make_collector(dir_name: &str) -> (Arc<MetricsCollector>, std::path::PathBuf) {
        let dir = std::env::temp_dir().join(dir_name);
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let collector = Arc::new(MetricsCollector::new(&dir).unwrap());
        (collector, dir)
    }

    fn read_csv(dir: &std::path::Path) -> String {
        let entry = std::fs::read_dir(dir)
            .unwrap()
            .filter_map(|e| e.ok())
            .find(|e| {
                e.file_name()
                    .to_str()
                    .unwrap_or("")
                    .starts_with("scheduler_metrics_")
            })
            .expect("metrics file not found");
        std::fs::read_to_string(entry.path()).unwrap()
    }

    fn make_ctx(collector: Arc<MetricsCollector>) -> MetricsContext {
        MetricsContext {
            collector,
            request_id: "req-1".to_owned(),
            instance_id: 0,
            instance_addr: "10.0.0.1:8000".to_owned(),
            timestamp_unix_ms: 0,
            start: Instant::now(),
        }
    }

    #[test]
    fn collector_creates_file_with_header() {
        let (collector, dir) = make_collector("magnet_metrics_header");
        drop(collector);
        let content = read_csv(&dir);
        assert_eq!(
            content.lines().next().unwrap(),
            "request_id,instance_id,instance_addr,timestamp_unix_ms,ttft_ms,latency_ms"
        );
    }

    #[test]
    fn collector_record_appends_formatted_row() {
        let (collector, dir) = make_collector("magnet_metrics_row");
        collector.record(MetricsRecord {
            request_id: "req-xyz".to_owned(),
            instance_id: 3,
            instance_addr: "192.168.0.1:8080".to_owned(),
            timestamp_unix_ms: 1_000_000,
            ttft_ms: 12.345,
            latency_ms: 99.999,
        });
        drop(collector);
        let content = read_csv(&dir);
        assert!(content.contains("req-xyz,3,192.168.0.1:8080,1000000,12.345,99.999"));
    }

    #[tokio::test]
    async fn stream_no_ctx_passes_through() {
        let (collector, dir) = make_collector("magnet_metrics_norecord");
        let inner =
            tokio_stream::iter(vec![Ok::<Bytes, std::io::Error>(Bytes::from("hello"))]);
        let mut stream = MetricsStream::new(inner, None);
        assert_eq!(
            stream.next().await.unwrap().unwrap(),
            Bytes::from("hello")
        );
        assert!(stream.next().await.is_none());
        drop(stream);
        drop(collector);
        // No data row written — only the header.
        let content = read_csv(&dir);
        assert_eq!(content.lines().count(), 1);
    }

    #[tokio::test]
    async fn stream_records_row_on_exhaustion() {
        let (collector, dir) = make_collector("magnet_metrics_exhaust");
        let ctx = make_ctx(Arc::clone(&collector));
        let inner =
            tokio_stream::iter(vec![Ok::<Bytes, std::io::Error>(Bytes::from("chunk"))]);
        let mut stream = MetricsStream::new(inner, Some(ctx));
        stream.next().await; // data chunk
        stream.next().await; // Poll::Ready(None) → record_now
        drop(stream);
        drop(collector); // flushes BufWriter
        let csv = read_csv(&dir);
        let lines: Vec<&str> = csv.lines().collect();
        assert_eq!(lines.len(), 2);
        assert!(lines[1].starts_with("req-1,"));
    }

    #[tokio::test]
    async fn stream_records_row_on_drop() {
        let (collector, dir) = make_collector("magnet_metrics_drop");
        let ctx = make_ctx(Arc::clone(&collector));
        let inner = tokio_stream::iter(vec![
            Ok::<Bytes, std::io::Error>(Bytes::from("a")),
            Ok(Bytes::from("b")),
        ]);
        let mut stream = MetricsStream::new(inner, Some(ctx));
        stream.next().await; // consume one chunk, stream not exhausted
        drop(stream); // Drop impl fires record_now
        drop(collector);
        let content = read_csv(&dir);
        assert_eq!(content.lines().count(), 2); // header + one data row
    }

    #[tokio::test]
    async fn stream_does_not_double_record() {
        let (collector, dir) = make_collector("magnet_metrics_double");
        let ctx = make_ctx(Arc::clone(&collector));
        let inner =
            tokio_stream::iter(vec![Ok::<Bytes, std::io::Error>(Bytes::from("x"))]);
        let mut stream = MetricsStream::new(inner, Some(ctx));
        stream.next().await;
        stream.next().await; // Poll::Ready(None) → record_now, sets done=true
        drop(stream); // Drop → record_now is a no-op (done=true)
        drop(collector);
        let content = read_csv(&dir);
        assert_eq!(content.lines().count(), 2); // exactly one data row, not two
    }

    #[tokio::test]
    async fn stream_ttft_not_set_on_empty_chunk() {
        let (collector, _dir) = make_collector("magnet_metrics_empty_chunk");
        let ctx = make_ctx(Arc::clone(&collector));
        let inner = tokio_stream::iter(vec![
            Ok::<Bytes, std::io::Error>(Bytes::new()), // empty → must not trigger TTFT
            Ok(Bytes::from("data")),
        ]);
        let mut stream = MetricsStream::new(inner, Some(ctx));
        stream.next().await;
        assert!(stream.state.ttft_ms.is_none());
        stream.next().await; // real bytes → TTFT recorded
        assert!(stream.state.ttft_ms.is_some());
    }
}
