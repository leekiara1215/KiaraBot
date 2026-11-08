//! Docker Compose lifecycle backend.
//!
//! The backend translates launcher intent into Compose operations and host
//! diagnostics. W1 freezes only two capabilities — [`ComposeBackend::check`]
//! (host/engine/Compose prerequisites) and [`ComposeBackend::install_plan`]
//! (dry-run planning, no external command execution). Start, stop, backup and
//! upgrade are intentionally not implemented yet: a fake lifecycle would make
//! the CLI claim capabilities the code does not have.
//!
//! Every external command goes through the injectable
//! [`CommandRunner`](crate::runner::CommandRunner) port, so tests never execute
//! real Docker.

use std::path::PathBuf;

use kiarabot_launcher_core::state::BackendKind;
use kiarabot_launcher_core::{CheckStatus, DiagnosticCheck, ErrorCode, LauncherError, Result};
use serde::Serialize;

use crate::plan::{build_install_steps, InstallPlan, InstallRequest};
use crate::runner::{CommandOutput, CommandRunner, SystemRunner};

/// Minimum Docker Compose version required by the target stack (`include:`).
pub const MINIMUM_COMPOSE_VERSION: (u64, u64) = (2, 24);

/// Result of inspecting the Docker/Compose host environment.
#[derive(Debug, Clone, Serialize)]
pub struct ComposeCheck {
    /// Whether the Docker CLI executable is available.
    pub docker_present: bool,
    /// Reported `docker compose` version, when it could be read.
    pub compose_version: Option<String>,
    /// Whether the detected Compose version satisfies the minimum.
    pub compose_version_ok: bool,
    /// Active Docker context, when it could be read.
    pub context: Option<String>,
    /// Actionable diagnostics suitable for `kiarabot-launcher doctor`.
    pub checks: Vec<DiagnosticCheck>,
}

impl ComposeCheck {
    /// Whether any check is blocking.
    #[must_use]
    pub fn has_failures(&self) -> bool {
        self.checks.iter().any(|check| check.status.is_failure())
    }
}

/// Compose lifecycle backend: prerequisite checking and dry-run install planning.
pub struct ComposeBackend {
    project_name: String,
    compose_file: PathBuf,
    env_file: PathBuf,
    context: Option<String>,
    compose_version: Option<String>,
    compose_version_parsed: Option<(u64, u64)>,
    runner: Box<dyn CommandRunner>,
}

impl std::fmt::Debug for ComposeBackend {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("ComposeBackend")
            .field("project_name", &self.project_name)
            .field("compose_file", &self.compose_file)
            .field("env_file", &self.env_file)
            .field("context", &self.context)
            .field("compose_version", &self.compose_version)
            .finish_non_exhaustive()
    }
}

impl ComposeBackend {
    /// Creates a backend for `project_name` using the production command runner.
    #[must_use]
    pub fn new(project_name: impl Into<String>) -> Self {
        Self {
            project_name: project_name.into(),
            compose_file: PathBuf::from("deploy/compose.target.yml"),
            env_file: PathBuf::from("deploy/target.env"),
            context: None,
            compose_version: None,
            compose_version_parsed: None,
            runner: Box::new(SystemRunner::new()),
        }
    }

    /// Overrides the Compose file (defaults to the target stack deployment file).
    #[must_use]
    pub fn with_compose_file(mut self, compose_file: impl Into<PathBuf>) -> Self {
        self.compose_file = compose_file.into();
        self
    }

    /// Overrides the Compose environment file.
    #[must_use]
    pub fn with_env_file(mut self, env_file: impl Into<PathBuf>) -> Self {
        self.env_file = env_file.into();
        self
    }

    /// Selects an explicit Docker context for planned Compose commands.
    #[must_use]
    pub fn with_context(mut self, context: impl Into<String>) -> Self {
        self.context = Some(context.into());
        self
    }

    /// Injects a command runner (tests use a scripted fake runner).
    #[must_use]
    pub fn with_runner(mut self, runner: impl CommandRunner + 'static) -> Self {
        self.runner = Box::new(runner);
        self
    }

    /// Compose project name that owns the installation resources.
    #[must_use]
    pub fn project_name(&self) -> &str {
        &self.project_name
    }

    /// Compose file the backend was configured with.
    #[must_use]
    pub fn compose_file(&self) -> &std::path::Path {
        &self.compose_file
    }

    /// Compose environment file the backend was configured with.
    #[must_use]
    pub fn env_file(&self) -> &std::path::Path {
        &self.env_file
    }

    /// Inspects Docker CLI, Compose version, Docker context and project scope.
    ///
    /// Failures are reported as actionable diagnostics and never as errors: a
    /// missing container engine is an expected, user-fixable environment gap.
    pub fn check(&mut self) -> ComposeCheck {
        let mut checks = Vec::new();
        let docker_arguments = vec![
            "version".to_string(),
            "--format".to_string(),
            "{{.Client.Version}}".to_string(),
        ];
        match self.runner.run("docker", &docker_arguments) {
            Err(error) if error.code() == ErrorCode::BackendUnavailable => {
                checks.push(
                    DiagnosticCheck::new(
                        "docker_cli",
                        CheckStatus::Fail,
                        "Docker CLI was not found on PATH",
                    )
                    .with_detail(error.detail().to_string())
                    .with_remediation(
                        "install Docker Desktop or Colima, then rerun `kiarabot-launcher doctor`; the launcher never installs container runtimes automatically",
                    ),
                );
                checks.push(
                    DiagnosticCheck::new(
                        "docker_compose",
                        CheckStatus::Fail,
                        "Docker Compose cannot be checked because the Docker CLI is missing",
                    )
                    .with_remediation(
                        "install Docker Desktop (which bundles the Compose v2 plugin) or the standalone Compose v2 plugin",
                    ),
                );
                checks.push(DiagnosticCheck::new(
                    "docker_context",
                    CheckStatus::Warn,
                    "Docker context cannot be determined without the Docker CLI",
                ));
                checks.push(compose_project_check(&self.project_name));
                return ComposeCheck {
                    docker_present: false,
                    compose_version: None,
                    compose_version_ok: false,
                    context: None,
                    checks,
                };
            }
            Err(error) => {
                checks.push(
                    DiagnosticCheck::new(
                        "docker_cli",
                        CheckStatus::Warn,
                        "Docker CLI was found but could not be executed",
                    )
                    .with_detail(error.detail().to_string())
                    .with_remediation(
                        "verify the Docker CLI installation and its file permissions",
                    ),
                );
            }
            Ok(output) => {
                checks.push(docker_cli_check(&output));
            }
        }

        let compose_version = self.check_compose_version(&mut checks);
        let context = self.check_context(&mut checks);
        checks.push(compose_project_check(&self.project_name));
        let compose_version_ok = self
            .compose_version_parsed
            .is_some_and(|(major, minor)| (major, minor) >= MINIMUM_COMPOSE_VERSION);

        ComposeCheck {
            docker_present: true,
            compose_version,
            compose_version_ok,
            context,
            checks,
        }
    }

    /// Generates the ordered dry-run install plan without executing anything.
    ///
    /// # Errors
    /// Returns [`ErrorCode::BackendVersionTooOld`] when a previous
    /// [`ComposeBackend::check`] confirmed a Compose version older than
    /// [`MINIMUM_COMPOSE_VERSION`]. An unknown or unparsable version does not
    /// block planning; the diagnostics carry the warning instead.
    pub fn install_plan(&mut self, request: &InstallRequest) -> Result<InstallPlan> {
        if let Some((major, minor)) = self.compose_version_parsed {
            if (major, minor) < MINIMUM_COMPOSE_VERSION {
                let version = self
                    .compose_version
                    .as_deref()
                    .unwrap_or("an unknown version");
                return Err(LauncherError::new(
                    ErrorCode::BackendVersionTooOld,
                    format!(
                        "Docker Compose {version} is older than the required 2.24; upgrade Docker Compose before installing"
                    ),
                ));
            }
        }
        Ok(InstallPlan {
            install_id: request.install_id.clone(),
            backend: BackendKind::Compose,
            project_name: self.project_name.clone(),
            data_dir: request.data_dir.clone(),
            release_version: request.release_version.clone(),
            platform: request.platform,
            steps: build_install_steps(request, &self.project_name, self.context.as_deref()),
        })
    }

    fn check_compose_version(&mut self, checks: &mut Vec<DiagnosticCheck>) -> Option<String> {
        let arguments = vec![
            "compose".to_string(),
            "version".to_string(),
            "--short".to_string(),
        ];
        match self.runner.run("docker", &arguments) {
            Ok(output) if output.success => {
                let raw = output.stdout.trim().to_string();
                let parsed = parse_compose_version(&raw);
                self.compose_version_parsed = parsed;
                self.compose_version = if raw.is_empty() {
                    None
                } else {
                    Some(raw.clone())
                };
                match parsed {
                    Some(version) if version >= MINIMUM_COMPOSE_VERSION => {
                        checks.push(DiagnosticCheck::new(
                            "docker_compose",
                            CheckStatus::Pass,
                            format!("Docker Compose {raw} satisfies the minimum required 2.24"),
                        ));
                    }
                    Some(_) => {
                        checks.push(
                            DiagnosticCheck::new(
                                "docker_compose",
                                CheckStatus::Fail,
                                format!("Docker Compose {raw} is older than the required 2.24"),
                            )
                            .with_remediation(
                                "upgrade Docker Compose to 2.24 or newer before installing",
                            ),
                        );
                    }
                    None => {
                        let reported = if raw.is_empty() {
                            "an empty version".to_string()
                        } else {
                            raw.clone()
                        };
                        checks.push(
                            DiagnosticCheck::new(
                                "docker_compose",
                                CheckStatus::Warn,
                                format!(
                                    "Docker Compose version could not be parsed ({reported}); the 2.24 requirement cannot be confirmed"
                                ),
                            )
                            .with_remediation(
                                "run `docker compose version` manually and confirm it is v2.24 or newer",
                            ),
                        );
                    }
                }
                self.compose_version.clone()
            }
            Ok(output) => {
                self.compose_version = None;
                self.compose_version_parsed = None;
                checks.push(
                    DiagnosticCheck::new(
                        "docker_compose",
                        CheckStatus::Fail,
                        "Docker Compose plugin is not available",
                    )
                    .with_detail(failure_detail(&output))
                    .with_remediation(
                        "install Docker Compose v2 (bundled with Docker Desktop); the legacy docker-compose v1 script is not supported",
                    ),
                );
                None
            }
            Err(error) => {
                self.compose_version = None;
                self.compose_version_parsed = None;
                checks.push(
                    DiagnosticCheck::new(
                        "docker_compose",
                        CheckStatus::Warn,
                        "Docker Compose version could not be determined",
                    )
                    .with_detail(error.detail().to_string()),
                );
                None
            }
        }
    }

    fn check_context(&mut self, checks: &mut Vec<DiagnosticCheck>) -> Option<String> {
        let arguments = vec!["context".to_string(), "show".to_string()];
        match self.runner.run("docker", &arguments) {
            Ok(output) if output.success => {
                let context = output.stdout.trim().to_string();
                if context.is_empty() {
                    checks.push(DiagnosticCheck::new(
                        "docker_context",
                        CheckStatus::Warn,
                        "Docker context could not be determined",
                    ));
                    None
                } else {
                    checks.push(DiagnosticCheck::new(
                        "docker_context",
                        CheckStatus::Pass,
                        format!("Docker context: {context}"),
                    ));
                    Some(context)
                }
            }
            Ok(output) => {
                checks.push(
                    DiagnosticCheck::new(
                        "docker_context",
                        CheckStatus::Warn,
                        "Docker context could not be determined",
                    )
                    .with_detail(failure_detail(&output))
                    .with_remediation("run `docker context show` and select the intended context"),
                );
                None
            }
            Err(error) => {
                checks.push(
                    DiagnosticCheck::new(
                        "docker_context",
                        CheckStatus::Warn,
                        "Docker context could not be determined",
                    )
                    .with_detail(error.detail().to_string()),
                );
                None
            }
        }
    }
}

/// W1 lifecycle capability: prerequisite check plus dry-run install planning.
///
/// Start, stop, backup and upgrade are deliberately absent from this trait: they
/// are not implemented and must not be faked. The trait keeps the CLI and future
/// desktop shell backend-agnostic.
pub trait LifecycleBackend {
    /// Backend-specific check report.
    type Check;

    /// Inspects the host environment for this backend.
    fn check(&mut self) -> Self::Check;

    /// Builds a dry-run install plan without executing external commands.
    ///
    /// # Errors
    /// Backend-specific failures such as an unsupported or too old engine.
    fn install_plan(&mut self, request: &InstallRequest) -> Result<InstallPlan>;
}

impl LifecycleBackend for ComposeBackend {
    type Check = ComposeCheck;

    fn check(&mut self) -> Self::Check {
        ComposeBackend::check(self)
    }

    fn install_plan(&mut self, request: &InstallRequest) -> Result<InstallPlan> {
        ComposeBackend::install_plan(self, request)
    }
}

fn docker_cli_check(output: &CommandOutput) -> DiagnosticCheck {
    let client_version = output.stdout.trim();
    if output.success {
        let summary = if client_version.is_empty() {
            "Docker CLI is available".to_string()
        } else {
            format!("Docker CLI is available (client {client_version})")
        };
        DiagnosticCheck::new("docker_cli", CheckStatus::Pass, summary)
    } else {
        DiagnosticCheck::new(
            "docker_cli",
            CheckStatus::Warn,
            "Docker CLI is present but the Docker engine may not be running",
        )
        .with_detail(failure_detail(output))
        .with_remediation(
            "start Docker Desktop or Colima, then rerun `kiarabot-launcher doctor`; the launcher never starts container engines automatically",
        )
    }
}

fn compose_project_check(project_name: &str) -> DiagnosticCheck {
    if is_valid_project_name(project_name) {
        DiagnosticCheck::new(
            "compose_project",
            CheckStatus::Pass,
            format!("Compose project name `{project_name}` is valid"),
        )
    } else {
        DiagnosticCheck::new(
            "compose_project",
            CheckStatus::Fail,
            "Compose project name is invalid",
        )
        .with_detail(format!("rejected project name: `{project_name}`"))
        .with_remediation(
            "use a project name that starts with a lowercase letter or digit and only contains lowercase letters, digits, dashes and underscores",
        )
    }
}

/// Whether a string is acceptable as a Docker Compose project name.
#[must_use]
pub fn is_valid_project_name(project_name: &str) -> bool {
    let mut characters = project_name.chars();
    match characters.next() {
        Some(first) if first.is_ascii_lowercase() || first.is_ascii_digit() => {}
        _ => return false,
    }
    if project_name.len() > 63 {
        return false;
    }
    characters.all(|character| {
        character.is_ascii_lowercase()
            || character.is_ascii_digit()
            || matches!(character, '-' | '_')
    })
}

/// Parses a Compose version string into `(major, minor)` for comparison.
///
/// Accepts an optional leading `v`, leading label text and pre-release suffixes
/// such as `2.24.6-desktop.1`.
#[must_use]
pub fn parse_compose_version(raw: &str) -> Option<(u64, u64)> {
    let line = raw.lines().next()?.trim();
    let start = line.find(|character: char| character.is_ascii_digit())?;
    let rest = &line[start..];
    let mut components = rest.split('.');
    let major = components.next()?.parse::<u64>().ok()?;
    let minor_digits: String = components
        .next()?
        .chars()
        .take_while(char::is_ascii_digit)
        .collect();
    let minor = minor_digits.parse::<u64>().ok()?;
    Some((major, minor))
}

fn failure_detail(output: &CommandOutput) -> String {
    let summary = output.stderr_summary();
    if summary.is_empty() {
        match output.status_code {
            Some(code) => format!("exit status {code} without stderr output"),
            None => "process terminated without an exit code".to_string(),
        }
    } else {
        let code = output
            .status_code
            .map_or_else(|| "unknown".to_string(), |code| code.to_string());
        format!("exit status {code}: {summary}")
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use kiarabot_launcher_core::state::BackendKind;
    use kiarabot_launcher_core::{Arch, CheckStatus, ErrorCode, Os, Platform};

    use super::{
        is_valid_project_name, parse_compose_version, ComposeBackend, LifecycleBackend,
        MINIMUM_COMPOSE_VERSION,
    };
    use crate::plan::InstallRequest;
    use crate::runner::fake::{FakeRunner, ScriptedResponse};
    use crate::runner::CommandOutput;

    fn backend_with(responses: Vec<ScriptedResponse>) -> ComposeBackend {
        ComposeBackend::new("kiarabot-test").with_runner(FakeRunner::new(responses))
    }

    fn scripted_output(success: bool, stdout: &str, stderr: &str) -> ScriptedResponse {
        ScriptedResponse::Output(CommandOutput::new(
            success,
            Some(if success { 0 } else { 1 }),
            stdout,
            stderr,
        ))
    }

    fn present_host() -> Vec<ScriptedResponse> {
        vec![
            scripted_output(true, "27.3.1\n", ""),
            scripted_output(true, "2.24.6\n", ""),
            scripted_output(true, "desktop-linux\n", ""),
        ]
    }

    fn request() -> InstallRequest {
        InstallRequest {
            install_id: "11111111-1111-4111-8111-111111111111".to_string(),
            data_dir: PathBuf::from("/tmp/kiarabot-instance"),
            release_version: "1.2.3".to_string(),
            platform: Platform {
                os: Os::Macos,
                arch: Arch::Aarch64,
            },
            compose_file: PathBuf::from("/repo/deploy/compose.target.yml"),
            env_file: PathBuf::from("/repo/deploy/target.env"),
        }
    }

    fn check_status(check: &super::ComposeCheck, id: &str) -> CheckStatus {
        check
            .checks
            .iter()
            .find(|candidate| candidate.id == id)
            .map_or_else(
                || panic!("missing check `{id}`"),
                |candidate| candidate.status,
            )
    }

    #[test]
    fn check_accepts_compose_2_24() {
        let mut backend = backend_with(present_host());
        let check = backend.check();
        assert!(check.docker_present);
        assert_eq!(check.compose_version.as_deref(), Some("2.24.6"));
        assert!(check.compose_version_ok);
        assert_eq!(check.context.as_deref(), Some("desktop-linux"));
        assert!(!check.has_failures());
        assert_eq!(check_status(&check, "docker_compose"), CheckStatus::Pass);
        assert_eq!(check_status(&check, "docker_context"), CheckStatus::Pass);
        assert_eq!(check_status(&check, "compose_project"), CheckStatus::Pass);
    }

    #[test]
    fn check_flags_compose_2_23_as_too_old() {
        let responses = vec![
            scripted_output(true, "27.3.1\n", ""),
            scripted_output(true, "2.23.0\n", ""),
            scripted_output(true, "default\n", ""),
        ];
        let mut backend = backend_with(responses);
        let check = backend.check();
        assert_eq!(check.compose_version.as_deref(), Some("2.23.0"));
        assert!(!check.compose_version_ok);
        assert!(check.has_failures());
        assert_eq!(check_status(&check, "docker_compose"), CheckStatus::Fail);
        let compose_check = check
            .checks
            .iter()
            .find(|candidate| candidate.id == "docker_compose")
            .expect("compose check");
        assert!(compose_check.remediation.is_some());
        let plan_error = backend
            .install_plan(&request())
            .expect_err("too old compose must block planning");
        assert_eq!(plan_error.code(), ErrorCode::BackendVersionTooOld);
    }

    #[test]
    fn check_reports_missing_docker_with_remediation_and_skips_commands() {
        let runner = FakeRunner::new(vec![ScriptedResponse::Error(
            ErrorCode::BackendUnavailable,
            "executable `docker` was not found on PATH".to_string(),
        )]);
        let log = runner.log();
        let mut backend = ComposeBackend::new("kiarabot-test").with_runner(runner);
        let check = backend.check();
        assert!(!check.docker_present);
        assert!(check.compose_version.is_none());
        assert!(!check.compose_version_ok);
        assert!(check.context.is_none());
        assert!(check.has_failures());
        assert_eq!(check_status(&check, "docker_cli"), CheckStatus::Fail);
        assert_eq!(check_status(&check, "docker_compose"), CheckStatus::Fail);
        for id in ["docker_cli", "docker_compose"] {
            let diagnostic = check
                .checks
                .iter()
                .find(|candidate| candidate.id == id)
                .expect("check present");
            assert!(diagnostic.remediation.is_some());
        }
        // Missing Docker short-circuits: compose/context probes are not attempted.
        let calls = log.borrow();
        assert_eq!(calls.len(), 1);
        assert_eq!(calls[0].0, "docker");
        assert_eq!(calls[0].1[0], "version");
    }

    #[test]
    fn check_warns_when_compose_version_cannot_be_parsed() {
        let responses = vec![
            scripted_output(true, "27.3.1\n", ""),
            scripted_output(true, "development-build\n", ""),
            scripted_output(true, "default\n", ""),
        ];
        let mut backend = backend_with(responses);
        let check = backend.check();
        assert_eq!(check.compose_version.as_deref(), Some("development-build"));
        assert!(!check.compose_version_ok);
        assert!(!check.has_failures());
        assert_eq!(check_status(&check, "docker_compose"), CheckStatus::Warn);
    }

    #[test]
    fn check_warns_but_still_plans_when_compose_version_is_unknown() {
        let responses = vec![
            scripted_output(false, "", "Cannot connect to the Docker daemon\n"),
            scripted_output(false, "", "docker: 'compose' is not a docker command\n"),
            scripted_output(false, "", "Cannot connect to the Docker daemon\n"),
        ];
        let mut backend = backend_with(responses);
        let check = backend.check();
        assert!(check.docker_present);
        assert_eq!(check_status(&check, "docker_cli"), CheckStatus::Warn);
        assert_eq!(check_status(&check, "docker_compose"), CheckStatus::Fail);
        assert_eq!(check_status(&check, "docker_context"), CheckStatus::Warn);
        let plan = backend
            .install_plan(&request())
            .expect("unknown version must not block planning");
        assert!(!plan.steps.is_empty());
    }

    #[test]
    fn check_reports_project_name_diagnostics() {
        let mut backend =
            ComposeBackend::new("KiaraBot Target").with_runner(FakeRunner::new(present_host()));
        let check = backend.check();
        assert_eq!(check_status(&check, "compose_project"), CheckStatus::Fail);
        assert!(check.has_failures());
    }

    #[test]
    fn install_plan_executes_no_external_command() {
        let runner = FakeRunner::new(Vec::new());
        let log = runner.log();
        let mut backend = ComposeBackend::new("kiarabot-test").with_runner(runner);
        let plan = backend.install_plan(&request()).expect("plan");
        assert_eq!(plan.steps.len(), 14);
        assert!(
            log.borrow().is_empty(),
            "install_plan must be a pure planning operation"
        );
    }

    #[test]
    fn install_plan_echoes_request_and_backend_identity() {
        let mut backend = backend_with(present_host());
        let check = backend.check();
        assert!(check.compose_version_ok);
        let plan = backend.install_plan(&request()).expect("plan");
        assert_eq!(plan.install_id, "11111111-1111-4111-8111-111111111111");
        assert_eq!(plan.backend, BackendKind::Compose);
        assert_eq!(plan.project_name, "kiarabot-test");
        assert_eq!(plan.data_dir, PathBuf::from("/tmp/kiarabot-instance"));
        assert_eq!(plan.release_version, "1.2.3");
        assert_eq!(plan.steps.len(), 14);
        let encoded = serde_json::to_value(&plan).expect("plan serializes");
        assert_eq!(encoded["backend"], "compose");
        assert!(encoded["steps"].is_array());
    }

    #[test]
    fn lifecycle_backend_trait_is_implemented() {
        let mut backend = backend_with(present_host());
        let check: <ComposeBackend as LifecycleBackend>::Check = backend.check();
        assert!(check.docker_present);
        let plan = LifecycleBackend::install_plan(&mut backend, &request()).expect("plan");
        assert_eq!(plan.steps.len(), 14);
    }

    #[test]
    fn project_name_and_version_helpers() {
        assert!(is_valid_project_name("kiarabot"));
        assert!(is_valid_project_name("kiarabot-2_test"));
        assert!(!is_valid_project_name(""));
        assert!(!is_valid_project_name("KiaraBot"));
        assert!(!is_valid_project_name("-kiarabot"));
        assert!(!is_valid_project_name("kiarabot target"));
        assert_eq!(parse_compose_version("2.24.6\n"), Some((2, 24)));
        assert_eq!(parse_compose_version("v2.24.0-desktop.1"), Some((2, 24)));
        assert_eq!(
            parse_compose_version("Docker Compose version 2.25.1"),
            Some((2, 25))
        );
        assert_eq!(parse_compose_version("development-build"), None);
        assert_eq!(parse_compose_version(""), None);
        assert!(MINIMUM_COMPOSE_VERSION <= (2, 24));
    }
}
