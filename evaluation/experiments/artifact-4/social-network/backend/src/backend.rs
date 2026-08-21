use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use anyhow::anyhow;
use futures::stream::{FuturesUnordered, StreamExt};
use futures::TryStreamExt;
use log::{error, info, warn};
use lru::LruCache;
use mongodb::bson::doc;
use mongodb::Database;
use redis::aio::MultiplexedConnection;
use redis::AsyncCommands;
use serde::Deserialize;
use serde_json::Value;
use tokio::sync::Mutex as AsyncMutex;

// ─── Types matching the Magnet push-pull protocol ───────────────────────────

#[derive(Deserialize, Debug)]
pub struct PushRequest {
    pub request_id: String,
    pub payload: Value,
}

#[derive(Deserialize, Debug)]
pub struct PushBatch {
    pub instance_id: usize,
    pub requests: Vec<PushRequest>,
}

// ─── Post LRU cache (json + media_refs only) ─────────────────────────────────

pub struct CachedPost {
    pub json: Arc<String>,
    pub media_refs: Arc<Vec<(i64, String)>>,
}

pub struct PostCache {
    inner: Mutex<LruCache<i64, CachedPost>>,
}

impl PostCache {
    pub fn new(capacity: usize) -> Self {
        Self {
            inner: Mutex::new(LruCache::new(
                std::num::NonZeroUsize::new(capacity.max(1)).unwrap(),
            )),
        }
    }

    pub fn get(&self, id: i64) -> Option<(Arc<String>, Arc<Vec<(i64, String)>>)> {
        let mut cache = self.inner.lock().unwrap();
        cache
            .get(&id)
            .map(|c| (Arc::clone(&c.json), Arc::clone(&c.media_refs)))
    }

    /// Returns the evicted post_id if capacity was exceeded by a new entry.
    pub fn put(&self, id: i64, entry: CachedPost) -> Option<i64> {
        let mut cache = self.inner.lock().unwrap();
        let evicted = if cache.len() == cache.cap().get() && !cache.contains(&id) {
            cache.peek_lru().map(|(k, _)| *k)
        } else {
            None
        };
        cache.put(id, entry);
        evicted
    }
}

// ─── Media LRU cache (bytes keyed by media_id) ───────────────────────────────

pub struct MediaCache {
    inner: Mutex<LruCache<i64, (bytes::Bytes, String)>>,
}

impl MediaCache {
    pub fn new(capacity: usize) -> Self {
        Self {
            inner: Mutex::new(LruCache::new(
                std::num::NonZeroUsize::new(capacity.max(1)).unwrap(),
            )),
        }
    }

    pub fn get(&self, media_id: i64) -> Option<(bytes::Bytes, String)> {
        self.inner.lock().unwrap().get(&media_id).cloned()
    }

    /// Returns the evicted media_id if capacity was exceeded by a new entry.
    pub fn put(&self, media_id: i64, data: bytes::Bytes, content_type: String) -> Option<i64> {
        let mut cache = self.inner.lock().unwrap();
        let evicted = if cache.len() == cache.cap().get() && !cache.contains(&media_id) {
            cache.peek_lru().map(|(k, _)| *k)
        } else {
            None
        };
        cache.put(media_id, (data, content_type));
        evicted
    }
}

// ─── Shared backend state ────────────────────────────────────────────────────

pub struct BackendState {
    pub scheduler_url: String,
    pub pull_enabled: bool,
    pub max_in_flight: usize,
    pub post_cache: Arc<PostCache>,
    pub media_cache: Arc<MediaCache>,
    pub media_frontend_url: String,
    pub post_db: Database,
    pub user_timeline_redis: Arc<AsyncMutex<MultiplexedConnection>>,
    pub home_timeline_redis: Arc<AsyncMutex<MultiplexedConnection>>,
    pub http: reqwest::Client,
}

impl BackendState {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        scheduler_url: String,
        pull_enabled: bool,
        max_in_flight: usize,
        cache_capacity: usize,
        media_frontend_url: String,
        post_db: Database,
        user_timeline_redis: MultiplexedConnection,
        home_timeline_redis: MultiplexedConnection,
    ) -> Arc<Self> {
        Arc::new(Self {
            scheduler_url,
            pull_enabled,
            max_in_flight,
            post_cache: Arc::new(PostCache::new(cache_capacity)),
            media_cache: Arc::new(MediaCache::new(cache_capacity)),
            media_frontend_url,
            post_db,
            user_timeline_redis: Arc::new(AsyncMutex::new(user_timeline_redis)),
            home_timeline_redis: Arc::new(AsyncMutex::new(home_timeline_redis)),
            http: reqwest::Client::builder()
                .pool_max_idle_per_host(512)
                .build()
                .unwrap(),
        })
    }
}

// ─── Cache event notification (fire-and-forget) ──────────────────────────────

fn notify_event(
    client: &reqwest::Client,
    scheduler_url: &str,
    instance_id: usize,
    event: &'static str,
    key: i64,
) {
    let url = format!("{}/event/{}", scheduler_url, instance_id);
    let body = serde_json::json!({"event": event, "key": key.to_string()});
    let fut = client.post(url).json(&body).send();
    tokio::spawn(async move {
        let _ = fut.await;
    });
}

// ─── Media helpers ───────────────────────────────────────────────────────────

/// Extracts `(media_id, media_type)` pairs from post JSON strings.
/// Handles both plain JSON numbers and BSON extended-JSON `{"$numberLong":"..."}`.
fn collect_media_refs(posts: &[&str]) -> Vec<(i64, String)> {
    let mut refs = Vec::new();
    for post_str in posts {
        let Ok(Value::Object(obj)) = serde_json::from_str(post_str) else {
            continue;
        };
        let Some(Value::Array(media_arr)) = obj.get("media") else {
            continue;
        };
        for m in media_arr {
            let media_id = m.get("media_id").and_then(|v| {
                v.as_i64()
                    .or_else(|| {
                        // Extended JSON v2: {"$numberLong": "123"}
                        v.get("$numberLong")
                            .and_then(|n| n.as_str().and_then(|s| s.parse().ok()))
                    })
                    .or_else(|| {
                        // BSON String stored by DSB: "1234567890123456"
                        v.as_str().and_then(|s| s.parse::<i64>().ok())
                    })
            });
            let media_type = m.get("media_type").and_then(|v| v.as_str());
            if let (Some(id), Some(mtype)) = (media_id, media_type) {
                refs.push((id, mtype.to_string()));
            }
        }
    }
    refs
}

async fn fetch_media(
    client: &reqwest::Client,
    base_url: &str,
    media_id: i64,
    media_type: &str,
) -> anyhow::Result<bytes::Bytes> {
    let url = format!(
        "{}/get-media?filename={}.{}",
        base_url, media_id, media_type
    );
    Ok(client
        .get(&url)
        .send()
        .await?
        .error_for_status()?
        .bytes()
        .await?)
}

fn media_content_type(media_type: &str) -> String {
    let mime = match media_type {
        "jpg" | "jpeg" => "jpeg",
        "png" => "png",
        "gif" => "gif",
        "webp" => "webp",
        other => other,
    };
    format!("image/{}", mime)
}

// ─── Redis helpers ───────────────────────────────────────────────────────────

async fn fetch_timeline_post_ids(
    conn: &Arc<AsyncMutex<MultiplexedConnection>>,
    user_id: i64,
    start: i64,
    stop: i64,
) -> anyhow::Result<Vec<i64>> {
    let key = user_id.to_string();
    let ids_str: Vec<String> = conn
        .lock()
        .await
        .zrevrange(key, start as isize, (stop - 1) as isize)
        .await?;
    Ok(ids_str.iter().filter_map(|s| s.parse().ok()).collect())
}

// ─── MongoDB helpers ─────────────────────────────────────────────────────────

async fn fetch_post_mongo(db: &Database, post_id: i64) -> anyhow::Result<String> {
    let filter = doc! { "post_id": post_id };
    let mut cursor = db
        .collection::<mongodb::bson::Document>("post")
        .find(filter)
        .await?;
    if let Some(doc) = cursor.try_next().await? {
        // doc.to_string() produces BSON display format (e.g. ObjectId("...")) which is
        // NOT valid JSON.  Use serde_json to get canonical Extended JSON v2 instead.
        let json = serde_json::to_string(&doc)
            .map_err(|e| anyhow!("bson→json for post {}: {}", post_id, e))?;
        Ok(json)
    } else {
        Err(anyhow!("post {} not found", post_id))
    }
}

// ─── Per-request job handler ─────────────────────────────────────────────────

async fn process_and_complete(req: PushRequest, state: Arc<BackendState>, instance_id: usize) {
    let complete_url = format!("{}/api/complete/{}", state.scheduler_url, req.request_id);

    let result = handle_job(&req.payload, &state, instance_id).await;

    // cache_hit: Some(true)=HIT, Some(false)=MISS, None=not a cacheable request (no header)
    let (body, cache_hit, content_type) = match result {
        Ok((b, hit, ct)) => (b, hit, ct),
        Err(e) => {
            error!("request {}: {}", req.request_id, e);
            (
                bytes::Bytes::from(format!("{{\"error\":\"{}\"}}", e).into_bytes()),
                None,
                "application/json".to_string(),
            )
        }
    };

    let req = state
        .http
        .post(&complete_url)
        .header("content-type", content_type);
    let req = match cache_hit {
        Some(true) => req.header("x-cache", "HIT"),
        Some(false) => req.header("x-cache", "MISS"),
        None => req,
    };

    if let Err(e) = req.body(body).send().await {
        warn!("failed to POST /complete {}: {}", complete_url, e);
    }
}

async fn handle_job(
    payload: &Value,
    state: &Arc<BackendState>,
    instance_id: usize,
) -> anyhow::Result<(bytes::Bytes, Option<bool>, String)> {
    let req_type = payload
        .get("type")
        .and_then(|v| v.as_str())
        .ok_or_else(|| anyhow!("missing 'type' field"))?;

    match req_type {
        // ── Timeline: only Redis lookup, return post_ids for client to fetch ──
        "read_user_timeline" | "read_home_timeline" => {
            let user_id = payload["user_id"]
                .as_i64()
                .ok_or_else(|| anyhow!("missing user_id"))?;
            let start = payload["start"].as_i64().unwrap_or(0);
            let stop = payload["stop"].as_i64().unwrap_or(10);

            let redis_conn = if req_type == "read_user_timeline" {
                &state.user_timeline_redis
            } else {
                &state.home_timeline_redis
            };

            let post_ids = fetch_timeline_post_ids(redis_conn, user_id, start, stop).await?;
            let json = serde_json::to_vec(&serde_json::json!({"post_ids": post_ids}))?;
            Ok((
                bytes::Bytes::from(json),
                None,
                "application/json".to_string(),
            ))
        }

        // ── get_post: post cache only, immediate put after MongoDB ───────────
        "get_post" => {
            let post_id = payload["post_id"]
                .as_i64()
                .ok_or_else(|| anyhow!("missing post_id"))?;

            if let Some((json_arc, refs_arc)) = state.post_cache.get(post_id) {
                let media_refs: Vec<serde_json::Value> = refs_arc
                    .iter()
                    .map(|(id, mt)| serde_json::json!({"media_id": id, "media_type": mt}))
                    .collect();
                let body = serde_json::to_vec(&serde_json::json!({
                    "post_id":    post_id,
                    "post_json":  *json_arc,
                    "media_refs": media_refs,
                }))?;
                return Ok((
                    bytes::Bytes::from(body),
                    Some(true),
                    "application/json".to_string(),
                ));
            }

            // Miss: fetch from MongoDB and cache immediately (no media fetch)
            let post_json = fetch_post_mongo(&state.post_db, post_id).await?;
            let media_refs_list = collect_media_refs(&[post_json.as_str()]);

            let evicted = state.post_cache.put(
                post_id,
                CachedPost {
                    json: Arc::new(post_json.clone()),
                    media_refs: Arc::new(media_refs_list.clone()),
                },
            );
            notify_event(
                &state.http,
                &state.scheduler_url,
                instance_id,
                "load_post",
                post_id,
            );
            if let Some(evicted_id) = evicted {
                notify_event(
                    &state.http,
                    &state.scheduler_url,
                    instance_id,
                    "evict_post",
                    evicted_id,
                );
            }

            let media_refs: Vec<serde_json::Value> = media_refs_list
                .iter()
                .map(|(id, mt)| serde_json::json!({"media_id": id, "media_type": mt}))
                .collect();
            let body = serde_json::to_vec(&serde_json::json!({
                "post_id":    post_id,
                "post_json":  post_json,
                "media_refs": media_refs,
            }))?;
            Ok((
                bytes::Bytes::from(body),
                Some(false),
                "application/json".to_string(),
            ))
        }

        // ── get_media: media cache, routed by media_id affinity ──────────────
        "get_media" => {
            let media_id = payload["media_id"]
                .as_i64()
                .ok_or_else(|| anyhow!("missing media_id"))?;
            let media_type = payload["media_type"]
                .as_str()
                .ok_or_else(|| anyhow!("missing media_type"))?;

            if let Some((data, ct)) = state.media_cache.get(media_id) {
                return Ok((data, Some(true), ct));
            }

            // Miss: fetch from media frontend and cache
            let data =
                fetch_media(&state.http, &state.media_frontend_url, media_id, media_type).await?;
            if data.is_empty() {
                warn!(
                    "get_media {}.{}: empty response from media-frontend",
                    media_id, media_type
                );
            }
            let ct = media_content_type(media_type);
            let evicted = state.media_cache.put(media_id, data.clone(), ct.clone());
            notify_event(
                &state.http,
                &state.scheduler_url,
                instance_id,
                "load_media",
                media_id,
            );
            if let Some(evicted_id) = evicted {
                notify_event(
                    &state.http,
                    &state.scheduler_url,
                    instance_id,
                    "evict_media",
                    evicted_id,
                );
            }
            Ok((data, Some(false), ct))
        }

        other => Err(anyhow!("unknown request type: {}", other)),
    }
}

// ─── Batch lifecycle (mirrors face-detection run_batch) ──────────────────────

async fn pull_batch(
    state: &Arc<BackendState>,
    instance_id: usize,
) -> anyhow::Result<Option<Vec<PushRequest>>> {
    let url = format!("{}/api/pull/{}", state.scheduler_url, instance_id);
    let resp = state.http.post(&url).send().await?;
    let status = resp.status().as_u16();
    if status == 204 {
        return Ok(None);
    }
    resp.error_for_status_ref()?;
    let items: Vec<PushRequest> = resp.json().await?;
    Ok(Some(items))
}

async fn signal_ready(state: &Arc<BackendState>, instance_id: usize) {
    let url = format!("{}/api/ready/{}", state.scheduler_url, instance_id);
    match state.http.post(&url).send().await {
        Ok(r) if !r.status().is_success() => {
            warn!("ready: scheduler returned {}", r.status());
        }
        Err(e) => error!("ready: {}", e),
        _ => {}
    }
}

pub async fn run_batch(initial: PushBatch, state: Arc<BackendState>) {
    info!(
        "batch: {} request(s) for instance {}",
        initial.requests.len(),
        initial.instance_id
    );

    let instance_id = initial.instance_id;
    let max_in_flight = state.max_in_flight;
    let pull_enabled = state.pull_enabled;

    let mut pending: VecDeque<PushRequest> = VecDeque::from(initial.requests);
    let mut in_flight: FuturesUnordered<tokio::task::JoinHandle<()>> = FuturesUnordered::new();

    if pull_enabled {
        let mut pull_task: Option<
            tokio::task::JoinHandle<anyhow::Result<Option<Vec<PushRequest>>>>,
        > = None;

        loop {
            while !pending.is_empty() && (max_in_flight == 0 || in_flight.len() < max_in_flight) {
                let req = pending.pop_front().unwrap();
                let s = state.clone();
                in_flight.push(tokio::spawn(process_and_complete(req, s, instance_id)));
            }

            if pull_task.is_none() && (max_in_flight == 0 || in_flight.len() < max_in_flight) {
                let s = state.clone();
                pull_task = Some(tokio::spawn(
                    async move { pull_batch(&s, instance_id).await },
                ));
            }

            if in_flight.is_empty() && pull_task.is_none() && pending.is_empty() {
                break;
            }

            tokio::select! {
                finished = in_flight.next(), if !in_flight.is_empty() => {
                    if let Some(Err(e)) = finished {
                        warn!("task error: {}", e);
                    }
                }
                pull_res = async { pull_task.as_mut().unwrap().await }, if pull_task.is_some() => {
                    pull_task = None;
                    match pull_res {
                        Ok(Ok(Some(reqs))) => pending.extend(reqs),
                        Ok(Ok(None)) => {
                            if in_flight.is_empty() && pending.is_empty() { break; }
                        }
                        Ok(Err(e)) => {
                            warn!("pull error: {}", e);
                            if in_flight.is_empty() && pending.is_empty() { break; }
                        }
                        Err(e) => error!("pull task panicked: {}", e),
                    }
                }
            }
        }
    } else {
        while let Some(req) = pending.pop_front() {
            while max_in_flight != 0 && in_flight.len() >= max_in_flight {
                if let Some(Err(e)) = in_flight.next().await {
                    warn!("task error: {}", e);
                }
            }
            let s = state.clone();
            in_flight.push(tokio::spawn(process_and_complete(req, s, instance_id)));
        }
        while let Some(res) = in_flight.next().await {
            if let Err(e) = res {
                warn!("task error: {}", e);
            }
        }
    }

    info!("batch done, signalling ready");
    signal_ready(&state, instance_id).await;
}
