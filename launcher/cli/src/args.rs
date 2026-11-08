//! Hand-written command line parsing.
//!
//! The launcher deliberately keeps its CLI dependency-free (no clap): the
//! command surface is tiny, stable and frozen in the W1 contract, and the
//! parser has to reject unknown commands/arguments with the stable usage error
//! code instead of guessing.

use std::path::PathBuf;

use kiarabot_launcher_core::{ErrorCode, LauncherError, Result};

/// Options accepted by every command.
#[derive(Debug, Default)]
pub struct GlobalOptions {
    /// Explicit absolute instance data directory (`--data-dir`).
    pub data_dir: Option<PathBuf>,
    /// Emit stable machine-readable JSON instead of human-readable text.
    pub json: bool,
}

/// Lifecycle backend requested by `install --backend`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BackendChoice {
    /// Docker Compose backend (W1).
    Compose,
    /// Native backend (not implemented yet; planning is rejected).
    Native,
}

impl BackendChoice {
    fn parse(value: &str) -> Option<Self> {
        match value {
            "compose" => Some(Self::Compose),
            "native" => Some(Self::Native),
            _ => None,
        }
    }
}

/// Options for `install`.
#[derive(Debug)]
pub struct InstallOptions {
    /// Only plan the installation; never execute it.
    pub dry_run: bool,
    /// Release version the plan is generated for.
    pub release_version: String,
    /// Requested lifecycle backend.
    pub backend: BackendChoice,
    /// Release resource manifest used together with `staging_dir`.
    pub manifest: Option<PathBuf>,
    /// Staging directory containing the release resources.
    pub staging_dir: Option<PathBuf>,
}

impl Default for InstallOptions {
    fn default() -> Self {
        Self {
            dry_run: false,
            release_version: "0.0.0-dev".to_string(),
            backend: BackendChoice::Compose,
            manifest: None,
            staging_dir: None,
        }
    }
}

/// Supported launcher commands.
#[derive(Debug)]
pub enum Command {
    /// Print the launcher version and platform.
    Version,
    /// Inspect the local environment and lifecycle backend prerequisites.
    Doctor,
    /// Report the persisted install state.
    Status,
    /// Plan (never execute) an installation.
    Install(InstallOptions),
}

/// Result of parsing the command line.
#[derive(Debug)]
pub enum ParseOutcome {
    /// `--help` / `-h`: print usage and exit with the usage exit code.
    Help,
    /// A command with its global options.
    Command(GlobalOptions, Command),
}

/// Parses process arguments (without the executable name).
///
/// # Errors
/// Returns [`ErrorCode::UsageInvalid`] for unknown commands or options,
/// missing option values and malformed command usage.
pub fn parse(arguments: Vec<String>) -> Result<ParseOutcome> {
    let mut global = GlobalOptions::default();
    let mut install = InstallOptions::default();
    let mut command_name: Option<String> = None;
    let mut index = 0;
    while index < arguments.len() {
        let argument = arguments[index].as_str();
        match argument {
            "-h" | "--help" => return Ok(ParseOutcome::Help),
            "--json" => {
                global.json = true;
                index += 1;
            }
            "--data-dir" => {
                let value = take_value(&arguments, &mut index, "--data-dir")?;
                global.data_dir = Some(PathBuf::from(value));
            }
            "--dry-run" if command_name.as_deref() == Some("install") => {
                install.dry_run = true;
                index += 1;
            }
            "--release-version" if command_name.as_deref() == Some("install") => {
                let value = take_value(&arguments, &mut index, "--release-version")?;
                if value.trim().is_empty() {
                    return Err(usage("--release-version must not be empty"));
                }
                install.release_version = value;
            }
            "--backend" if command_name.as_deref() == Some("install") => {
                let value = take_value(&arguments, &mut index, "--backend")?;
                install.backend = BackendChoice::parse(&value).ok_or_else(|| {
                    usage(format!(
                        "unsupported backend `{value}`; expected `compose` or `native`"
                    ))
                })?;
            }
            "--manifest" if command_name.as_deref() == Some("install") => {
                install.manifest = Some(PathBuf::from(take_value(
                    &arguments,
                    &mut index,
                    "--manifest",
                )?));
            }
            "--staging-dir" if command_name.as_deref() == Some("install") => {
                install.staging_dir = Some(PathBuf::from(take_value(
                    &arguments,
                    &mut index,
                    "--staging-dir",
                )?));
            }
            other if !other.starts_with('-') => {
                if command_name.is_some() {
                    return Err(usage(format!("unexpected argument `{other}`")));
                }
                command_name = Some(other.to_string());
                index += 1;
            }
            other => return Err(usage(format!("unknown option `{other}`"))),
        }
    }

    let command = match command_name.as_deref() {
        Some("version") => Command::Version,
        Some("doctor") => Command::Doctor,
        Some("status") => Command::Status,
        Some("install") => Command::Install(install),
        Some(other) => return Err(usage(format!("unknown command `{other}`"))),
        None => {
            return Err(usage(
                "missing command; run `kiarabot-launcher --help` for usage",
            ))
        }
    };
    Ok(ParseOutcome::Command(global, command))
}

fn take_value(arguments: &[String], index: &mut usize, option: &str) -> Result<String> {
    *index += 1;
    match arguments.get(*index) {
        Some(value) if !value.starts_with("--") => {
            *index += 1;
            Ok(value.clone())
        }
        _ => Err(usage(format!("{option} requires a value"))),
    }
}

fn usage(detail: impl Into<String>) -> LauncherError {
    LauncherError::new(ErrorCode::UsageInvalid, detail)
}

#[cfg(test)]
mod tests {
    use super::{parse, BackendChoice, Command, ParseOutcome};
    use kiarabot_launcher_core::ErrorCode;

    fn parse_args(arguments: &[&str]) -> ParseOutcome {
        let owned: Vec<String> = arguments.iter().map(|value| (*value).to_string()).collect();
        parse(owned).expect("arguments should parse")
    }

    #[test]
    fn parses_version_json_with_global_flags_in_any_order() {
        match parse_args(&["--json", "version"]) {
            ParseOutcome::Command(global, Command::Version) => assert!(global.json),
            other => panic!("unexpected parse outcome: {other:?}"),
        }
        match parse_args(&["version", "--data-dir", "/tmp/instance"]) {
            ParseOutcome::Command(global, Command::Version) => {
                assert_eq!(
                    global.data_dir,
                    Some(std::path::PathBuf::from("/tmp/instance"))
                );
            }
            other => panic!("unexpected parse outcome: {other:?}"),
        }
    }

    #[test]
    fn parses_install_planning_options() {
        let ParsedInstall { options, global } = parse_install(&[
            "--data-dir",
            "/tmp/instance",
            "--json",
            "install",
            "--dry-run",
            "--release-version",
            "9.9.9",
            "--backend",
            "compose",
            "--manifest",
            "/tmp/manifest.json",
            "--staging-dir",
            "/tmp/staging",
        ]);
        assert!(options.dry_run);
        assert_eq!(options.release_version, "9.9.9");
        assert_eq!(options.backend, BackendChoice::Compose);
        assert_eq!(
            options.manifest,
            Some(std::path::PathBuf::from("/tmp/manifest.json"))
        );
        assert_eq!(
            options.staging_dir,
            Some(std::path::PathBuf::from("/tmp/staging"))
        );
        assert!(global.json);
    }

    struct ParsedInstall {
        options: super::InstallOptions,
        global: super::GlobalOptions,
    }

    fn parse_install(arguments: &[&str]) -> ParsedInstall {
        let owned: Vec<String> = arguments.iter().map(|value| (*value).to_string()).collect();
        match parse(owned).expect("arguments should parse") {
            ParseOutcome::Command(global, Command::Install(options)) => {
                ParsedInstall { options, global }
            }
            other => panic!("unexpected parse outcome: {other:?}"),
        }
    }

    #[test]
    fn help_is_reported_for_both_spellings() {
        assert!(matches!(parse_args(&["--help"]), ParseOutcome::Help));
        assert!(matches!(parse_args(&["-h", "doctor"]), ParseOutcome::Help));
    }

    #[test]
    fn rejects_unknown_command_option_and_missing_command() {
        for arguments in [
            vec!["deploy"],
            vec!["doctor", "--bogus"],
            vec!["--bogus"],
            vec![],
            vec!["--data-dir"],
            vec!["status", "extra"],
            vec!["version", "extra"],
        ] {
            let owned: Vec<String> = arguments.iter().map(|value| value.to_string()).collect();
            let error = parse(owned).expect_err("must be rejected");
            assert_eq!(error.code(), ErrorCode::UsageInvalid);
            assert!(!error.detail().is_empty());
        }
    }

    #[test]
    fn rejects_install_options_for_other_commands() {
        let error = parse(vec!["doctor".to_string(), "--dry-run".to_string()])
            .expect_err("dry-run belongs to install");
        assert_eq!(error.code(), ErrorCode::UsageInvalid);
    }

    #[test]
    fn rejects_unsupported_backend() {
        let error = parse(vec![
            "install".to_string(),
            "--backend".to_string(),
            "kubernetes".to_string(),
        ])
        .expect_err("unsupported backend");
        assert_eq!(error.code(), ErrorCode::UsageInvalid);
    }
}
