use actix_web::{Error, HttpResponse, get, post, rt::time::sleep, web};
use log::{error, warn};

use crate::{
    openai::{ChatCompletionRequest, CompletionRequest},
    routing::{MAX_RETRIES, RETRY_DELAY, State, get_or_create_client, proxy_handler},
};

#[get("/api/v1/models")]
async fn models(state: web::Data<State>) -> Result<HttpResponse, Error> {
    let server_url = &state.server_addrs[state.random_server_idx()];
    let client = get_or_create_client();
    let url = format!("{}/v1/models", server_url);



    let response = {
        let mut last_response = None;
        for attempt in 0..=MAX_RETRIES {
            let res = client.get(&url).send().await;

            let should_break = match &res {
                Ok(resp) => {
                    let status = resp.status();
                    if status.is_success() || status.is_client_error() {
                        true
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

#[get("/api/health")]
async fn health(state: web::Data<State>) -> Result<HttpResponse, Error> {
    // Check health in all servers
    for server in &state.server_addrs {
        let client = get_or_create_client();

        let url = format!("{}/v1/health", server);
        let response = client.get(&url).send().await;

        match response {
            Ok(resp) => {
                if resp.status().is_success() {
                    continue;
                } else {
                    return Ok(HttpResponse::ServiceUnavailable().finish());
                }
            }
            Err(_) => {
                return Ok(HttpResponse::ServiceUnavailable().finish());
            }
        }
    }

    Ok(HttpResponse::Ok().finish())
}

// Handler for /v1/chat/completions
#[post("/api/v1/chat/completions")]
async fn chat_completions_handler(
    body: web::Json<ChatCompletionRequest>,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    proxy_handler(body, state, "/v1/chat/completions").await
}

// Handler for /v1/completions
#[post("/api/v1/completions")]
async fn completions_handler(
    body: web::Json<CompletionRequest>,
    state: web::Data<State>,
) -> Result<HttpResponse, Error> {
    proxy_handler(body, state, "/v1/completions").await
}
