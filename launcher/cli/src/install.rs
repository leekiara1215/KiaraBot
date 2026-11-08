//! `kiarabot-launcher install --dry-run`: plan an installation without effects.
//!
//! The dry-run only produces the ordered plan and diagnostics. It never writes
//! `install-state.json`, never starts a container and never executes a displayed
//! command. Real installation, native backend support and every lifecycle
//! operation after install are explicitly not implemented in W1.

use std::path::{Path, PathBuf};

use kiarabot_launcher_backend::{ComposeBackend, InstallPlan, InstallRequest, PlannedStep};
use kiarabot_launcher_core::manifest::{verify_staged_dir, ResourceManifest};
use kiarabot_launcher_core::state::load_state_if_present;
use kiarabot_launcher_core::{
    new_instance_id, DiagnosticCheck, ErrorCode, LauncherError, Platform, Result,
};
use serde::Serialize;

use crate::args::{BackendChoice, GlobalOptions, InstallOptions};
use crate::output::{self, EXIT_SUCCESS};

/// Default Compose file, relative to the deployment root.
const DEFAULT_COMPOSE_FILE: &str = "deploy/compose.target.yml";
/// Default Compose environment file, relative to the deployment root.
const DEFAULT_ENV_FILE: &str = "deploy/target.env";
/// How many ancestor levels may be searched for the deployment root.
const MAX_ROOT_SEARCH_DEPTH: usize = 6;

#[derive(Serialize)]
struct DryRunOutput<'a> {
    dry_run: bool,
    install_id: &'a str,
    backend: &'a str,
    data_dir: &'a Path,
    release_version: &'a str,
    steps: &'a [PlannedStep],
    diagnostics: &'a [DiagnosticCheck],
}

/// Runs `install` and returns the process exit code.
///
/// # Errors
/// Returns [`ErrorCode::BackendNotImplemented`] for real installs and the native
/// backend, [`ErrorCode::UsageInvalid`] for a half-specified resource
/// verification and the usual manifest/state/backend errors otherwise.
pub fn run(global: &GlobalOptions, options: &InstallOptions) -> Result<i32> {
    match options.backend {
        BackendChoice::Compose => {}
        BackendChoice::Native => {
            return Err(LauncherError::new(
                ErrorCode::BackendNotImplemented,
                "the native backend is not implemented in this release; only `compose` planning is available",
            ));
        }
    }
    if !options.dry_run {
        return Err(LauncherError::new(
            ErrorCode::BackendNotImplemented,
            "real installation is not implemented in this release; run `kiarabot-launcher install --dry-run` to print the install plan",
        ));
    }
    if options.manifest.is_some() != options.staging_dir.is_some() {
        return Err(LauncherError::new(
            ErrorCode::UsageInvalid,
            "--manifest and --staging-dir must be provided together: both verify the staged resources, neither skips verification",
        ));
    }

    let platform = Platform::current();
    let paths = output::resolve_paths(global)?;
    let existing = load_state_if_present(&paths.install_state_file)?;
    let install_id = match existing {
        Some(state) => state.install_id,
        None => new_instance_id()?,
    };

    // The dry-run must not touch the data directory (no layout creation, no
    // probe files, no install state). Only the read-only backend checks run;
    // `doctor` is the command that creates the layout to prove writability.
    //
    // Default compose/env paths are resolved against the repository root so
    // every command preview is absolute, points at real deployment files and
    // stays reproducible if a later executor runs from another directory.
    // README/samples run the CLI from `launcher/`, where a plain cwd join would
    // preview a nonexistent `launcher/deploy/...`.
    let current_dir = std::env::current_dir().map_err(|error| {
        LauncherError::with_source(
            ErrorCode::IoFailed,
            "cannot resolve the current directory for the default compose paths",
            error,
        )
    })?;
    let deployment_root = find_deployment_root(&current_dir);
    let mut backend = ComposeBackend::new(output::default_project_name())
        .with_compose_file(deployment_root.join(DEFAULT_COMPOSE_FILE))
        .with_env_file(deployment_root.join(DEFAULT_ENV_FILE));
    let diagnostics = backend.check().checks;

    let verification = verify_resources(options, platform)?;

    let request = InstallRequest {
        install_id,
        data_dir: paths.instance_root.clone(),
        release_version: options.release_version.clone(),
        platform,
        compose_file: backend.compose_file().to_path_buf(),
        env_file: backend.env_file().to_path_buf(),
    };
    let mut plan = backend.install_plan(&request)?;
    annotate_resource_step(&mut plan, verification);

    if global.json {
        output::write_json(&DryRunOutput {
            dry_run: true,
            install_id: &plan.install_id,
            backend: plan.backend.as_str(),
            data_dir: plan.data_dir.as_path(),
            release_version: &plan.release_version,
            steps: &plan.steps,
            diagnostics: &diagnostics,
        })?;
    } else {
        print_plan_text(&plan, &diagnostics);
    }

    Ok(EXIT_SUCCESS)
}

fn verify_resources(options: &InstallOptions, platform: Platform) -> Result<Option<(usize, u64)>> {
    let (Some(manifest_path), Some(staging_dir)) = (&options.manifest, &options.staging_dir) else {
        return Ok(None);
    };
    let manifest = ResourceManifest::load(manifest_path)?;
    manifest.validate(platform)?;
    let report = verify_staged_dir(staging_dir, &manifest)?;
    Ok(Some((report.files_verified, report.total_bytes)))
}

/// Finds the deployment root holding the default Compose file.
///
/// Walks up from `start` (inclusive) at most [`MAX_ROOT_SEARCH_DEPTH`]
/// ancestors and returns the first directory that contains the default Compose
/// file, so running the CLI from `launcher/` still previews the repository's
/// `deploy/` files. Falls back to `start` when no marker is found; the plan then
/// remains absolute even if the deployment files are absent.
fn find_deployment_root(start: &Path) -> PathBuf {
    start
        .ancestors()
        .take(MAX_ROOT_SEARCH_DEPTH + 1)
        .find(|directory| directory.join(DEFAULT_COMPOSE_FILE).is_file())
        .map_or_else(|| start.to_path_buf(), Path::to_path_buf)
}

/// Marks the `resources.verify` step with the verification outcome.
///
/// The explicit install task verifies resources before extraction; a dry-run
/// without a manifest/staging pair cannot verify them and says so instead of
/// pretending the step is ready.
fn annotate_resource_step(plan: &mut InstallPlan, verification: Option<(usize, u64)>) {
    let Some(step) = plan
        .steps
        .iter_mut()
        .find(|step| step.id == "resources.verify")
    else {
        return;
    };
    let description = step.description.clone();
    step.description = match verification {
        Some((files, bytes)) => format!(
            "{description} (verified {files} files, {bytes} bytes against the staging directory)"
        ),
        None => format!(
            "{description} (pending verification: pass --manifest and --staging-dir to verify the staged resources before a real install)"
        ),
    };
}

fn print_plan_text(plan: &InstallPlan, diagnostics: &[DiagnosticCheck]) {
    let install_id = &plan.install_id;
    let backend = plan.backend.as_str();
    let project_name = &plan.project_name;
    let data_dir = plan.data_dir.display();
    let release_version = &plan.release_version;
    let os = plan.platform.os.as_str();
    let arch = plan.platform.arch.as_str();
    println!("dry-run install plan");
    println!("  install id: {install_id}");
    println!("  backend: {backend}");
    println!("  project name: {project_name}");
    println!("  data dir: {data_dir}");
    println!("  release version: {release_version}");
    println!("  platform: {os}/{arch}");
    println!("steps:");
    for (index, step) in plan.steps.iter().enumerate() {
        let number = index + 1;
        let phase = output::phase_name(step.phase);
        let id = &step.id;
        let description = &step.description;
        println!("  {number}. [{phase}] {id}");
        println!("     {description}");
        for command in &step.commands {
            let program = &command.program;
            let arguments = command.args.join(" ");
            println!("     $ {program} {arguments}");
        }
    }
    println!("diagnostics:");
    output::print_check_lines(diagnostics);
    let overall = output::overall_status(diagnostics);
    let overall_name = overall.as_str();
    println!("diagnostic overall: {overall_name}");
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use tempfile::TempDir;

    use super::{
        find_deployment_root, DEFAULT_COMPOSE_FILE, DEFAULT_ENV_FILE, MAX_ROOT_SEARCH_DEPTH,
    };

    fn deployment_root() -> (TempDir, PathBuf) {
        let temp = tempfile::tempdir().expect("temp dir");
        let deploy = temp.path().join("deploy");
        std::fs::create_dir_all(&deploy).expect("deploy dir");
        std::fs::write(deploy.join("compose.target.yml"), b"name: test\n").expect("compose file");
        let root = temp.path().to_path_buf();
        (temp, root)
    }

    #[test]
    fn finds_the_marker_in_a_parent_directory() {
        let (temp, root) = deployment_root();
        let nested = temp.path().join("launcher").join("cli");
        std::fs::create_dir_all(&nested).expect("nested dirs");
        assert_eq!(find_deployment_root(&nested), root);
        assert_eq!(find_deployment_root(temp.path()), root);
    }

    #[test]
    fn falls_back_to_the_start_directory_without_a_marker() {
        let temp = tempfile::tempdir().expect("temp dir");
        let nested = temp.path().join("a").join("b");
        std::fs::create_dir_all(&nested).expect("nested dirs");
        assert_eq!(find_deployment_root(&nested), nested);
    }

    #[test]
    fn stops_after_the_bounded_search_depth() {
        let (temp, root) = deployment_root();
        let mut nested = temp.path().to_path_buf();
        for _ in 0..=MAX_ROOT_SEARCH_DEPTH {
            nested.push("level");
        }
        std::fs::create_dir_all(&nested).expect("deep dirs");
        let found = find_deployment_root(&nested);
        assert_eq!(
            found, nested,
            "marker above the search depth must be ignored"
        );
        assert_ne!(found, root);
    }

    #[test]
    fn default_paths_are_absolute_and_share_the_deployment_root() {
        let (temp, root) = deployment_root();
        let nested = temp.path().join("launcher");
        std::fs::create_dir_all(&nested).expect("nested dir");
        let deployment_root = find_deployment_root(&nested);
        let compose = deployment_root.join(DEFAULT_COMPOSE_FILE);
        let env = deployment_root.join(DEFAULT_ENV_FILE);
        assert!(compose.is_absolute());
        assert!(env.is_absolute());
        assert_eq!(compose, root.join(DEFAULT_COMPOSE_FILE));
        assert_eq!(env, root.join(DEFAULT_ENV_FILE));
        assert_eq!(
            compose.parent().expect("compose parent"),
            env.parent().expect("env parent")
        );
    }
}
