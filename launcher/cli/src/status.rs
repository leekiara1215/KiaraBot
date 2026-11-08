//! `kiarabot-launcher status`: report the persisted install state.
//!
//! The command is read-only. A `running` step loaded from disk means a previous
//! launcher process exited without finishing it; the step is reported as
//! `unknown` (blocked) in this report and the state document is left untouched,
//! so inspecting status never rewrites installation evidence. Blocked or unknown
//! states exit with the "operator attention required" code instead of suggesting
//! a blind rerun.

use std::path::Path;

use kiarabot_launcher_core::state::{
    load_state_if_present, InstallPhase, InstallState, StepStatus,
};
use kiarabot_launcher_core::Result;
use serde::Serialize;

use crate::args::GlobalOptions;
use crate::output::{self, EXIT_NEEDS_ATTENTION, EXIT_SUCCESS};

#[derive(Serialize)]
struct StatusOutput<'a> {
    installed: bool,
    state: Option<&'a InstallState>,
    resumable: bool,
    blocked_reason: Option<&'a str>,
}

/// Runs `status` and returns the process exit code.
///
/// # Errors
/// Propagates path resolution and state loading errors (missing state is not an
/// error, a corrupt document is).
pub fn run(global: &GlobalOptions) -> Result<i32> {
    let paths = output::resolve_paths(global)?;
    let loaded = load_state_if_present(&paths.install_state_file)?;
    let Some(mut state) = loaded else {
        if global.json {
            output::write_json(&StatusOutput {
                installed: false,
                state: None,
                resumable: false,
                blocked_reason: None,
            })?;
        } else {
            let path = paths.install_state_file.display();
            println!("installed: no");
            println!("install state: absent ({path})");
        }
        return Ok(EXIT_SUCCESS);
    };

    let recovered_interrupted_step = state.mark_interrupted_as_unknown();
    let resumable = state.is_resumable();
    let blocked_reason = blocked_reason(&state);

    if global.json {
        output::write_json(&StatusOutput {
            installed: true,
            state: Some(&state),
            resumable,
            blocked_reason: blocked_reason.as_deref(),
        })?;
    } else {
        print_status_text(
            &state,
            resumable,
            blocked_reason.as_deref(),
            &paths.install_state_file,
        );
        if recovered_interrupted_step {
            println!(
                "warning: an interrupted step was reported as unknown; verify the real resource state before retrying"
            );
        }
    }

    Ok(if blocked_reason.is_some() {
        EXIT_NEEDS_ATTENTION
    } else {
        EXIT_SUCCESS
    })
}

fn blocked_reason(state: &InstallState) -> Option<String> {
    if let Some(step) = state
        .steps
        .iter()
        .find(|step| step.status == StepStatus::Failed)
    {
        let id = &step.id;
        let code = step.error_code.as_deref().unwrap_or("no error code");
        return Some(format!(
            "install step `{id}` failed with {code}; verify the real resource state and the remediation before retrying"
        ));
    }
    if let Some(step) = state
        .steps
        .iter()
        .find(|step| step.status == StepStatus::Unknown)
    {
        let id = &step.id;
        return Some(format!(
            "install step `{id}` has an unknown outcome; verify the real resource state before retrying (do not blindly rerun)"
        ));
    }
    if matches!(
        state.phase,
        InstallPhase::Blocked | InstallPhase::UnknownOutcome
    ) {
        return Some(
            "installation is blocked and requires operator investigation before it can be resumed"
                .to_string(),
        );
    }
    None
}

fn print_status_text(
    state: &InstallState,
    resumable: bool,
    blocked_reason: Option<&str>,
    state_path: &Path,
) {
    let install_id = &state.install_id;
    let backend = state.backend.as_str();
    let release_version = &state.release_version;
    let phase = output::phase_name(state.phase);
    let succeeded = state
        .steps
        .iter()
        .filter(|step| step.status == StepStatus::Succeeded)
        .count();
    let total = state.steps.len();
    let resumable_text = if resumable { "yes" } else { "no" };
    let path = state_path.display();
    println!("installed: yes");
    println!("install id: {install_id}");
    println!("backend: {backend}");
    println!("release version: {release_version}");
    println!("phase: {phase}");
    println!("steps: {succeeded}/{total} succeeded");
    println!("resumable: {resumable_text}");
    if let Some(reason) = blocked_reason {
        println!("blocked: {reason}");
    } else if let Some(next) = state.next_actionable_step() {
        let next_id = &next.id;
        println!("next step: {next_id}");
    }
    println!("install state: {path}");
}
