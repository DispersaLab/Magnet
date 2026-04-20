use crate::{
    api::models::openai::{self, ChatCompletionRequest, CompletionRequest, RoutableRequest},
    cache_affinity::index::{CacheIndex, RequestKind},
    routing::{
        executor::run_executor,
        instance::Instance,
        metrics::{MetricsCollector, MetricsContext, MetricsStream},
        queue::{QueuedRequest, RequestId, ResponseReceiver, ResponseSender},
    },
};
use actix_web::web::Bytes;
use actix_web::{Error, HttpResponse, rt::time::sleep, web};
use awc::Client;
use dashmap::DashMap;
use log::{debug, error, info, warn};
use pin_project_lite::pin_project;
use rand::SeedableRng;
use rand::rngs::StdRng;
use rand_distr::{Distribution, Uniform};
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use std::{
    cell::RefCell,
    sync::{
        Mutex,
        atomic::{AtomicUsize, Ordering},
    },
};
use tokio::sync::{mpsc, oneshot};
use tokio_stream::wrappers::ReceiverStream;
use tokio_stream::{Stream, StreamExt};
use uuid::Uuid;

pub const MAX_RETRIES: usize = 4;
pub const RETRY_DELAY: Duration = Duration::from_millis(100);

#[derive(Debug)]
pub enum RoutingPolicy {
    /// KV-cache aware routing using block-level prefix matching.
    PreciseRouting,

    /// Load-aware routing that selects the least loaded server.
    LoadAwareRouting,

    /// Uniform random routing (baseline / fallback).
    Random,
}

#[derive(Debug)]
pub enum DispatchMode {
    /// Forward the request directly to the selected server.
    DirectForwarding,

    /// Enqueue the request; Usagi instances pull it and stream the response back via /complete.
    PushPull,
}

pub struct ScalingConfig {
    pub enabled: bool,
    pub max_tokens_per_instance: usize,
    pub scale_down_threshold: f64,
}

pub struct TokenLoadGuard {
    instance: Arc<Instance>,
    tokens: usize,
}

impl TokenLoadGuard {
    pub fn new(instance: Arc<Instance>, tokens: usize) -> Self {
        instance.active_tokens.fetch_add(tokens, Ordering::Relaxed);
        Self { instance, tokens }
    }
}

impl Drop for TokenLoadGuard {
    fn drop(&mut self) {
        self.instance
            .active_tokens
            .fetch_sub(self.tokens, Ordering::Relaxed);
    }
}

pin_project! {
    pub struct GuardedStream<S, G> {
        #[pin]
        inner: S,
        guard: G,
    }
}

impl<S, G> GuardedStream<S, G> {
    pub fn new(inner: S, guard: G) -> Self {
        Self { inner, guard }
    }
}

impl<S, G, E> Stream for GuardedStream<S, G>
where
    S: Stream<Item = Result<Bytes, E>>,
{
    type Item = Result<Bytes, E>;

    fn poll_next(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        self.project().inner.poll_next(cx)
    }
}

pub struct State {
    pub routing_policy: RoutingPolicy,
    pub dispatch_mode: DispatchMode,
    /// All registered instances (both active and standby).
    /// Instances `[0..active_count]` are currently active for routing.
    pub instances: Vec<Arc<Instance>>,
    /// Number of instances currently active for routing.
    active_count: AtomicUsize,
    pub load_penalty: f64,
    /// Combined RNG + Uniform distribution, kept in sync under the same lock.
    rng: Mutex<(StdRng, Uniform<usize>)>,
    pub cache_index: Option<CacheIndex>,
    pub block_size: usize,
    /// Pending response channels for PushPull mode (request_id → oneshot sender).
    pending: DashMap<RequestId, ResponseSender>,
    /// Long-polling timeout for GET /api/pull/{id} when the queue is empty.
    pub pull_timeout: Duration,
    /// Optional per-request metrics collector.
    pub metrics: Option<Arc<MetricsCollector>>,
    pub scaling: ScalingConfig,
}

impl State {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        routing_policy: RoutingPolicy,
        dispatch_mode: DispatchMode,
        instances: Vec<Arc<Instance>>,
        initial_active: usize,
        seed: u64,
        load_penalty: f64,
        block_size: usize,
        cache_index: Option<CacheIndex>,
        pull_timeout: Duration,
        metrics: Option<Arc<MetricsCollector>>,
        scaling: ScalingConfig,
    ) -> Self {
        let n = instances.len();
        let initial_active = initial_active.max(1).min(n);
        info!(
            "Initializing State: {} total instances, {} initially active, policy: {:?}, dispatch: {:?}",
            n, initial_active, routing_policy, dispatch_mode
        );

        Self {
            routing_policy,
            dispatch_mode,
            instances,
            active_count: AtomicUsize::new(initial_active),
            load_penalty,
            rng: Mutex::new((
                StdRng::seed_from_u64(seed),
                Uniform::new(0, initial_active).unwrap(),
            )),
            block_size,
            cache_index,
            pending: DashMap::new(),
            pull_timeout,
            metrics,
            scaling,
        }
    }

    pub fn n_active(&self) -> usize {
        self.active_count.load(Ordering::Relaxed)
    }

    pub fn n_instances(&self) -> usize {
        self.instances.len()
    }

    pub fn active_instances(&self) -> &[Arc<Instance>] {
        let n = self.n_active();
        &self.instances[..n]
    }

    /// Update `active_count` and re-create the `Uniform` distribution atomically.
    fn set_active_count(&self, new_n: usize) {
        // Update the Uniform under the RNG lock first, then publish the new count.
        let mut guard = self.rng.lock().unwrap();
        guard.1 = Uniform::new(0, new_n).unwrap();
        drop(guard);
        self.active_count.store(new_n, Ordering::Relaxed);
    }

    pub fn least_loaded_server_idx(&self) -> usize {
        let n = self.n_active();
        self.instances[..n]
            .iter()
            .enumerate()
            .min_by_key(|(_, inst)| inst.active_token_count())
            .map(|(i, _)| i)
            .unwrap_or_else(|| self.random_server_idx())
    }

    pub fn random_server_idx(&self) -> usize {
        let mut guard = self.rng.lock().unwrap();
        let (rng, uniform) = &mut *guard;
        uniform.sample(rng)
    }

    /// Evaluate load and adjust active_count if scaling is enabled.
    /// Called at the start of every routing decision.
    pub fn maybe_update_scaling(&self) {
        if !self.scaling.enabled {
            return;
        }

        let n_active = self.n_active();
        let total = self.instances.len();
        let max_t = self.scaling.max_tokens_per_instance;
        let threshold = self.scaling.scale_down_threshold;

        // Scale UP: all active instances saturated and spare capacity exists.
        if n_active < total {
            let loads: Vec<usize> = self.instances[..n_active]
                .iter()
                .map(|i| i.active_token_count())
                .collect();
            debug!(
                "Scale-up check: active={}/{} loads={:?} max_tokens={}",
                n_active, total, loads, max_t
            );
            let all_saturated = loads.iter().all(|&t| t >= max_t);
            if all_saturated {
                let new_n = (n_active + 1).min(total);
                self.set_active_count(new_n);
                info!(
                    "Scaling UP: active instances {} -> {} (all {} active instances saturated >= {} tokens, adding instance {})",
                    n_active,
                    new_n,
                    n_active,
                    max_t,
                    new_n - 1
                );
                return;
            }
        }

        // Scale DOWN: average load across active instances below threshold.
        if n_active > 1 {
            let loads: Vec<usize> = self.instances[..n_active]
                .iter()
                .map(|i| i.active_token_count())
                .collect();
            let avg_load: f64 = loads.iter().sum::<usize>() as f64 / n_active as f64;
            let down_threshold = threshold * max_t as f64;
            debug!(
                "Scale-down check: active={} loads={:?} avg={:.0} threshold={:.0}",
                n_active, loads, avg_load, down_threshold
            );
            if avg_load < down_threshold {
                let new_n = n_active - 1;
                self.set_active_count(new_n);
                info!(
                    "Scaling DOWN: active instances {} -> {} (avg load {:.0} < threshold {:.0}, removing instance {})",
                    n_active,
                    new_n,
                    avg_load,
                    down_threshold,
                    n_active - 1
                );
            }
        }
    }

    /// Enqueue a request for the given instance and return the response channel.
    pub async fn enqueue(
        &self,
        instance_id: usize,
        payload: serde_json::Value,
        kv_score: usize,
        total_input_tokens: usize,
    ) -> Option<(RequestId, oneshot::Receiver<ResponseReceiver>)> {
        let instance = self.instances.get(instance_id)?;
        let request_id = Uuid::new_v4().to_string();
        let (tx, rx) = oneshot::channel::<ResponseReceiver>();
        self.pending.insert(request_id.clone(), tx);
        instance.enqueue_request(QueuedRequest {
            request_id: request_id.clone(),
            payload,
            kv_score,
            total_input_tokens,
        });
        Some((request_id, rx))
    }

    /// Pull up to `max` requests from the given instance's queue.
    pub async fn pull_batch(&self, instance_id: usize, max: usize) -> Vec<QueuedRequest> {
        self.instances
            .get(instance_id)
            .map(|i| i.pull_batch(max))
            .unwrap_or_default()
    }

    /// Suspend until a request is enqueued for the given instance.
    pub async fn wait_for_request(&self, instance_id: usize) {
        if let Some(instance) = self.instances.get(instance_id) {
            instance.wait_for_enqueued().await;
        }
    }

    /// Signal the executor for the given instance that Usagi is ready.
    pub fn signal_ready(&self, instance_id: usize) {
        if let Some(instance) = self.instances.get(instance_id) {
            instance.signal_ready();
        }
    }

    /// Called by POST /api/complete/{request_id}: opens the byte channel and
    /// hands the receiver to the waiting client handler.
    pub async fn start_response(
        &self,
        request_id: &str,
    ) -> Option<mpsc::Sender<Result<Bytes, Box<dyn std::error::Error + Send + Sync>>>> {
        let (_, client_tx) = self.pending.remove(request_id)?;
        let (byte_tx, byte_rx) = mpsc::channel(64);
        let _ = client_tx.send(byte_rx);
        Some(byte_tx)
    }
}

thread_local! {
    static CLIENT: RefCell<Option<Client>> = RefCell::new(None);
}

pub fn get_or_create_client() -> Client {
    CLIENT.with(|c| {
        let mut opt = c.borrow_mut();
        if opt.is_none() {
            *opt = Some(
                Client::builder()
                    .timeout(Duration::from_secs(300))
                    .connector(
                        awc::Connector::new()
                            .timeout(Duration::from_secs(15))
                            .conn_lifetime(Duration::from_secs(300))
                            .conn_keep_alive(Duration::from_secs(5))
                            .limit(512),
                    )
                    .finish(),
            );
        }
        opt.as_ref().unwrap().clone()
    })
}

pub fn register_proxy_routes(cfg: &mut web::ServiceConfig, n: usize) {
    info!("Registering {} direct proxy routes", n * 4);
    for i in 1..=n {
        let idx = i - 1;

        cfg.service(
            web::resource(format!("/api/{}/v1/chat/completions", i)).route(web::post().to(
                move |body: web::Json<ChatCompletionRequest>, state: web::Data<State>| {
                    direct_proxy_handler(body, state, idx, "/v1/chat/completions")
                },
            )),
        );

        cfg.service(
            web::resource(format!("/api/{}/v1/completions", i)).route(web::post().to(
                move |body: web::Json<CompletionRequest>, state: web::Data<State>| {
                    direct_proxy_handler(body, state, idx, "/v1/completions")
                },
            )),
        );

        cfg.service(
            web::resource(format!("/api/{}/v1/models", i)).route(
                web::get().to(move |state: web::Data<State>| {
                    direct_get_handler(state, idx, "/v1/models")
                }),
            ),
        );

        cfg.service(web::resource(format!("/api/{}/health", i)).route(
            web::get().to(move |state: web::Data<State>| direct_get_handler(state, idx, "/health")),
        ));
    }
}

/// Returns `(instance_id, kv_score, total_input_tokens)`.
pub async fn select_target<T: RoutableRequest>(
    request: &T,
    state: &State,
) -> Result<(usize, usize, usize), Error> {
    state.maybe_update_scaling();

    match state.routing_policy {
        RoutingPolicy::PreciseRouting => {
            let Some(cache_index) = &state.cache_index else {
                warn!("Cache index not available, falling back to least loaded server");
                return Ok((state.least_loaded_server_idx(), 0, 0));
            };

            let chat_msgs = request.get_chat_messages();
            let kind: RequestKind<'_> = match request.get_kind() {
                openai::RequestKind::ChatCompletion => {
                    let msgs = chat_msgs.as_deref().unwrap_or(&[]);
                    RequestKind::ChatCompletion {
                        messages: msgs,
                        add_generation_prompt: true,
                    }
                }
                openai::RequestKind::TextCompletion => {
                    let prompt = request.as_text_prompt().unwrap_or("");
                    RequestKind::TextCompletion(prompt)
                }
            };

            let (scores, total_input_tokens) = match cache_index.cache_scores(kind).await {
                Ok(s) => s,
                Err(e) => {
                    warn!(
                        "Error computing cache scores: {}, falling back to least loaded",
                        e
                    );
                    return Ok((state.least_loaded_server_idx(), 0, 0));
                }
            };

            let n_active = state.n_active();
            let block_size = state.block_size as f64;
            let mut best_score = f64::MIN;
            let mut best_idx = None;
            let mut best_kv_score: usize = 0;

            for score in scores {
                // Ignore standby instances.
                if score.instance_id >= n_active {
                    continue;
                }
                let load = state.instances[score.instance_id].active_token_count() as f64;
                let adjusted = (score.score as f64 * block_size) - state.load_penalty * load;
                debug!(
                    "Server {}: raw={:.4} load={} adjusted={:.4}",
                    score.instance_id, score.score, load, adjusted
                );
                if adjusted > best_score {
                    best_score = adjusted;
                    best_idx = Some(score.instance_id);
                    best_kv_score = score.score;
                }
            }

            let idx = best_idx.unwrap_or_else(|| state.least_loaded_server_idx());
            Ok((idx, best_kv_score, total_input_tokens))
        }

        RoutingPolicy::LoadAwareRouting => {
            let idx = state.least_loaded_server_idx();
            let total_input_tokens = if let Some(cache_index) = &state.cache_index {
                let chat_msgs = request.get_chat_messages();
                let kind: RequestKind<'_> = match request.get_kind() {
                    openai::RequestKind::ChatCompletion => {
                        let msgs = chat_msgs.as_deref().unwrap_or(&[]);
                        RequestKind::ChatCompletion {
                            messages: msgs,
                            add_generation_prompt: true,
                        }
                    }
                    openai::RequestKind::TextCompletion => {
                        let prompt = request.as_text_prompt().unwrap_or("");
                        RequestKind::TextCompletion(prompt)
                    }
                };
                cache_index.count_tokens(kind).await.unwrap_or(0)
            } else {
                0
            };
            Ok((idx, 0, total_input_tokens))
        }

        RoutingPolicy::Random => Ok((state.random_server_idx(), 0, 0)),
    }
}

/// Main entry point for client requests.
pub async fn proxy_handler<T>(
    body: web::Json<T>,
    state: web::Data<State>,
    endpoint: &str,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    let metrics_timing: Option<(Instant, u128)> = if state.metrics.is_some() {
        Some((
            Instant::now(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis(),
        ))
    } else {
        None
    };

    let request = body.into_inner();
    let (target_idx, kv_score, total_input_tokens) = select_target(&request, &state).await?;

    let expected_tokens = request.get_expected_tokens() + total_input_tokens;
    let instance = state.instances[target_idx].clone();
    info!(
        "Routing request to server {} ({})",
        target_idx, instance.server_addr
    );
    let guard = TokenLoadGuard::new(instance, expected_tokens);

    if let DispatchMode::PushPull = state.dispatch_mode {
        return pull_enqueue_handler(
            request,
            state,
            target_idx,
            kv_score,
            total_input_tokens,
            guard,
            metrics_timing,
        )
        .await;
    }

    forward_request(
        target_idx,
        endpoint,
        &request,
        &state,
        guard,
        metrics_timing,
    )
    .await
}

async fn pull_enqueue_handler<T>(
    request: T,
    state: web::Data<State>,
    instance_id: usize,
    kv_score: usize,
    total_input_tokens: usize,
    guard: TokenLoadGuard,
    metrics_timing: Option<(Instant, u128)>,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    let payload = request.get_json();

    let (request_id, response_rx) = state
        .enqueue(instance_id, payload, kv_score, total_input_tokens)
        .await
        .ok_or_else(|| actix_web::error::ErrorBadRequest("Invalid instance id"))?;

    info!(
        "Enqueued request {} for instance {} (pull scheduling)",
        request_id, instance_id
    );

    let metrics_ctx =
        if let (Some(col), Some((start, timestamp_unix_ms))) = (&state.metrics, metrics_timing) {
            Some(MetricsContext {
                collector: col.clone(),
                request_id: request_id.clone(),
                instance_id,
                instance_addr: state.instances[instance_id].server_addr.clone(),
                timestamp_unix_ms,
                start,
            })
        } else {
            None
        };

    let byte_rx = response_rx.await.map_err(|_| {
        actix_web::error::ErrorInternalServerError("Response channel closed unexpectedly")
    })?;

    let stream = ReceiverStream::new(byte_rx)
        .map(|r| r.map_err(|e| actix_web::error::ErrorInternalServerError(e)));
    let metrics_stream = MetricsStream::new(stream, metrics_ctx);
    Ok(HttpResponse::Ok()
        .content_type("text/event-stream")
        .streaming(GuardedStream::new(metrics_stream, guard)))
}

const HOP_BY_HOP: &[&str] = &[
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
];

async fn direct_proxy_handler<T>(
    body: web::Json<T>,
    state: web::Data<State>,
    server_idx: usize,
    endpoint: &str,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    let metrics_timing: Option<(Instant, u128)> = if state.metrics.is_some() {
        Some((
            Instant::now(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis(),
        ))
    } else {
        None
    };

    let request = body.into_inner();
    let total_input_tokens = if let Some(cache_index) = &state.cache_index {
        let chat_msgs = request.get_chat_messages();
        let kind: RequestKind<'_> = match request.get_kind() {
            openai::RequestKind::ChatCompletion => {
                let msgs = chat_msgs.as_deref().unwrap_or(&[]);
                RequestKind::ChatCompletion {
                    messages: msgs,
                    add_generation_prompt: true,
                }
            }
            openai::RequestKind::TextCompletion => {
                let prompt = request.as_text_prompt().unwrap_or("");
                RequestKind::TextCompletion(prompt)
            }
        };
        cache_index.count_tokens(kind).await.unwrap_or(0)
    } else {
        0
    };
    let expected_tokens = request.get_expected_tokens() + total_input_tokens;
    let instance = state.instances[server_idx].clone();
    let guard = TokenLoadGuard::new(instance, expected_tokens);
    forward_request(
        server_idx,
        endpoint,
        &request,
        &state,
        guard,
        metrics_timing,
    )
    .await
}

async fn direct_get_handler(
    state: web::Data<State>,
    server_idx: usize,
    endpoint: &str,
) -> Result<HttpResponse, Error> {
    let client = get_or_create_client();
    let url = format!("{}{}", state.instances[server_idx].server_addr, endpoint);
    debug!("GET {}", url);

    match client.get(&url).send().await {
        Ok(resp) => {
            let status = resp.status();
            let mut builder = HttpResponse::build(status);
            for (name, value) in resp.headers() {
                if !HOP_BY_HOP.contains(&name.as_str()) {
                    builder.insert_header((name.clone(), value.clone()));
                }
            }
            Ok(builder.streaming(resp))
        }
        Err(e) => handle_send_error(e, &url),
    }
}

async fn forward_request<T>(
    server_idx: usize,
    endpoint: &str,
    request: &T,
    state: &State,
    guard: TokenLoadGuard,
    metrics_timing: Option<(Instant, u128)>,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    let metrics_ctx =
        if let (Some(col), Some((start, timestamp_unix_ms))) = (&state.metrics, metrics_timing) {
            Some(MetricsContext {
                collector: col.clone(),
                request_id: Uuid::new_v4().to_string(),
                instance_id: server_idx,
                instance_addr: state.instances[server_idx].server_addr.clone(),
                timestamp_unix_ms,
                start,
            })
        } else {
            None
        };

    let client = get_or_create_client();
    let url = format!("{}{}", state.instances[server_idx].server_addr, endpoint);
    debug!("POST {}", url);

    let body_value = request.get_json();
    let mut last = None;

    for attempt in 0..=MAX_RETRIES {
        let res = client.post(&url).send_json(&body_value).await;
        let done = match &res {
            Ok(r) if r.status().is_success() || r.status().is_client_error() => true,
            Ok(r) => {
                warn!(
                    "Attempt {}/{}: {} returned {}",
                    attempt + 1,
                    MAX_RETRIES + 1,
                    url,
                    r.status()
                );
                false
            }
            Err(e) => {
                warn!(
                    "Attempt {}/{}: {} error: {}",
                    attempt + 1,
                    MAX_RETRIES + 1,
                    url,
                    e
                );
                false
            }
        };
        last = Some(res);
        if done || attempt == MAX_RETRIES {
            break;
        }
        sleep(RETRY_DELAY).await;
    }

    match last.unwrap() {
        Ok(resp) => {
            let status = resp.status();
            let mut builder = HttpResponse::build(status);
            for (name, value) in resp.headers() {
                if !HOP_BY_HOP.contains(&name.as_str()) {
                    builder.insert_header((name.clone(), value.clone()));
                }
            }
            let guarded_stream = GuardedStream::new(resp, guard);
            Ok(builder.streaming(MetricsStream::new(guarded_stream, metrics_ctx)))
        }
        Err(e) => handle_send_error(e, &url),
    }
}

fn handle_send_error(e: awc::error::SendRequestError, url: &str) -> Result<HttpResponse, Error> {
    match e {
        awc::error::SendRequestError::Timeout => {
            error!("Timeout: {}", url);
            Ok(HttpResponse::GatewayTimeout().finish())
        }
        _ => {
            error!("Send error {}: {}", url, e);
            Ok(HttpResponse::ServiceUnavailable().finish())
        }
    }
}

/// Spawn executor tasks for all PushPull instances.
/// Call this after constructing `State` and before starting the HTTP server.
pub fn spawn_executors(state: &web::Data<State>, batch_timeout: Duration) {
    if !matches!(state.dispatch_mode, DispatchMode::PushPull) {
        return;
    }
    for instance in &state.instances {
        if instance.handles.is_some() {
            actix_web::rt::spawn(run_executor(instance.clone(), batch_timeout));
        }
    }
}
