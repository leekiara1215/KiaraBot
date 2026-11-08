//! Persistent install state machine.
//!
//! The state document records *intent and observed outcome* for every install
//! step. It never stores passwords, tokens or private keys, only step
//! identifiers, statuses, timestamps and sanitized details.
//!
//! Invariants enforced by [`validate_state`]:
//! - `schema_version` equals [`STATE_SCHEMA_VERSION`];
//! - the install id is non-empty;
//! - step ids are unique and non-empty, and at least one step exists;
//! - terminal steps have a finish timestamp, running steps have a start
//!   timestamp, and every timestamp is plausible (`started <= finished`);
//! - the recorded phase is consistent with the recorded step statuses.
//!
//! A process crash while a step is `Running` must be recovered as
//! [`StepStatus::Unknown`] by [`InstallState::mark_interrupted_as_unknown`];
//! callers must not blindly mark it succeeded or re-run it.
//!
//! Transitions are guarded twice. [`InstallState::begin_step`] refuses to start
//! new work while the install is [`InstallPhase::Blocked`],
//! [`InstallPhase::UnknownOutcome`] or [`InstallPhase::Complete`], and
//! [`InstallState::finish_step`] only records an outcome for a `Running` step.
//! [`validate_state`] then rejects a recorded phase that disagrees with the
//! step statuses instead of accepting a stale "blocked" marker.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::{ErrorCode, LauncherError, Result};

/// Version of the persisted JSON document schema.
pub const STATE_SCHEMA_VERSION: u32 = 1;

/// Which lifecycle backend owns the installation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BackendKind {
    Compose,
    Native,
}

impl BackendKind {
    /// Stable lowercase identifier used in JSON output.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Compose => "compose",
            Self::Native => "native",
        }
    }
}

/// High level install phase. Steps advance the phase in document order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InstallPhase {
    Preparing,
    ResourcesVerified,
    SecretsReady,
    ClusterReady,
    DatabasesReady,
    IdentityReady,
    Published,
    Complete,
    Blocked,
    UnknownOutcome,
}

/// Per-step outcome status.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StepStatus {
    Pending,
    Running,
    Succeeded,
    Failed,
    Unknown,
}

impl StepStatus {
    /// Whether the status needs operator investigation instead of retrying.
    #[must_use]
    pub const fn is_blocked(self) -> bool {
        matches!(self, Self::Failed | Self::Unknown)
    }
}

/// One planned or attempted install step.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StepRecord {
    pub id: String,
    pub phase: InstallPhase,
    pub status: StepStatus,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub started_at_ms: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub finished_at_ms: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error_code: Option<String>,
}

impl StepRecord {
    /// Creates a pending step belonging to `phase`.
    #[must_use]
    pub fn pending(id: impl Into<String>, phase: InstallPhase) -> Self {
        Self {
            id: id.into(),
            phase,
            status: StepStatus::Pending,
            started_at_ms: None,
            finished_at_ms: None,
            detail: None,
            error_code: None,
        }
    }
}

/// Outcome passed to [`InstallState::finish_step`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StepOutcome {
    Succeeded,
    Failed { error_code: String, detail: String },
    Unknown { detail: String },
}

/// Persistent install state.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InstallState {
    pub schema_version: u32,
    pub install_id: String,
    pub backend: BackendKind,
    pub release_version: String,
    pub phase: InstallPhase,
    pub steps: Vec<StepRecord>,
    pub created_at_ms: u64,
    pub updated_at_ms: u64,
}

impl InstallState {
    /// Creates a fresh state document with pending steps.
    #[must_use]
    pub fn new(
        install_id: impl Into<String>,
        backend: BackendKind,
        release_version: impl Into<String>,
        steps: Vec<StepRecord>,
    ) -> Self {
        let now = now_ms();
        Self {
            schema_version: STATE_SCHEMA_VERSION,
            install_id: install_id.into(),
            backend,
            release_version: release_version.into(),
            phase: InstallPhase::Preparing,
            steps,
            created_at_ms: now,
            updated_at_ms: now,
        }
    }

    /// Looks up one step by id.
    #[must_use]
    pub fn step(&self, id: &str) -> Option<&StepRecord> {
        self.steps.iter().find(|step| step.id == id)
    }

    /// First step that may be executed without violating resume rules.
    ///
    /// Returns `None` when the install is complete, blocked/unknown, or has an
    /// interrupted `Running` step that must be recovered first with
    /// [`InstallState::mark_interrupted_as_unknown`].
    #[must_use]
    pub fn next_actionable_step(&self) -> Option<&StepRecord> {
        if matches!(
            self.phase,
            InstallPhase::Complete | InstallPhase::Blocked | InstallPhase::UnknownOutcome
        ) {
            return None;
        }
        if self
            .steps
            .iter()
            .any(|step| step.status == StepStatus::Running)
        {
            return None;
        }
        self.steps
            .iter()
            .find(|step| step.status == StepStatus::Pending)
    }

    /// Marks a pending step as running.
    ///
    /// # Errors
    /// Returns [`ErrorCode::StateNotResumable`] when the install is complete,
    /// [`ErrorCode::StateStepBlocked`] when the install is blocked by a failed
    /// or unknown step, when the step is not pending, or when another step is
    /// still running, and [`ErrorCode::StateMalformed`] for unknown step ids.
    ///
    /// Blocked and unknown outcomes are not retried automatically: plan §5.2
    /// requires the real schema/CLI result/ownership to be inspected first, so a
    /// blind re-run must be refused here rather than left to callers.
    pub fn begin_step(&mut self, id: &str) -> Result<()> {
        match self.phase {
            InstallPhase::Complete => {
                return Err(LauncherError::new(
                    ErrorCode::StateNotResumable,
                    format!("install is complete; step {id} cannot start"),
                ));
            }
            InstallPhase::Blocked => {
                return Err(LauncherError::new(
                    ErrorCode::StateStepBlocked,
                    format!("install is blocked by a failed step; step {id} must not run before investigation"),
                ));
            }
            InstallPhase::UnknownOutcome => {
                return Err(LauncherError::new(
                    ErrorCode::StateStepBlocked,
                    format!(
                        "install has an unknown step outcome; step {id} must not be re-run blindly"
                    ),
                ));
            }
            _ => {}
        }
        let index = self
            .steps
            .iter()
            .position(|step| step.id == id)
            .ok_or_else(|| {
                LauncherError::new(
                    ErrorCode::StateMalformed,
                    format!("unknown install step {id}"),
                )
            })?;
        if self.steps[index].status != StepStatus::Pending {
            return Err(LauncherError::new(
                ErrorCode::StateStepBlocked,
                format!("step {id} is not pending ({:?})", self.steps[index].status),
            ));
        }
        if let Some(running) = self
            .steps
            .iter()
            .find(|step| step.status == StepStatus::Running)
        {
            if running.id != id {
                return Err(LauncherError::new(
                    ErrorCode::StateStepBlocked,
                    format!(
                        "step {} is still running; step {id} cannot start concurrently",
                        running.id
                    ),
                ));
            }
        }
        let now = now_ms();
        let step = &mut self.steps[index];
        step.status = StepStatus::Running;
        step.started_at_ms = Some(now);
        step.finished_at_ms = None;
        step.detail = None;
        step.error_code = None;
        self.updated_at_ms = self.updated_at_ms.max(now);
        self.phase = self.derive_phase();
        Ok(())
    }

    /// Records the outcome of a running step.
    ///
    /// A successful step keeps no error detail; failed and unknown steps keep
    /// the caller-provided detail together with a stable error code
    /// (`state_unknown_outcome` for unknown outcomes). Every terminal status gets
    /// a finish timestamp.
    ///
    /// # Errors
    /// Returns [`ErrorCode::StateMalformed`] for unknown step ids, failed
    /// outcomes without a stable error code, and [`ErrorCode::StateStepBlocked`]
    /// when the step is not running.
    pub fn finish_step(&mut self, id: &str, outcome: StepOutcome) -> Result<()> {
        if let StepOutcome::Failed { error_code, .. } = &outcome {
            if error_code.trim().is_empty() {
                return Err(LauncherError::new(
                    ErrorCode::StateMalformed,
                    format!("step {id} failed without a stable error code"),
                ));
            }
        }
        let step = self
            .steps
            .iter_mut()
            .find(|step| step.id == id)
            .ok_or_else(|| {
                LauncherError::new(
                    ErrorCode::StateMalformed,
                    format!("unknown install step {id}"),
                )
            })?;
        if step.status != StepStatus::Running {
            return Err(LauncherError::new(
                ErrorCode::StateStepBlocked,
                format!("step {id} is not running ({:?})", step.status),
            ));
        }
        // Never record a finish time before the matching start time even if the
        // wall clock stepped backwards between the two calls.
        let now = now_ms();
        let now = step.started_at_ms.map_or(now, |started| now.max(started));
        step.finished_at_ms = Some(now);
        match outcome {
            StepOutcome::Succeeded => {
                step.status = StepStatus::Succeeded;
                step.detail = None;
                step.error_code = None;
            }
            StepOutcome::Failed { error_code, detail } => {
                step.status = StepStatus::Failed;
                step.error_code = Some(error_code);
                step.detail = Some(detail);
            }
            StepOutcome::Unknown { detail } => {
                step.status = StepStatus::Unknown;
                step.error_code = Some(ErrorCode::StateUnknownOutcome.as_str().to_string());
                step.detail = Some(detail);
            }
        }
        self.updated_at_ms = self.updated_at_ms.max(now);
        self.phase = self.derive_phase();
        Ok(())
    }

    /// Phase implied by the current step statuses.
    #[must_use]
    pub fn derive_phase(&self) -> InstallPhase {
        if self.steps.is_empty() {
            return InstallPhase::Preparing;
        }
        if self
            .steps
            .iter()
            .any(|step| step.status == StepStatus::Unknown)
        {
            return InstallPhase::UnknownOutcome;
        }
        if self
            .steps
            .iter()
            .any(|step| step.status == StepStatus::Failed)
        {
            return InstallPhase::Blocked;
        }
        if self
            .steps
            .iter()
            .all(|step| step.status == StepStatus::Succeeded)
        {
            return InstallPhase::Complete;
        }
        self.steps
            .iter()
            .find(|step| step.status != StepStatus::Succeeded)
            .map_or(InstallPhase::Preparing, |step| step.phase)
    }

    /// Whether a new process may continue this install.
    ///
    /// Blocked and unknown outcomes need an operator decision, a complete
    /// install needs nothing, and a `Running` step must first be recovered as
    /// unknown, so none of them are resumable.
    #[must_use]
    pub fn is_resumable(&self) -> bool {
        if matches!(
            self.phase,
            InstallPhase::Complete | InstallPhase::Blocked | InstallPhase::UnknownOutcome
        ) {
            return false;
        }
        !self
            .steps
            .iter()
            .any(|step| step.status.is_blocked() || step.status == StepStatus::Running)
    }

    /// Converts interrupted `Running` steps into `Unknown` outcomes.
    ///
    /// Must be called once after loading a state document that was not written
    /// by a clean shutdown. Returns `true` when anything was rewritten.
    pub fn mark_interrupted_as_unknown(&mut self) -> bool {
        let now = now_ms();
        let mut changed = false;
        for step in &mut self.steps {
            if step.status == StepStatus::Running {
                let finished = step.started_at_ms.map_or(now, |started| now.max(started));
                step.status = StepStatus::Unknown;
                step.finished_at_ms = Some(finished);
                step.error_code = Some(ErrorCode::StateUnknownOutcome.as_str().to_string());
                step.detail = Some("launcher exited while this step was running".to_string());
                changed = true;
            }
        }
        if changed {
            self.updated_at_ms = self.updated_at_ms.max(now);
            self.phase = self.derive_phase();
        }
        changed
    }
}

/// Validates schema invariants without performing I/O.
///
/// In addition to the schema/identity/timestamp rules this function checks that
/// the recorded phase is exactly the phase implied by the step statuses. The
/// earlier draft let any `Blocked`/`UnknownOutcome` value pass even when the
/// steps disagreed; that would have hidden corrupted and half-written documents
/// from recovery, so the check is strict now.
///
/// # Errors
/// Returns [`ErrorCode::StateUnsupportedSchema`] for an unknown schema version
/// and [`ErrorCode::StateMalformed`] for every other invariant violation.
pub fn validate_state(state: &InstallState) -> Result<()> {
    if state.schema_version != STATE_SCHEMA_VERSION {
        return Err(LauncherError::new(
            ErrorCode::StateUnsupportedSchema,
            format!(
                "install state schema {} is not supported (expected {})",
                state.schema_version, STATE_SCHEMA_VERSION
            ),
        ));
    }
    if state.install_id.trim().is_empty() {
        return Err(LauncherError::new(
            ErrorCode::StateMalformed,
            "install state has an empty install id",
        ));
    }
    if state.steps.is_empty() {
        return Err(LauncherError::new(
            ErrorCode::StateMalformed,
            "install state has no steps",
        ));
    }
    let mut seen = std::collections::BTreeSet::new();
    let mut running_steps = 0_usize;
    for step in &state.steps {
        if step.id.trim().is_empty() {
            return Err(LauncherError::new(
                ErrorCode::StateMalformed,
                "install state has a step with an empty id",
            ));
        }
        if !seen.insert(step.id.as_str()) {
            return Err(LauncherError::new(
                ErrorCode::StateMalformed,
                format!("install state has a duplicate step id {}", step.id),
            ));
        }
        match step.status {
            StepStatus::Pending => {
                if step.started_at_ms.is_some() || step.finished_at_ms.is_some() {
                    return Err(LauncherError::new(
                        ErrorCode::StateMalformed,
                        format!("pending step {} carries timestamps", step.id),
                    ));
                }
            }
            StepStatus::Running => {
                running_steps += 1;
                if step.started_at_ms.is_none() || step.finished_at_ms.is_some() {
                    return Err(LauncherError::new(
                        ErrorCode::StateMalformed,
                        format!(
                            "running step {} must have a start timestamp and no finish timestamp",
                            step.id
                        ),
                    ));
                }
            }
            StepStatus::Succeeded | StepStatus::Failed | StepStatus::Unknown => {
                let (Some(started), Some(finished)) = (step.started_at_ms, step.finished_at_ms)
                else {
                    return Err(LauncherError::new(
                        ErrorCode::StateMalformed,
                        format!("terminal step {} lacks start/finish timestamps", step.id),
                    ));
                };
                if finished < started {
                    return Err(LauncherError::new(
                        ErrorCode::StateMalformed,
                        format!("step {} finishes before it starts", step.id),
                    ));
                }
                if matches!(step.status, StepStatus::Failed | StepStatus::Unknown) {
                    let has_code = step
                        .error_code
                        .as_deref()
                        .is_some_and(|code| !code.trim().is_empty());
                    if !has_code {
                        return Err(LauncherError::new(
                            ErrorCode::StateMalformed,
                            format!(
                                "step {} has an unresolved outcome without a stable error code",
                                step.id
                            ),
                        ));
                    }
                }
            }
        }
    }
    if running_steps > 1 {
        return Err(LauncherError::new(
            ErrorCode::StateMalformed,
            "install state has more than one running step",
        ));
    }
    if state.updated_at_ms < state.created_at_ms {
        return Err(LauncherError::new(
            ErrorCode::StateMalformed,
            "install state was updated before it was created",
        ));
    }
    let derived = state.derive_phase();
    if state.phase != derived {
        return Err(LauncherError::new(
            ErrorCode::StateMalformed,
            format!(
                "install phase {:?} does not match step statuses ({derived:?})",
                state.phase
            ),
        ));
    }
    Ok(())
}

/// Minimal project of a state document used to reject unsupported schema
/// versions with a precise error code before the full document is parsed.
#[derive(Deserialize)]
struct StateSchemaProbe {
    schema_version: u32,
}

/// Loads and validates an install state document.
///
/// # Errors
/// Returns [`ErrorCode::StateMissing`] for a missing file,
/// [`ErrorCode::StateMalformed`] for invalid JSON or invariants and
/// [`ErrorCode::StateUnsupportedSchema`] for a newer schema version.
pub fn load_state(path: &Path) -> Result<InstallState> {
    let raw = std::fs::read(path).map_err(|error| {
        let code = if error.kind() == std::io::ErrorKind::NotFound {
            ErrorCode::StateMissing
        } else {
            ErrorCode::IoFailed
        };
        LauncherError::with_source(
            code,
            format!("cannot read install state {}", path.display()),
            error,
        )
    })?;
    let probe: StateSchemaProbe = serde_json::from_slice(&raw).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::StateMalformed,
            format!("install state {} is not valid JSON", path.display()),
            error,
        )
    })?;
    if probe.schema_version != STATE_SCHEMA_VERSION {
        return Err(LauncherError::new(
            ErrorCode::StateUnsupportedSchema,
            format!(
                "install state schema {} is not supported (expected {STATE_SCHEMA_VERSION})",
                probe.schema_version
            ),
        ));
    }
    let state: InstallState = serde_json::from_slice(&raw).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::StateMalformed,
            format!("install state {} is not valid JSON", path.display()),
            error,
        )
    })?;
    validate_state(&state)?;
    Ok(state)
}

/// Loads the state document when it exists.
///
/// # Errors
/// Propagates [`load_state`] errors; a missing file is `Ok(None)`.
pub fn load_state_if_present(path: &Path) -> Result<Option<InstallState>> {
    match load_state(path) {
        Ok(state) => Ok(Some(state)),
        Err(error) if error.code() == ErrorCode::StateMissing => Ok(None),
        Err(error) => Err(error),
    }
}

/// Atomically persists `state`.
///
/// The document is written to a temporary file in the same directory, synced,
/// renamed over the target and the directory entry is synced on Unix. The file
/// mode is `0600` on Unix. No secrets are ever accepted in this document.
///
/// # Errors
/// Returns [`ErrorCode::StateMalformed`] for invalid invariants and
/// [`ErrorCode::StateWriteFailed`] for I/O failures.
pub fn save_state(path: &Path, state: &InstallState) -> Result<()> {
    validate_state(state)?;
    let encoded = serde_json::to_vec_pretty(state).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::StateWriteFailed,
            "cannot encode install state",
            error,
        )
    })?;
    let parent = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty());
    if let Some(parent) = parent {
        std::fs::create_dir_all(parent).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::StateWriteFailed,
                format!("cannot create state directory {}", parent.display()),
                error,
            )
        })?;
    }
    let suffix = crate::random_hex(8).map_err(|_| {
        LauncherError::new(
            ErrorCode::StateWriteFailed,
            "cannot allocate a temporary install state file name",
        )
    })?;
    let temporary = path.with_extension(format!("tmp-{suffix}"));
    let write_result = (|| -> std::io::Result<()> {
        use std::io::Write;
        let mut options = std::fs::OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            // Set the private mode atomically on creation instead of fixing it
            // after the file already exists.
            options.mode(0o600);
        }
        let mut file = options.open(&temporary)?;
        file.write_all(&encoded)?;
        file.sync_all()?;
        std::fs::rename(&temporary, path)?;
        Ok(())
    })();
    if let Err(error) = write_result {
        let _ = std::fs::remove_file(&temporary);
        return Err(LauncherError::with_source(
            ErrorCode::StateWriteFailed,
            format!("cannot persist install state {}", path.display()),
            error,
        ));
    }
    #[cfg(unix)]
    {
        if let Some(parent) = parent {
            if let Ok(directory) = std::fs::File::open(parent) {
                let _ = directory.sync_all();
            }
        }
    }
    Ok(())
}

/// Current wall clock time in Unix milliseconds.
#[must_use]
pub fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |duration| {
            u64::try_from(duration.as_millis()).unwrap_or(u64::MAX)
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn step(id: &str, phase: InstallPhase, status: StepStatus) -> StepRecord {
        let mut record = StepRecord::pending(id, phase);
        record.status = status;
        match status {
            StepStatus::Pending => {}
            StepStatus::Running => {
                record.started_at_ms = Some(1_000);
            }
            StepStatus::Succeeded => {
                record.started_at_ms = Some(1_000);
                record.finished_at_ms = Some(2_000);
            }
            StepStatus::Failed => {
                record.started_at_ms = Some(1_000);
                record.finished_at_ms = Some(2_000);
                record.error_code = Some("backend_command_failed".to_string());
                record.detail = Some("docker compose failed".to_string());
            }
            StepStatus::Unknown => {
                record.started_at_ms = Some(1_000);
                record.finished_at_ms = Some(2_000);
                record.error_code = Some(ErrorCode::StateUnknownOutcome.as_str().to_string());
                record.detail = Some("outcome could not be determined".to_string());
            }
        }
        record
    }

    fn state_with(steps: Vec<StepRecord>, phase: InstallPhase) -> InstallState {
        InstallState {
            schema_version: STATE_SCHEMA_VERSION,
            install_id: "install-0001".to_string(),
            backend: BackendKind::Compose,
            release_version: "0.1.0".to_string(),
            phase,
            steps,
            created_at_ms: 1_000,
            updated_at_ms: 2_000,
        }
    }

    fn planned_steps() -> Vec<StepRecord> {
        vec![
            StepRecord::pending("verify-resources", InstallPhase::Preparing),
            StepRecord::pending("prepare-secrets", InstallPhase::ResourcesVerified),
            StepRecord::pending("publish", InstallPhase::Published),
        ]
    }

    fn fresh_state() -> InstallState {
        InstallState::new(
            "install-0001",
            BackendKind::Compose,
            "0.1.0",
            planned_steps(),
        )
    }

    fn advance(state: &mut InstallState, id: &str) {
        state.begin_step(id).expect("begin step");
        state
            .finish_step(id, StepOutcome::Succeeded)
            .expect("finish step");
    }

    fn state_file(root: &tempfile::TempDir) -> std::path::PathBuf {
        root.path().join("install-state.json")
    }

    fn validation_code(state: &InstallState) -> ErrorCode {
        validate_state(state)
            .expect_err("state must be rejected")
            .code()
    }

    #[test]
    fn new_state_is_preparing_and_resumable() {
        let state = fresh_state();
        assert_eq!(state.schema_version, STATE_SCHEMA_VERSION);
        assert_eq!(state.phase, InstallPhase::Preparing);
        assert_eq!(state.created_at_ms, state.updated_at_ms);
        assert!(state
            .steps
            .iter()
            .all(|step| step.status == StepStatus::Pending));
        assert!(state.is_resumable());
        assert_eq!(
            state.next_actionable_step().map(|step| step.id.as_str()),
            Some("verify-resources")
        );
        validate_state(&state).expect("fresh state is valid");
    }

    #[test]
    fn begin_step_marks_running_and_advances_phase() {
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        let record = state.step("verify-resources").expect("step");
        assert_eq!(record.status, StepStatus::Running);
        assert!(record.started_at_ms.is_some());
        assert!(record.finished_at_ms.is_none());
        assert_eq!(state.phase, InstallPhase::Preparing);
        assert!(!state.is_resumable());
        assert!(state.next_actionable_step().is_none());
        validate_state(&state).expect("running state is valid");

        state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect("finish");
        assert_eq!(state.phase, InstallPhase::ResourcesVerified);
        assert!(state.is_resumable());
        assert_eq!(
            state.next_actionable_step().map(|step| step.id.as_str()),
            Some("prepare-secrets")
        );
    }

    #[test]
    fn begin_step_rejects_unknown_step_id() {
        let mut state = fresh_state();
        let error = state.begin_step("missing-step").expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateMalformed);
    }

    #[test]
    fn begin_step_rejects_non_pending_steps() {
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        let running = state.begin_step("verify-resources").expect_err("must fail");
        assert_eq!(running.code(), ErrorCode::StateStepBlocked);

        state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect("finish");
        let succeeded = state.begin_step("verify-resources").expect_err("must fail");
        assert_eq!(succeeded.code(), ErrorCode::StateStepBlocked);
    }

    #[test]
    fn begin_step_refuses_concurrent_steps() {
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        let error = state.begin_step("prepare-secrets").expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateStepBlocked);
        assert!(error.detail().contains("still running"));
        // The rejected transition left a valid, saveable state behind.
        validate_state(&state).expect("state is valid");
        assert_eq!(
            state.step("prepare-secrets").map(|step| step.status),
            Some(StepStatus::Pending)
        );
    }

    #[test]
    fn begin_step_refuses_complete_install() {
        let mut state = fresh_state();
        advance(&mut state, "verify-resources");
        advance(&mut state, "prepare-secrets");
        advance(&mut state, "publish");
        assert_eq!(state.phase, InstallPhase::Complete);
        let error = state.begin_step("verify-resources").expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateNotResumable);
        assert!(state.next_actionable_step().is_none());
        assert!(!state.is_resumable());
    }

    #[test]
    fn begin_step_refuses_blocked_and_unknown_installs() {
        let mut blocked = fresh_state();
        blocked.begin_step("verify-resources").expect("begin");
        blocked
            .finish_step(
                "verify-resources",
                StepOutcome::Failed {
                    error_code: "backend_command_failed".to_string(),
                    detail: "docker compose failed".to_string(),
                },
            )
            .expect("finish");
        assert_eq!(blocked.phase, InstallPhase::Blocked);
        let error = blocked
            .begin_step("prepare-secrets")
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateStepBlocked);
        assert!(blocked.next_actionable_step().is_none());
        assert!(!blocked.is_resumable());
        validate_state(&blocked).expect("blocked state is valid");

        let mut unknown = fresh_state();
        unknown.begin_step("verify-resources").expect("begin");
        unknown
            .finish_step(
                "verify-resources",
                StepOutcome::Unknown {
                    detail: "timeout".to_string(),
                },
            )
            .expect("finish");
        assert_eq!(unknown.phase, InstallPhase::UnknownOutcome);
        let error = unknown
            .begin_step("prepare-secrets")
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateStepBlocked);
        assert!(!unknown.is_resumable());
        validate_state(&unknown).expect("unknown state is valid");
    }

    #[test]
    fn finish_step_succeeded_clears_detail_and_sets_timestamps() {
        let mut state = fresh_state();
        let created = state.created_at_ms;
        state.begin_step("verify-resources").expect("begin");
        state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect("finish");
        let record = state.step("verify-resources").expect("step");
        assert_eq!(record.status, StepStatus::Succeeded);
        assert!(record.detail.is_none());
        assert!(record.error_code.is_none());
        let started = record.started_at_ms.expect("started");
        let finished = record.finished_at_ms.expect("finished");
        assert!(finished >= started);
        assert!(state.updated_at_ms >= created);
        validate_state(&state).expect("state is valid");
    }

    #[test]
    fn finish_step_failed_records_error_code_and_detail() {
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        state
            .finish_step(
                "verify-resources",
                StepOutcome::Failed {
                    error_code: "backend_command_failed".to_string(),
                    detail: "docker compose failed".to_string(),
                },
            )
            .expect("finish");
        let record = state.step("verify-resources").expect("step");
        assert_eq!(record.status, StepStatus::Failed);
        assert_eq!(record.error_code.as_deref(), Some("backend_command_failed"));
        assert_eq!(record.detail.as_deref(), Some("docker compose failed"));
        assert_eq!(state.phase, InstallPhase::Blocked);
        validate_state(&state).expect("state is valid");
    }

    #[test]
    fn finish_step_unknown_uses_stable_error_code() {
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        state
            .finish_step(
                "verify-resources",
                StepOutcome::Unknown {
                    detail: "process state unknown".to_string(),
                },
            )
            .expect("finish");
        let record = state.step("verify-resources").expect("step");
        assert_eq!(record.status, StepStatus::Unknown);
        assert_eq!(
            record.error_code.as_deref(),
            Some(ErrorCode::StateUnknownOutcome.as_str())
        );
        assert!(record.finished_at_ms.is_some());
        assert_eq!(state.phase, InstallPhase::UnknownOutcome);
        validate_state(&state).expect("state is valid");
    }

    #[test]
    fn finish_step_rejects_steps_that_are_not_running() {
        let mut state = fresh_state();
        let pending = state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect_err("must fail");
        assert_eq!(pending.code(), ErrorCode::StateStepBlocked);
        let missing = state
            .finish_step("missing-step", StepOutcome::Succeeded)
            .expect_err("must fail");
        assert_eq!(missing.code(), ErrorCode::StateMalformed);

        state.begin_step("verify-resources").expect("begin");
        state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect("finish");
        let done = state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect_err("must fail");
        assert_eq!(done.code(), ErrorCode::StateStepBlocked);
    }

    #[test]
    fn finish_step_rejects_failure_without_stable_error_code() {
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        let error = state
            .finish_step(
                "verify-resources",
                StepOutcome::Failed {
                    error_code: "   ".to_string(),
                    detail: "free text only".to_string(),
                },
            )
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateMalformed);
        // The step was not partially mutated by the rejected outcome.
        let record = state.step("verify-resources").expect("step");
        assert_eq!(record.status, StepStatus::Running);
        assert!(record.finished_at_ms.is_none());
        validate_state(&state).expect("state remains valid");
    }

    #[test]
    fn validate_accepts_consistent_states() {
        validate_state(&fresh_state()).expect("fresh state");
        let mut complete = fresh_state();
        advance(&mut complete, "verify-resources");
        advance(&mut complete, "prepare-secrets");
        advance(&mut complete, "publish");
        assert_eq!(complete.phase, InstallPhase::Complete);
        validate_state(&complete).expect("complete state");

        let failed = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Failed)],
            InstallPhase::Blocked,
        );
        validate_state(&failed).expect("failed state");

        let unknown = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Unknown)],
            InstallPhase::UnknownOutcome,
        );
        validate_state(&unknown).expect("unknown state");

        let mixed = state_with(
            vec![
                step("a", InstallPhase::Preparing, StepStatus::Failed),
                step("b", InstallPhase::ResourcesVerified, StepStatus::Unknown),
            ],
            InstallPhase::UnknownOutcome,
        );
        validate_state(&mixed).expect("unknown takes priority over failed");
    }

    #[test]
    fn validate_rejects_unsupported_schema() {
        let mut state = fresh_state();
        state.schema_version = STATE_SCHEMA_VERSION + 1;
        assert_eq!(validation_code(&state), ErrorCode::StateUnsupportedSchema);
    }

    #[test]
    fn validate_rejects_empty_install_id() {
        let mut state = fresh_state();
        state.install_id = "  ".to_string();
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_missing_or_empty_or_duplicate_steps() {
        let mut empty = fresh_state();
        empty.steps.clear();
        empty.phase = InstallPhase::Preparing;
        assert_eq!(validation_code(&empty), ErrorCode::StateMalformed);

        let mut empty_id = fresh_state();
        empty_id.steps[0].id = "".to_string();
        empty_id.phase = InstallPhase::Preparing;
        assert_eq!(validation_code(&empty_id), ErrorCode::StateMalformed);

        let duplicate = state_with(
            vec![
                step("a", InstallPhase::Preparing, StepStatus::Pending),
                step("a", InstallPhase::ResourcesVerified, StepStatus::Pending),
            ],
            InstallPhase::Preparing,
        );
        assert_eq!(validation_code(&duplicate), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_pending_step_with_timestamps() {
        let mut record = step("a", InstallPhase::Preparing, StepStatus::Pending);
        record.started_at_ms = Some(1_000);
        let state = state_with(vec![record], InstallPhase::Preparing);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_inconsistent_running_steps() {
        let mut no_start = step("a", InstallPhase::Preparing, StepStatus::Running);
        no_start.started_at_ms = None;
        let state = state_with(vec![no_start], InstallPhase::Preparing);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);

        let mut with_finish = step("a", InstallPhase::Preparing, StepStatus::Running);
        with_finish.finished_at_ms = Some(2_000);
        let state = state_with(vec![with_finish], InstallPhase::Preparing);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);

        let twice_running = state_with(
            vec![
                step("a", InstallPhase::Preparing, StepStatus::Running),
                step("b", InstallPhase::Preparing, StepStatus::Running),
            ],
            InstallPhase::Preparing,
        );
        assert_eq!(validation_code(&twice_running), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_terminal_steps_with_bad_timestamps() {
        let mut missing = step("a", InstallPhase::Preparing, StepStatus::Succeeded);
        missing.finished_at_ms = None;
        let state = state_with(vec![missing], InstallPhase::Complete);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);

        let mut reversed = step("a", InstallPhase::Preparing, StepStatus::Succeeded);
        reversed.started_at_ms = Some(2_000);
        reversed.finished_at_ms = Some(1_000);
        let state = state_with(vec![reversed], InstallPhase::Complete);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_unresolved_outcomes_without_error_code() {
        let mut failed = step("a", InstallPhase::Preparing, StepStatus::Failed);
        failed.error_code = None;
        let state = state_with(vec![failed], InstallPhase::Blocked);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);

        let mut unknown = step("a", InstallPhase::Preparing, StepStatus::Unknown);
        unknown.error_code = Some("   ".to_string());
        let state = state_with(vec![unknown], InstallPhase::UnknownOutcome);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_state_updated_before_created() {
        let mut state = fresh_state();
        state.updated_at_ms = state.created_at_ms.saturating_sub(1);
        assert_eq!(validation_code(&state), ErrorCode::StateMalformed);
    }

    #[test]
    fn validate_rejects_phase_that_does_not_match_steps() {
        let state = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Pending)],
            InstallPhase::Complete,
        );
        let error = validate_state(&state).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateMalformed);
        assert!(error.detail().contains("does not match"));
    }

    #[test]
    fn validate_rejects_stale_blocked_and_unknown_phases() {
        // Regression: the draft implementation let any Blocked/UnknownOutcome
        // phase pass even when the steps said otherwise.
        let stale_blocked = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Succeeded)],
            InstallPhase::Blocked,
        );
        assert_eq!(validation_code(&stale_blocked), ErrorCode::StateMalformed);

        let stale_unknown = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Succeeded)],
            InstallPhase::UnknownOutcome,
        );
        assert_eq!(validation_code(&stale_unknown), ErrorCode::StateMalformed);

        // ... while a genuinely blocked state still validates.
        let blocked = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Failed)],
            InstallPhase::Blocked,
        );
        validate_state(&blocked).expect("real blocked state");
    }

    #[test]
    fn derive_phase_priority_and_empty_state() {
        let empty = state_with(Vec::new(), InstallPhase::Preparing);
        assert_eq!(empty.derive_phase(), InstallPhase::Preparing);

        let mixed = state_with(
            vec![
                step("a", InstallPhase::Preparing, StepStatus::Failed),
                step("b", InstallPhase::ResourcesVerified, StepStatus::Unknown),
            ],
            InstallPhase::UnknownOutcome,
        );
        assert_eq!(mixed.derive_phase(), InstallPhase::UnknownOutcome);

        let pending = state_with(planned_steps(), InstallPhase::Preparing);
        assert_eq!(pending.derive_phase(), InstallPhase::Preparing);

        let mut progressed = fresh_state();
        advance(&mut progressed, "verify-resources");
        assert_eq!(progressed.derive_phase(), InstallPhase::ResourcesVerified);
    }

    #[test]
    fn save_and_load_round_trip() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let state = fresh_state();
        save_state(&path, &state).expect("save");
        let loaded = load_state(&path).expect("load");
        assert_eq!(loaded, state);

        // No temporary files are left behind after a successful atomic write.
        let names: Vec<String> = std::fs::read_dir(root.path())
            .expect("read dir")
            .map(|entry| {
                entry
                    .expect("dir entry")
                    .file_name()
                    .to_string_lossy()
                    .into_owned()
            })
            .collect();
        assert_eq!(names, vec!["install-state.json".to_string()]);
    }

    #[test]
    fn save_overwrites_previous_document_atomically() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let mut state = fresh_state();
        save_state(&path, &state).expect("first save");
        advance(&mut state, "verify-resources");
        save_state(&path, &state).expect("second save");
        assert_eq!(load_state(&path).expect("load"), state);
        assert_eq!(std::fs::read_dir(root.path()).expect("dir").count(), 1);
    }

    #[test]
    fn load_state_reports_missing_file() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let error = load_state(&path).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateMissing);
        assert_eq!(load_state_if_present(&path).expect("optional load"), None);
    }

    #[test]
    fn load_state_if_present_reads_existing_document() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let state = fresh_state();
        save_state(&path, &state).expect("save");
        assert_eq!(
            load_state_if_present(&path).expect("optional load"),
            Some(state)
        );
    }

    #[test]
    fn load_state_rejects_invalid_json_and_unsupported_schema() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        std::fs::write(&path, b"{ not json").expect("write broken state");
        assert_eq!(
            load_state(&path).expect_err("must fail").code(),
            ErrorCode::StateMalformed
        );

        std::fs::write(&path, br#"{"schema_version": 2}"#).expect("write newer schema");
        assert_eq!(
            load_state(&path).expect_err("must fail").code(),
            ErrorCode::StateUnsupportedSchema
        );
    }

    #[test]
    fn load_state_rejects_inconsistent_document() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let mut state = fresh_state();
        state.phase = InstallPhase::Complete;
        let encoded = serde_json::to_vec_pretty(&state).expect("encode");
        std::fs::write(&path, encoded).expect("write inconsistent state");
        let error = load_state(&path).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateMalformed);
        assert!(error.detail().contains("does not match"));
    }

    #[test]
    fn save_state_rejects_malformed_state_before_writing() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let duplicate = state_with(
            vec![
                step("a", InstallPhase::Preparing, StepStatus::Pending),
                step("a", InstallPhase::ResourcesVerified, StepStatus::Pending),
            ],
            InstallPhase::Preparing,
        );
        let error = save_state(&path, &duplicate).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateMalformed);
        assert!(!path.exists());
    }

    #[test]
    fn save_state_reports_unwritable_path() {
        let root = tempfile::tempdir().expect("temp dir");
        let blocker = root.path().join("blocker");
        std::fs::write(&blocker, b"file, not a directory").expect("write blocker");
        let path = blocker.join("install-state.json");
        let error = save_state(&path, &fresh_state()).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::StateWriteFailed);
    }

    #[cfg(unix)]
    #[test]
    fn save_state_restricts_file_permissions() {
        use std::os::unix::fs::PermissionsExt;

        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        save_state(&path, &fresh_state()).expect("save");
        let mode = std::fs::metadata(&path)
            .expect("state metadata")
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(mode, 0o600);
    }

    #[test]
    fn mark_interrupted_as_unknown_recovers_running_step() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = state_file(&root);
        let mut state = fresh_state();
        state.begin_step("verify-resources").expect("begin");
        save_state(&path, &state).expect("save running state");

        let mut loaded = load_state(&path).expect("load running state");
        assert!(loaded.mark_interrupted_as_unknown());
        let record = loaded.step("verify-resources").expect("step");
        assert_eq!(record.status, StepStatus::Unknown);
        assert!(record.finished_at_ms.is_some());
        assert_eq!(
            record.error_code.as_deref(),
            Some(ErrorCode::StateUnknownOutcome.as_str())
        );
        assert!(record.detail.is_some());
        assert_eq!(loaded.phase, InstallPhase::UnknownOutcome);
        assert!(!loaded.is_resumable());
        assert!(loaded.next_actionable_step().is_none());
        validate_state(&loaded).expect("recovered state is valid");

        // Recovery is idempotent and persists.
        assert!(!loaded.mark_interrupted_as_unknown());
        save_state(&path, &loaded).expect("save recovered state");
        assert_eq!(load_state(&path).expect("reload"), loaded);
    }

    #[test]
    fn mark_interrupted_as_unknown_returns_false_without_running_step() {
        let mut state = fresh_state();
        assert!(!state.mark_interrupted_as_unknown());
        state.begin_step("verify-resources").expect("begin");
        state
            .finish_step("verify-resources", StepOutcome::Succeeded)
            .expect("finish");
        assert!(!state.mark_interrupted_as_unknown());
        assert_eq!(state.phase, InstallPhase::ResourcesVerified);
    }

    #[test]
    fn is_resumable_covers_running_blocked_unknown_and_complete() {
        let mut running = fresh_state();
        running.begin_step("verify-resources").expect("begin");
        assert!(!running.is_resumable());

        let blocked = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Failed)],
            InstallPhase::Blocked,
        );
        assert!(!blocked.is_resumable());

        let unknown = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Unknown)],
            InstallPhase::UnknownOutcome,
        );
        assert!(!unknown.is_resumable());

        let complete = state_with(
            vec![step("a", InstallPhase::Preparing, StepStatus::Succeeded)],
            InstallPhase::Complete,
        );
        assert!(!complete.is_resumable());
        assert!(complete.next_actionable_step().is_none());
    }

    #[test]
    fn next_actionable_step_follows_pending_order_and_blocks_on_interruption() {
        let mut state = fresh_state();
        assert_eq!(
            state.next_actionable_step().map(|step| step.id.as_str()),
            Some("verify-resources")
        );
        advance(&mut state, "verify-resources");
        assert_eq!(
            state.next_actionable_step().map(|step| step.id.as_str()),
            Some("prepare-secrets")
        );

        // A crashed step must be recovered before any later step is offered.
        state.begin_step("prepare-secrets").expect("begin");
        assert!(state.next_actionable_step().is_none());
        state.mark_interrupted_as_unknown();
        assert!(state.next_actionable_step().is_none());
    }
}
