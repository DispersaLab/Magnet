use crate::openai::{ChatCompletionRequest, CompletionRequest, RoutableRequest};
use actix_web::{Error, HttpResponse, rt::time::sleep, web};
use awc::Client;
use dashmap::DashMap;
use log::{debug, error, info, warn};
use rand::SeedableRng;
use rand::rngs::StdRng;
use rand_distr::{Distribution, Uniform};
use regex::Regex;
use std::{
    cell::RefCell,
    sync::{Arc, Mutex},
};

pub const MAX_RETRIES: usize = 4;
pub const RETRY_DELAY: std::time::Duration = std::time::Duration::from_millis(100);

#[derive(Debug)]
pub enum RoutingPolicy {
    KvCacheAware,
    Serverless,
    AlwaysCacheMiss,
}
pub struct State {
    pub routing_policy: RoutingPolicy,
    pub server_addrs: Vec<String>,
    pub hash_map: Arc<DashMap<String, usize>>,
    pub rng: Mutex<StdRng>,
    pub uniform: Uniform<usize>,
    pub re: Option<Regex>,
}

impl State {
    pub fn new(
        routing_policy: RoutingPolicy,
        server_addrs: Vec<String>,
        regex_str: Option<&str>,
        seed: u64,
    ) -> Self {
        let n = server_addrs.len();
        info!(
            "Initializing State with {} servers, policy: {:?}, seed: {}",
            n, routing_policy, seed
        );

        let regex = {
            if let Some(regex_str) = regex_str {
                Some(Regex::new(regex_str).unwrap())
            } else {
                None
            }
        };

        Self {
            routing_policy,
            server_addrs,
            hash_map: Arc::new(DashMap::new()),
            rng: Mutex::new(StdRng::seed_from_u64(seed)),
            uniform: Uniform::new(0, n).unwrap(),
            re: regex,
        }
    }

    pub fn random_server_idx(&self) -> usize {
        let mut rng = self.rng.lock().unwrap();
        let idx = self.uniform.sample(&mut *rng);
        debug!("Random server selection: index {}", idx);
        idx
    }

    pub fn insert(&self, key: String, value: usize) {
        self.hash_map.insert(key, value);
    }

    pub fn get(&self, key: &str) -> Option<usize> {
        match self.hash_map.get(key) {
            Some(entry) => Some(*entry.value()),
            None => None,
        }
    }

    // Given a prompt, find the server that previously saw it
    pub fn find_server(&self, prompt: &str) -> Option<usize> {
        let prefix = if let Some(first_user_prompt) = self.extract_user_prompts(prompt).first() {
            if !first_user_prompt.is_empty() {
                first_user_prompt
                    .chars()
                    .take(100.min(first_user_prompt.len()))
                    .collect::<String>()
            } else {
                // Regex failed or found no user prompt: fallback to raw prompt prefix
                prompt
                    .chars()
                    .take(100.min(prompt.len()))
                    .collect::<String>()
            }
        } else {
            // Regex failed or found no user prompt: fallback to raw prompt prefix
            prompt
                .chars()
                .take(100.min(prompt.len()))
                .collect::<String>()
        };
        self.get(&prefix)
    }

    pub fn extract_user_prompts(&self, templated: &str) -> Vec<String> {
        if self.re.is_none() {
            return vec![];
        }
        let re = self.re.as_ref().unwrap();
        re.captures_iter(templated)
            .filter_map(|cap| cap.get(1).map(|m| m.as_str().trim().to_string()))
            .collect()
    }
}

// Let's reuse client per-thread
thread_local! {
    static CLIENT: RefCell<Option<Client>> = RefCell::new(None);
}

pub fn get_or_create_client() -> Client {
    CLIENT.with(|c| {
        let mut client_opt = c.borrow_mut();
        if client_opt.is_none() {
            *client_opt = Some(
                Client::builder()
                    .timeout(std::time::Duration::from_secs(300))
                    .connector(
                        awc::Connector::new()
                            .timeout(std::time::Duration::from_secs(15))
                            .conn_lifetime(std::time::Duration::from_secs(300))
                            .conn_keep_alive(std::time::Duration::from_secs(5))
                            .limit(512),
                    )
                    .finish(),
            );
        }
        client_opt.as_ref().unwrap().clone()
    })
}

// Dynamic Routing
pub fn register_proxy_routes(cfg: &mut web::ServiceConfig, n: usize) {
    info!("Registering {} direct proxy routes", n * 2);
    for i in 1..=n {
        let chat_path = format!("/api/{}/v1/chat/completions", i);
        let completion_path = format!("/api/{}/v1/completions", i);
        let models_path = format!("/api/{}/v1/models", i);
        let health_path = format!("/api/{}/health", i);

        debug!("Registering route: {} -> server index {}", chat_path, i - 1);
        cfg.service(web::resource(&chat_path).route(web::post().to(
            move |body: web::Json<ChatCompletionRequest>, state: web::Data<State>| {
                direct_proxy_handler(body, state, i - 1, "/v1/chat/completions")
            },
        )));

        debug!(
            "Registering route: {} -> server index {}",
            completion_path,
            i - 1
        );
        cfg.service(web::resource(&completion_path).route(web::post().to(
            move |body: web::Json<CompletionRequest>, state: web::Data<State>| {
                direct_proxy_handler(body, state, i - 1, "/v1/completions")
            },
        )));

        debug!(
            "Registering route: {} -> server index {}",
            models_path,
            i - 1
        );
        cfg.service(
            web::resource(&models_path).route(
                web::get().to(move |state: web::Data<State>| {
                    direct_get_handler(state, i - 1, "/v1/models")
                }),
            ),
        );

        debug!(
            "Registering route: {} -> server index {}",
            health_path,
            i - 1
        );
        cfg.service(
            web::resource(&health_path).route(
                web::get().to(move |state: web::Data<State>| {
                    direct_get_handler(state, i - 1, "/v1/health")
                }),
            ),
        );
    }
}

// Generic proxy handler using the trait
pub async fn proxy_handler<T>(
    body: web::Json<T>,
    state: web::Data<State>,
    endpoint: &str,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    debug!("Proxy handler called for endpoint: {}", endpoint);
    let request = body.into_inner();

    let model = request.get_model();
    let is_streaming = request.is_streaming();
    debug!(
        "Request details - model: {}, streaming: {}",
        model, is_streaming
    );

    let target_idx = select_target(&request, &state)?;

    info!(
        "Routing request to server index {} ({})",
        target_idx, state.server_addrs[target_idx]
    );
    forward_request(target_idx, endpoint, &request, &state).await
}

pub fn select_target<T: RoutableRequest>(request: &T, state: &State) -> Result<usize, Error> {
    match state.routing_policy {
        RoutingPolicy::KvCacheAware => {
            debug!("Using KV-cache aware routing");
            // Extract the first prompt, check if present in the hashmap and return the corresponding server
            if let Some(prompts) = request.get_prompts() {
                if let Some(prompt) = prompts.first() {
                    let server = state.find_server(prompt);
                    if let Some(server_idx) = server {
                        debug!(
                            "KV-cache HIT: Prompt prefix routing to same server {}",
                            server_idx
                        );
                        return Ok(server_idx);
                    } else {
                        debug!("KV-cache MISS: Prompt prefix not found in hashmap");
                        return Ok(state.random_server_idx());
                    }
                } else {
                    panic!("No prompts found in request") // TODO: Remove this and manage the error
                }
            } else {
                panic!("No prompts found in request") // TODO: Remove this and manage the error
            }
        }
        RoutingPolicy::Serverless => {
            debug!("Using serverless (random) routing");
            // Random routing with fixed seed
            Ok(state.random_server_idx())
        }
        RoutingPolicy::AlwaysCacheMiss => {
            debug!("Using always cache miss routing");
            if let Some(prompts) = request.get_prompts() {
                if let Some(prompt) = prompts.first() {
                    let server = state.find_server(prompt);
                    if let Some(server_idx) = server {
                        debug!("Reroute the request to a random server :-)");
                        loop {
                            let random_idx = state.random_server_idx();
                            if random_idx != server_idx {

                                return Ok(random_idx);
                            }
                        }
                    } else {
                        return Ok(state.random_server_idx());
                    }
                } else {
                    panic!("No prompts found in request") // TODO: Remove this and manage the error
                }
            } else {
                panic!("No prompts found in request") // TODO: Remove this and manage the error
            }
        }
    }
}

// Direct proxy to specific server
async fn direct_proxy_handler<T>(
    body: web::Json<T>,
    state: web::Data<State>,
    server_idx: usize,
    endpoint: &str,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    info!(
        "Direct proxy to server index {} at endpoint {}",
        server_idx, endpoint
    );
    forward_request(server_idx, endpoint, &body.into_inner(), &state).await
}

async fn direct_get_handler(
    state: web::Data<State>,
    server_idx: usize,
    endpoint: &str,
) -> Result<HttpResponse, Error> {
    info!(
        "Direct GET proxy to server index {} at endpoint {}",
        server_idx, endpoint
    );
    forward_get_request(server_idx, endpoint, &state).await
}

// Forward request to target vLLM server
async fn forward_request<T>(
    server_idx: usize,
    endpoint: &str,
    request: &T,
    state: &State,
) -> Result<HttpResponse, Error>
where
    T: RoutableRequest,
{
    let client = get_or_create_client();

    let target_url = &state.server_addrs[server_idx];
    // Check ther type of the request, extract the prompt and save it in the hashmap
    if let Some(prompts) = request.get_prompts() {
        if let Some(prompt) = prompts.first() {
            let prefix = if let Some(first_user_prompt) = state.extract_user_prompts(prompt).first()
            {
                if !first_user_prompt.is_empty() {
                    first_user_prompt
                        .chars()
                        .take(100.min(first_user_prompt.len()))
                        .collect::<String>()
                } else {
                    prompt
                        .chars()
                        .take(100.min(prompt.len()))
                        .collect::<String>()
                }
            } else {
                // Regex failed or found no user prompt: fallback to raw prompt prefix
                prompt
                    .chars()
                    .take(100.min(prompt.len()))
                    .collect::<String>()
            };

            if let Some(existing_idx) = state.get(&prefix) {
                if existing_idx == server_idx {
                    debug!(
                        "KV-cache HIT: Prompt prefix {} routing to same server {}",
                        prefix, server_idx
                    );
                } else {
                    debug!(
                        "KV-cache MISS: Prompt prefix {} previously on server {}, now on {}",
                        prefix, existing_idx, server_idx
                    );
                    // Update mapping to the new server
                    state.insert(prefix, server_idx);
                }
            } else {
                debug!(
                    "New prompt prefix {}, storing mapping to server {}",
                    prefix, server_idx
                );
                state.insert(prefix, server_idx);
            }
        }
    }

    // Build full URL
    let url = format!("{}{}", target_url, endpoint);
    debug!("Forwarding request to: {}", url);

    // Serialize using the trait method
    let body_value = request.get_json();

    // Make request with awc with retry logic
    let response = {
        let mut last_response = None;

        for attempt in 0..=MAX_RETRIES {
            let res = client.post(&url).send_json(&body_value).await;

            let should_break = match &res {
                Ok(resp) => {
                    let status = resp.status();
                    if status.is_success() || status.is_client_error() {
                        true // Don't retry on success or 4xx errors
                    } else {
                        warn!(
                            "Attempt {}/{}: Request to {} failed with status code {}",
                            attempt + 1,
                            MAX_RETRIES + 1,
                            url,
                            status
                        );
                        false
                    }
                }
                Err(e) => {
                    warn!(
                        "Attempt {}/{}: Failed to send request to {}: {}",
                        attempt + 1,
                        MAX_RETRIES + 1,
                        url,
                        e
                    );
                    false
                }
            };

            last_response = Some(res);

            if should_break || attempt == MAX_RETRIES {
                break;
            }

            sleep(RETRY_DELAY).await;
        }

        last_response.unwrap()
    };

    match response {
        Ok(resp) => {
            let status = resp.status();
            let mut client_resp = HttpResponse::build(status);

            for (name, value) in resp.headers().iter() {
                match name.as_str() {
                    // Hop-by-Hop Headers (RFC 7230) - Must Remove
                    "connection"
                    | "keep-alive"
                    | "proxy-authenticate"
                    | "proxy-authorization"
                    | "te"
                    | "trailer"
                    | "transfer-encoding"
                    | "upgrade" => {
                        continue;
                    }

                    "content-length" => {
                        continue;
                    }

                    "content-encoding" => {
                        continue;
                    }

                    _ => {
                        client_resp.insert_header((name.clone(), value.clone()));
                    }
                }
            }

            Ok(client_resp.streaming(resp))
        }
        Err(e) => match e {
            awc::error::SendRequestError::Timeout => {
                error!("Request to {} timed out", url);
                Ok(HttpResponse::GatewayTimeout().finish())
            }
            _ => {
                error!("Failed to send request to {}: {}", url, e);
                Ok(HttpResponse::ServiceUnavailable().finish())
            }
        },
    }
}

// Forward GET request to target vLLM server
async fn forward_get_request(
    server_idx: usize,
    endpoint: &str,
    state: &State,
) -> Result<HttpResponse, Error> {
    let client = get_or_create_client();

    let target_url = &state.server_addrs[server_idx];
    let url = format!("{}{}", target_url, endpoint);

    debug!("Forwarding GET request to: {}", url);

    let response = client.get(&url).send().await;

    match response {
        Ok(resp) => {
            let status = resp.status();
            let mut client_resp = HttpResponse::build(status);

            for (name, value) in resp.headers().iter() {
                match name.as_str() {
                    // Hop-by-Hop Headers (RFC 7230) - Must Remove
                    "connection"
                    | "keep-alive"
                    | "proxy-authenticate"
                    | "proxy-authorization"
                    | "te"
                    | "trailer"
                    | "transfer-encoding"
                    | "upgrade" => {
                        continue;
                    }

                    "content-length" => {
                        continue;
                    }

                    "content-encoding" => {
                        continue;
                    }

                    _ => {
                        client_resp.insert_header((name.clone(), value.clone()));
                    }
                }
            }

            Ok(client_resp.streaming(resp))
        }
        Err(e) => match e {
            awc::error::SendRequestError::Timeout => {
                error!("Request to {} timed out", url);
                Ok(HttpResponse::GatewayTimeout().finish())
            }
            _ => {
                error!("Failed to send request to {}: {}", url, e);
                Ok(HttpResponse::ServiceUnavailable().finish())
            }
        },
    }
}
