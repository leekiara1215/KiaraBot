//! Local, side-effect bounded diagnostics for `kiarabot-launcher doctor`.
//!
//! Checks are deliberately small and observable: platform matrix, data
//! directory preparation, free disk space and the presence of an install state
//! document. Backend checks (Docker/Compose, service readiness) live in the
//! backend crate so this module never executes external commands.

use std::path::Path;

use serde::Serialize;

use crate::error::{ErrorCode, LauncherError, Result};
use crate::paths::DataPaths;
use crate::platform::{Platform, SupportLevel};

/// Severity of one diagnostic check.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum CheckStatus {
    Pass,
    Warn,
    Fail,
    Info,
}

impl CheckStatus {
    /// Stable lowercase identifier used in CLI JSON.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pass => "pass",
            Self::Warn => "warn",
            Self::Fail => "fail",
            Self::Info => "info",
        }
    }

    /// Whether the check blocks installation or startup.
    #[must_use]
    pub const fn is_failure(self) -> bool {
        matches!(self, Self::Fail)
    }
}

/// One actionable diagnostic result.
#[derive(Debug, Clone, Serialize)]
pub struct DiagnosticCheck {
    pub id: &'static str,
    pub status: CheckStatus,
    pub summary: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remediation: Option<String>,
}

impl DiagnosticCheck {
    /// Creates a check with only a summary.
    #[must_use]
    pub fn new(id: &'static str, status: CheckStatus, summary: impl Into<String>) -> Self {
        Self {
            id,
            status,
            summary: summary.into(),
            detail: None,
            remediation: None,
        }
    }

    /// Attaches a sanitized detail (never secrets).
    #[must_use]
    pub fn with_detail(mut self, detail: impl Into<String>) -> Self {
        self.detail = Some(detail.into());
        self
    }

    /// Attaches an actionable remediation hint.
    #[must_use]
    pub fn with_remediation(mut self, remediation: impl Into<String>) -> Self {
        self.remediation = Some(remediation.into());
        self
    }
}

/// Aggregate report rendered by the CLI (text or `--json`).
#[derive(Debug, Clone, Serialize)]
pub struct DiagnosticReport {
    pub platform: Platform,
    pub checks: Vec<DiagnosticCheck>,
}

impl DiagnosticReport {
    /// Worst status across checks: fail beats warn beats pass; info is ignored.
    #[must_use]
    pub fn overall_status(&self) -> CheckStatus {
        if self
            .checks
            .iter()
            .any(|check| check.status == CheckStatus::Fail)
        {
            return CheckStatus::Fail;
        }
        if self
            .checks
            .iter()
            .any(|check| check.status == CheckStatus::Warn)
        {
            return CheckStatus::Warn;
        }
        CheckStatus::Pass
    }

    /// Whether any check is blocking.
    #[must_use]
    pub fn has_failures(&self) -> bool {
        self.checks.iter().any(|check| check.status.is_failure())
    }
}

/// Tunable thresholds for local checks.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DiagnosticOptions {
    /// Minimum free bytes required on the instance volume.
    pub min_disk_bytes: u64,
}

impl Default for DiagnosticOptions {
    fn default() -> Self {
        Self {
            min_disk_bytes: 2 * 1024 * 1024 * 1024,
        }
    }
}

/// Runs the local diagnostics for `paths` on an explicit platform.
///
/// This may create the instance directory layout (idempotent) and writes a
/// short-lived probe file inside the instance root; it never touches business
/// data, secrets or external processes.
#[must_use]
pub fn run_local_checks(
    platform: Platform,
    paths: &DataPaths,
    options: &DiagnosticOptions,
) -> DiagnosticReport {
    let mut checks = Vec::new();

    let support = platform.support_level();
    let (status, summary) = match support {
        SupportLevel::Supported => (CheckStatus::Pass, "platform target is supported"),
        SupportLevel::Planned => (
            CheckStatus::Warn,
            "platform target is planned but not implemented for packaging",
        ),
        SupportLevel::Unsupported => (CheckStatus::Fail, "platform target is unsupported"),
    };
    checks.push(
        DiagnosticCheck::new("platform_support", status, summary)
            .with_detail(platform.support_note().to_string()),
    );

    match paths.create_layout() {
        Ok(()) => {
            let probe = paths
                .instance_root
                .join(format!(".launcher-write-probe-{}", process_tag()));
            let probe_result =
                std::fs::write(&probe, b"probe").and_then(|()| std::fs::remove_file(&probe));
            match probe_result {
                Ok(()) => checks.push(
                    DiagnosticCheck::new(
                        "data_directory",
                        CheckStatus::Pass,
                        "instance directory is writable",
                    )
                    .with_detail(paths.instance_root.display().to_string()),
                ),
                Err(error) => checks.push(
                    DiagnosticCheck::new(
                        "data_directory",
                        CheckStatus::Fail,
                        "instance directory is not writable",
                    )
                    .with_detail(format!("{}: {error}", paths.instance_root.display()))
                    .with_remediation("choose a writable --data-dir or fix directory permissions"),
                ),
            }
        }
        Err(error) => checks.push(
            DiagnosticCheck::new(
                "data_directory",
                CheckStatus::Fail,
                "instance directory cannot be created",
            )
            .with_detail(error.detail().to_string())
            .with_remediation("choose a writable --data-dir or fix directory permissions"),
        ),
    }

    match disk_free_bytes(&paths.instance_root) {
        Ok(free_bytes) => {
            if free_bytes < options.min_disk_bytes {
                checks.push(
                    DiagnosticCheck::new(
                        "disk_space",
                        CheckStatus::Fail,
                        "not enough free disk space for installation",
                    )
                    .with_detail(format!(
                        "free={free_bytes} required={}",
                        options.min_disk_bytes
                    ))
                    .with_remediation("free disk space or choose another data directory"),
                );
            } else {
                checks.push(
                    DiagnosticCheck::new(
                        "disk_space",
                        CheckStatus::Pass,
                        "disk space is sufficient",
                    )
                    .with_detail(format!("free={free_bytes}")),
                );
            }
        }
        Err(error) => checks.push(
            DiagnosticCheck::new(
                "disk_space",
                CheckStatus::Warn,
                "disk space could not be probed",
            )
            .with_detail(error.detail().to_string()),
        ),
    }

    if paths.install_state_file.is_file() {
        checks.push(
            DiagnosticCheck::new(
                "install_state",
                CheckStatus::Pass,
                "an install state document is present",
            )
            .with_detail(paths.install_state_file.display().to_string()),
        );
    } else {
        checks.push(DiagnosticCheck::new(
            "install_state",
            CheckStatus::Info,
            "no install state yet; first run will create it",
        ));
    }

    DiagnosticReport { platform, checks }
}

fn process_tag() -> String {
    crate::random_hex(6).unwrap_or_else(|_| format!("{:x}", std::process::id()))
}

/// Free bytes available on the filesystem containing `path`.
///
/// # Errors
/// Returns [`ErrorCode::IoFailed`] when the platform probe fails and
/// [`ErrorCode::PlatformUnsupported`] when the platform has no probe yet.
#[cfg(unix)]
pub fn disk_free_bytes(path: &Path) -> Result<u64> {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;

    let encoded = CString::new(path.as_os_str().as_bytes()).map_err(|_| {
        LauncherError::new(
            ErrorCode::PathInvalid,
            format!("path contains NUL: {}", path.display()),
        )
    })?;
    // SAFETY: `encoded` is a valid NUL-terminated path and `stats` is a
    // zero-initialized statvfs buffer owned by this frame. statvfs only writes
    // into the provided buffer on success.
    let mut stats: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: see above; the pointer is valid for the duration of the call.
    let result = unsafe { libc::statvfs(encoded.as_ptr(), &mut stats) };
    if result != 0 {
        return Err(LauncherError::with_source(
            ErrorCode::IoFailed,
            format!("statvfs failed for {}", path.display()),
            std::io::Error::last_os_error(),
        ));
    }
    let block_size = stats.f_frsize as u64;
    Ok((stats.f_bavail as u64).saturating_mul(block_size))
}

/// Free bytes available on the filesystem containing `path`.
///
/// # Errors
/// Returns [`ErrorCode::PlatformUnsupported`] on platforms without a probe.
#[cfg(not(unix))]
pub fn disk_free_bytes(path: &Path) -> Result<u64> {
    Err(LauncherError::new(
        ErrorCode::PlatformUnsupported,
        format!("disk space probe is not implemented for {}", path.display()),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::platform::{Arch, Os};

    fn current_platform() -> Platform {
        Platform::current()
    }

    #[test]
    fn empty_install_reports_info_and_no_failures() {
        let root = tempfile::tempdir().expect("temp dir");
        let paths = DataPaths::with_root(root.path());
        let report = run_local_checks(current_platform(), &paths, &DiagnosticOptions::default());
        assert!(!report.has_failures());
        let state = report
            .checks
            .iter()
            .find(|check| check.id == "install_state")
            .expect("install_state check");
        assert_eq!(state.status, CheckStatus::Info);
    }

    #[test]
    fn existing_state_document_is_reported() {
        let root = tempfile::tempdir().expect("temp dir");
        let paths = DataPaths::with_root(root.path());
        paths.create_layout().expect("layout");
        std::fs::write(&paths.install_state_file, b"{}").expect("state file");
        let report = run_local_checks(current_platform(), &paths, &DiagnosticOptions::default());
        let state = report
            .checks
            .iter()
            .find(|check| check.id == "install_state")
            .expect("install_state check");
        assert_eq!(state.status, CheckStatus::Pass);
    }

    #[test]
    fn tiny_disk_threshold_fails_with_remediation() {
        let root = tempfile::tempdir().expect("temp dir");
        let paths = DataPaths::with_root(root.path());
        let options = DiagnosticOptions {
            min_disk_bytes: u64::MAX,
        };
        let report = run_local_checks(current_platform(), &paths, &options);
        let disk = report
            .checks
            .iter()
            .find(|check| check.id == "disk_space")
            .expect("disk check");
        assert_eq!(disk.status, CheckStatus::Fail);
        assert!(disk.remediation.is_some());
        assert_eq!(report.overall_status(), CheckStatus::Fail);
    }

    #[test]
    fn planned_platform_is_a_warning_not_a_failure() {
        let root = tempfile::tempdir().expect("temp dir");
        let paths = DataPaths::with_root(root.path());
        let windows = Platform {
            os: Os::Windows,
            arch: Arch::X86_64,
        };
        let report = run_local_checks(windows, &paths, &DiagnosticOptions::default());
        let platform = report
            .checks
            .iter()
            .find(|check| check.id == "platform_support")
            .expect("platform check");
        assert_eq!(platform.status, CheckStatus::Warn);
    }

    #[test]
    fn overall_status_severity_order() {
        let report = DiagnosticReport {
            platform: current_platform(),
            checks: vec![
                DiagnosticCheck::new("a", CheckStatus::Pass, ""),
                DiagnosticCheck::new("b", CheckStatus::Warn, ""),
            ],
        };
        assert_eq!(report.overall_status(), CheckStatus::Warn);
        let failures = DiagnosticReport {
            platform: current_platform(),
            checks: vec![
                DiagnosticCheck::new("a", CheckStatus::Warn, ""),
                DiagnosticCheck::new("b", CheckStatus::Fail, ""),
            ],
        };
        assert_eq!(failures.overall_status(), CheckStatus::Fail);
    }
}
