//! Injectable command execution port for the lifecycle backends.
//!
//! Backends never spawn processes directly: every external command goes through
//! [`CommandRunner`], which lets tests script the exact command/output sequence
//! and assert which commands a backend would execute. [`SystemRunner`] is the
//! only production implementation and stays deliberately thin: no shell, the
//! current environment is inherited, and captured output is bounded so a noisy
//! command cannot flood the launcher.

use kiarabot_launcher_core::{ErrorCode, LauncherError, Result};

/// Maximum number of bytes captured for stdout and for stderr, each stream.
pub const MAX_CAPTURED_OUTPUT_BYTES: usize = 8 * 1024;

/// Outcome of one externally executed command.
///
/// A non-zero exit status is a normal outcome, not an error: callers decide
/// whether it is a diagnostic warning or a hard failure. Only an executable
/// that cannot be started at all is reported as a [`LauncherError`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommandOutput {
    /// `true` when the process exited with status code 0.
    pub success: bool,
    /// Exit code when the process terminated normally.
    pub status_code: Option<i32>,
    /// Captured standard output, bounded to [`MAX_CAPTURED_OUTPUT_BYTES`].
    pub stdout: String,
    /// Captured standard error, bounded to [`MAX_CAPTURED_OUTPUT_BYTES`].
    pub stderr: String,
}

impl CommandOutput {
    /// Creates an output from explicit fields.
    #[must_use]
    pub fn new(
        success: bool,
        status_code: Option<i32>,
        stdout: impl Into<String>,
        stderr: impl Into<String>,
    ) -> Self {
        Self {
            success,
            status_code,
            stdout: stdout.into(),
            stderr: stderr.into(),
        }
    }

    /// A successful command that printed nothing.
    #[must_use]
    pub fn ok() -> Self {
        Self::new(true, Some(0), String::new(), String::new())
    }

    /// A successful command that printed `stdout`.
    #[must_use]
    pub fn stdout_only(stdout: impl Into<String>) -> Self {
        Self::new(true, Some(0), stdout, String::new())
    }

    /// First non-empty stderr line, truncated, for sanitized error details.
    #[must_use]
    pub fn stderr_summary(&self) -> String {
        let line = self
            .stderr
            .lines()
            .map(str::trim)
            .find(|line| !line.is_empty())
            .unwrap_or("");
        truncate_chars(line, 200)
    }
}

/// Runs one external program without a shell.
pub trait CommandRunner {
    /// Executes `program` with `args`, inheriting the current environment.
    ///
    /// # Errors
    /// Returns [`ErrorCode::BackendUnavailable`] when the executable cannot be
    /// found on `PATH`, and [`ErrorCode::BackendCommandFailed`] when it exists
    /// but cannot be started. A non-zero exit status is **not** an error; it is
    /// reported through [`CommandOutput::success`].
    fn run(&mut self, program: &str, args: &[String]) -> Result<CommandOutput>;
}

/// Production [`CommandRunner`] backed by [`std::process::Command`].
///
/// The command is executed directly (never through a shell), stdin is closed
/// and both output streams are captured with a fixed upper bound.
#[derive(Debug, Default, Clone, Copy)]
pub struct SystemRunner;

impl SystemRunner {
    /// Creates a runner that executes commands on this machine.
    #[must_use]
    pub fn new() -> Self {
        Self
    }
}

impl CommandRunner for SystemRunner {
    fn run(&mut self, program: &str, args: &[String]) -> Result<CommandOutput> {
        let output = std::process::Command::new(program)
            .args(args)
            .stdin(std::process::Stdio::null())
            .output()
            .map_err(|error| {
                if error.kind() == std::io::ErrorKind::NotFound {
                    LauncherError::with_source(
                        ErrorCode::BackendUnavailable,
                        format!("executable `{program}` was not found on PATH"),
                        error,
                    )
                } else {
                    LauncherError::with_source(
                        ErrorCode::BackendCommandFailed,
                        format!("cannot execute `{program}`"),
                        error,
                    )
                }
            })?;
        Ok(CommandOutput {
            success: output.status.success(),
            status_code: output.status.code(),
            stdout: bounded_text(&output.stdout),
            stderr: bounded_text(&output.stderr),
        })
    }
}

/// Decodes captured bytes and truncates to the fixed capture bound.
fn bounded_text(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    if text.len() <= MAX_CAPTURED_OUTPUT_BYTES {
        return text.into_owned();
    }
    let mut end = MAX_CAPTURED_OUTPUT_BYTES;
    while end > 0 && !text.is_char_boundary(end) {
        end -= 1;
    }
    let mut bounded = text[..end].to_string();
    bounded.push_str("\n[output truncated]");
    bounded
}

fn truncate_chars(text: &str, max_chars: usize) -> String {
    if text.chars().count() <= max_chars {
        return text.to_string();
    }
    let mut truncated: String = text.chars().take(max_chars).collect();
    truncated.push('…');
    truncated
}

/// Scripted [`CommandRunner`] for unit tests.
///
/// Responses are consumed in call order; every invocation is recorded so tests
/// can assert the exact command a backend would have executed. It is compiled
/// only for the crate's unit tests, never linked into the production binary.
#[cfg(test)]
pub(crate) mod fake {
    use std::cell::RefCell;
    use std::collections::VecDeque;
    use std::rc::Rc;

    use super::{CommandOutput, CommandRunner};
    use kiarabot_launcher_core::{ErrorCode, LauncherError, Result};

    /// One scripted response.
    pub(crate) enum ScriptedResponse {
        Output(CommandOutput),
        Error(ErrorCode, String),
    }

    /// Shared, inspectable log of `(program, args)` invocations.
    pub(crate) type CallLog = Rc<RefCell<Vec<(String, Vec<String>)>>>;

    /// Fake runner with a scripted response queue.
    pub(crate) struct FakeRunner {
        responses: VecDeque<ScriptedResponse>,
        calls: CallLog,
    }

    impl FakeRunner {
        pub(crate) fn new(responses: Vec<ScriptedResponse>) -> Self {
            Self {
                responses: responses.into(),
                calls: Rc::new(RefCell::new(Vec::new())),
            }
        }

        /// Shared call log; keep a clone before moving the runner into a backend.
        pub(crate) fn log(&self) -> CallLog {
            Rc::clone(&self.calls)
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&mut self, program: &str, args: &[String]) -> Result<CommandOutput> {
            self.calls
                .borrow_mut()
                .push((program.to_string(), args.to_vec()));
            match self.responses.pop_front() {
                Some(ScriptedResponse::Output(output)) => Ok(output),
                Some(ScriptedResponse::Error(code, detail)) => {
                    Err(LauncherError::new(code, detail))
                }
                None => Err(LauncherError::new(
                    ErrorCode::BackendCommandFailed,
                    format!("FakeRunner has no scripted response for `{program}`"),
                )),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runner::fake::{FakeRunner, ScriptedResponse};

    #[test]
    fn bounded_text_keeps_short_output_unchanged() {
        assert_eq!(bounded_text(b"hello\n"), "hello\n");
    }

    #[test]
    fn bounded_text_truncates_long_ascii_output() {
        let text = "a".repeat(MAX_CAPTURED_OUTPUT_BYTES + 100);
        let bounded = bounded_text(text.as_bytes());
        assert!(bounded.len() <= MAX_CAPTURED_OUTPUT_BYTES + "\n[output truncated]".len());
        assert!(bounded.ends_with("[output truncated]"));
    }

    #[test]
    fn bounded_text_truncates_on_a_char_boundary() {
        let text = "é".repeat(MAX_CAPTURED_OUTPUT_BYTES);
        assert!(text.len() > MAX_CAPTURED_OUTPUT_BYTES);
        let bounded = bounded_text(text.as_bytes());
        assert!(bounded.is_char_boundary(0));
        // The result must still be valid UTF-8; a broken boundary would have
        // replaced bytes with U+FFFD and failed the suffix check below.
        assert!(bounded.ends_with("[output truncated]"));
        assert!(
            bounded
                .chars()
                .filter(|character| *character == 'é')
                .count()
                > 0
        );
    }

    #[test]
    fn stderr_summary_uses_the_first_non_empty_line() {
        let output = CommandOutput::new(false, Some(1), "", "\n  cannot connect\nmore detail\n");
        assert_eq!(output.stderr_summary(), "cannot connect");
        assert_eq!(CommandOutput::ok().stderr_summary(), "");
    }

    #[test]
    fn fake_runner_consumes_scripted_responses_in_order() {
        let mut runner = FakeRunner::new(vec![
            ScriptedResponse::Output(CommandOutput::stdout_only("first")),
            ScriptedResponse::Error(ErrorCode::BackendUnavailable, "missing".to_string()),
        ]);
        let log = runner.log();
        let first = runner
            .run("docker", &["version".to_string()])
            .expect("first response");
        assert_eq!(first.stdout, "first");
        let second = runner.run("docker", &[]).expect_err("scripted error");
        assert_eq!(second.code(), ErrorCode::BackendUnavailable);
        let calls = log.borrow();
        assert_eq!(calls.len(), 2);
        assert_eq!(calls[0].0, "docker");
        assert_eq!(calls[0].1, vec!["version".to_string()]);
    }
}
