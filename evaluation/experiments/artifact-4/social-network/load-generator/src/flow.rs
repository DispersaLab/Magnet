use anyhow::{Context, Result};
use futures::StreamExt;
use reqwest::Client;
use serde::Deserialize;
use std::time::Instant;

pub struct FlowResult {
    pub timeline_us: u64,
    pub post_us: Vec<u64>,
    pub image_us: Vec<u64>,
    pub bytes_sent: u64,
    pub bytes_recv: u64,
}

#[derive(Deserialize)]
struct TimelineResp {
    post_ids: Vec<u64>,
}

#[derive(Deserialize)]
struct MediaRef {
    media_id: u64,
    media_type: String,
}

#[derive(Deserialize)]
struct PostResp {
    #[allow(dead_code)]
    post_id: u64,
    #[allow(dead_code)]
    post_json: String,
    media_refs: Vec<MediaRef>,
}

/// Reads a response body chunk-by-chunk via bytes_stream().
/// This correctly handles chunked/streaming HTTP responses from actix-web.
async fn collect_body(resp: reqwest::Response) -> Result<Vec<u8>> {
    let mut stream = resp.bytes_stream();
    let mut buf = Vec::new();
    while let Some(chunk) = stream.next().await {
        buf.extend_from_slice(&chunk.context("body chunk")?);
    }
    Ok(buf)
}

pub async fn execute_flow(
    client: &Client,
    scheduler_url: &str,
    user_id: u64,
    timeline_size: usize,
) -> Result<FlowResult> {
    let mut post_us = Vec::new();
    let mut image_us = Vec::new();
    let mut bytes_sent: u64 = 0;
    let mut bytes_recv: u64 = 0;

    // Phase 1: timeline (alternate user/home by user_id parity)
    let timeline_type = if user_id % 2 == 0 {
        "read_home_timeline"
    } else {
        "read_user_timeline"
    };

    let body = serde_json::to_vec(&serde_json::json!({
        "type": timeline_type,
        "user_id": user_id,
        "start": 0,
        "stop": timeline_size,
    }))?;
    bytes_sent += body.len() as u64;


    let t = Instant::now();
    let resp = client
        .post(format!("{scheduler_url}/request"))
        .header("Content-Type", "application/json")
        .body(body)
        .send()
        .await
        .context("timeline send")?;
 
    let status = resp.status();
    let resp_bytes = collect_body(resp).await.context("timeline body")?;
    bytes_recv += resp_bytes.len() as u64;
    let timeline_us = t.elapsed().as_micros() as u64;

    if !status.is_success() {
        anyhow::bail!("timeline HTTP {}", status);
    }

    let tl: TimelineResp =
        serde_json::from_slice(&resp_bytes).context("timeline parse")?;

    // Phase 2: get_post (sequential)
    for post_id in &tl.post_ids {
        let body = serde_json::to_vec(&serde_json::json!({
            "type": "get_post",
            "post_id": post_id,
        }))?;
        bytes_sent += body.len() as u64;

        let t = Instant::now();
        let resp = client
            .post(format!("{scheduler_url}/request"))
            .header("Content-Type", "application/json")
            .body(body)
            .send()
            .await
            .context("get_post send")?;

        let status = resp.status();
        let resp_bytes = collect_body(resp).await.context("get_post body")?;
        bytes_recv += resp_bytes.len() as u64;
        post_us.push(t.elapsed().as_micros() as u64);

        if !status.is_success() {
            anyhow::bail!("get_post HTTP {}", status);
        }

        let pr: PostResp =
            serde_json::from_slice(&resp_bytes).context("get_post parse")?;

        // Phase 3: get_media (sequential)
        for mr in &pr.media_refs {
            let body = serde_json::to_vec(&serde_json::json!({
                "type": "get_media",
                "post_id": post_id,
                "media_id": mr.media_id,
                "media_type": mr.media_type,
            }))?;
            bytes_sent += body.len() as u64;

            let t = Instant::now();
            let resp = client
                .post(format!("{scheduler_url}/request"))
                .header("Content-Type", "application/json")
                .body(body)
                .send()
                .await
                .context("get_media send")?;

            let status = resp.status();
            let resp_bytes = collect_body(resp).await.context("get_media body")?;
            bytes_recv += resp_bytes.len() as u64;
            image_us.push(t.elapsed().as_micros() as u64);

            if !status.is_success() {
                anyhow::bail!("get_media HTTP {}", status);
            }
        }
    }

    Ok(FlowResult { timeline_us, post_us, image_us, bytes_sent, bytes_recv })
}
