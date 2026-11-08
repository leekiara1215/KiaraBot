//! `kiarabot-launcher doctor`: merged local and lifecycle-backend diagnostics.
//!
//! Local checks come from the deterministic `kiarabot-launcher-core` module;
//! Docker/Compose checks come from the Compose backend. Backend command failures
//! are converted into diagnostics, never into panics.

use kiarabot_launcher_backend::ComposeBackend;
use kiarabot_launcher_core::{
    run_local_checks, CheckStatus, DiagnosticCheck, DiagnosticOptions, Platform, Result,
};
use serde::Serialize;

use crate::args::GlobalOptions;
use crate::output::{self, EXIT_FAILURE, EXIT_SUCCESS};

#[derive(Serialize)]
struct DoctorOutput<'a> {
    platform: Platform,
    overall: CheckStatus,
    checks: &'a [DiagnosticCheck],
}

/// Runs `doctor` and returns the process exit code.
///
/// # Errors
/// Returns launcher errors for path/environment resolution failures only; a
/// failed diagnostic is a normal report and exits with [`EXIT_FAILURE`].
pub fn run(global: &GlobalOptions) -> Result<i32> {
    let platform = Platform::current();
    let paths = output::resolve_paths(global)?;
    let local_report = run_local_checks(platform, &paths, &DiagnosticOptions::default());
    let mut checks = local_report.checks;
    let mut backend = ComposeBackend::new(output::default_project_name());
    let backend_check = backend.check();
    checks.extend(backend_check.checks);
    let overall = output::overall_status(&checks);

    if global.json {
        output::write_json(&DoctorOutput {
            platform,
            overall,
            checks: &checks,
        })?;
    } else {
        let os = platform.os.as_str();
        let arch = platform.arch.as_str();
        println!("kiarabot-launcher doctor");
        println!("platform: {os}/{arch}");
        output::print_check_lines(&checks);
        let overall_name = overall.as_str();
        println!("overall: {overall_name}");
    }

    let failed = checks.iter().any(|check| check.status.is_failure());
    Ok(if failed { EXIT_FAILURE } else { EXIT_SUCCESS })
}
