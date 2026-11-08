//! End-to-end flow over the public launcher-core API.
//!
//! The unit tests in each module cover individual invariants; this integration
//! test wires resource verification, the instance lock and the persisted install
//! state together the way the launcher supervisor will use them. It only uses
//! `tempfile`, never the network, a real Docker daemon or the host data
//! directory.

use std::fs;
use std::path::Path;

use kiarabot_launcher_core::instance_lock::{read_owner, InstanceLock, LockOwner};
use kiarabot_launcher_core::manifest::{
    sha256_file, verify_staged_dir, ResourceFile, ResourceManifest, MANIFEST_SCHEMA_VERSION,
};
use kiarabot_launcher_core::platform::Platform;
use kiarabot_launcher_core::state::{
    load_state, now_ms, save_state, BackendKind, InstallPhase, InstallState, StepOutcome,
    StepRecord, StepStatus,
};
use kiarabot_launcher_core::{DataPaths, ErrorCode};

fn staged_entry(staging: &Path, relative: &str, contents: &[u8]) -> ResourceFile {
    let path = staging.join(relative);
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).expect("create staged directory");
    }
    fs::write(&path, contents).expect("write staged file");
    ResourceFile {
        path: relative.to_string(),
        size: u64::try_from(contents.len()).expect("size fits u64"),
        sha256: sha256_file(&path).expect("digest"),
        executable: false,
    }
}

fn lock_owner(install_id: &str) -> LockOwner {
    LockOwner {
        install_id: install_id.to_string(),
        pid: std::process::id(),
        process_name: "kiarabot-launcher".to_string(),
        acquired_at_ms: now_ms(),
    }
}

fn planned_steps() -> Vec<StepRecord> {
    vec![
        StepRecord::pending("verify-resources", InstallPhase::Preparing),
        StepRecord::pending("prepare-secrets", InstallPhase::ResourcesVerified),
        StepRecord::pending("publish", InstallPhase::Published),
    ]
}

#[test]
fn supervisor_flow_verifies_resources_locks_and_recovers_crash() {
    let root = tempfile::tempdir().expect("temp dir");
    let paths = DataPaths::with_root(root.path());
    paths.create_layout().expect("instance layout");
    let install_id = "install-integration";

    // --- release resources: manifest validation + staged verification -------
    let staging = root.path().join("staging");
    let manifest = ResourceManifest {
        schema_version: MANIFEST_SCHEMA_VERSION,
        release_version: "0.1.0".to_string(),
        platform: Platform::current(),
        files: vec![
            staged_entry(&staging, "bin/kiarabot-identity", b"identity-binary"),
            staged_entry(&staging, "panel/index.html", b"<html></html>"),
        ],
    };
    manifest
        .validate(Platform::current())
        .expect("manifest matches this platform");
    let report = verify_staged_dir(&staging, &manifest).expect("staged resources verified");
    assert_eq!(report.files_verified, manifest.files.len());
    assert_eq!(
        report.total_bytes,
        manifest.files.iter().map(|file| file.size).sum::<u64>()
    );

    // --- single-instance lock ------------------------------------------------
    let owner = lock_owner(install_id);
    {
        let lock = InstanceLock::acquire(&paths.lock_file, &owner).expect("acquire instance lock");
        assert_eq!(lock.path(), paths.lock_file.as_path());
        assert_eq!(
            read_owner(&paths.lock_file).expect("read owner"),
            Some(owner.clone())
        );
        let busy = InstanceLock::acquire(&paths.lock_file, &owner).expect_err("second lock");
        assert_eq!(busy.code(), ErrorCode::InstanceLockBusy);
    }
    // The owner document outlives the lock; another launch can still explain
    // which process last owned the directory.
    assert_eq!(
        read_owner(&paths.lock_file).expect("read owner"),
        Some(owner)
    );
    let lock = InstanceLock::acquire(&paths.lock_file, &lock_owner(install_id))
        .expect("re-acquire after drop");
    drop(lock);

    // --- install state machine ----------------------------------------------
    let mut state = InstallState::new(
        install_id,
        BackendKind::Compose,
        manifest.release_version.clone(),
        planned_steps(),
    );
    assert!(state.is_resumable());
    state.begin_step("verify-resources").expect("begin");
    state
        .finish_step("verify-resources", StepOutcome::Succeeded)
        .expect("finish");
    assert_eq!(state.phase, InstallPhase::ResourcesVerified);

    // Simulate a crash while `prepare-secrets` is running.
    state.begin_step("prepare-secrets").expect("begin");
    save_state(&paths.install_state_file, &state).expect("persist running state");

    let mut recovered = load_state(&paths.install_state_file).expect("load persisted state");
    assert_eq!(recovered, state);
    assert!(!recovered.is_resumable());
    assert!(recovered.next_actionable_step().is_none());
    assert!(recovered.mark_interrupted_as_unknown());
    save_state(&paths.install_state_file, &recovered).expect("persist recovered state");
    let reloaded = load_state(&paths.install_state_file).expect("reload recovered state");
    assert_eq!(reloaded, recovered);
    assert_eq!(reloaded.phase, InstallPhase::UnknownOutcome);
    assert_eq!(
        reloaded.step("prepare-secrets").map(|step| step.status),
        Some(StepStatus::Unknown)
    );

    // Unknown outcomes block blind re-runs until an operator resolves them.
    let mut blocked = reloaded;
    let error = blocked.begin_step("publish").expect_err("must not re-run");
    assert_eq!(error.code(), ErrorCode::StateStepBlocked);
    assert!(!blocked.mark_interrupted_as_unknown());
}
