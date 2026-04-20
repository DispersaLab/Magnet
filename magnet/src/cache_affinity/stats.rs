//! Runtime statistics for a KV cache listener instance.
//!
//! Designed to be held as `Arc<KVCacheStats>` and updated from the
//! listener loop. Counters are atomic; lifetime records use a Mutex.

use std::{
    fs::File,
    io::{BufWriter, Write},
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

use log::{error, info};
use tokio::sync::{Mutex, mpsc};

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum EvictionKind {
    /// LRU eviction via BlockRemoved.
    Removed,
    /// Bulk wipe via AllBlocksCleared.
    Cleared,
}

#[derive(Debug, Clone)]
pub struct LifetimeRecord {
    pub block_hash: u64,
    pub lifetime_seconds: f64,
    pub eviction: EvictionKind,
}

#[derive(Debug)]
pub struct KVCacheStats {
    /// Total individual block insertions.
    pub stored: AtomicU64,
    /// Total individual block removals (LRU only).
    pub removed: AtomicU64,
    /// Number of AllBlocksCleared events received.
    pub cleared: AtomicU64,
    /// Total lifetime records collected (removed + cleared).
    pub lifetimes_collected: AtomicU64,
    pub lifetime_records: Mutex<Vec<LifetimeRecord>>,
    /// Sender to the background CSV writer task. `None` if metrics are disabled.
    csv_tx: Option<mpsc::UnboundedSender<LifetimeRecord>>,
}

impl KVCacheStats {
    pub fn new(metrics_dir: Option<PathBuf>, instance_id: usize) -> Self {
        let csv_tx = metrics_dir.and_then(|dir| {
            let ts = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis();
            let path = dir.join(format!("kvcache_stats_{instance_id}_{ts}.csv"));
            match File::create(&path) {
                Err(e) => {
                    error!("Cannot create KVCache CSV {}: {e}", path.display());
                    None
                }
                Ok(file) => {
                    info!("KVCache stats will be written to {}", path.display());
                    let (tx, mut rx) = mpsc::unbounded_channel::<LifetimeRecord>();
                    let mut w = BufWriter::new(file);
                    let _ = writeln!(w, "block_hash,lifetime_seconds,eviction");
                    tokio::spawn(async move {
                        while let Some(r) = rx.recv().await {
                            let kind = match r.eviction {
                                EvictionKind::Removed => "removed",
                                EvictionKind::Cleared => "cleared",
                            };
                            if let Err(e) =
                                writeln!(w, "{},{:.6},{}", r.block_hash, r.lifetime_seconds, kind)
                            {
                                error!("KVCache CSV write error: {e}");
                            }
                        }
                        // rx closed → BufWriter dropped → flush
                    });
                    Some(tx)
                }
            }
        });

        Self {
            stored: AtomicU64::new(0),
            removed: AtomicU64::new(0),
            cleared: AtomicU64::new(0),
            lifetimes_collected: AtomicU64::new(0),
            lifetime_records: Mutex::new(Vec::new()),
            csv_tx,
        }
    }

    /// Register `count` newly stored blocks.
    #[inline]
    pub fn on_stored(&self, count: u64) {
        self.stored.fetch_add(count, Ordering::Relaxed);
    }

    /// Register a single LRU-evicted block with its observed lifetime.
    pub async fn on_removed(&self, block_hash: u64, lifetime_seconds: f64) {
        self.removed.fetch_add(1, Ordering::Relaxed);
        self.push_record(LifetimeRecord {
            block_hash,
            lifetime_seconds,
            eviction: EvictionKind::Removed,
        })
        .await;
    }

    /// Register all blocks wiped by an AllBlocksCleared event.
    /// `records` yields `(block_hash, lifetime_seconds)` for each live block.
    pub async fn on_cleared(&self, records: impl Iterator<Item = (u64, f64)>) {
        self.cleared.fetch_add(1, Ordering::Relaxed);
        let mut guard = self.lifetime_records.lock().await;
        for (block_hash, lifetime_seconds) in records {
            let record = LifetimeRecord {
                block_hash,
                lifetime_seconds,
                eviction: EvictionKind::Cleared,
            };
            if let Some(tx) = &self.csv_tx {
                let _ = tx.send(record.clone());
            }
            guard.push(record);
            self.lifetimes_collected.fetch_add(1, Ordering::Relaxed);
        }
    }

    async fn push_record(&self, record: LifetimeRecord) {
        if let Some(tx) = &self.csv_tx {
            let _ = tx.send(record.clone());
        }
        self.lifetime_records.lock().await.push(record);
        self.lifetimes_collected.fetch_add(1, Ordering::Relaxed);
    }

    pub async fn print_summary(&self, instance_id: &str) {
        info!("--- Summary for {} ---", instance_id);
        info!(
            "  Blocks stored:           {}",
            self.stored.load(Ordering::Relaxed)
        );
        info!(
            "  Blocks removed:          {}",
            self.removed.load(Ordering::Relaxed)
        );
        info!(
            "  AllBlocksCleared events: {}",
            self.cleared.load(Ordering::Relaxed)
        );
        info!(
            "  Lifetimes collected:     {}",
            self.lifetimes_collected.load(Ordering::Relaxed)
        );

        let records = self.lifetime_records.lock().await;

        if records.is_empty() {
            info!("  No lifetime data collected.");
            return;
        }

        let mut lifetimes: Vec<f64> = records.iter().map(|r| r.lifetime_seconds).collect();
        lifetimes.sort_by(f64::total_cmp);
        let n = lifetimes.len();

        let mean = lifetimes.iter().sum::<f64>() / n as f64;
        let p50 = lifetimes[(n as f64 * 0.50) as usize];
        let p90 = lifetimes[(n as f64 * 0.90) as usize];
        let p99 = lifetimes[(n as f64 * 0.99) as usize];

        info!("  Block lifetime (seconds):");
        info!("    mean = {:.3}", mean);
        info!("    p50  = {:.3}", p50);
        info!("    p90  = {:.3}", p90);
        info!("    p99  = {:.3}", p99);
        info!("    min  = {:.3}", lifetimes[0]);
        info!("    max  = {:.3}", lifetimes[n - 1]);

        let n_removed = records
            .iter()
            .filter(|r| r.eviction == EvictionKind::Removed)
            .count();
        let n_cleared = records
            .iter()
            .filter(|r| r.eviction == EvictionKind::Cleared)
            .count();
        info!("  Eviction breakdown:");
        info!("    removed (LRU):  {}", n_removed);
        info!("    cleared (bulk): {}", n_cleared);
    }
}
