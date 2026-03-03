use clap::Parser;

#[derive(Parser)]
#[command(name = "rust-cli-tool")]
#[command(version = "0.0.1")]
#[command(author = "Quentin Cartier")]
#[command(about = "lsblk in Rust")]
struct Cli {
    // Add your arguments/flags here
    #[arg(long, help = "A value to print")]
    device: Option<String>,
}

fn main() {
     let _cli = Cli::parse();
    println!("Hello, world!");
    if let Some(device) = _cli.device {
        let output = serde_json::to_string(&rust_cli_tool::run_lsblk(&device)).unwrap();
         println!("Value: {}", output);
    }
}
