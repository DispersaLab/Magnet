//! Background listener for cache affinity information from VLLM's event stream.

use std::{path::PathBuf, sync::Arc, time::Duration};

use actix_web::web::Bytes;
use anyhow::{Context, Result, anyhow, bail};
use dashmap::DashMap;
use log::{debug, error, info, warn};
use tokio::{task::JoinHandle, time::timeout};
use tokio_util::sync::CancellationToken;
use zeromq::{ReqSocket, Socket, SocketRecv, SocketSend, SubSocket, ZmqMessage};

use crate::cache_affinity::{
    kv_event::{KVCacheEvent, KVEventBatch},
    stats::KVCacheStats,
};

/// Everything vLLM reported when the block was first stored.
#[derive(Debug, Clone)]
pub struct BlockEntry {
    pub timestamp: f64, // Unix timestamp representing when the block was first stored.
    pub parent_block_hash: Option<u64>,
    pub token_ids: Vec<u32>,
    pub block_size: u32,
    pub lora_id: Option<u32>,
}

/// Listen to a VLLM event stream and maintain an in-memory map of block hash to BlockEntry for all currently cached blocks.
pub struct KVCacheListener {
    instance_ip: String,
    pub_port: u16,
    replay_port: u16,
    topic: String,
    blocks: Arc<DashMap<u64, BlockEntry>>,
    stats: Arc<KVCacheStats>,
    handler: Option<JoinHandle<()>>,
    cancellation: CancellationToken,
    summary_interval_secs: Option<u64>,
}

impl KVCacheListener {
    pub fn new(
        instance_id: usize,
        instance_ip: String,
        pub_port: u16,
        replay_port: u16,
        topic: String,
        summary_interval_secs: Option<u64>,
        metrics_dir: Option<PathBuf>,
    ) -> Self {
        let blocks = Arc::new(DashMap::new());
        let cancellation = CancellationToken::new();

        Self {
            instance_ip,
            pub_port,
            replay_port,
            topic,
            blocks,
            stats: Arc::new(KVCacheStats::new(metrics_dir, instance_id)),
            handler: None,
            cancellation,
            summary_interval_secs,
        }
    }

    pub fn start(&mut self) {
        let pub_addr = format!("tcp://{}:{}", self.instance_ip, self.pub_port);
        let replay_addr = format!("tcp://{}:{}", self.instance_ip, self.replay_port);
        let stats = self.stats.clone();
        let topic = self.topic.clone();
        let blocks = self.blocks.clone();
        let cancellation = self.cancellation.clone();
        let summary_interval_secs = self.summary_interval_secs;

        self.handler = Some(tokio::spawn(async move {
            if let Err(e) = run_zmq_loop(
                pub_addr,
                replay_addr,
                topic,
                blocks,
                stats,
                summary_interval_secs,
                cancellation,
            )
            .await
            {
                error!("Error in ZMQ loop: {:#}", e);
            }
        }));
    }

    pub fn shutdown(&self) {
        self.cancellation.cancel();
    }

    pub fn blocks(&self) -> Arc<DashMap<u64, BlockEntry>> {
        self.blocks.clone()
    }

    pub fn stats(&self) -> Arc<KVCacheStats> {
        self.stats.clone()
    }

    pub fn get_address(&self) -> String {
        self.instance_ip.clone()
    }
}

async fn run_zmq_loop(
    pub_addr: String,
    replay_addr: String,
    topic: String,
    blocks: Arc<DashMap<u64, BlockEntry>>,
    stats: Arc<KVCacheStats>,
    summary_interval_secs: Option<u64>,
    cancellation: CancellationToken,
) -> Result<()> {
    let mut sub = SubSocket::new();
    sub.connect(&pub_addr).await?;
    sub.subscribe(&topic).await?;

    let mut replay = ReqSocket::new();
    replay.connect(&replay_addr).await?;

    let mut summary_ticker =
        tokio::time::interval(Duration::from_secs(summary_interval_secs.unwrap_or(60)));

    info!("Connected to pub: {} and replay: {}", pub_addr, replay_addr);

    let mut last_seq: Option<u64> = None;
    loop {
        tokio::select! {
            msg = sub.recv() => {
                match msg {
                    Ok(msg) => {
                        if let Err(e) = handle_message(msg, &mut last_seq, &mut replay, &blocks, &stats).await {
                            warn!("Error handling message: {:#}", e);
                        }
                    },
                    Err(e) => warn!("Error receiving message: {}", e),
                }
            },

            _ = summary_ticker.tick() => {
                stats.print_summary(&format!("VLLM Instance {}", pub_addr)).await;
            }

            _ = cancellation.cancelled() => {
                info!("Shutting down...");
                break;
            }

            _ = tokio::signal::ctrl_c() => {
                info!("Shutting down...");
                break;
            }
        }
    }

    Ok(())
}

async fn handle_message(
    msg: ZmqMessage,
    last_seq: &mut Option<u64>,
    replay: &mut ReqSocket,
    blocks: &DashMap<u64, BlockEntry>,
    stats: &Arc<KVCacheStats>,
) -> Result<()> {
    // Frame 0: topic (empty for catch-all subscription) - we don't care about this :p
    // Frame 1: seq number as big-endian u64
    // Frame 2: msgpack-encoded KVEventBatch

    let seq_frame = msg.get(1).context("Missing seq frame")?;
    if seq_frame.len() != 8 {
        bail!("Invalid seq frame length: {}", seq_frame.len());
    }

    let seq = u64::from_be_bytes(
        seq_frame
            .to_vec()
            .try_into()
            .map_err(|_| anyhow!("seq frame not 8 bytes"))?,
    );

    let payload = msg.get(2).context("Missing payload frame")?;

    // If we have a last_seq and the new seq is not exactly last_seq + 1, we need to replay from last_seq + 1 to seq - 1.
    if let Some(last) = *last_seq {
        if seq != last + 1 {
            warn!(
                "Detected gap in event stream: last_seq = {}, new_seq = {}. Initiating replay...",
                last, seq
            );
            replay_helper(replay, blocks, last + 1, seq - 1, stats).await?;
        }
    }

    *last_seq = Some(seq);

    match rmp_serde::from_slice::<KVEventBatch>(payload) {
        Ok(batch) => apply_batch(&batch, blocks, stats).await,
        Err(e) => {
            warn!(
                "Failed to deserialize batch for seq {}: {}, payload={:?}",
                seq, e, payload
            );
        }
    }

    Ok(())
}

async fn replay_helper(
    replay: &mut ReqSocket,
    blocks: &DashMap<u64, BlockEntry>,
    from_seq: u64,
    to_seq: u64,
    stats: &Arc<KVCacheStats>,
) -> Result<()> {
    replay
        .send(ZmqMessage::from(Bytes::copy_from_slice(
            &from_seq.to_be_bytes(),
        )))
        .await?;

    loop {
        let msg = timeout(Duration::from_millis(500), replay.recv()).await;

        match msg {
            Err(_) => {
                warn!("Replay timed out, retrying...");
                break;
            }
            Ok(Err(e)) => return Err(e.into()),
            Ok(Ok(msg)) => {
                let seq_frame = msg.get(0).context("Missing seq frame")?;
                if seq_frame.len() != 8 {
                    error!("Invalid seq frame length: {}", seq_frame.len());
                    break;
                }

                let seq = u64::from_be_bytes(
                    seq_frame
                        .to_vec()
                        .try_into()
                        .map_err(|_| anyhow!("Failed to parse seq frame"))?,
                );

                if let Some(payload) = msg.get(1) {
                    match rmp_serde::from_slice::<KVEventBatch>(payload) {
                        Ok(batch) => apply_batch(&batch, blocks, stats).await,
                        Err(e) => {
                            warn!(
                                "Failed to deserialize batch for seq {}: {}, retrying...",
                                seq, e
                            );
                            break;
                        }
                    }
                }

                if seq >= to_seq {
                    info!("Replay completed up to seq {}", seq);
                    break;
                }
            }
        }
    }
    Ok(())
}

async fn apply_batch(
    batch: &KVEventBatch,
    blocks: &DashMap<u64, BlockEntry>,
    stats: &Arc<KVCacheStats>,
) {
    for event in &batch.events {
        match event {
            KVCacheEvent::BlockStored(e) => {
                let bs = e.block_size as usize;
                for (i, &block_hash) in e.block_hashes.iter().enumerate() {
                    let start = i * bs;
                    let end = (start + bs).min(e.token_ids.len());
                    blocks.insert(
                        block_hash,
                        BlockEntry {
                            timestamp: batch.timestamp,
                            parent_block_hash: e.parent_block_hash,
                            token_ids: e.token_ids[start..end].to_vec(),
                            block_size: e.block_size,
                            lora_id: e.lora_id,
                        },
                    );
                }
                stats.on_stored(e.block_hashes.len() as u64);
                debug!("Stored {} blocks", e.block_hashes.len());
            }
            KVCacheEvent::BlockRemoved(e) => {
                for &block_hash in &e.block_hashes {
                    if let Some((_, entry)) = blocks.remove(&block_hash) {
                        stats
                            .on_removed(block_hash, batch.timestamp - entry.timestamp)
                            .await;
                    }
                }
                debug!("Removed {} blocks", e.block_hashes.len());
            }
            KVCacheEvent::AllBlocksCleared(_) => {
                stats
                    .on_cleared(
                        blocks
                            .iter()
                            .map(|e| (*e.key(), batch.timestamp - e.value().timestamp)),
                    )
                    .await;
                blocks.clear();
                debug!("Cleared all blocks");
            }
        }
    }
}
