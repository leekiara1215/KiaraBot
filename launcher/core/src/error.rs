//! Stable launcher error codes.
//!
//! Launcher codes are local to the desktop/installer outer layer. They never
//! replace or rewrite KiaraBot Core stable error codes exposed through
//! `proto/` or `api/`; the launcher only reports them as context.

use std::fmt;

/// Stable, machine-readable launcher error code.
///
/// The string form (`as_str`) is part of the CLI JSON output and must not be
/// renamed without a compatibility note. Human-readable text belongs in
/// [`LauncherError::detail`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorCode {
    PlatformUnsupported,
    EnvironmentMissing,
    PathInvalid,
    PathNotWritable,
    StateMissing,
    StateMalformed,
    StateUnsupportedSchema,
    StateWriteFailed,
    StateStepBlocked,
    StateUnknownOutcome,
    StateNotResumable,
    ManifestMalformed,
    ManifestUnsupportedPlatform,
    ManifestPathUnsafe,
    ManifestFileMissing,
    ManifestSizeMismatch,
    ManifestDigestMismatch,
    ManifestSymlinkRejected,
    ManifestReadFailed,
    InstanceLockBusy,
    InstanceLockFailed,
    BackendUnavailable,
    BackendVersionTooOld,
    BackendCommandFailed,
    BackendNotImplemented,
    UsageInvalid,
    IoFailed,
    RandomFailed,
}

impl ErrorCode {
    /// Stable snake_case identifier used in CLI JSON and tests.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::PlatformUnsupported => "platform_unsupported",
            Self::EnvironmentMissing => "environment_missing",
            Self::PathInvalid => "path_invalid",
            Self::PathNotWritable => "path_not_writable",
            Self::StateMissing => "state_missing",
            Self::StateMalformed => "state_malformed",
            Self::StateUnsupportedSchema => "state_unsupported_schema",
            Self::StateWriteFailed => "state_write_failed",
            Self::StateStepBlocked => "state_step_blocked",
            Self::StateUnknownOutcome => "state_unknown_outcome",
            Self::StateNotResumable => "state_not_resumable",
            Self::ManifestMalformed => "manifest_malformed",
            Self::ManifestUnsupportedPlatform => "manifest_unsupported_platform",
            Self::ManifestPathUnsafe => "manifest_path_unsafe",
            Self::ManifestFileMissing => "manifest_file_missing",
            Self::ManifestSizeMismatch => "manifest_size_mismatch",
            Self::ManifestDigestMismatch => "manifest_digest_mismatch",
            Self::ManifestSymlinkRejected => "manifest_symlink_rejected",
            Self::ManifestReadFailed => "manifest_read_failed",
            Self::InstanceLockBusy => "instance_lock_busy",
            Self::InstanceLockFailed => "instance_lock_failed",
            Self::BackendUnavailable => "backend_unavailable",
            Self::BackendVersionTooOld => "backend_version_too_old",
            Self::BackendCommandFailed => "backend_command_failed",
            Self::BackendNotImplemented => "backend_not_implemented",
            Self::UsageInvalid => "usage_invalid",
            Self::IoFailed => "io_failed",
            Self::RandomFailed => "random_failed",
        }
    }
}

impl fmt::Display for ErrorCode {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

/// Launcher failure with a stable code and sanitized, non-secret detail.
///
/// Detail strings must not contain tokens, passwords, private keys or message
/// contents; callers that handle such material must describe it by reference
/// or redact it before constructing the error.
#[derive(Debug)]
pub struct LauncherError {
    code: ErrorCode,
    detail: String,
    source: Option<Box<dyn std::error::Error + Send + Sync + 'static>>,
}

impl LauncherError {
    /// Creates an error without an underlying source.
    #[must_use]
    pub fn new(code: ErrorCode, detail: impl Into<String>) -> Self {
        Self {
            code,
            detail: detail.into(),
            source: None,
        }
    }

    /// Creates an error that keeps the underlying source for diagnostics.
    #[must_use]
    pub fn with_source(
        code: ErrorCode,
        detail: impl Into<String>,
        source: impl std::error::Error + Send + Sync + 'static,
    ) -> Self {
        Self {
            code,
            detail: detail.into(),
            source: Some(Box::new(source)),
        }
    }

    /// Stable error code.
    #[must_use]
    pub fn code(&self) -> ErrorCode {
        self.code
    }

    /// Sanitized human readable detail.
    #[must_use]
    pub fn detail(&self) -> &str {
        &self.detail
    }
}

impl fmt::Display for LauncherError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{}: {}", self.code.as_str(), self.detail)
    }
}

impl std::error::Error for LauncherError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        self.source
            .as_ref()
            .map(|source| source.as_ref() as &(dyn std::error::Error + 'static))
    }
}

/// Convenience result alias used across the launcher crates.
pub type Result<T> = std::result::Result<T, LauncherError>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codes_are_unique_and_snake_case() {
        let codes = [
            ErrorCode::PlatformUnsupported,
            ErrorCode::EnvironmentMissing,
            ErrorCode::PathInvalid,
            ErrorCode::PathNotWritable,
            ErrorCode::StateMissing,
            ErrorCode::StateMalformed,
            ErrorCode::StateUnsupportedSchema,
            ErrorCode::StateWriteFailed,
            ErrorCode::StateStepBlocked,
            ErrorCode::StateUnknownOutcome,
            ErrorCode::StateNotResumable,
            ErrorCode::ManifestMalformed,
            ErrorCode::ManifestUnsupportedPlatform,
            ErrorCode::ManifestPathUnsafe,
            ErrorCode::ManifestFileMissing,
            ErrorCode::ManifestSizeMismatch,
            ErrorCode::ManifestDigestMismatch,
            ErrorCode::ManifestSymlinkRejected,
            ErrorCode::ManifestReadFailed,
            ErrorCode::InstanceLockBusy,
            ErrorCode::InstanceLockFailed,
            ErrorCode::BackendUnavailable,
            ErrorCode::BackendVersionTooOld,
            ErrorCode::BackendCommandFailed,
            ErrorCode::BackendNotImplemented,
            ErrorCode::UsageInvalid,
            ErrorCode::IoFailed,
            ErrorCode::RandomFailed,
        ];
        let mut seen = std::collections::BTreeSet::new();
        for code in codes {
            let text = code.as_str();
            assert!(!text.is_empty());
            assert!(text
                .chars()
                .all(|character| character.is_ascii_lowercase() || character == '_'));
            assert!(seen.insert(text), "duplicate code {text}");
        }
    }

    #[test]
    fn error_display_includes_code_and_detail() {
        let error = LauncherError::new(ErrorCode::PathInvalid, "data directory is not absolute");
        assert_eq!(
            error.to_string(),
            "path_invalid: data directory is not absolute"
        );
        assert_eq!(error.detail(), "data directory is not absolute");
    }

    #[test]
    fn source_is_preserved_but_not_displayed() {
        let io_error = std::io::Error::new(std::io::ErrorKind::NotFound, "missing file");
        let error = LauncherError::with_source(
            ErrorCode::ManifestReadFailed,
            "cannot read manifest",
            io_error,
        );
        assert!(std::error::Error::source(&error).is_some());
        assert_eq!(
            error.to_string(),
            "manifest_read_failed: cannot read manifest"
        );
    }
}
