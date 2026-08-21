//! One HTTP/2 cleartext connection per session, multiplexing the session's in-flight requests.

use anyhow::{Context, Result, anyhow};
use bytes::Bytes;
use http_body_util::{BodyExt, Full};
use hyper::client::conn::http2::SendRequest;
use hyper::{Request, Uri};
use hyper_util::rt::{TokioExecutor, TokioIo};
use serde_json::Value;
use tokio::net::TcpStream;

pub type Sender = SendRequest<Full<Bytes>>;

/// One request's outcome as seen by the injector.
pub struct Completion {
    pub status: String,
    pub detail: String,
    pub exec_ts: Option<f64>,
    pub start_ts: Option<f64>,
}

impl Completion {
    pub fn error(detail: String) -> Self {
        Completion {
            status: "error".into(),
            detail,
            exec_ts: None,
            start_ts: None,
        }
    }
}

pub struct Target {
    pub authority: String,
    pub host: String,
    pub port: u16,
}

impl Target {
    pub fn parse(scheduler_url: &str) -> Result<Self> {
        let uri: Uri = scheduler_url
            .parse()
            .with_context(|| format!("bad --scheduler-url: {scheduler_url}"))?;
        if uri.scheme_str() != Some("http") {
            anyhow::bail!("--scheduler-url must be http:// (h2c, no TLS): {scheduler_url}");
        }
        let host = uri.host().ok_or_else(|| anyhow!("no host in URL"))?.to_string();
        let port = uri.port_u16().unwrap_or(80);
        Ok(Target {
            authority: format!("{host}:{port}"),
            host,
            port,
        })
    }

    pub fn url(&self, path: &str) -> String {
        format!("http://{}{}", self.authority, path)
    }
}

/// Open one h2c connection. The driver task owns the socket and lives as long as the sender.
pub async fn connect(target: &Target) -> Result<Sender> {
    let stream = TcpStream::connect((target.host.as_str(), target.port))
        .await
        .with_context(|| format!("connecting to {}", target.authority))?;
    stream.set_nodelay(true)?;

    let (sender, connection) =
        hyper::client::conn::http2::handshake(TokioExecutor::new(), TokioIo::new(stream))
            .await
            .with_context(|| format!("h2c handshake with {}", target.authority))?;

    tokio::spawn(async move {
        if let Err(e) = connection.await {
            eprintln!("[load-generator] connection closed: {e}");
        }
    });

    Ok(sender)
}

pub fn build(url: &str, body: Bytes) -> Result<Request<Full<Bytes>>> {
    Request::builder()
        .method("POST")
        .uri(url)
        .header("content-type", "application/json")
        .body(Full::new(body))
        .context("building request")
}

/// Read a response to completion and classify it the way the handler reports itself.
pub async fn read_completion(
    response: hyper::Response<hyper::body::Incoming>,
) -> Completion {
    let code = response.status();
    let body = match response.into_body().collect().await {
        Ok(b) => b.to_bytes(),
        Err(e) => return Completion::error(format!("body: {e}")),
    };

    let parsed: Option<Value> = serde_json::from_slice(&body).ok();

    if !code.is_success() {
        let detail: String = String::from_utf8_lossy(&body).chars().take(200).collect();
        return Completion {
            status: "error".into(),
            detail,
            exec_ts: None,
            start_ts: None,
        };
    }

    match parsed {
        Some(Value::Object(map)) => {
            let status = map
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or("success")
                .to_string();
            let detail = if status == "success" {
                String::new()
            } else {
                map.get("reason")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string()
            };
            Completion {
                status,
                detail,
                exec_ts: map.get("exec_ts").and_then(Value::as_f64),
                start_ts: map.get("start_ts").and_then(Value::as_f64),
            }
        }
        // 2xx with a body that is not a status dict: completed, but flagged.
        _ => Completion {
            status: "success".into(),
            detail: "unparsed body".into(),
            exec_ts: None,
            start_ts: None,
        },
    }
}

/// Blocking round trip, used by the unmeasured setup phase and the health probe.
pub async fn round_trip(sender: &mut Sender, url: &str, body: Bytes) -> Result<Completion> {
    let response = sender.send_request(build(url, body)?).await?;
    Ok(read_completion(response).await)
}

pub async fn health(sender: &mut Sender, url: &str) -> bool {
    let request = Request::builder()
        .method("GET")
        .uri(url)
        .body(Full::new(Bytes::new()));
    let Ok(request) = request else { return false };
    match sender.send_request(request).await {
        Ok(response) => {
            let ok = response.status().is_success();
            let _ = response.into_body().collect().await;
            ok
        }
        Err(_) => false,
    }
}
