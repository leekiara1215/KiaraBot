//! `kiarabot-launcher` command line entry point.
//!
//! W1 commands: `version`, `doctor`, `status` and `install --dry-run`. The CLI
//! is intentionally dependency-free (no clap) and performs no installation
//! side effects: the only external commands it may run are read-only
//! Docker/Compose probes, which are converted into diagnostics.
//!
//! # Exit codes
//!
//! - `0`: success
//! - `1`: runtime failure (failed diagnostic, I/O error, backend command failure)
//! - `2`: usage error
//! - `3`: operator attention required (blocked/unknown install state, backend not
//!   implemented or too old); the launcher never suggests blindly rerunning
//!
//! `--help` prints the usage text and exits successfully (`0`): an explicit
//! request for help succeeded. Unknown commands/options still exit `2`.

mod args;
mod doctor;
mod install;
mod output;
mod status;

use kiarabot_launcher_core::Result;

use args::{Command, GlobalOptions, ParseOutcome};

fn main() {
    std::process::exit(run());
}

fn run() -> i32 {
    let raw: Vec<String> = std::env::args().skip(1).collect();
    let json_requested = raw.iter().any(|argument| argument == "--json");
    match args::parse(raw) {
        Ok(ParseOutcome::Help) => {
            output::print_usage();
            output::EXIT_SUCCESS
        }
        Ok(ParseOutcome::Command(global, command)) => match dispatch(&global, command) {
            Ok(code) => code,
            Err(error) => {
                output::report_error(global.json, &error);
                output::exit_code_for(&error)
            }
        },
        Err(error) => {
            output::report_error(json_requested, &error);
            output::exit_code_for(&error)
        }
    }
}

fn dispatch(global: &GlobalOptions, command: Command) -> Result<i32> {
    match command {
        Command::Version => output::print_version(global.json).map(|()| output::EXIT_SUCCESS),
        Command::Doctor => doctor::run(global),
        Command::Status => status::run(global),
        Command::Install(options) => install::run(global, &options),
    }
}
