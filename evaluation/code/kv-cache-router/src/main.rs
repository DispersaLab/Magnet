use crate::routing::{RoutingPolicy, State};
use actix_web::web::Data;
use actix_web::{App, HttpServer};
use clap::Parser;
use std::str;
use std::time::Duration;

mod endpoints;
mod openai;
mod routing;

// CLI args
#[derive(Parser, Debug)]
#[command(version, about, long_about = None)]
struct Args {
    // Number of inference servers
    #[arg(short, long, required = true)]
    num_servers: usize,
    // List of server addresses in the format http://IP:PORT
    #[arg(short, long, required = true)]
    server_addrs: Vec<String>,
    // Seeds for the random number generator
    #[arg(short, long, required = false, default_value_t = 42)]
    rng_seed: u64,
    // Routing policy (KvCacheAware, Serverless, AlwaysCacheMiss)
    #[arg(long, required = true)]
    routing_policy: String,
    // Regex for the chat template
    #[arg(long, required = false)]
    chat_template: Option<String>,
}

#[actix_web::main]
async fn main() -> std::io::Result<()> {
    env_logger::init();

    let args = Args::parse();

    // Parse args
    let routing_policy = match args.routing_policy.as_str() {
        "KvCacheAware" => RoutingPolicy::KvCacheAware,
        "Serverless" => RoutingPolicy::Serverless,
        "AlwaysCacheMiss" => RoutingPolicy::AlwaysCacheMiss,
        _ => {
            eprintln!("Invalid routing policy: {}", args.routing_policy);
            std::process::exit(1);
        }
    };

    let state = Data::new(State::new(
        routing_policy,
        args.server_addrs.clone(),
        args.chat_template.clone().as_deref(),
        args.rng_seed,
    ));

    // Start the Actix web server
    HttpServer::new(move || {
        App::new()
            .app_data(state.clone())
            // Register smart routing endpoints
            .service(endpoints::chat_completions_handler)
            .service(endpoints::completions_handler)
            .service(endpoints::models)
            .service(endpoints::health)
            // Register direct proxy routes
            .configure(|cfg| routing::register_proxy_routes(cfg, args.num_servers))
    })
    .bind_auto_h2c(("0.0.0.0", 8080))?
    .tcp_nodelay(true)
    .max_connection_rate(1024)
    .max_connections(100_000)
    .keep_alive(Duration::from_secs(600))
    .run()
    .await?;

    Ok(())
}


