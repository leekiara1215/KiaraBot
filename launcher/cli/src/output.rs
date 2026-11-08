//! Stable CLI output, exit codes and shared option resolution.
//!
//! The JSON shapes and the exit codes are part of the frozen W1 CLI contract:
//! scripts must be able to rely on them, so they live in one place instead of
//! being scattered across command modules.

use kiarabot_launcher_core::state::InstallPhase;
use kiarabot_launcher_core::{
    CheckStatus, DataPaths, DiagnosticCheck, Environment, ErrorCode, LauncherError, Platform,
    Result,
};
use serde::Serialize;

use crate::args::GlobalOptions;

/// The command succeeded.
pub const EXIT_SUCCESS: i32 = 0;
/// A runtime failure (failed check, I/O error, backend command failure).
pub const EXIT_FAILURE: i32 = 1;
/// The command line was invalid.
pub const EXIT_USAGE: i32 = 2;
/// Operator attention required (blocked/unknown state, backend not implemented
/// or too old); do not blindly rerun.
pub const EXIT_NEEDS_ATTENTION: i32 = 3;

const USAGE: &str = "\
usage: kiarabot-launcher <command> [options]

commands:
  version                     print the launcher version and current platform
  doctor                      inspect the local environment and Docker/Compose prerequisites
  status                      report the persisted install state
  install --dry-run           print the planned install steps without executing anything

options:
  --data-dir <PATH>           absolute instance data directory (defaults to the OS-specific path)
  --json                      emit stable machine-readable JSON
  --release-version <VER>     release version for install planning (default 0.0.0-dev)
  --backend <compose|native>  lifecycle backend for install planning (default compose)
  --manifest <FILE>           release resource manifest (requires --staging-dir)
  --staging-dir <DIR>         staged release resources (requires --manifest)
  -h, --help                  print this usage text

exit codes:
  0  success
  1  runtime failure (failed diagnostic, I/O error, backend failure)
  2  usage error
  3  operator attention required (blocked or unknown install state, backend not implemented or too old)
";

/// Prints the usage text to standard output.
pub fn print_usage() {
    print!("{USAGE}");
}

fn print_usage_to_stderr() {
    eprint!("{USAGE}");
}

/// Maps a launcher error to the frozen CLI exit code.
#[must_use]
pub fn exit_code_for(error: &LauncherError) -> i32 {
    match error.code() {
        ErrorCode::UsageInvalid => EXIT_USAGE,
        ErrorCode::BackendNotImplemented
        | ErrorCode::BackendVersionTooOld
        | ErrorCode::InstanceLockBusy
        | ErrorCode::StateStepBlocked
        | ErrorCode::StateUnknownOutcome
        | ErrorCode::StateNotResumable => EXIT_NEEDS_ATTENTION,
        _ => EXIT_FAILURE,
    }
}

#[derive(Serialize)]
struct ErrorBody<'a> {
    code: &'a str,
    detail: &'a str,
}

#[derive(Serialize)]
struct ErrorEnvelope<'a> {
    error: ErrorBody<'a>,
}

/// Reports one error in the mode selected by `--json`.
///
/// JSON mode writes the stable `{"error":{"code","detail"}}` document to
/// standard output; text mode writes `error[<code>]: <detail>` to standard
/// error and, for usage errors, the usage text as well.
pub fn report_error(json: bool, error: &LauncherError) {
    if json {
        let envelope = ErrorEnvelope {
            error: ErrorBody {
                code: error.code().as_str(),
                detail: error.detail(),
            },
        };
        match serde_json::to_string(&envelope) {
            Ok(encoded) => println!("{encoded}"),
            Err(_) => {
                let code = error.code().as_str();
                let detail = error.detail();
                eprintln!("error[{code}]: {detail}");
            }
        }
        return;
    }
    if error.code() == ErrorCode::UsageInvalid {
        print_usage_to_stderr();
    }
    let code = error.code().as_str();
    let detail = error.detail();
    eprintln!("error[{code}]: {detail}");
}

/// Serializes `value` as one JSON line on standard output.
///
/// # Errors
/// Returns [`ErrorCode::IoFailed`] if the value cannot be encoded.
pub fn write_json<T: Serialize>(value: &T) -> Result<()> {
    let encoded = serde_json::to_string(value).map_err(|error| {
        LauncherError::with_source(ErrorCode::IoFailed, "cannot encode JSON output", error)
    })?;
    println!("{encoded}");
    Ok(())
}

#[derive(Serialize)]
struct VersionOutput {
    name: &'static str,
    version: &'static str,
    platform: Platform,
}

/// Prints the launcher version as text or as the frozen version JSON document.
///
/// # Errors
/// Returns [`ErrorCode::IoFailed`] if the version JSON cannot be encoded.
pub fn print_version(json: bool) -> Result<()> {
    if json {
        write_json(&VersionOutput {
            name: "kiarabot-launcher",
            version: env!("CARGO_PKG_VERSION"),
            platform: Platform::current(),
        })
    } else {
        let version = env!("CARGO_PKG_VERSION");
        println!("kiarabot-launcher {version}");
        Ok(())
    }
}

/// Resolves the instance data paths for the current command.
///
/// `--data-dir` keeps every path below one absolute directory; without it the
/// OS-specific default layout is resolved from the process environment.
///
/// # Errors
/// Returns [`ErrorCode::PathInvalid`] for a relative `--data-dir` and
/// [`ErrorCode::EnvironmentMissing`] when the environment cannot be resolved.
pub fn resolve_paths(global: &GlobalOptions) -> Result<DataPaths> {
    match &global.data_dir {
        Some(path) => {
            if !path.is_absolute() {
                return Err(LauncherError::new(
                    ErrorCode::PathInvalid,
                    format!("--data-dir must be an absolute path: {}", path.display()),
                ));
            }
            Ok(DataPaths::with_root(path))
        }
        None => {
            let environment = Environment::current()?;
            DataPaths::resolve(&environment)
        }
    }
}

/// Compose project name used for planning and diagnostics.
///
/// `COMPOSE_PROJECT_NAME` is honored so operators keep using the same project
/// scope as their deployment scripts; otherwise a neutral default is used.
#[must_use]
pub fn default_project_name() -> String {
    std::env::var("COMPOSE_PROJECT_NAME")
        .ok()
        .filter(|name| !name.trim().is_empty())
        .unwrap_or_else(|| "kiarabot".to_string())
}

/// Stable lowercase name of an install phase.
#[must_use]
pub fn phase_name(phase: InstallPhase) -> &'static str {
    match phase {
        InstallPhase::Preparing => "preparing",
        InstallPhase::ResourcesVerified => "resources_verified",
        InstallPhase::SecretsReady => "secrets_ready",
        InstallPhase::ClusterReady => "cluster_ready",
        InstallPhase::DatabasesReady => "databases_ready",
        InstallPhase::IdentityReady => "identity_ready",
        InstallPhase::Published => "published",
        InstallPhase::Complete => "complete",
        InstallPhase::Blocked => "blocked",
        InstallPhase::UnknownOutcome => "unknown_outcome",
    }
}

/// Worst status across checks: fail beats warn beats pass; info is ignored.
#[must_use]
pub fn overall_status(checks: &[DiagnosticCheck]) -> CheckStatus {
    if checks.iter().any(|check| check.status == CheckStatus::Fail) {
        return CheckStatus::Fail;
    }
    if checks.iter().any(|check| check.status == CheckStatus::Warn) {
        return CheckStatus::Warn;
    }
    CheckStatus::Pass
}

/// Prints diagnostic checks in the human-readable `doctor` style.
pub fn print_check_lines(checks: &[DiagnosticCheck]) {
    for check in checks {
        let status = check.status.as_str();
        let id = check.id;
        let summary = &check.summary;
        println!("  [{status}] {id}: {summary}");
        if let Some(detail) = &check.detail {
            println!("         detail: {detail}");
        }
        if let Some(remediation) = &check.remediation {
            println!("         remediation: {remediation}");
        }
    }
}
