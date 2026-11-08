//! Single-instance directory lock.
//!
//! A second launcher process must not silently drive the same data directory.
//! The lock file lives next to `install-state.json` and holds a sanitized owner
//! description so a second launch can activate the existing window instead of
//! taking over (or killing) the running process.
//!
//! W1 implements the Unix `flock` variant. Windows uses a different primitive
//! (handle-based exclusive open or DACL-protected mutex) and is part of the
//! Windows platform-layer task; it must not degrade to killing processes by
//! name or port.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::error::{ErrorCode, LauncherError, Result};

/// Maximum size of a lock owner document that [`read_owner`] is willing to read.
///
/// The owner description is a handful of short fields; a larger file means the
/// lock file was corrupted or replaced by something else.
const MAX_OWNER_BYTES: u64 = 64 * 1024;

/// Non-secret description of the process holding the instance lock.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LockOwner {
    pub install_id: String,
    pub pid: u32,
    pub process_name: String,
    pub acquired_at_ms: u64,
}

/// Held exclusive instance lock. Dropping it releases the lock.
#[derive(Debug)]
pub struct InstanceLock {
    path: PathBuf,
    _file: std::fs::File,
}

impl InstanceLock {
    /// Acquires the exclusive instance lock without blocking.
    ///
    /// The lock file is opened with owner-only permissions (`0600` on Unix) and
    /// the owner description is written only after the lock is held. The owner
    /// JSON is not a secret; it exists so a second launch can tell the user
    /// which process owns the data directory.
    ///
    /// # Errors
    /// Returns [`ErrorCode::InstanceLockBusy`] when another process (or another
    /// open handle in this process) holds the lock, and
    /// [`ErrorCode::InstanceLockFailed`] for I/O failures.
    ///
    /// Windows has no implementation in W1: native locking belongs to the L4
    /// platform layer, so this function fails instead of falling back to
    /// killing processes by name or port.
    #[cfg(unix)]
    pub fn acquire(path: &Path, owner: &LockOwner) -> Result<Self> {
        use std::os::unix::fs::OpenOptionsExt;
        use std::os::unix::io::AsRawFd;

        let mut options = std::fs::OpenOptions::new();
        options.read(true).write(true).create(true).mode(0o600);
        let mut file = options.open(path).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::InstanceLockFailed,
                format!("cannot open instance lock file {}", path.display()),
                error,
            )
        })?;
        let descriptor = file.as_raw_fd();
        // SAFETY: `descriptor` is valid for the lifetime of `file` and `flock`
        // only reads it; the lock is released when the file is closed.
        let locked = unsafe { libc::flock(descriptor, libc::LOCK_EX | libc::LOCK_NB) } == 0;
        if !locked {
            let error = std::io::Error::last_os_error();
            let not_held = matches!(
                error.raw_os_error(),
                Some(code) if code == libc::EWOULDBLOCK || code == libc::EAGAIN
            );
            if not_held {
                return Err(LauncherError::new(
                    ErrorCode::InstanceLockBusy,
                    format!(
                        "another launcher instance owns {}; its owner can be inspected with read_owner",
                        path.display()
                    ),
                ));
            }
            return Err(LauncherError::with_source(
                ErrorCode::InstanceLockFailed,
                format!("cannot lock instance lock file {}", path.display()),
                error,
            ));
        }
        let encoded = serde_json::to_vec(owner).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::InstanceLockFailed,
                "cannot encode instance lock owner",
                error,
            )
        })?;
        if let Err(error) = write_owner(&mut file, &encoded) {
            let _ = file.set_len(0);
            return Err(LauncherError::with_source(
                ErrorCode::InstanceLockFailed,
                format!("cannot write instance lock owner to {}", path.display()),
                error,
            ));
        }
        Ok(Self {
            path: path.to_path_buf(),
            _file: file,
        })
    }

    /// Acquires the exclusive instance lock without blocking.
    ///
    /// # Errors
    /// Always returns [`ErrorCode::InstanceLockFailed`]: the Windows lock
    /// primitive belongs to the L4 platform-layer task and W1 must not emulate
    /// it by terminating processes that look like another launcher.
    #[cfg(not(unix))]
    pub fn acquire(path: &Path, owner: &LockOwner) -> Result<Self> {
        let _ = owner;
        Err(LauncherError::new(
            ErrorCode::InstanceLockFailed,
            format!(
                "instance locking is not implemented for this platform ({}); \
                 Windows locking belongs to the L4 platform layer and the launcher \
                 must never kill processes to take over a data directory",
                path.display()
            ),
        ))
    }

    /// Path of the lock file.
    #[must_use]
    pub fn path(&self) -> &Path {
        &self.path
    }
}

/// Rewrites the lock file with the owner document while the lock is held.
#[cfg(unix)]
fn write_owner(file: &mut std::fs::File, encoded: &[u8]) -> std::io::Result<()> {
    use std::io::{Seek, SeekFrom, Write};

    file.set_len(0)?;
    file.seek(SeekFrom::Start(0))?;
    file.write_all(encoded)?;
    file.write_all(b"\n")?;
    file.flush()
}

/// Reads the current lock owner description without acquiring the lock.
///
/// Returns `Ok(None)` when the lock file does not exist or is empty. A partially
/// written document is reported as [`ErrorCode::InstanceLockFailed`] (corrupt
/// owner description), never as a panic.
///
/// # Errors
/// Returns [`ErrorCode::InstanceLockFailed`] when the file cannot be read or
/// does not contain a valid owner document.
pub fn read_owner(path: &Path) -> Result<Option<LockOwner>> {
    let metadata = match std::fs::metadata(path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(LauncherError::with_source(
                ErrorCode::InstanceLockFailed,
                format!("cannot inspect instance lock file {}", path.display()),
                error,
            ));
        }
    };
    if metadata.len() > MAX_OWNER_BYTES {
        return Err(LauncherError::new(
            ErrorCode::InstanceLockFailed,
            format!(
                "instance lock file {} is larger than the {MAX_OWNER_BYTES} byte owner limit",
                path.display()
            ),
        ));
    }
    let raw = match std::fs::read(path) {
        Ok(raw) => raw,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => {
            return Err(LauncherError::with_source(
                ErrorCode::InstanceLockFailed,
                format!("cannot read instance lock file {}", path.display()),
                error,
            ));
        }
    };
    if raw.iter().all(u8::is_ascii_whitespace) {
        return Ok(None);
    }
    let owner: LockOwner = serde_json::from_slice(&raw).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::InstanceLockFailed,
            format!(
                "instance lock file {} has a corrupt owner description",
                path.display()
            ),
            error,
        )
    })?;
    Ok(Some(owner))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn owner() -> LockOwner {
        LockOwner {
            install_id: "install-0001".to_string(),
            pid: std::process::id(),
            process_name: "kiarabot-launcher".to_string(),
            acquired_at_ms: 1_700_000_000_000,
        }
    }

    fn lock_path(root: &tempfile::TempDir) -> PathBuf {
        root.path().join("instance.lock")
    }

    #[test]
    fn first_acquire_succeeds_and_owner_is_readable() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = lock_path(&root);
        let lock = InstanceLock::acquire(&path, &owner()).expect("acquire lock");
        assert_eq!(lock.path(), path.as_path());
        assert!(path.is_file());
        assert_eq!(read_owner(&path).expect("read owner"), Some(owner()));
    }

    #[test]
    fn second_acquire_reports_busy_while_lock_is_held() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = lock_path(&root);
        let _lock = InstanceLock::acquire(&path, &owner()).expect("acquire lock");
        let error = InstanceLock::acquire(&path, &owner()).expect_err("second lock must fail");
        assert_eq!(error.code(), ErrorCode::InstanceLockBusy);
        // The detail must not leak secrets and must point at the owner lookup.
        assert!(error.detail().contains("read_owner"));
        assert!(!error.detail().contains("install-0001"));
    }

    #[test]
    fn lock_is_released_when_dropped() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = lock_path(&root);
        {
            let _lock = InstanceLock::acquire(&path, &owner()).expect("acquire lock");
        }
        let lock = InstanceLock::acquire(&path, &owner()).expect("re-acquire after drop");
        assert_eq!(lock.path(), path.as_path());
    }

    #[test]
    fn acquiring_truncates_a_stale_longer_owner_document() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = lock_path(&root);
        std::fs::write(&path, b"x".repeat(4096)).expect("write stale lock file");
        let _lock = InstanceLock::acquire(&path, &owner()).expect("acquire lock");
        assert_eq!(read_owner(&path).expect("read owner"), Some(owner()));
    }

    #[test]
    fn read_owner_returns_none_for_missing_or_empty_file() {
        let root = tempfile::tempdir().expect("temp dir");
        let missing = root.path().join("missing.lock");
        assert_eq!(read_owner(&missing).expect("missing file"), None);
        let empty = root.path().join("empty.lock");
        std::fs::write(&empty, b"").expect("write empty file");
        assert_eq!(read_owner(&empty).expect("empty file"), None);
        let blank = root.path().join("blank.lock");
        std::fs::write(&blank, b"  \n\t").expect("write blank file");
        assert_eq!(read_owner(&blank).expect("blank file"), None);
    }

    #[test]
    fn read_owner_reports_corrupt_documents() {
        let root = tempfile::tempdir().expect("temp dir");
        let broken = root.path().join("broken.lock");
        std::fs::write(&broken, b"{ not an owner").expect("write corrupt lock file");
        let error = read_owner(&broken).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::InstanceLockFailed);
        assert!(error.detail().contains("corrupt"));
    }

    #[test]
    fn read_owner_reports_oversized_documents() {
        let root = tempfile::tempdir().expect("temp dir");
        let oversized = root.path().join("oversized.lock");
        let bytes = vec![b'x'; usize::try_from(MAX_OWNER_BYTES + 1).expect("fits")];
        std::fs::write(&oversized, bytes).expect("write oversized lock file");
        let error = read_owner(&oversized).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::InstanceLockFailed);
    }

    #[test]
    fn acquire_fails_cleanly_when_directory_is_missing() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = root.path().join("missing-dir").join("instance.lock");
        let error = InstanceLock::acquire(&path, &owner()).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::InstanceLockFailed);
    }

    #[test]
    fn acquire_fails_when_path_is_a_directory() {
        let root = tempfile::tempdir().expect("temp dir");
        let directory = root.path().join("instance.lock");
        std::fs::create_dir(&directory).expect("create directory");
        let error = InstanceLock::acquire(&directory, &owner()).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::InstanceLockFailed);
    }

    #[cfg(unix)]
    #[test]
    fn lock_file_is_owner_only() {
        use std::os::unix::fs::PermissionsExt;

        let root = tempfile::tempdir().expect("temp dir");
        let path = lock_path(&root);
        let _lock = InstanceLock::acquire(&path, &owner()).expect("acquire lock");
        let mode = std::fs::metadata(&path)
            .expect("lock metadata")
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(mode, 0o600);
    }
}
