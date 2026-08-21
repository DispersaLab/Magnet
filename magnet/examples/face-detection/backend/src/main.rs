mod backend;
mod fd;

use actix_web::{App, HttpResponse, HttpServer, Responder, get, post, web};
use clap::Parser;
use log::info;
use serde_json::json;

use backend::{BackendState, PushBatch, run_batch};

#[derive(Parser, Debug, Clone)]
#[command(
    name = "face-detection-backend",
    about = "Example magnet backend: face detection over HTTP push/pull"
)]
struct Cli {
    /// Address to bind the HTTP server on.
    #[arg(long, env = "LISTEN", default_value = "0.0.0.0:9000")]
    listen: String,

    /// URL of the magnet scheduler (e.g. http://127.0.0.1:8080).
    #[arg(long, env = "SCHEDULER_URL", default_value = "http://127.0.0.1:8080")]
    scheduler_url: String,

    /// Enable pull mode: after processing the pushed batch, keep draining
    /// the scheduler queue via POST /pull/{instance_id} until empty.
    #[arg(long, env = "SCHEDULER_PULL", default_value_t = false)]
    pull: bool,

    /// Maximum number of concurrent in-flight requests. 0 = unlimited.
    /// In pull mode, pulling stops while the backend is saturated.
    #[arg(long, env = "MAX_IN_FLIGHT", default_value_t = 4)]
    max_in_flight: usize,

    /// Path to the seeta_fd_frontal_v1.0.bin model file.
    #[arg(long, env = "MODEL_PATH", default_value = "seeta_fd_frontal_v1.0.bin")]
    model_path: String,
}

#[post("/push")]
async fn push(
    batch: web::Json<PushBatch>,
    state: web::Data<std::sync::Arc<BackendState>>,
) -> impl Responder {
    let accepted = batch.requests.len();
    let s = state.get_ref().clone();
    tokio::spawn(run_batch(batch.into_inner(), s));
    HttpResponse::Accepted().json(json!({ "accepted": accepted }))
}

#[get("/health")]
async fn health() -> impl Responder {
    HttpResponse::Ok().body("ok")
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let cli = Cli::parse();

    unsafe { std::env::set_var("RUST_LOG", "info") };
    env_logger::init();

    info!(
        "Backend starting: listen={}, scheduler={}, pull={}, max_in_flight={}",
        cli.listen, cli.scheduler_url, cli.pull, cli.max_in_flight
    );

    if !std::path::Path::new(&cli.model_path).exists() {
        anyhow::bail!(
            "model file not found at '{}'. Copy seeta_fd_frontal_v1.0.bin or pass --model-path.",
            cli.model_path
        );
    }

    let state = BackendState::new(
        cli.scheduler_url.clone(),
        cli.pull,
        cli.max_in_flight,
        cli.model_path.clone(),
    );
    let data = web::Data::new(state);

    HttpServer::new(move || {
        App::new()
            .app_data(web::JsonConfig::default().limit(512 * 1024 * 1024))
            .app_data(web::PayloadConfig::default().limit(512 * 1024 * 1024))
            .app_data(data.clone())
            .service(push)
            .service(health)
    })
    .bind(&cli.listen)?
    .run()
    .await?;

    Ok(())
}
