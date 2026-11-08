//! Release resource manifest parsing and staged-content verification.
//!
//! A release manifest lists the exact files shipped for one release on one
//! platform. Verification happens against a staging directory *before*
//! extraction/installation: size, SHA-256, path safety and symlink rejection.
//! Nothing in this module creates, moves or deletes user data.

use std::collections::BTreeSet;
use std::io::Read;
use std::path::Path;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::error::{ErrorCode, LauncherError, Result};
use crate::platform::Platform;

/// Version of the resource manifest document schema.
pub const MANIFEST_SCHEMA_VERSION: u32 = 1;

/// Maximum manifest document size accepted by [`ResourceManifest::load`].
///
/// Manifests only contain file metadata, so 8 MiB is far above any expected
/// release; the cap keeps a corrupt or hostile document from exhausting memory
/// before it is rejected.
const MAX_MANIFEST_BYTES: u64 = 8 * 1024 * 1024;

/// Length of a lowercase/uppercase hex SHA-256 digest.
const SHA256_HEX_LEN: usize = 64;

/// Buffer size used when streaming files for hashing.
const HASH_BUFFER_BYTES: usize = 64 * 1024;

/// One file entry inside a release resource manifest.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResourceFile {
    /// Path relative to the resource staging root, using `/` separators.
    pub path: String,
    /// Exact byte size.
    pub size: u64,
    /// Hex SHA-256 digest; lower case is canonical, upper case is accepted.
    pub sha256: String,
    /// Whether the extracted file must keep the executable bit (Unix).
    #[serde(default)]
    pub executable: bool,
}

/// One platform release resource manifest.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResourceManifest {
    pub schema_version: u32,
    pub release_version: String,
    /// Platform this manifest applies to.
    pub platform: Platform,
    /// Files contained in the release archive, in archive order.
    pub files: Vec<ResourceFile>,
}

impl ResourceManifest {
    /// Reads a manifest document without validating it.
    ///
    /// Parsing is kept separate from [`ResourceManifest::validate`] because the
    /// expected platform is a caller concern: a downloaded manifest is parsed
    /// first and only then checked against the machine it will be installed on.
    ///
    /// # Errors
    /// Returns [`ErrorCode::ManifestReadFailed`] for I/O failures and
    /// [`ErrorCode::ManifestMalformed`] for documents larger than 8 MiB or
    /// invalid JSON.
    pub fn load(path: &Path) -> Result<Self> {
        let metadata = std::fs::metadata(path).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::ManifestReadFailed,
                format!("cannot inspect manifest {}", path.display()),
                error,
            )
        })?;
        if !metadata.is_file() {
            return Err(LauncherError::new(
                ErrorCode::ManifestReadFailed,
                format!("manifest {} is not a regular file", path.display()),
            ));
        }
        if metadata.len() > MAX_MANIFEST_BYTES {
            return Err(oversized_manifest_error(path));
        }
        let file = std::fs::File::open(path).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::ManifestReadFailed,
                format!("cannot read manifest {}", path.display()),
                error,
            )
        })?;
        // `take` bounds the allocation even if the file grew after `metadata`.
        let mut raw = Vec::new();
        file.take(MAX_MANIFEST_BYTES + 1)
            .read_to_end(&mut raw)
            .map_err(|error| {
                LauncherError::with_source(
                    ErrorCode::ManifestReadFailed,
                    format!("cannot read manifest {}", path.display()),
                    error,
                )
            })?;
        if u64::try_from(raw.len()).is_ok_and(|length| length > MAX_MANIFEST_BYTES) {
            return Err(oversized_manifest_error(path));
        }
        let manifest: Self = serde_json::from_slice(&raw).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::ManifestMalformed,
                format!("manifest {} is not valid JSON", path.display()),
                error,
            )
        })?;
        Ok(manifest)
    }

    /// Validates schema version, target platform, digest formats and path safety.
    ///
    /// # Errors
    /// Returns [`ErrorCode::ManifestUnsupportedPlatform`] when `expected` does
    /// not match, [`ErrorCode::ManifestMalformed`] for an unsupported schema,
    /// empty release/files, duplicate entries or bad digests, and
    /// [`ErrorCode::ManifestPathUnsafe`] for unsafe paths.
    pub fn validate(&self, expected: Platform) -> Result<()> {
        if self.schema_version != MANIFEST_SCHEMA_VERSION {
            return Err(LauncherError::new(
                ErrorCode::ManifestMalformed,
                format!(
                    "manifest schema {} is not supported (expected {MANIFEST_SCHEMA_VERSION})",
                    self.schema_version
                ),
            ));
        }
        if self.platform != expected {
            return Err(LauncherError::new(
                ErrorCode::ManifestUnsupportedPlatform,
                format!(
                    "manifest is for {}/{} but this launcher runs on {}/{}",
                    self.platform.os.as_str(),
                    self.platform.arch.as_str(),
                    expected.os.as_str(),
                    expected.arch.as_str()
                ),
            ));
        }
        if self.release_version.trim().is_empty() {
            return Err(LauncherError::new(
                ErrorCode::ManifestMalformed,
                "manifest has an empty release version",
            ));
        }
        if self.files.is_empty() {
            return Err(LauncherError::new(
                ErrorCode::ManifestMalformed,
                "manifest lists no files",
            ));
        }
        let mut seen = BTreeSet::new();
        for file in &self.files {
            require_safe_relative_path(&file.path)?;
            if !seen.insert(file.path.as_str()) {
                return Err(LauncherError::new(
                    ErrorCode::ManifestMalformed,
                    format!("manifest lists {} more than once", file.path),
                ));
            }
            if !is_sha256_hex(&file.sha256) {
                return Err(LauncherError::new(
                    ErrorCode::ManifestMalformed,
                    format!(
                        "manifest entry {} has a malformed SHA-256 digest",
                        file.path
                    ),
                ));
            }
        }
        Ok(())
    }
}

/// Result of verifying every manifest entry against a staging directory.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct VerificationReport {
    pub files_verified: usize,
    pub total_bytes: u64,
}

/// Verifies every manifest file against `staging_dir`.
///
/// Rejects absolute paths, parent traversal, symlinks and non-regular files,
/// then checks exact size and SHA-256. Digest comparison is case-insensitive so
/// upper-case manifests produced by packaging tools remain usable while
/// manifests written by the launcher itself stay lower case.
///
/// # Errors
/// Returns [`ErrorCode::ManifestReadFailed`] when the staging root cannot be
/// inspected (it is an environment precondition, not a document defect),
/// [`ErrorCode::ManifestPathUnsafe`] for unsafe entry paths, and the matching
/// `Manifest*` code for the first violating entry.
pub fn verify_staged_dir(
    staging_dir: &Path,
    manifest: &ResourceManifest,
) -> Result<VerificationReport> {
    let root_metadata = std::fs::metadata(staging_dir).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::ManifestReadFailed,
            format!("cannot inspect staging directory {}", staging_dir.display()),
            error,
        )
    })?;
    if !root_metadata.is_dir() {
        return Err(LauncherError::new(
            ErrorCode::ManifestReadFailed,
            format!("staging path {} is not a directory", staging_dir.display()),
        ));
    }
    let root = std::fs::canonicalize(staging_dir).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::ManifestReadFailed,
            format!("cannot resolve staging directory {}", staging_dir.display()),
            error,
        )
    })?;
    let mut report = VerificationReport {
        files_verified: 0,
        total_bytes: 0,
    };
    for file in &manifest.files {
        require_safe_relative_path(&file.path)?;
        let candidate = root.join(&file.path);
        let metadata = match std::fs::symlink_metadata(&candidate) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                return Err(LauncherError::with_source(
                    ErrorCode::ManifestFileMissing,
                    format!("manifest entry {} is missing from staging", file.path),
                    error,
                ));
            }
            Err(error) => {
                return Err(LauncherError::with_source(
                    ErrorCode::ManifestReadFailed,
                    format!("cannot inspect staged entry {}", file.path),
                    error,
                ));
            }
        };
        if metadata.file_type().is_symlink() {
            return Err(LauncherError::new(
                ErrorCode::ManifestSymlinkRejected,
                format!("manifest entry {} is a symbolic link", file.path),
            ));
        }
        if !metadata.is_file() {
            return Err(LauncherError::new(
                ErrorCode::ManifestMalformed,
                format!("manifest entry {} is not a regular file", file.path),
            ));
        }
        // Re-resolve and require the real path to stay inside the staging root:
        // this catches a symlinked parent directory that escapes the sandbox.
        let resolved = match std::fs::canonicalize(&candidate) {
            Ok(resolved) => resolved,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                return Err(LauncherError::with_source(
                    ErrorCode::ManifestFileMissing,
                    format!("manifest entry {} is missing from staging", file.path),
                    error,
                ));
            }
            Err(error) => {
                return Err(LauncherError::with_source(
                    ErrorCode::ManifestReadFailed,
                    format!("cannot resolve staged entry {}", file.path),
                    error,
                ));
            }
        };
        if !resolved.starts_with(&root) {
            return Err(LauncherError::new(
                ErrorCode::ManifestSymlinkRejected,
                format!(
                    "manifest entry {} resolves outside the staging directory",
                    file.path
                ),
            ));
        }
        let actual_size = metadata.len();
        if actual_size != file.size {
            return Err(LauncherError::new(
                ErrorCode::ManifestSizeMismatch,
                format!(
                    "manifest entry {} is {actual_size} bytes but the manifest declares {}",
                    file.path, file.size
                ),
            ));
        }
        let actual_digest = sha256_file(&resolved)?;
        if !actual_digest.eq_ignore_ascii_case(&file.sha256) {
            return Err(LauncherError::new(
                ErrorCode::ManifestDigestMismatch,
                format!(
                    "manifest entry {} does not match its SHA-256 digest",
                    file.path
                ),
            ));
        }
        report.files_verified += 1;
        report.total_bytes = report.total_bytes.saturating_add(actual_size);
    }
    Ok(report)
}

/// Streams `path` and returns its lowercase hex SHA-256 digest.
///
/// # Errors
/// Returns [`ErrorCode::ManifestReadFailed`] when the file cannot be read.
pub fn sha256_file(path: &Path) -> Result<String> {
    let mut file = std::fs::File::open(path).map_err(|error| {
        LauncherError::with_source(
            ErrorCode::ManifestReadFailed,
            format!("cannot read file {}", path.display()),
            error,
        )
    })?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0_u8; HASH_BUFFER_BYTES];
    loop {
        let read = file.read(&mut buffer).map_err(|error| {
            LauncherError::with_source(
                ErrorCode::ManifestReadFailed,
                format!("cannot read file {}", path.display()),
                error,
            )
        })?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

/// Whether `digest` is exactly 64 ASCII hex digits (either case).
fn is_sha256_hex(digest: &str) -> bool {
    digest.len() == SHA256_HEX_LEN && digest.bytes().all(|byte| byte.is_ascii_hexdigit())
}

fn oversized_manifest_error(path: &Path) -> LauncherError {
    LauncherError::new(
        ErrorCode::ManifestMalformed,
        format!(
            "manifest {} exceeds the {MAX_MANIFEST_BYTES} byte size limit",
            path.display()
        ),
    )
}

/// Whether `path` is a safe relative manifest path.
///
/// Rules: non-empty, not absolute, `/` separated, no empty/dot/parent
/// components, no backslashes, no NUL, not ending in `/`.
#[must_use]
pub fn is_safe_relative_path(path: &str) -> bool {
    if path.is_empty() || path.ends_with('/') {
        return false;
    }
    if path.contains('\\') || path.contains('\0') {
        return false;
    }
    path.split('/')
        .all(|component| !component.is_empty() && component != "." && component != "..")
}

/// Validates one manifest entry path and returns a `ManifestPathUnsafe` error.
///
/// # Errors
/// Returns [`ErrorCode::ManifestPathUnsafe`] when the path is unsafe.
pub fn require_safe_relative_path(path: &str) -> Result<()> {
    if is_safe_relative_path(path) {
        Ok(())
    } else {
        Err(LauncherError::new(
            ErrorCode::ManifestPathUnsafe,
            format!("manifest entry path is unsafe: {path}"),
        ))
    }
}

#[cfg(test)]
mod tests {
    use std::path::{Path, PathBuf};

    use super::*;
    use crate::platform::{Arch, Os};

    fn current_platform() -> Platform {
        Platform::current()
    }

    fn digest_of(bytes: &[u8]) -> String {
        format!("{:x}", Sha256::digest(bytes))
    }

    fn entry(path: &str, bytes: &[u8]) -> ResourceFile {
        ResourceFile {
            path: path.to_string(),
            size: u64::try_from(bytes.len()).expect("size fits u64"),
            sha256: digest_of(bytes),
            executable: false,
        }
    }

    fn manifest_with(files: Vec<ResourceFile>) -> ResourceManifest {
        ResourceManifest {
            schema_version: MANIFEST_SCHEMA_VERSION,
            release_version: "0.1.0".to_string(),
            platform: current_platform(),
            files,
        }
    }

    fn write_file(root: &Path, relative: &str, bytes: &[u8]) {
        let path = root.join(relative);
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).expect("create parent directory");
        }
        std::fs::write(&path, bytes).expect("write staged file");
    }

    fn write_manifest(document: &ResourceManifest, directory: &Path) -> PathBuf {
        let path = directory.join("resource-manifest.json");
        let encoded = serde_json::to_vec_pretty(document).expect("encode manifest");
        std::fs::write(&path, encoded).expect("write manifest");
        path
    }

    fn verify_code(staging: &Path, manifest: &ResourceManifest) -> ErrorCode {
        verify_staged_dir(staging, manifest)
            .expect_err("verification must fail")
            .code()
    }

    #[test]
    fn sha256_file_matches_known_vectors() {
        let root = tempfile::tempdir().expect("temp dir");
        let empty = root.path().join("empty");
        std::fs::write(&empty, b"").expect("write empty file");
        assert_eq!(
            sha256_file(&empty).expect("digest"),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        let abc = root.path().join("abc");
        std::fs::write(&abc, b"abc").expect("write abc file");
        assert_eq!(
            sha256_file(&abc).expect("digest"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        // 90_000 bytes crosses the 64 KiB streaming buffer boundary.
        let chunked = root.path().join("chunked");
        std::fs::write(&chunked, b"kiarabot-resource-".repeat(5000)).expect("write chunked file");
        assert_eq!(
            sha256_file(&chunked).expect("digest"),
            "75e89c8baa41e9496377975d9138f48fa74fae26c829e28b5031f0cbbb174304"
        );
    }

    #[test]
    fn sha256_file_reports_missing_file() {
        let root = tempfile::tempdir().expect("temp dir");
        let error = sha256_file(&root.path().join("missing")).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestReadFailed);
    }

    #[test]
    fn load_parses_a_valid_document_without_validating() {
        let root = tempfile::tempdir().expect("temp dir");
        let mut manifest = manifest_with(vec![entry("bin/kiarabot-identity", b"binary")]);
        let path = write_manifest(&manifest, root.path());
        let loaded = ResourceManifest::load(&path).expect("load manifest");
        assert_eq!(loaded, manifest);
        // A wrong platform/schema is a `validate` concern, not a parse error.
        manifest.schema_version = 7;
        manifest.platform = Platform {
            os: Os::Windows,
            arch: Arch::X86_64,
        };
        let path = write_manifest(&manifest, root.path());
        let loaded = ResourceManifest::load(&path).expect("load manifest");
        assert_eq!(loaded, manifest);
    }

    #[test]
    fn load_reports_missing_file() {
        let root = tempfile::tempdir().expect("temp dir");
        let error =
            ResourceManifest::load(&root.path().join("missing.json")).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestReadFailed);
    }

    #[test]
    fn load_rejects_invalid_json() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = root.path().join("broken.json");
        std::fs::write(&path, b"{ not json").expect("write broken manifest");
        let error = ResourceManifest::load(&path).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestMalformed);
    }

    #[test]
    fn load_rejects_oversized_documents() {
        let root = tempfile::tempdir().expect("temp dir");
        let path = root.path().join("huge.json");
        let oversized = vec![b'a'; usize::try_from(MAX_MANIFEST_BYTES + 1).expect("fits")];
        std::fs::write(&path, oversized).expect("write oversized manifest");
        let error = ResourceManifest::load(&path).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestMalformed);
    }

    #[test]
    fn validate_accepts_matching_manifest() {
        let manifest = manifest_with(vec![
            entry("bin/kiarabot-identity", b"binary"),
            entry("panel/index.html", b"<html></html>"),
        ]);
        manifest
            .validate(current_platform())
            .expect("valid manifest");
    }

    #[test]
    fn validate_accepts_uppercase_and_zero_size_entries() {
        let mut file = entry("placeholder", b"");
        file.sha256 = file.sha256.to_uppercase();
        let manifest = manifest_with(vec![file]);
        manifest
            .validate(current_platform())
            .expect("uppercase digest is accepted");
    }

    #[test]
    fn validate_rejects_unsupported_schema() {
        let mut manifest = manifest_with(vec![entry("a", b"a")]);
        manifest.schema_version = MANIFEST_SCHEMA_VERSION + 1;
        let error = manifest
            .validate(current_platform())
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestMalformed);
    }

    #[test]
    fn validate_rejects_other_platform() {
        let manifest = manifest_with(vec![entry("a", b"a")]);
        let other = Platform {
            os: Os::Windows,
            arch: Arch::X86_64,
        };
        let error = manifest.validate(other).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestUnsupportedPlatform);
    }

    #[test]
    fn validate_rejects_empty_release_version() {
        let mut manifest = manifest_with(vec![entry("a", b"a")]);
        manifest.release_version = "   ".to_string();
        let error = manifest
            .validate(current_platform())
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestMalformed);
    }

    #[test]
    fn validate_rejects_empty_file_list() {
        let manifest = manifest_with(Vec::new());
        let error = manifest
            .validate(current_platform())
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestMalformed);
    }

    #[test]
    fn validate_rejects_unsafe_entry_paths() {
        for unsafe_path in [
            "../escape",
            "/etc/passwd",
            "a/../../escape",
            "a\\b",
            "a//b",
            "a/./b",
            "dir/",
            "bad\0name",
        ] {
            let manifest = manifest_with(vec![entry(unsafe_path, b"x")]);
            let error = manifest
                .validate(current_platform())
                .expect_err("must reject unsafe path");
            assert_eq!(error.code(), ErrorCode::ManifestPathUnsafe, "{unsafe_path}");
        }
    }

    #[test]
    fn validate_rejects_duplicate_paths() {
        let manifest = manifest_with(vec![entry("bin/a", b"a"), entry("bin/a", b"a")]);
        let error = manifest
            .validate(current_platform())
            .expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::ManifestMalformed);
    }

    #[test]
    fn validate_rejects_malformed_digests() {
        let malformed = [
            String::new(),
            "abc".to_string(),
            "z".repeat(SHA256_HEX_LEN),
            "a".repeat(SHA256_HEX_LEN - 1),
        ];
        for digest in malformed {
            let mut manifest = manifest_with(vec![entry("a", b"a")]);
            manifest.files[0].sha256 = digest.clone();
            let error = manifest
                .validate(current_platform())
                .expect_err("must fail");
            assert_eq!(error.code(), ErrorCode::ManifestMalformed, "{digest}");
        }
    }

    #[test]
    fn verify_accepts_complete_staging_tree() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        let files: &[(&str, &[u8])] = &[
            ("bin/kiarabot-identity", b"identity-binary"),
            ("panel/index.html", b"<html></html>"),
            ("runtime/empty-marker", b""),
        ];
        let mut entries = Vec::new();
        for (path, bytes) in files {
            write_file(&staging, path, bytes);
            entries.push(entry(path, bytes));
        }
        let manifest = manifest_with(entries);
        let report = verify_staged_dir(&staging, &manifest).expect("verification");
        assert_eq!(report.files_verified, files.len());
        let expected_bytes: u64 = files
            .iter()
            .map(|(_, bytes)| u64::try_from(bytes.len()).expect("fits"))
            .sum();
        assert_eq!(report.total_bytes, expected_bytes);
    }

    #[test]
    fn verify_accepts_uppercase_manifest_digest() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        write_file(&staging, "bin/tool", b"tool");
        let mut file = entry("bin/tool", b"tool");
        file.sha256 = file.sha256.to_uppercase();
        let manifest = manifest_with(vec![file]);
        let report = verify_staged_dir(&staging, &manifest).expect("verification");
        assert_eq!(report.files_verified, 1);
    }

    #[test]
    fn verify_rejects_size_mismatch() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        write_file(&staging, "bin/tool", b"tool");
        let mut file = entry("bin/tool", b"tool");
        file.size = 99;
        let manifest = manifest_with(vec![file]);
        assert_eq!(
            verify_code(&staging, &manifest),
            ErrorCode::ManifestSizeMismatch
        );
    }

    #[test]
    fn verify_rejects_digest_mismatch() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        write_file(&staging, "bin/tool", b"tool");
        let mut file = entry("bin/tool", b"tool");
        file.sha256 = digest_of(b"other content");
        let manifest = manifest_with(vec![file]);
        assert_eq!(
            verify_code(&staging, &manifest),
            ErrorCode::ManifestDigestMismatch
        );
    }

    #[test]
    fn verify_rejects_missing_file() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        std::fs::create_dir_all(&staging).expect("staging dir");
        let manifest = manifest_with(vec![entry("bin/missing", b"missing")]);
        assert_eq!(
            verify_code(&staging, &manifest),
            ErrorCode::ManifestFileMissing
        );
    }

    #[test]
    fn verify_rejects_directory_entry() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        std::fs::create_dir_all(staging.join("bin")).expect("create directory entry");
        let manifest = manifest_with(vec![ResourceFile {
            path: "bin".to_string(),
            size: 0,
            sha256: digest_of(b""),
            executable: false,
        }]);
        assert_eq!(
            verify_code(&staging, &manifest),
            ErrorCode::ManifestMalformed
        );
    }

    #[test]
    fn verify_rejects_unsafe_path_before_touching_staging() {
        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        std::fs::create_dir_all(&staging).expect("staging dir");
        let manifest = manifest_with(vec![entry("../outside", b"x")]);
        assert_eq!(
            verify_code(&staging, &manifest),
            ErrorCode::ManifestPathUnsafe
        );
    }

    #[test]
    fn verify_rejects_missing_or_non_directory_staging_root() {
        let root = tempfile::tempdir().expect("temp dir");
        let manifest = manifest_with(vec![entry("a", b"a")]);
        let missing = root.path().join("missing-staging");
        assert_eq!(
            verify_code(&missing, &manifest),
            ErrorCode::ManifestReadFailed
        );
        let file = root.path().join("staging-file");
        std::fs::write(&file, b"not a directory").expect("write file");
        assert_eq!(verify_code(&file, &manifest), ErrorCode::ManifestReadFailed);
    }

    #[cfg(unix)]
    #[test]
    fn verify_rejects_symlink_entry() {
        use std::os::unix::fs::symlink;

        let root = tempfile::tempdir().expect("temp dir");
        let staging = root.path().join("staging");
        std::fs::create_dir_all(&staging).expect("staging dir");
        std::fs::write(staging.join("real.bin"), b"content").expect("write real file");
        symlink(staging.join("real.bin"), staging.join("link.bin")).expect("create symlink");
        let manifest = manifest_with(vec![entry("link.bin", b"content")]);
        assert_eq!(
            verify_code(&staging, &manifest),
            ErrorCode::ManifestSymlinkRejected
        );
    }

    #[cfg(unix)]
    #[test]
    fn verify_rejects_symlinked_parent_escape() {
        use std::os::unix::fs::symlink;

        let staging_root = tempfile::tempdir().expect("staging root");
        let outside = tempfile::tempdir().expect("outside root");
        std::fs::write(outside.path().join("secret.bin"), b"secret").expect("write outside file");
        symlink(outside.path(), staging_root.path().join("escape")).expect("create parent symlink");
        let manifest = manifest_with(vec![entry("escape/secret.bin", b"secret")]);
        assert_eq!(
            verify_code(staging_root.path(), &manifest),
            ErrorCode::ManifestSymlinkRejected
        );
    }

    #[cfg(unix)]
    #[test]
    fn verify_accepts_symlinked_staging_root() {
        use std::os::unix::fs::symlink;

        let root = tempfile::tempdir().expect("temp dir");
        let real_staging = root.path().join("real-staging");
        std::fs::create_dir_all(&real_staging).expect("staging dir");
        std::fs::write(real_staging.join("tool"), b"tool").expect("write tool");
        let linked_staging = root.path().join("linked-staging");
        symlink(&real_staging, &linked_staging).expect("create staging symlink");
        let manifest = manifest_with(vec![entry("tool", b"tool")]);
        let report =
            verify_staged_dir(&linked_staging, &manifest).expect("symlinked root is resolved");
        assert_eq!(report.files_verified, 1);
    }
}
