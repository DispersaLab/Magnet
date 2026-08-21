mod backend;

use std::{sync::Arc, time::Duration};

use actix_web::{get, post, web, App, HttpResponse, HttpServer, Responder};
use clap::Parser;
use log::info;
use mongodb::Client as MongoClient;
use redis::aio::MultiplexedConnection;
use serde_json::json;

use backend::{run_batch, BackendState, PushBatch};

#[derive(Parser, Debug, Clone)]
#[command(name = "social-network-backend")]
struct Cli {
    #[arg(long, env = "LISTEN", default_value = "0.0.0.0:9000")]
    listen: String,

    #[arg(long, env = "SCHEDULER_URL", default_value = "http://127.0.0.1:8080")]
    scheduler_url: String,

    /// MongoDB URI for the post collection (post.post).
    #[arg(
        long,
        env = "POST_MONGO_URI",
        default_value = "mongodb://localhost:27017"
    )]
    post_mongo_uri: String,

    /// Redis URL for user-timeline sorted sets.
    #[arg(
        long,
        env = "USER_TIMELINE_REDIS_URL",
        default_value = "redis://localhost:6379"
    )]
    user_timeline_redis_url: String,

    /// Redis URL for home-timeline sorted sets.
    #[arg(
        long,
        env = "HOME_TIMELINE_REDIS_URL",
        default_value = "redis://localhost:6379"
    )]
    home_timeline_redis_url: String,

    #[arg(long, env = "CACHE_CAPACITY", default_value_t = 512)]
    cache_capacity: usize,

    #[arg(
        long,
        env = "MEDIA_FRONTEND_URL",
        default_value = "http://localhost:8081"
    )]
    media_frontend_url: String,

    /// Enable pull mode: keep draining scheduler queue after the initial push.
    #[arg(long, env = "SCHEDULER_PULL", default_value_t = false)]
    pull: bool,

    /// Max concurrent in-flight requests (0 = unlimited).
    #[arg(long, env = "MAX_IN_FLIGHT", default_value_t = 0)]
    max_in_flight: usize,
}

#[post("/push")]
async fn push(batch: web::Json<PushBatch>, state: web::Data<Arc<BackendState>>) -> impl Responder {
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
        "Connecting to MongoDB (posts: {}) and Redis",
        cli.post_mongo_uri
    );

    let post_mongo = MongoClient::with_uri_str(&cli.post_mongo_uri)
        .await?
        .database("post");

    let user_timeline_redis: MultiplexedConnection =
        redis::Client::open(cli.user_timeline_redis_url.as_str())?
            .get_multiplexed_tokio_connection()
            .await?;
    let home_timeline_redis: MultiplexedConnection =
        redis::Client::open(cli.home_timeline_redis_url.as_str())?
            .get_multiplexed_tokio_connection()
            .await?;

    let state = BackendState::new(
        cli.scheduler_url.clone(),
        cli.pull,
        cli.max_in_flight,
        cli.cache_capacity,
        cli.media_frontend_url.clone(),
        post_mongo,
        user_timeline_redis,
        home_timeline_redis,
    );
    let data = web::Data::new(state);

    info!("Listening on {}", cli.listen);

    HttpServer::new(move || {
        App::new()
            .app_data(web::JsonConfig::default().limit(4 * 1024 * 1024))
            .app_data(data.clone())
            .service(push)
            .service(health)
    })
    .bind(&cli.listen)?
    .tcp_nodelay(true)
    .max_connection_rate(1024)
    .max_connections(100_000)
    .keep_alive(Duration::from_secs(600))
    .run()
    .await?;

    Ok(())
}
