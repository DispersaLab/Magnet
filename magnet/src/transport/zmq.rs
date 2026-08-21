use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result, anyhow, bail};
use bytes::Bytes;
use log::{error, info, warn};
use tokio::time::timeout;
use zeromq::{ReqSocket, Socket, SocketOptions, SocketRecv, SocketSend, SubSocket, ZmqMessage};

use crate::affinity::AffinityStrategy;
use crate::utils::config::BackendConfig;

/// Extract the hostname from a URL like `http://host:port/path` → `host`.
fn extract_host(addr: &str) -> Option<String> {
    // Strip scheme
    let without_scheme = addr
        .strip_prefix("https://")
        .or_else(|| addr.strip_prefix("http://"))
        .unwrap_or(addr);
    // Take only host (before first '/' or ':')
    let host_port = without_scheme.split('/').next()?;
    let host = host_port.split(':').next()?;
    if host.is_empty() {
        None
    } else {
        Some(host.to_string())
    }
}

/// Spawn one ZMQ task per backend that has a valid PUB address.
///
/// For each backend:
/// - `zmq_pub_addr` field takes precedence over `{host}:{default_pub_port}`
/// - `zmq_replay_addr` field takes precedence over `{host}:{default_replay_port}`
///
/// If `default_pub_port` is set, backends without an explicit `zmq_pub_addr`
/// get `tcp://{backend_host}:{default_pub_port}`.
pub fn spawn(
    backends: &[Arc<crate::routing::instance::BackendState>],
    backend_configs: &[BackendConfig],
    default_pub_port: u16,
    default_replay_port: Option<u16>,
    connect_timeout: Duration,
    max_retries: u32,
    affinity: Arc<dyn AffinityStrategy>,
) {
    for (backend, cfg) in backends.iter().zip(backend_configs.iter()) {
        let pub_addr = match &cfg.zmq_pub_addr {
            Some(a) => a.clone(),
            None => match extract_host(&cfg.addr) {
                Some(host) => format!("tcp://{}:{}", host, default_pub_port),
                None => {
                    warn!(
                        "backend[{}]: cannot extract host from '{}', skipping ZMQ",
                        backend.id, cfg.addr
                    );
                    continue;
                }
            },
        };

        let replay_addr = cfg.zmq_replay_addr.clone().or_else(|| {
            default_replay_port.and_then(|port| {
                extract_host(&cfg.addr).map(|host| format!("tcp://{}:{}", host, port))
            })
        });

        let instance_id = backend.id as u32;
        let affinity = Arc::clone(&affinity);
        let pub_addr_clone = pub_addr.clone();
        let replay_addr_clone = replay_addr.clone();

        tokio::spawn(async move {
            info!(
                "ZMQ[{}]: starting SUB on {} (replay: {:?})",
                instance_id, pub_addr_clone, replay_addr_clone
            );
            if let Err(e) = run_zmq_loop(
                instance_id,
                pub_addr_clone,
                replay_addr_clone,
                connect_timeout,
                max_retries,
                affinity,
            )
            .await
            {
                error!("ZMQ[{}]: loop exited with error: {:#}", instance_id, e);
            }
        });
    }
}

/// Backoff cap shared by the replay retry loop and the SUB connect loop below.
const MAX_BACKOFF: Duration = Duration::from_secs(60);

async fn run_zmq_loop(
    instance_id: u32,
    pub_addr: String,
    replay_addr: Option<String>,
    connect_timeout: Duration,
    max_retries: u32,
    affinity: Arc<dyn AffinityStrategy>,
) -> Result<()> {
    // Replay first (blocking): recover any events missed since last startup.
    // Retries with the same max_retries/connect_timeout as the SUB connect below
    // (max_retries == 0 means retry forever). This call fully completes (or gives
    // up) before the SUB is connected, so a replayed event can never race with a
    // live one for the same block.
    if let Some(ref replay) = replay_addr {
        let mut attempt: u32 = 0;
        let mut backoff = Duration::from_secs(1);
        loop {
            attempt += 1;
            match run_replay(instance_id, replay, &affinity, connect_timeout).await {
                Ok(()) => break,
                Err(e) => {
                    if max_retries != 0 && attempt >= max_retries {
                        warn!(
                            "ZMQ[{}]: replay failed after {} attempt(s) ({:#}), giving up and continuing with live stream",
                            instance_id, attempt, e
                        );
                        break;
                    }
                    warn!(
                        "ZMQ[{}]: replay attempt {} failed ({:#}), retrying in {:?}",
                        instance_id, attempt, e, backoff
                    );
                    tokio::time::sleep(backoff).await;
                    backoff = (backoff * 2).min(MAX_BACKOFF);
                }
            }
        }
    }

    let mut backoff = Duration::from_secs(1);
    let mut sub_attempt: u32 = 0;

    let mut sub = loop {
        sub_attempt += 1;
        let mut opts = SocketOptions::default();
        opts.connect_timeout(connect_timeout);
        let mut s = SubSocket::with_options(opts);
        match s.connect(&pub_addr).await {
            Ok(()) => break s,
            Err(e) => {
                if max_retries != 0 && sub_attempt >= max_retries {
                    bail!(
                        "ZMQ[{}]: connect SUB to {} failed after {} attempt(s): {:#}",
                        instance_id,
                        pub_addr,
                        sub_attempt,
                        e
                    );
                }
                warn!(
                    "ZMQ[{}]: connect SUB to {} failed: {:#}; retrying in {:?}",
                    instance_id, pub_addr, e, backoff
                );
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 2).min(MAX_BACKOFF);
            }
        }
    };
    sub.subscribe("")
        .await
        .with_context(|| format!("ZMQ[{}]: subscribe", instance_id))?;

    info!("ZMQ[{}]: SUB connected to {}", instance_id, pub_addr);

    let mut last_seq: Option<u64> = None;

    loop {
        let msg = sub.recv().await;
        match msg {
            Ok(msg) => {
                if let Err(e) = handle_message(
                    instance_id,
                    msg,
                    &mut last_seq,
                    &replay_addr,
                    connect_timeout,
                    &affinity,
                )
                .await
                {
                    warn!("ZMQ[{}]: message handling error: {:#}", instance_id, e);
                }
            }
            Err(e) => {
                error!("ZMQ[{}]: recv error: {}", instance_id, e);
                // Brief back-off before retrying to avoid a tight error loop.
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        }
    }
}

/// ZMQ message format (from vLLM):
///   Frame 0: topic (empty string for catch-all subscription)
///   Frame 1: sequence number as big-endian u64
///   Frame 2: msgpack-encoded KVEventBatch payload
async fn handle_message(
    instance_id: u32,
    msg: ZmqMessage,
    last_seq: &mut Option<u64>,
    replay_addr: &Option<String>,
    connect_timeout: Duration,
    affinity: &Arc<dyn AffinityStrategy>,
) -> Result<()> {
    let seq_frame = msg.get(1).context("missing seq frame")?;
    if seq_frame.len() != 8 {
        bail!("invalid seq frame length: {}", seq_frame.len());
    }

    let seq = u64::from_be_bytes(
        seq_frame
            .to_vec()
            .try_into()
            .map_err(|_| anyhow!("seq frame not 8 bytes"))?,
    );

    // Gap detection: if seq is not contiguous, attempt replay.
    if let (Some(last), Some(replay)) = (*last_seq, replay_addr) {
        if seq != last + 1 {
            warn!(
                "ZMQ[{}]: gap detected last_seq={} new_seq={}, attempting replay",
                instance_id, last, seq
            );
            let from = last + 1;
            let to = seq.saturating_sub(1);
            if let Err(e) =
                replay_range(instance_id, replay, from, to, affinity, connect_timeout).await
            {
                warn!("ZMQ[{}]: gap replay failed: {:#}", instance_id, e);
            }
        }
    }

    *last_seq = Some(seq);

    let payload: &[u8] = msg.get(2).context("missing payload frame")?;
    affinity.on_backend_event(instance_id, payload).await;

    Ok(())
}

/// Perform full replay from seq=0 on startup using the REQ socket.
async fn run_replay(
    instance_id: u32,
    replay_addr: &str,
    affinity: &Arc<dyn AffinityStrategy>,
    connect_timeout: Duration,
) -> Result<()> {
    replay_range(
        instance_id,
        replay_addr,
        0,
        u64::MAX,
        affinity,
        connect_timeout,
    )
    .await
}

/// Request events in range [from_seq, to_seq] from the replay endpoint.
async fn replay_range(
    instance_id: u32,
    replay_addr: &str,
    from_seq: u64,
    to_seq: u64,
    affinity: &Arc<dyn AffinityStrategy>,
    connect_timeout: Duration,
) -> Result<()> {
    let mut opts = SocketOptions::default();
    opts.connect_timeout(connect_timeout);
    let mut req = ReqSocket::with_options(opts);
    req.connect(replay_addr)
        .await
        .with_context(|| format!("ZMQ[{}]: connect REQ to {}", instance_id, replay_addr))?;

    info!(
        "ZMQ[{}]: replay from seq={} to seq={}",
        instance_id, from_seq, to_seq
    );

    req.send(ZmqMessage::from(Bytes::copy_from_slice(
        &from_seq.to_be_bytes(),
    )))
    .await
    .context("replay REQ send")?;

    loop {
        let reply = timeout(Duration::from_millis(2000), req.recv()).await;

        match reply {
            Err(_) => {
                info!("ZMQ[{}]: replay timed out, done", instance_id);
                break;
            }
            Ok(Err(e)) => {
                return Err(e.into());
            }
            Ok(Ok(msg)) => {
                let seq_frame = msg.get(0).context("replay: missing seq frame")?;
                if seq_frame.len() != 8 {
                    bail!("replay: invalid seq frame length: {}", seq_frame.len());
                }
                let seq = u64::from_be_bytes(
                    seq_frame
                        .to_vec()
                        .try_into()
                        .map_err(|_| anyhow!("replay: seq frame not 8 bytes"))?,
                );

                if let Some(payload) = msg.get(1) {
                    affinity.on_backend_event(instance_id, payload).await;
                }

                if seq >= to_seq {
                    info!("ZMQ[{}]: replay completed up to seq={}", instance_id, seq);
                    break;
                }
            }
        }
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extract_host_http() {
        assert_eq!(
            extract_host("http://vllm-host:8000"),
            Some("vllm-host".to_string())
        );
    }

    #[test]
    fn extract_host_https_with_path() {
        assert_eq!(
            extract_host("https://my-host:9000/api/v1"),
            Some("my-host".to_string())
        );
    }

    #[test]
    fn extract_host_no_scheme() {
        assert_eq!(
            extract_host("plain-host:5000"),
            Some("plain-host".to_string())
        );
    }

    #[test]
    fn extract_host_empty() {
        assert_eq!(extract_host(""), None);
    }
}
