//! Operating system and CPU architecture facts used by the launcher.
//!
//! These types describe the platform matrix from the cross-platform launcher
//! plan. `Supported` means the launcher core is expected to run and the release
//! target is in scope for the current implementation wave; `Planned` means the
//! target is in the approved product matrix but its native packaging and
//! platform layer are not implemented or verified yet.

use serde::{Deserialize, Serialize};

/// Operating system family relevant to installer and data directory rules.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum Os {
    #[serde(rename = "macos")]
    Macos,
    #[serde(rename = "linux")]
    Linux,
    #[serde(rename = "windows")]
    Windows,
}

impl Os {
    /// Stable lowercase identifier used in JSON output and manifests.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Macos => "macos",
            Self::Linux => "linux",
            Self::Windows => "windows",
        }
    }

    /// Operating system this build was compiled for.
    #[must_use]
    pub const fn current() -> Self {
        #[cfg(target_os = "macos")]
        {
            Self::Macos
        }
        #[cfg(target_os = "linux")]
        {
            Self::Linux
        }
        #[cfg(target_os = "windows")]
        {
            Self::Windows
        }
    }
}

/// CPU architecture family relevant to release resource lookup.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum Arch {
    #[serde(rename = "aarch64")]
    Aarch64,
    #[serde(rename = "x86_64")]
    X86_64,
}

impl Arch {
    /// Stable lowercase identifier used in JSON output and manifests.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Aarch64 => "aarch64",
            Self::X86_64 => "x86_64",
        }
    }

    /// CPU architecture this build was compiled for.
    #[must_use]
    pub const fn current() -> Self {
        #[cfg(target_arch = "aarch64")]
        {
            Self::Aarch64
        }
        #[cfg(target_arch = "x86_64")]
        {
            Self::X86_64
        }
    }
}

/// Platform matrix entry state.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SupportLevel {
    /// Launcher core and current wave cover this target.
    Supported,
    /// Approved product target whose platform layer/packaging is not implemented.
    Planned,
    /// Not an approved target for the current product matrix.
    Unsupported,
}

/// Operating system plus CPU architecture of the current machine.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Platform {
    pub os: Os,
    pub arch: Arch,
}

impl Platform {
    /// Platform of the running process.
    #[must_use]
    pub const fn current() -> Self {
        Self {
            os: Os::current(),
            arch: Arch::current(),
        }
    }

    /// Support state from the approved cross-platform matrix.
    ///
    /// W1 supports macOS (both architectures) and Linux x86_64 launcher core.
    /// Windows, Linux arm64 and macOS packaging remain planned; a `Planned`
    /// platform must not be described as verified or installable.
    #[must_use]
    pub const fn support_level(self) -> SupportLevel {
        match (self.os, self.arch) {
            (Os::Macos, Arch::Aarch64 | Arch::X86_64) => SupportLevel::Supported,
            (Os::Linux, Arch::X86_64) => SupportLevel::Supported,
            (Os::Linux, Arch::Aarch64) => SupportLevel::Planned,
            (Os::Windows, Arch::Aarch64 | Arch::X86_64) => SupportLevel::Planned,
        }
    }

    /// Short speech-friendly note for diagnostics and UI.
    #[must_use]
    pub const fn support_note(self) -> &'static str {
        match self.support_level() {
            SupportLevel::Supported => "launcher core is supported on this target",
            SupportLevel::Planned => {
                "approved target, but native packaging/platform layer is not implemented yet"
            }
            SupportLevel::Unsupported => "target is outside the cross-platform launcher matrix",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stable_identifiers_are_lowercase() {
        assert_eq!(Os::Macos.as_str(), "macos");
        assert_eq!(Os::Linux.as_str(), "linux");
        assert_eq!(Os::Windows.as_str(), "windows");
        assert_eq!(Arch::Aarch64.as_str(), "aarch64");
        assert_eq!(Arch::X86_64.as_str(), "x86_64");
    }

    #[test]
    fn current_platform_uses_compile_target() {
        let platform = Platform::current();
        assert_eq!(platform.os, Os::current());
        assert_eq!(platform.arch, Arch::current());
    }

    #[test]
    fn matrix_matches_approved_targets() {
        let mac_arm = Platform {
            os: Os::Macos,
            arch: Arch::Aarch64,
        };
        let linux_x64 = Platform {
            os: Os::Linux,
            arch: Arch::X86_64,
        };
        let windows_x64 = Platform {
            os: Os::Windows,
            arch: Arch::X86_64,
        };
        assert_eq!(mac_arm.support_level(), SupportLevel::Supported);
        assert_eq!(linux_x64.support_level(), SupportLevel::Supported);
        assert_eq!(windows_x64.support_level(), SupportLevel::Planned);
        assert_ne!(windows_x64.support_note(), "");
    }
}
