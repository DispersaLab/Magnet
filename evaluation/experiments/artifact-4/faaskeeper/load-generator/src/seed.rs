//! Node seeding for the distributor arm: the state-table item with its `pendingUpdates`, and
//! the user-storage object. Both must exist before the run.

use std::process::Stdio;

use anyhow::{Context, Result, bail};
use serde_json::{Value, json};
use tokio::process::Command;

use crate::config::SeedArgs;
use crate::payload;
use crate::schedule::Schedule;

/// S3Reader.serialize with no epoch and no children: `<4Q1I` then `<I`, little-endian and
/// unpadded, followed by the raw payload.
fn node_object(counter: u64, data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(40 + data.len());
    for value in [0u64, counter, 0u64, counter] {
        out.extend_from_slice(&value.to_le_bytes());
    }
    out.extend_from_slice(&0u32.to_le_bytes()); // epoch entries
    out.extend_from_slice(&0u32.to_le_bytes()); // children
    out.extend_from_slice(data);
    out
}

fn state_item(path: &str, counter: u64, event_ids: &[String]) -> Value {
    json!({
        "path": {"S": path},
        "cFxidSys": {"L": [{"N": counter.to_string()}]},
        "mFxidSys": {"L": [{"N": counter.to_string()}]},
        "children": {"L": []},
        "pendingUpdates": {"L": event_ids.iter().map(|e| json!({"S": e})).collect::<Vec<_>>()},
    })
}

async fn aws(args: &[&str], region: &str) -> Result<Vec<u8>> {
    let output = Command::new("aws")
        .args(args)
        .arg("--region")
        .arg(region)
        .stdin(Stdio::null())
        .output()
        .await
        .context("running the aws CLI (is AWS CLI v2 on PATH?)")?;
    if !output.status.success() {
        bail!(
            "aws {} failed: {}",
            args.first().copied().unwrap_or(""),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(output.stdout)
}

/// The bucket name carries a stack-id-derived suffix, so it has to be looked up.
async fn discover_data_bucket(deployment: &str, region: &str) -> Result<String> {
    let prefix = format!("faaskeeper-{deployment}-data-");
    let raw = aws(&["s3api", "list-buckets"], region).await?;
    let parsed: Value = serde_json::from_slice(&raw).context("parsing list-buckets")?;
    let matches: Vec<String> = parsed["Buckets"]
        .as_array()
        .map(|buckets| {
            buckets
                .iter()
                .filter_map(|b| b["Name"].as_str())
                .filter(|name| name.starts_with(&prefix))
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default();

    match matches.len() {
        0 => bail!("no bucket matching {prefix}* -- is the stack deployed?"),
        1 => Ok(matches.into_iter().next().unwrap()),
        _ => bail!("ambiguous data bucket, found {matches:?}"),
    }
}

async fn seed_one(
    path: &str,
    event_ids: &[String],
    object: &[u8],
    counter: u64,
    table: &str,
    bucket: &str,
    region: &str,
) -> Result<()> {
    let dir = std::env::temp_dir().join(format!("fk-seed-{}", path.trim_start_matches('/')));
    let item_path = dir.with_extension("json");
    let body_path = dir.with_extension("bin");
    tokio::fs::write(&item_path, serde_json::to_vec(&state_item(path, counter, event_ids))?).await?;
    tokio::fs::write(&body_path, object).await?;

    let result = async {
        aws(
            &[
                "dynamodb",
                "put-item",
                "--table-name",
                table,
                "--item",
                &format!("file://{}", item_path.display()),
            ],
            region,
        )
        .await?;
        aws(
            &[
                "s3api",
                "put-object",
                "--bucket",
                bucket,
                "--key",
                path,
                "--body",
                &body_path.display().to_string(),
            ],
            region,
        )
        .await
    }
    .await;

    let _ = tokio::fs::remove_file(&item_path).await;
    let _ = tokio::fs::remove_file(&body_path).await;
    result.map(|_| ())
}

pub async fn main(args: SeedArgs) -> Result<()> {
    args.plan.validate()?;
    let schedule = Schedule::build(&args.plan);

    if let Some(path) = &args.emit_schedule {
        crate::schedule::write(path, &schedule)?;
        println!("[seed] {} offset(s) -> {path}", schedule.total());
        return Ok(());
    }

    let counter = args.counter_base.saturating_sub(1);
    let data = payload::random_data(args.plan.payload_size);
    let object = node_object(counter, &data);

    if let Some(path) = &args.emit_object {
        tokio::fs::write(path, &object).await?;
        println!("[seed] wrote {} bytes of node object to {path}", object.len());
        return Ok(());
    }

    let bucket = match &args.data_bucket {
        Some(b) => b.clone(),
        None => discover_data_bucket(&args.deployment_name, &args.region).await?,
    };
    let table = format!("faaskeeper-{}-state", args.deployment_name);

    println!(
        "[seed] {} node(s), {} pending update(s) in total -> {table} + {bucket}",
        args.plan.sessions,
        schedule.total()
    );

    let mut pending = Vec::new();
    for i in 0..args.plan.sessions {
        let path = args.plan.path(i);
        let session_id = args.plan.session_id(i);
        let event_ids: Vec<String> = (0..schedule.requests_for_session(i))
            .map(|seq| format!("{session_id}-{seq:06}"))
            .collect();
        pending.push((path, event_ids));
    }

    let mut failures = 0usize;
    for chunk in pending.chunks(args.concurrency.max(1)) {
        let mut tasks = Vec::with_capacity(chunk.len());
        for (path, event_ids) in chunk {
            let (path, event_ids) = (path.clone(), event_ids.clone());
            let (object, table, bucket, region) = (
                object.clone(),
                table.clone(),
                bucket.clone(),
                args.region.clone(),
            );
            tasks.push(tokio::spawn(async move {
                seed_one(
                    &path, &event_ids, &object, counter, &table, &bucket, &region,
                )
                .await
                .map_err(|e| format!("{path}: {e}"))
            }));
        }
        for task in tasks {
            if let Err(e) = task.await? {
                eprintln!("[seed] {e}");
                failures += 1;
            }
        }
    }

    if failures > 0 {
        bail!("{failures} node(s) failed to seed");
    }
    println!("[seed] done");
    Ok(())
}
