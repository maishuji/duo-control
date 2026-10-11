use clap::Parser;
use duo_control::display::watchdog::run_restore_watchdog;
use duo_control::display::{DisplayPosition, DisplayRestorePoint};
use std::process::ExitCode;
use std::time::Duration;

#[derive(Parser)]
#[command(name = "duo-control-display-watchdog")]
#[command(about = "Internal experimental display restoration worker")]
struct Args {
    /// Explicitly opt in to this experimental display-state operation.
    #[arg(long)]
    experimental_display_write: bool,
    /// KScreen connector name observed during the preflight.
    #[arg(long)]
    output: String,
    /// KScreen mode ID observed during the preflight.
    #[arg(long)]
    mode_id: String,
    /// Original horizontal output position.
    #[arg(long)]
    x: i64,
    /// Original vertical output position.
    #[arg(long)]
    y: i64,
    /// Delay before checking for an outstanding restoration.
    #[arg(long, value_name = "MILLISECONDS")]
    after_ms: u64,
}

fn main() -> ExitCode {
    let args = Args::parse();
    if !args.experimental_display_write {
        eprintln!("error: --experimental-display-write is required");
        return ExitCode::from(2);
    }

    let restore_point = DisplayRestorePoint {
        name: args.output,
        mode_id: args.mode_id,
        position: DisplayPosition {
            x: args.x,
            y: args.y,
        },
    };
    match run_restore_watchdog(&restore_point, Duration::from_millis(args.after_ms)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("display watchdog error: {error}");
            ExitCode::FAILURE
        }
    }
}
