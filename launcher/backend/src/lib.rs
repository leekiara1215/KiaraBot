//! KiaraBot launcher lifecycle backends.
//!
//! This crate translates launcher install/lifecycle intent into backend
//! operations and exposes actionable diagnostics, without ever becoming a second
//! plugin supervisor. W1 delivers the Docker Compose backend: prerequisite
//! checking (Docker CLI, Compose ≥ 2.24, Docker context, compose project scope)
//! and dry-run install planning. Start, stop, backup and upgrade are not
//! implemented yet and are deliberately absent instead of faked.
//!
//! External commands are executed only through the injectable
//! [`CommandRunner`](runner::CommandRunner) port; tests inject a scripted fake
//! runner and never execute real Docker.

pub mod compose;
pub mod plan;
pub mod runner;

pub use compose::{
    is_valid_project_name, parse_compose_version, ComposeBackend, ComposeCheck, LifecycleBackend,
    MINIMUM_COMPOSE_VERSION,
};
pub use plan::{CommandPreview, InstallPlan, InstallRequest, PlannedStep};
pub use runner::{CommandOutput, CommandRunner, SystemRunner, MAX_CAPTURED_OUTPUT_BYTES};
