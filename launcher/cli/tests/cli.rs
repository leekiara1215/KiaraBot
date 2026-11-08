//! Integration tests for the `kiarabot-launcher` binary.
//!
//! Every invocation resolves `PATH` to a directory that does not exist so the
//! Compose backend reports "Docker CLI was not found" instead of touching a real
//! Docker installation. Tests never access the network and never call a real
//! container engine.

use std::path::Path;
use std::process::{Command, Output};

use kiarabot_launcher_core::state::{
    load_state, save_state, BackendKind, InstallPhase, InstallState, StepRecord, StepStatus,
};
use tempfile::TempDir;

/// `PATH` value that cannot contain any executable, simulating a machine
/// without a container engine while keeping the test independent of the host.
const NO_DOCKER_PATH: &str = "/nonexistent-kiarabot-launcher-test-bin";

fn launcher() -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_kiarabot-launcher"));
    command.env("PATH", NO_DOCKER_PATH);
    command
}

fn run(arguments: &[&str]) -> Output {
    launcher()
        .args(arguments)
        .output()
        .expect("launcher binary must run")
}

fn exit_code(output: &Output) -> i32 {
    output.status.code().expect("process must exit with a code")
}

fn stdout_text(output: &Output) -> String {
    String::from_utf8_lossy(&output.stdout).into_owned()
}

fn stderr_text(output: &Output) -> String {
    String::from_utf8_lossy(&output.stderr).into_owned()
}

fn json_stdout(output: &Output) -> serde_json::Value {
    let text = stdout_text(output);
    serde_json::from_str(&text)
        .unwrap_or_else(|error| panic!("stdout is not valid JSON: {error}\nstdout: {text}"))
}

fn sorted_object_keys(value: &serde_json::Value) -> Vec<String> {
    let object = value.as_object().expect("JSON object");
    let mut keys: Vec<String> = object.keys().cloned().collect();
    keys.sort();
    keys
}

fn directory_mtime(path: &Path) -> std::time::SystemTime {
    std::fs::metadata(path)
        .expect("metadata")
        .modified()
        .expect("modification time")
}

fn run_with_data_dir(dir: &TempDir, arguments: &[&str]) -> Output {
    let mut all: Vec<String> = vec![
        "--data-dir".to_string(),
        dir.path().to_string_lossy().into_owned(),
    ];
    all.extend(arguments.iter().map(|argument| (*argument).to_string()));
    let borrowed: Vec<&str> = all.iter().map(String::as_str).collect();
    run(&borrowed)
}

fn state_file(dir: &TempDir) -> std::path::PathBuf {
    dir.path().join("install-state.json")
}

fn pending_state() -> InstallState {
    InstallState::new(
        "11111111-1111-4111-8111-111111111111",
        BackendKind::Compose,
        "9.9.9",
        vec![
            StepRecord::pending("resources.verify", InstallPhase::Preparing),
            StepRecord::pending("dirs.create", InstallPhase::Preparing),
        ],
    )
}

#[test]
fn version_json_reports_the_frozen_document() {
    let output = run(&["version", "--json"]);
    assert_eq!(exit_code(&output), 0);
    let value = json_stdout(&output);
    assert_eq!(value["name"], "kiarabot-launcher");
    assert_eq!(value["version"], env!("CARGO_PKG_VERSION"));
    assert!(value["platform"]["os"].is_string());
    assert!(value["platform"]["arch"].is_string());
    assert_eq!(
        sorted_object_keys(&value),
        vec!["name", "platform", "version"]
    );
}

#[test]
fn version_text_is_a_single_line() {
    let output = run(&["version"]);
    assert_eq!(exit_code(&output), 0);
    let text = stdout_text(&output);
    let expected = format!("kiarabot-launcher {}", env!("CARGO_PKG_VERSION"));
    assert_eq!(text.trim(), expected.as_str());
}

#[test]
fn status_json_reports_not_installed_for_an_empty_data_dir() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(&dir, &["status", "--json"]);
    assert_eq!(exit_code(&output), 0);
    let value = json_stdout(&output);
    assert_eq!(value["installed"], false);
    assert!(value["state"].is_null());
    assert_eq!(value["resumable"], false);
    assert!(value["blocked_reason"].is_null());
    assert_eq!(
        sorted_object_keys(&value),
        vec!["blocked_reason", "installed", "resumable", "state"]
    );
}

#[test]
fn status_corrupt_state_is_an_error_with_exit_code_1() {
    let dir = tempfile::tempdir().expect("temp dir");
    std::fs::write(state_file(&dir), b"{ not valid json").expect("write corrupt state");
    let output = run_with_data_dir(&dir, &["status", "--json"]);
    assert_eq!(exit_code(&output), 1);
    let value = json_stdout(&output);
    assert_eq!(value["error"]["code"], "state_malformed");
    assert!(value["error"]["detail"].is_string());
}

#[test]
fn status_json_reports_a_resumable_pending_install() {
    let dir = tempfile::tempdir().expect("temp dir");
    save_state(&state_file(&dir), &pending_state()).expect("save pending state");
    let output = run_with_data_dir(&dir, &["status", "--json"]);
    assert_eq!(exit_code(&output), 0);
    let value = json_stdout(&output);
    assert_eq!(value["installed"], true);
    assert_eq!(value["resumable"], true);
    assert!(value["blocked_reason"].is_null());
    assert_eq!(
        value["state"]["install_id"],
        "11111111-1111-4111-8111-111111111111"
    );
    assert_eq!(value["state"]["backend"], "compose");
    assert_eq!(value["state"]["phase"], "preparing");
}

#[test]
fn status_json_reports_an_interrupted_step_as_blocked_and_stays_read_only() {
    let dir = tempfile::tempdir().expect("temp dir");
    let mut state = pending_state();
    state.begin_step("resources.verify").expect("begin step");
    save_state(&state_file(&dir), &state).expect("save running state");

    let output = run_with_data_dir(&dir, &["status", "--json"]);
    assert_eq!(exit_code(&output), 3);
    let value = json_stdout(&output);
    assert_eq!(value["installed"], true);
    assert_eq!(value["resumable"], false);
    assert_eq!(value["state"]["phase"], "unknown_outcome");
    let reason = value["blocked_reason"]
        .as_str()
        .expect("blocked reason must be reported");
    assert!(reason.contains("unknown outcome"), "reason: {reason}");

    // Status is read-only: the persisted evidence keeps the original status.
    let persisted = load_state(&state_file(&dir)).expect("persisted state remains valid");
    assert_eq!(persisted.steps[0].status, StepStatus::Running);
}

#[test]
fn doctor_json_is_valid_even_when_docker_is_unavailable() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(&dir, &["doctor", "--json"]);
    let code = exit_code(&output);
    assert!(
        code == 0 || code == 1,
        "doctor must exit with 0 or 1, got {code}: {}",
        stderr_text(&output)
    );
    let value = json_stdout(&output);
    assert!(value["platform"]["os"].is_string());
    assert!(value["platform"]["arch"].is_string());
    assert_eq!(
        sorted_object_keys(&value),
        vec!["checks", "overall", "platform"]
    );
    let overall = value["overall"].as_str().expect("overall string");
    assert!(matches!(overall, "pass" | "warn" | "fail"));
    let checks = value["checks"].as_array().expect("checks array");
    assert!(!checks.is_empty());
    for check in checks {
        assert!(check["id"].is_string());
        assert!(check["summary"].is_string());
        let status = check["status"].as_str().expect("status string");
        assert!(matches!(status, "pass" | "warn" | "fail" | "info"));
        let keys = sorted_object_keys(check);
        for key in &keys {
            assert!(
                ["detail", "id", "remediation", "status", "summary"].contains(&key.as_str()),
                "unexpected check key {key}"
            );
        }
    }
    let docker = checks
        .iter()
        .find(|check| check["id"] == "docker_cli")
        .expect("docker_cli check must be present");
    assert_eq!(docker["status"], "fail");
    assert!(docker["remediation"].is_string());
}

#[test]
fn install_dry_run_json_prints_a_plan_and_writes_nothing() {
    let dir = tempfile::tempdir().expect("temp dir");
    let before = directory_mtime(dir.path());
    let output = run_with_data_dir(&dir, &["install", "--dry-run", "--json"]);
    assert_eq!(exit_code(&output), 0, "stderr: {}", stderr_text(&output));
    let value = json_stdout(&output);
    assert_eq!(value["dry_run"], true);
    let install_id = value["install_id"].as_str().expect("install id");
    assert!(!install_id.is_empty());
    assert_eq!(value["backend"], "compose");
    assert!(value["data_dir"].is_string());
    assert_eq!(value["release_version"], "0.0.0-dev");
    // Frozen contract: the plan is the flat document, without a "plan" wrapper.
    assert!(value.get("plan").is_none());

    let steps = value["steps"].as_array().expect("steps array");
    assert_eq!(steps.len(), 14);
    assert_eq!(steps[0]["id"], "resources.verify");
    assert_eq!(steps[0]["phase"], "preparing");
    for step in steps {
        assert!(step["id"].is_string());
        assert!(step["phase"].is_string());
        assert!(step["description"].is_string());
        assert!(step["commands"].is_array());
    }
    let ids: Vec<&str> = steps
        .iter()
        .filter_map(|step| step["id"].as_str())
        .collect();
    for expected in [
        "tls.generate",
        "pg.cluster.init",
        "db.initialize.identity",
        "db.initialize.runtime",
        "db.initialize.scheduler",
        "db.initialize.model",
        "identity.bootstrap",
        "config.publish",
        "service.start",
        "service.start.deferred_host",
        "service.start.deferred_adapter",
    ] {
        assert!(ids.contains(&expected), "missing planned step {expected}");
    }

    // Compose/env paths are resolved to absolute paths so the previewed
    // commands stay reproducible from any working directory.
    let mut checked_env_file = false;
    let mut checked_compose_file = false;
    for step in steps {
        for command in step["commands"].as_array().expect("commands array") {
            if command["program"] != "docker" {
                continue;
            }
            let arguments: Vec<&str> = command["args"]
                .as_array()
                .expect("args array")
                .iter()
                .filter_map(|argument| argument.as_str())
                .collect();
            if let Some(position) = arguments
                .iter()
                .position(|argument| *argument == "--env-file")
            {
                let path = arguments.get(position + 1).expect("env file value");
                assert!(
                    Path::new(path).is_absolute(),
                    "env file path must be absolute: {path}"
                );
                checked_env_file = true;
            }
            if let Some(position) = arguments.iter().position(|argument| *argument == "-f") {
                let path = arguments.get(position + 1).expect("compose file value");
                assert!(
                    Path::new(path).is_absolute(),
                    "compose file path must be absolute: {path}"
                );
                checked_compose_file = true;
            }
        }
    }
    assert!(checked_env_file, "plan must reference an absolute env file");
    assert!(
        checked_compose_file,
        "plan must reference an absolute compose file"
    );

    assert_eq!(
        sorted_object_keys(&value),
        vec![
            "backend",
            "data_dir",
            "diagnostics",
            "dry_run",
            "install_id",
            "release_version",
            "steps",
        ]
    );
    let diagnostics = value["diagnostics"].as_array().expect("diagnostics array");
    assert!(!diagnostics.is_empty());
    assert!(
        !state_file(&dir).exists(),
        "dry-run must not write install state"
    );
    assert!(
        !dir.path().join("config").exists(),
        "dry-run must not create the data directory layout"
    );
    assert_eq!(
        before,
        directory_mtime(dir.path()),
        "dry-run must not modify the data directory"
    );
}

#[test]
fn install_dry_run_reuses_the_persisted_install_id() {
    let dir = tempfile::tempdir().expect("temp dir");
    save_state(&state_file(&dir), &pending_state()).expect("save pending state");
    let output = run_with_data_dir(&dir, &["install", "--dry-run", "--json"]);
    assert_eq!(exit_code(&output), 0);
    let value = json_stdout(&output);
    assert_eq!(value["install_id"], "11111111-1111-4111-8111-111111111111");
    // A dry-run never rewrites the persisted state document.
    let persisted = load_state(&state_file(&dir)).expect("state remains valid");
    assert_eq!(persisted.phase, InstallPhase::Preparing);
    assert_eq!(persisted.steps.len(), 2);
}

#[test]
fn install_dry_run_text_prints_phases_and_command_previews() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(&dir, &["install", "--dry-run"]);
    assert_eq!(exit_code(&output), 0);
    let text = stdout_text(&output);
    assert!(text.contains("dry-run install plan"));
    assert!(text.contains("db.initialize.identity"));
    assert!(text.contains("$ docker compose"));
    assert!(!state_file(&dir).exists());
    assert!(!dir.path().join("config").exists());
}

#[test]
fn install_without_dry_run_is_rejected_as_not_implemented() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(&dir, &["install", "--json"]);
    assert_eq!(exit_code(&output), 3);
    let value = json_stdout(&output);
    assert_eq!(value["error"]["code"], "backend_not_implemented");
    assert!(!state_file(&dir).exists());
}

#[test]
fn native_backend_planning_is_rejected_as_not_implemented() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(
        &dir,
        &["install", "--dry-run", "--backend", "native", "--json"],
    );
    assert_eq!(exit_code(&output), 3);
    assert_eq!(
        json_stdout(&output)["error"]["code"],
        "backend_not_implemented"
    );
}

#[test]
fn manifest_without_staging_dir_is_a_usage_error() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(
        &dir,
        &[
            "install",
            "--dry-run",
            "--manifest",
            "/tmp/manifest.json",
            "--json",
        ],
    );
    assert_eq!(exit_code(&output), 2);
    assert_eq!(json_stdout(&output)["error"]["code"], "usage_invalid");
    assert!(!state_file(&dir).exists());
}

#[test]
fn relative_data_dir_is_rejected_as_an_invalid_path() {
    let output = run(&["--data-dir", "relative-dir", "status", "--json"]);
    assert_eq!(exit_code(&output), 1);
    assert_eq!(json_stdout(&output)["error"]["code"], "path_invalid");
}

#[test]
fn unknown_arguments_exit_with_the_usage_code() {
    let text_output = run(&["--bogus"]);
    assert_eq!(exit_code(&text_output), 2);
    assert!(stderr_text(&text_output).contains("error[usage_invalid]"));
    assert!(stderr_text(&text_output).contains("usage: kiarabot-launcher"));

    let json_output = run(&["--json", "--bogus"]);
    assert_eq!(exit_code(&json_output), 2);
    let value = json_stdout(&json_output);
    assert_eq!(value["error"]["code"], "usage_invalid");
}

#[test]
fn unknown_command_exits_with_the_usage_code() {
    let output = run(&["deploy", "--json"]);
    assert_eq!(exit_code(&output), 2);
    assert_eq!(json_stdout(&output)["error"]["code"], "usage_invalid");
}

#[test]
fn help_prints_usage_and_exits_successfully() {
    for arguments in [["--help"], ["-h"]] {
        let output = run(&arguments);
        assert_eq!(exit_code(&output), 0);
        assert!(stdout_text(&output).contains("usage: kiarabot-launcher"));
    }
}

#[test]
fn data_directory_layout_is_created_by_diagnostics_only() {
    let dir = tempfile::tempdir().expect("temp dir");
    let output = run_with_data_dir(&dir, &["doctor", "--json"]);
    assert!(exit_code(&output) == 0 || exit_code(&output) == 1);
    assert!(dir.path().join("config").is_dir());
    assert!(dir.path().join("secrets").is_dir());
    assert!(Path::new(&dir.path().join("tls")).is_dir());
}
