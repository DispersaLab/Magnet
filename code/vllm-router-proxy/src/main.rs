use actix_web::{App, Error, HttpRequest, HttpResponse, HttpServer, web};
use awc::Client;
use bytes::Bytes;
use clap::Parser;
use log::{debug, info, warn};
use regex::Regex;
use std::cell::RefCell;
use std::net::SocketAddr;
use std::time::Duration;

/// Minimal proxy that injects X-Session-ID derived from the first user prompt.
///
/// For /v1/chat/completions  -> extracts messages[0].content directly from JSON.
/// For /v1/completions       -> applies --regex to the templated prompt string.
/// All other paths are forwarded transparently.
#[derive(Parser, Debug)]
#[command(name = "vllm-router-proxy")]
struct Args {
    /// Address to listen on
    #[arg(long, default_value = "0.0.0.0:8081")]
    listen: SocketAddr,

    /// Upstream URL (e.g. http://10.0.0.1:8080)
    #[arg(long)]
    upstream: String,

    /// Header name to inject
    #[arg(long, default_value = "x-session-id")]
    header: String,

    /// Regex with one capture group to extract the user prompt from a
    /// chat-templated completion string.
    /// Example (Llama3):  "\[INST\](.*?)\[/INST\]"
    /// Example (ChatML):  "<\|im_start\|>user\n(.*?)<\|im_end\|>"
    #[arg(long)]
    regex: Option<String>,

    /// Number of characters from the extracted prompt to use as session key
    #[arg(long, default_value_t = 100)]
    prefix_len: usize,
}

// ── Shared state ─────────────────────────────────────────────────────────────

struct AppState {
    upstream:   String,
    header:     String,
    regex:      Option<Regex>,
    prefix_len: usize,
}

// ── Per-thread awc client ─────────────────────────────────────────────────────

thread_local! {
    static CLIENT: RefCell<Option<Client>> = RefCell::new(None);
}

fn get_or_create_client() -> Client {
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

// ── Hop-by-hop headers ────────────────────────────────────────────────────────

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

// ── Prompt extraction ─────────────────────────────────────────────────────────

fn key_from_chat_body(body: &[u8], prefix_len: usize) -> Option<String> {
    let json: serde_json::Value = serde_json::from_slice(body).ok()?;
    let content = json["messages"]
        .as_array()?
        .first()?["content"]
        .as_str()?;
    Some(content.chars().take(prefix_len).collect())
}

fn key_from_completion_body(
    body: &[u8],
    re: Option<&Regex>,
    prefix_len: usize,
) -> Option<String> {
    let json: serde_json::Value = serde_json::from_slice(body).ok()?;
    let prompt = json["prompt"].as_str()?;

    let key = if let Some(re) = re {
        re.captures_iter(prompt)
            .filter_map(|cap| cap.get(1).map(|m| m.as_str().trim().to_string()))
            .next()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| prompt.chars().take(prefix_len).collect())
    } else {
        prompt.chars().take(prefix_len).collect()
    };

    Some(key.chars().take(prefix_len).collect())
}

// ── Core forwarding ───────────────────────────────────────────────────────────

async fn forward(
    req: HttpRequest,
    body: Bytes,
    state: web::Data<AppState>,
    session_id: Option<String>,
) -> Result<HttpResponse, Error> {
    let client = get_or_create_client();

    let path = req
        .uri()
        .path_and_query()
        .map(|p| p.as_str())
        .unwrap_or("/");
    let url = format!("{}{}", state.upstream.trim_end_matches('/'), path);
    debug!("Forwarding {} {}", req.method(), url);

    let mut upstream_req = client.request(req.method().clone(), &url);

    for (name, value) in req.headers() {
        if name == actix_web::http::header::HOST {
            continue;
        }
        upstream_req = upstream_req.insert_header((name.clone(), value.clone()));
    }

    if let Some(ref id) = session_id {
        upstream_req = upstream_req.insert_header((state.header.as_str(), id.as_str()));
        debug!("injected {}={}", state.header, id);
    }

    match upstream_req.send_body(body).await {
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
        Err(e) => {
            log::error!("Upstream error for {}: {}", url, e);
            Ok(HttpResponse::BadGateway().body(format!("upstream error: {e}")))
        }
    }
}

// ── Handlers ──────────────────────────────────────────────────────────────────

async fn chat_completions(
    req: HttpRequest,
    body: Bytes,
    state: web::Data<AppState>,
) -> Result<HttpResponse, Error> {
    let session_id = key_from_chat_body(&body, state.prefix_len)
        .map(|k| format!("{:x}", md5::compute(k.as_bytes())));
    debug!("chat/completions session_id={:?}", session_id);
    forward(req, body, state, session_id).await
}

async fn completions(
    req: HttpRequest,
    body: Bytes,
    state: web::Data<AppState>,
) -> Result<HttpResponse, Error> {
    let session_id =
        key_from_completion_body(&body, state.regex.as_ref(), state.prefix_len)
            .map(|k| format!("{:x}", md5::compute(k.as_bytes())));
    debug!("completions session_id={:?}", session_id);
    forward(req, body, state, session_id).await
}

async fn passthrough(
    req: HttpRequest,
    body: Bytes,
    state: web::Data<AppState>,
) -> Result<HttpResponse, Error> {
    forward(req, body, state, None).await
}

// ── Entry point ───────────────────────────────────────────────────────────────

#[actix_web::main]
async fn main() -> std::io::Result<()> {
    env_logger::init();

    let args = Args::parse();

    let regex = match &args.regex {
        Some(r) => {
            let re = Regex::new(r).unwrap_or_else(|e| {
                eprintln!("Invalid regex: {e}");
                std::process::exit(1);
            });
            info!("Using regex: {}", r);
            Some(re)
        }
        None => {
            warn!("No --regex provided; falling back to raw prompt prefix for /v1/completions");
            None
        }
    };

    let state = web::Data::new(AppState {
        upstream:   args.upstream.clone(),
        header:     args.header.clone(),
        regex,
        prefix_len: args.prefix_len,
    });

    info!(
        "Session proxy listening on {} -> {}  (header: {})",
        args.listen, args.upstream, args.header
    );

    HttpServer::new(move || {
        App::new()
            .app_data(state.clone())
            .route("/v1/chat/completions", web::post().to(chat_completions))
            .route("/v1/completions", web::post().to(completions))
            .default_service(web::to(passthrough))
    })
    .bind_auto_h2c(args.listen)?
    .tcp_nodelay(true)
    .max_connection_rate(1024)
    .max_connections(100_000)
    .keep_alive(Duration::from_secs(15))
    .run()
    .await
}
