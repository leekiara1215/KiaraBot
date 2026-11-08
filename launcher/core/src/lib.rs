//! KiaraBot launcher core.
//!
//! The launcher is the outer operations module of KiaraBot: it prepares the
//! environment, owns the install state machine, verifies release resources and
//! delegates process/container lifecycle to a pluggable backend. It never
//! writes business data and never replaces the Core service contracts.
//!
//! This crate contains only deterministic, platform-aware building blocks. Any
//! external effect (Docker, PostgreSQL, certificates) is performed by callers or
//! backends through explicit, testable ports.

pub mod diagnostics;
pub mod error;
pub mod instance_lock;
pub mod manifest;
pub mod paths;
pub mod platform;
pub mod state;

pub use diagnostics::{
    disk_free_bytes, run_local_checks, CheckStatus, DiagnosticCheck, DiagnosticOptions,
    DiagnosticReport,
};
pub use error::{ErrorCode, LauncherError, Result};
pub use paths::{DataPaths, Environment};
pub use platform::{Arch, Os, Platform, SupportLevel};

/// Returns `byte_len` cryptographically random bytes encoded as lowercase hex.
///
/// # Errors
/// Returns [`ErrorCode::RandomFailed`] when the operating system random source
/// is unavailable.
pub fn random_hex(byte_len: usize) -> Result<String> {
    let mut buffer = vec![0_u8; byte_len];
    getrandom::getrandom(&mut buffer)
        .map_err(|_| LauncherError::new(ErrorCode::RandomFailed, "OS random source failed"))?;
    let mut encoded = String::with_capacity(byte_len * 2);
    for byte in buffer {
        encoded.push_str(&format!("{byte:02x}"));
    }
    Ok(encoded)
}

/// Creates a random RFC 4122 version 4 UUID in lowercase hyphenated form.
///
/// Launchers use this identifier to own a single install instance. It is not a
/// secret and it is persisted in `install-state.json`.
pub fn new_instance_id() -> Result<String> {
    let mut bytes = [0_u8; 16];
    getrandom::getrandom(&mut bytes)
        .map_err(|_| LauncherError::new(ErrorCode::RandomFailed, "OS random source failed"))?;
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    let mut encoded = String::with_capacity(36);
    for (index, byte) in bytes.iter().enumerate() {
        if matches!(index, 4 | 6 | 8 | 10) {
            encoded.push('-');
        }
        encoded.push_str(&format!("{byte:02x}"));
    }
    Ok(encoded)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn random_hex_has_expected_shape_and_differs() {
        let first = random_hex(16).expect("random source");
        let second = random_hex(16).expect("random source");
        assert_eq!(first.len(), 32);
        assert!(first.chars().all(|character| character.is_ascii_hexdigit()));
        assert_ne!(first, second);
    }

    #[test]
    fn instance_id_looks_like_uuid_v4() {
        let id = new_instance_id().expect("random source");
        assert_eq!(id.len(), 36);
        let groups: Vec<&str> = id.split('-').collect();
        assert_eq!(
            groups.iter().map(|group| group.len()).collect::<Vec<_>>(),
            vec![8, 4, 4, 4, 12]
        );
        assert!(id.chars().next().expect("id").is_ascii_hexdigit());
        let version = groups[2].chars().next().expect("version nibble");
        assert_eq!(version, '4');
    }
}
