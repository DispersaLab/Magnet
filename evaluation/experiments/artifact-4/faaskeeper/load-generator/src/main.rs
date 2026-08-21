mod analyze;
mod client;
mod config;
mod payload;
mod record;
mod run;
mod schedule;
mod seed;

use anyhow::Result;
use clap::Parser;

#[tokio::main]
async fn main() -> Result<()> {
    match config::Cli::parse().command {
        config::Command::Seed(args) => seed::main(args).await,
        config::Command::Run(args) => {
            let code = run::main(args).await?;
            if code != 0 {
                std::process::exit(code);
            }
            Ok(())
        }
    }
}
