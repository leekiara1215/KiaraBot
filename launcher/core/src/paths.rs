//! Instance data directory layout and per-OS resolution rules.
//!
//! The launcher keeps installation resources read-only and versioned, while
//! user data lives in an instance directory owned by that installation:
//!
//! - macOS: `~/Library/Application Support/KiaraBot`,
//!   logs in `~/Library/Logs/KiaraBot`.
//! - Windows: `%LOCALAPPDATA%/KiaraBot`.
//! - Linux: XDG_CONFIG_HOME for configuration, XDG_DATA_HOME for data and
//!   XDG_STATE_HOME for logs and install state.
//!
//! An explicit `--data-dir` keeps every path below one directory, which is what
//! tests and operator-driven installations use.

use std::path::{Path, PathBuf};

use crate::error::{ErrorCode, LauncherError, Result};
use crate::platform::{Os, Platform};

/// Environment variables relevant to directory resolution.
///
/// Building this from an explicit lookup keeps resolution testable without
/// reading or mutating process globals.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Environment {
    pub os: Os,
    pub home: PathBuf,
    pub xdg_config_home: Option<PathBuf>,
    pub xdg_data_home: Option<PathBuf>,
    pub xdg_state_home: Option<PathBuf>,
    pub local_app_data: Option<PathBuf>,
}

impl Environment {
    /// Reads the current process environment for the current OS.
    ///
    /// # Errors
    /// Returns [`ErrorCode::EnvironmentMissing`] when a required variable such
    /// as `HOME` / `USERPROFILE` / `LOCALAPPDATA` is absent.
    pub fn current() -> Result<Self> {
        let os = Platform::current().os;
        Self::from_lookup(os, |key| {
            std::env::var_os(key).map(|value| value.to_string_lossy().into_owned())
        })
    }

    /// Reads the environment through an injected lookup function.
    ///
    /// The lookup returns the raw value (no `$VAR` expansion). Missing optional
    /// XDG variables fall back to the documented default below `home`.
    ///
    /// # Errors
    /// Returns [`ErrorCode::EnvironmentMissing`] when the home directory or the
    /// Windows `LOCALAPPDATA` directory is missing.
    pub fn from_lookup<F>(os: Os, lookup: F) -> Result<Self>
    where
        F: Fn(&str) -> Option<String>,
    {
        let home = lookup("HOME")
            .or_else(|| lookup("USERPROFILE"))
            .map(PathBuf::from)
            .filter(|path| !path.as_os_str().is_empty())
            .ok_or_else(|| {
                LauncherError::new(
                    ErrorCode::EnvironmentMissing,
                    "neither HOME nor USERPROFILE is set for the current user",
                )
            })?;
        let to_path_buf = |key: &str| lookup(key).map(PathBuf::from);
        let environment = Self {
            os,
            home,
            xdg_config_home: to_path_buf("XDG_CONFIG_HOME"),
            xdg_data_home: to_path_buf("XDG_DATA_HOME"),
            xdg_state_home: to_path_buf("XDG_STATE_HOME"),
            local_app_data: to_path_buf("LOCALAPPDATA"),
        };
        if os == Os::Windows && environment.local_app_data.is_none() {
            return Err(LauncherError::new(
                ErrorCode::EnvironmentMissing,
                "LOCALAPPDATA is not set for the current user",
            ));
        }
        Ok(environment)
    }
}

/// Absolute paths owned by one KiaraBot installation instance.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DataPaths {
    /// Instance directory reported to the user; also the macOS/Windows root.
    pub instance_root: PathBuf,
    /// Configuration directory (`config/`).
    pub config_dir: PathBuf,
    /// Instance TLS material directory (`tls/`).
    pub tls_dir: PathBuf,
    /// Private secrets directory (`secrets/`).
    pub secrets_dir: PathBuf,
    /// Private PostgreSQL cluster directory (`postgres/`).
    pub postgres_dir: PathBuf,
    /// Managed plugin host state directory (`host/`).
    pub host_dir: PathBuf,
    /// Per-adapter instance material directory (`adapters/`).
    pub adapters_dir: PathBuf,
    /// Installed plugin/extension packages (`packages/`).
    pub packages_dir: PathBuf,
    /// Coordinated backups (`backups/`).
    pub backups_dir: PathBuf,
    /// Log directory (`logs/`).
    pub logs_dir: PathBuf,
    /// Install/release state directory.
    pub state_dir: PathBuf,
    /// Persistent install state machine document.
    pub install_state_file: PathBuf,
    /// Published release/version document.
    pub release_state_file: PathBuf,
    /// Single-instance lock file.
    pub lock_file: PathBuf,
}

impl DataPaths {
    /// Resolves the platform default layout for `environment`.
    ///
    /// # Errors
    /// Currently infallible after [`Environment`] construction; the signature
    /// keeps room for per-OS validation without breaking callers.
    pub fn resolve(environment: &Environment) -> Result<Self> {
        match environment.os {
            Os::Macos => {
                let root = environment
                    .home
                    .join("Library")
                    .join("Application Support")
                    .join("KiaraBot");
                let logs = environment
                    .home
                    .join("Library")
                    .join("Logs")
                    .join("KiaraBot");
                Ok(Self::assemble(
                    root.clone(),
                    root.clone(),
                    root.join("config"),
                    logs,
                    root,
                ))
            }
            Os::Linux => {
                let config_root = environment
                    .xdg_config_home
                    .clone()
                    .unwrap_or_else(|| environment.home.join(".config"))
                    .join("kiarabot");
                let data_root = environment
                    .xdg_data_home
                    .clone()
                    .unwrap_or_else(|| environment.home.join(".local").join("share"))
                    .join("kiarabot");
                let state_root = environment
                    .xdg_state_home
                    .clone()
                    .unwrap_or_else(|| environment.home.join(".local").join("state"))
                    .join("kiarabot");
                let logs = state_root.join("logs");
                Ok(Self::assemble(
                    state_root.clone(),
                    data_root,
                    config_root,
                    logs,
                    state_root,
                ))
            }
            Os::Windows => {
                let root = environment
                    .local_app_data
                    .clone()
                    .ok_or_else(|| {
                        LauncherError::new(
                            ErrorCode::EnvironmentMissing,
                            "LOCALAPPDATA is required on Windows",
                        )
                    })?
                    .join("KiaraBot");
                Ok(Self::assemble(
                    root.clone(),
                    root.clone(),
                    root.join("config"),
                    root.join("logs"),
                    root.clone(),
                ))
            }
        }
    }

    /// Explicit operator/test layout with every path below `root`.
    #[must_use]
    pub fn with_root(root: &Path) -> Self {
        Self::assemble(
            root.to_path_buf(),
            root.to_path_buf(),
            root.join("config"),
            root.join("logs"),
            root.to_path_buf(),
        )
    }

    fn assemble(
        instance_root: PathBuf,
        data_root: PathBuf,
        config_dir: PathBuf,
        logs_dir: PathBuf,
        state_dir: PathBuf,
    ) -> Self {
        let install_state_file = state_dir.join("install-state.json");
        let release_state_file = state_dir.join("release-state.json");
        let lock_file = state_dir.join("instance.lock");
        Self {
            instance_root,
            config_dir,
            tls_dir: data_root.join("tls"),
            secrets_dir: data_root.join("secrets"),
            postgres_dir: data_root.join("postgres"),
            host_dir: data_root.join("host"),
            adapters_dir: data_root.join("adapters"),
            packages_dir: data_root.join("packages"),
            backups_dir: data_root.join("backups"),
            logs_dir,
            state_dir,
            install_state_file,
            release_state_file,
            lock_file,
        }
    }

    /// Every directory that must exist for an install instance.
    #[must_use]
    pub fn directories(&self) -> [&Path; 10] {
        [
            self.instance_root.as_path(),
            self.config_dir.as_path(),
            self.tls_dir.as_path(),
            self.secrets_dir.as_path(),
            self.postgres_dir.as_path(),
            self.host_dir.as_path(),
            self.adapters_dir.as_path(),
            self.packages_dir.as_path(),
            self.backups_dir.as_path(),
            self.logs_dir.as_path(),
        ]
    }

    /// Creates the directory layout idempotently.
    ///
    /// Private material directories (`tls/`, `secrets/`) are restricted to the
    /// current user on Unix. Existing content is never removed or rewritten.
    ///
    /// # Errors
    /// Returns [`ErrorCode::PathNotWritable`] with the failing path when a
    /// directory cannot be created.
    pub fn create_layout(&self) -> Result<()> {
        for directory in self.directories() {
            std::fs::create_dir_all(directory).map_err(|error| {
                LauncherError::with_source(
                    ErrorCode::PathNotWritable,
                    format!("cannot create directory {}", directory.display()),
                    error,
                )
            })?;
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            for directory in [self.tls_dir.as_path(), self.secrets_dir.as_path()] {
                std::fs::set_permissions(directory, std::fs::Permissions::from_mode(0o700))
                    .map_err(|error| {
                        LauncherError::with_source(
                            ErrorCode::PathNotWritable,
                            format!("cannot restrict directory {}", directory.display()),
                            error,
                        )
                    })?;
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lookup<'a>(values: &'a [(&'a str, &'a str)]) -> impl Fn(&str) -> Option<String> + 'a {
        move |key| {
            values
                .iter()
                .find(|(name, _)| *name == key)
                .map(|(_, value)| (*value).to_string())
        }
    }

    #[test]
    fn macos_layout_uses_application_support_and_logs_directory() {
        let environment =
            Environment::from_lookup(Os::Macos, lookup(&[("HOME", "/Users/sparrow")]))
                .expect("environment");
        let paths = DataPaths::resolve(&environment).expect("paths");
        assert_eq!(
            paths.instance_root,
            PathBuf::from("/Users/sparrow/Library/Application Support/KiaraBot")
        );
        assert_eq!(
            paths.logs_dir,
            PathBuf::from("/Users/sparrow/Library/Logs/KiaraBot")
        );
        assert_eq!(
            paths.install_state_file,
            paths.instance_root.join("install-state.json")
        );
        assert_eq!(paths.secrets_dir, paths.instance_root.join("secrets"));
    }

    #[test]
    fn linux_layout_honours_xdg_variables() {
        let environment = Environment::from_lookup(
            Os::Linux,
            lookup(&[
                ("HOME", "/home/sparrow"),
                ("XDG_CONFIG_HOME", "/home/sparrow/.config-custom"),
                ("XDG_DATA_HOME", "/home/sparrow/.data-custom"),
                ("XDG_STATE_HOME", "/home/sparrow/.state-custom"),
            ]),
        )
        .expect("environment");
        let paths = DataPaths::resolve(&environment).expect("paths");
        assert_eq!(
            paths.config_dir,
            PathBuf::from("/home/sparrow/.config-custom/kiarabot")
        );
        assert_eq!(
            paths.tls_dir,
            PathBuf::from("/home/sparrow/.data-custom/kiarabot/tls")
        );
        assert_eq!(
            paths.install_state_file,
            PathBuf::from("/home/sparrow/.state-custom/kiarabot/install-state.json")
        );
    }

    #[test]
    fn linux_layout_falls_back_to_documented_defaults() {
        let environment = Environment::from_lookup(Os::Linux, lookup(&[("HOME", "/home/sparrow")]))
            .expect("environment");
        let paths = DataPaths::resolve(&environment).expect("paths");
        assert_eq!(
            paths.config_dir,
            PathBuf::from("/home/sparrow/.config/kiarabot")
        );
        assert_eq!(
            paths.tls_dir,
            PathBuf::from("/home/sparrow/.local/share/kiarabot/tls")
        );
        assert_eq!(
            paths.install_state_file,
            PathBuf::from("/home/sparrow/.local/state/kiarabot/install-state.json")
        );
    }

    #[test]
    fn windows_layout_requires_local_app_data() {
        let missing =
            Environment::from_lookup(Os::Windows, lookup(&[("USERPROFILE", r"C:\Users\Sparrow")]));
        assert_eq!(
            missing.expect_err("must fail").code(),
            ErrorCode::EnvironmentMissing
        );
        let environment = Environment::from_lookup(
            Os::Windows,
            lookup(&[
                ("USERPROFILE", r"C:\Users\Sparrow"),
                ("LOCALAPPDATA", r"C:\Users\Sparrow\AppData\Local"),
            ]),
        )
        .expect("environment");
        let paths = DataPaths::resolve(&environment).expect("paths");
        assert_eq!(
            paths.instance_root,
            PathBuf::from(r"C:\Users\Sparrow\AppData\Local").join("KiaraBot")
        );
    }

    #[test]
    fn explicit_root_keeps_every_path_inside_root() {
        let root = tempfile::tempdir().expect("temp dir");
        let paths = DataPaths::with_root(root.path());
        assert_eq!(
            paths.install_state_file,
            root.path().join("install-state.json")
        );
        assert_eq!(paths.logs_dir, root.path().join("logs"));
        for directory in paths.directories() {
            assert!(
                directory.starts_with(root.path()),
                "{}",
                directory.display()
            );
        }
    }

    #[test]
    fn create_layout_is_idempotent_and_restricts_private_directories() {
        let root = tempfile::tempdir().expect("temp dir");
        let paths = DataPaths::with_root(root.path());
        paths.create_layout().expect("layout");
        paths.create_layout().expect("layout again");
        assert!(paths.secrets_dir.is_dir());
        assert!(paths.install_state_file.parent().expect("parent").is_dir());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(&paths.secrets_dir)
                .expect("metadata")
                .permissions()
                .mode()
                & 0o777;
            assert_eq!(mode, 0o700);
        }
    }

    #[test]
    fn missing_home_is_reported() {
        let error = Environment::from_lookup(Os::Linux, lookup(&[])).expect_err("must fail");
        assert_eq!(error.code(), ErrorCode::EnvironmentMissing);
    }
}
