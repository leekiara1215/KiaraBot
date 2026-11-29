//! KiaraBot desktop shell — W4-01 L0 PoC (macOS arm64).
//!
//! Minimal Tauri 2 shell that loads the running same-origin desktop gateway
//! (`https://localhost:8443` by default, `--gateway-url` overrides). It exists to
//! prove the shell can host the real business page and run a real
//! login → REST → WSS self-test from inside the WebView.
//!
//! Security boundaries for this PoC:
//! - The only Tauri IPC command is `report_selftest`, which validates the report
//!   shape, writes `data/desktop/run/l0-selftest.json` (0600) and exits. There is
//!   no shell, no arbitrary file read/write and no arbitrary process command.
//! - The administrator password is read from its 0600 file into memory and only
//!   injected into the WebView's JavaScript; it is never logged, never passed in
//!   argv and never written into the result document.
//! - TLS verification is never disabled. If the instance CA is not trusted by
//!   the system/WebView, the page fails to load and the report says so.
//!
//! Usage:
//!   kiarabot-desktop                          open the shell window (normal mode)
//!   kiarabot-desktop --self-test              load the gateway, run the real
//!                                             login/REST/WSS self-test, write the
//!                                             result JSON and exit 0/1
//!   --gateway-url <URL>                       gateway origin override
//!   --username <NAME>                         self-test login name (default administrator)
//!   --password-file <PATH>                    override the admin password file
//!   --record-file <PATH>                      override the result JSON path
//!   --timeout-secs <N>                        self-test timeout (default 60)

use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindowBuilder};

const DEFAULT_GATEWAY_URL: &str = "https://localhost:8443";
const DEFAULT_USERNAME: &str = "administrator";
const DEFAULT_TIMEOUT_SECS: u64 = 60;

/// Runtime configuration resolved from argv + repository layout.
struct ShellConfig {
    gateway_url: String,
    username: String,
    password_file: PathBuf,
    record_file: PathBuf,
    self_test: bool,
    timeout: Duration,
}

/// State shared with the `report_selftest` command and the timeout guard.
struct ShellState {
    gateway_url: String,
    record_file: PathBuf,
    started_at: String,
    completed: AtomicBool,
    webview_loaded: AtomicBool,
}

pub fn main() {
    let config = match parse_args(std::env::args().skip(1)) {
        Ok(config) => config,
        Err(message) => {
            eprintln!("kiarabot-desktop: {message}");
            eprintln!(
                "usage: kiarabot-desktop [--self-test] [--gateway-url <URL>] [--username <NAME>] \
                 [--password-file <PATH>] [--record-file <PATH>] [--timeout-secs <N>]"
            );
            std::process::exit(2);
        }
    };
    run(config);
}

fn run(config: ShellConfig) {
    let self_test = config.self_test;
    let timeout = config.timeout;
    let gateway_url = config.gateway_url.clone();
    let gateway_parsed: url::Url = match gateway_url.parse() {
        Ok(url) => url,
        Err(error) => {
            let message = format!("invalid --gateway-url: {error}");
            let report = preflight_failure_report(&gateway_url, &iso8601_now(), &message);
            finish_with_report(&config.record_file, &report, 2);
            return;
        }
    };
    let started_at = iso8601_now();

    // The password only ever lives in this local variable and in the injected
    // script string; the script is not logged and the report cannot carry it.
    let script = if self_test {
        match read_password(&config.password_file) {
            Ok(password) => Some(build_self_test_script(&config.username, &password)),
            Err(message) => {
                let report = preflight_failure_report(&gateway_url, &started_at, &message);
                finish_with_report(&config.record_file, &report, 1);
                return;
            }
        }
    } else {
        None
    };

    let record_file = config.record_file.clone();
    let state = ShellState {
        gateway_url: gateway_url.clone(),
        record_file,
        started_at,
        completed: AtomicBool::new(false),
        webview_loaded: AtomicBool::new(false),
    };

    tauri::Builder::default()
        .manage(state)
        .invoke_handler(tauri::generate_handler![report_selftest])
        .setup(move |app| {
            let mut builder = WebviewWindowBuilder::new(
                app,
                "l0-test",
                WebviewUrl::External(gateway_parsed.clone()),
            )
            .title("KiaraBot Desktop — L0 PoC")
            .inner_size(1280.0, 860.0)
            .min_inner_size(960.0, 640.0);
            if let Some(script) = script.clone() {
                let handle = app.handle().clone();
                builder = builder.on_page_load(move |webview, payload| {
                    if payload.event() != PageLoadEvent::Finished {
                        return;
                    }
                    let state = handle.state::<ShellState>();
                    state.webview_loaded.store(true, Ordering::SeqCst);
                    println!("[selftest] gateway page loaded: {}", payload.url());
                    if let Err(error) = webview.eval(script.clone()) {
                        eprintln!("[selftest] cannot inject the self-test script: {error}");
                    }
                });
            }
            builder.build()?;

            if self_test {
                let handle = app.handle().clone();
                std::thread::spawn(move || timeout_guard(handle, timeout));
            }
            Ok(())
        })
        .run(crate::application_context())
        .expect("desktop shell event loop failed");
    // `run` only returns when the app exits; the exit code is set by
    // `AppHandle::exit` from the report command or the timeout guard.
}

/// Report command invoked from the injected self-test script.
///
/// Rejects non-object payloads and unknown outcomes; never logs report contents
/// beyond the non-secret summary. The report is written as mode 0600 and the
/// process exits 0 for `passed`, 1 otherwise.
#[tauri::command]
fn report_selftest(
    app: AppHandle,
    state: State<'_, ShellState>,
    payload: Value,
) -> Result<(), String> {
    let outcome = payload
        .get("outcome")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if !matches!(outcome, "passed" | "failed" | "blocked") {
        return Err("selftest report has a missing or invalid outcome".to_string());
    }
    persist_report(&state.record_file, &payload)
        .map_err(|error| format!("cannot persist the selftest report: {error}"))?;
    state.completed.store(true, Ordering::SeqCst);
    print_summary(&payload);
    let exit_code = if outcome == "passed" { 0 } else { 1 };
    app.exit(exit_code);
    Ok(())
}

fn timeout_guard(app: AppHandle, timeout: Duration) {
    std::thread::sleep(timeout);
    let state = app.state::<ShellState>();
    if state.completed.load(Ordering::SeqCst) {
        return;
    }
    let loaded = state.webview_loaded.load(Ordering::SeqCst);
    let message = if loaded {
        "the self-test script did not report within the timeout; check the injected script and the Tauri IPC channel"
    } else {
        "the WebView did not finish loading the gateway page; check the instance CA trust, TLS certificate and gateway availability"
    };
    let report = json!({
        "schema_version": 1,
        "outcome": "failed",
        "gateway_url": state.gateway_url,
        "webview_loaded": loaded,
        "login": { "ok": false, "status": 0 },
        "me": { "ok": false, "status": 0 },
        "list_read": { "ok": false, "status": 0 },
        "websocket": {
            "channel": "health",
            "status": "not_attempted",
            "session_ready": false
        },
        "errors": [message],
        "started_at": state.started_at,
        "elapsed_ms": timeout.as_millis() as u64,
        "finished_at": iso8601_now(),
    });
    if let Err(error) = persist_report(&state.record_file, &report) {
        eprintln!(
            "[selftest] cannot persist timeout report to {}: {error}",
            state.record_file.display()
        );
    }
    print_summary(&report);
    state.completed.store(true, Ordering::SeqCst);
    app.exit(1);
}

fn preflight_failure_report(gateway_url: &str, started_at: &str, message: &str) -> Value {
    json!({
        "schema_version": 1,
        "outcome": "blocked",
        "gateway_url": gateway_url,
        "webview_loaded": false,
        "login": { "ok": false, "status": 0 },
        "me": { "ok": false, "status": 0 },
        "list_read": { "ok": false, "status": 0 },
        "websocket": {
            "channel": "health",
            "status": "not_attempted",
            "session_ready": false
        },
        "errors": [message],
        "started_at": started_at,
        "elapsed_ms": 0,
        "finished_at": iso8601_now(),
    })
}

fn finish_with_report(record_file: &Path, report: &Value, exit_code: i32) {
    if let Err(error) = persist_report(record_file, report) {
        eprintln!("kiarabot-desktop: cannot persist the selftest report: {error}");
    }
    print_summary(report);
    std::process::exit(exit_code);
}

fn read_password(path: &Path) -> Result<String, String> {
    let contents = std::fs::read_to_string(path).map_err(|error| {
        format!(
            "cannot read the administrator password file {}: {error}",
            path.display()
        )
    })?;
    let password = contents.trim_end_matches(['\r', '\n']).to_string();
    if password.trim().is_empty() {
        return Err(format!(
            "the administrator password file {} is empty",
            path.display()
        ));
    }
    Ok(password)
}

fn parse_args(arguments: impl Iterator<Item = String>) -> Result<ShellConfig, String> {
    let arguments: Vec<String> = arguments.collect();
    let current_dir = std::env::current_dir().map_err(|error| error.to_string())?;
    let repository_root = find_repository_root(&current_dir);
    let mut gateway_url = DEFAULT_GATEWAY_URL.to_string();
    let mut username = DEFAULT_USERNAME.to_string();
    let mut password_file = repository_root.join("data/desktop/secrets/admin-password");
    let mut record_file = repository_root.join("data/desktop/run/l0-selftest.json");
    let mut timeout_secs = DEFAULT_TIMEOUT_SECS;
    let mut self_test = false;
    let mut index = 0;
    while index < arguments.len() {
        let argument = arguments[index].as_str();
        match argument {
            "--self-test" => {
                self_test = true;
                index += 1;
            }
            "--gateway-url" => {
                gateway_url = take_value(&arguments, &mut index, "--gateway-url")?;
            }
            "--username" => {
                username = take_value(&arguments, &mut index, "--username")?;
            }
            "--password-file" => {
                password_file =
                    PathBuf::from(take_value(&arguments, &mut index, "--password-file")?);
            }
            "--record-file" => {
                record_file = PathBuf::from(take_value(&arguments, &mut index, "--record-file")?);
            }
            "--timeout-secs" => {
                let parsed = take_value(&arguments, &mut index, "--timeout-secs")?;
                timeout_secs = parsed.parse::<u64>().map_err(|_| {
                    format!("--timeout-secs expects a positive integer, got {parsed}")
                })?;
                if timeout_secs == 0 {
                    return Err("--timeout-secs must be greater than zero".to_string());
                }
            }
            other => return Err(format!("unknown argument `{other}`")),
        }
    }
    Ok(ShellConfig {
        gateway_url,
        username,
        password_file,
        record_file,
        self_test,
        timeout: Duration::from_secs(timeout_secs),
    })
}

fn take_value(arguments: &[String], index: &mut usize, name: &str) -> Result<String, String> {
    *index += 1;
    let value = arguments
        .get(*index)
        .cloned()
        .ok_or_else(|| format!("{name} requires a value"))?;
    *index += 1;
    Ok(value)
}

fn find_repository_root(start: &Path) -> PathBuf {
    start
        .ancestors()
        .take(8)
        .find(|directory| directory.join("scripts/desktop/gateway.py").is_file())
        .map_or_else(|| start.to_path_buf(), Path::to_path_buf)
}

fn persist_report(path: &Path, report: &Value) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let encoded = serde_json::to_vec_pretty(report)
        .map_err(|error| std::io::Error::new(std::io::ErrorKind::InvalidData, error))?;
    let temporary = path.with_extension(format!("tmp-{}", std::process::id()));
    let write_result = (|| -> std::io::Result<()> {
        let mut options = std::fs::OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options.open(&temporary)?;
        file.write_all(&encoded)?;
        file.sync_all()?;
        std::fs::rename(&temporary, path)?;
        Ok(())
    })();
    if write_result.is_err() {
        let _ = std::fs::remove_file(&temporary);
    }
    write_result
}

/// Prints a non-secret one-line summary; tokens, passwords and session ids are
/// never part of the report by construction and are not printed here.
fn print_summary(report: &Value) {
    let outcome = report
        .get("outcome")
        .and_then(Value::as_str)
        .unwrap_or("unknown");
    let loaded = report
        .get("webview_loaded")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let login_status = report
        .pointer("/login/status")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    let me_status = report
        .pointer("/me/status")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    let list_status = report
        .pointer("/list_read/status")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    let channel = report
        .pointer("/websocket/channel")
        .and_then(Value::as_str)
        .unwrap_or("?");
    let websocket_status = report
        .pointer("/websocket/status")
        .and_then(Value::as_str)
        .unwrap_or("?");
    let session_ready = report
        .pointer("/websocket/session_ready")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let error_count = report
        .get("errors")
        .and_then(Value::as_array)
        .map_or(0, Vec::len);
    println!(
        "[selftest] outcome={outcome} webview_loaded={loaded} login={login_status} me={me_status} \
         list_read={list_status} websocket={channel}:{websocket_status} \
         session_ready={session_ready} errors={error_count}"
    );
}

fn iso8601_now() -> String {
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |duration| duration.as_secs());
    iso8601_from_epoch_seconds(seconds)
}

fn iso8601_from_epoch_seconds(epoch_seconds: u64) -> String {
    let days = i64::from((epoch_seconds / 86_400) as u32);
    let seconds_of_day = epoch_seconds % 86_400;
    let (year, month, day) = civil_from_days(days);
    let hour = seconds_of_day / 3_600;
    let minute = (seconds_of_day % 3_600) / 60;
    let second = seconds_of_day % 60;
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z")
}

/// Civil date from days since the Unix epoch (Howard Hinnant's algorithm).
fn civil_from_days(days_since_epoch: i64) -> (i64, u32, u32) {
    let z = days_since_epoch + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let day_of_era = z - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_prime = (5 * day_of_year + 2) / 153;
    let day = (day_of_year - (153 * month_prime + 2) / 5 + 1) as u32;
    let month = if month_prime < 10 {
        month_prime + 3
    } else {
        month_prime - 9
    } as u32;
    (if month <= 2 { year + 1 } else { year }, month, day)
}

/// Builds the self-test JavaScript that runs inside the loaded gateway page.
///
/// The password is embedded as a JSON string literal (properly escaped) in a
/// script that is never logged; the report object contains no token, password or
/// session id. The health channel hello frame follows the frozen target
/// contract (`RESOURCE_CATALOG/control` scope, SESSION_READY reply).
fn build_self_test_script(username: &str, password: &str) -> String {
    let username = serde_json::to_string(username).unwrap_or_else(|_| "\"\"".to_string());
    let password = serde_json::to_string(password).unwrap_or_else(|_| "\"\"".to_string());
    SELF_TEST_SCRIPT
        .replace("__KIARABOT_USERNAME__", &username)
        .replace("__KIARABOT_PASSWORD__", &password)
}

const SELF_TEST_SCRIPT: &str = r#"
(async () => {
  const USERNAME = __KIARABOT_USERNAME__;
  let PASSWORD = __KIARABOT_PASSWORD__;
  const report = {
    schema_version: 1,
    outcome: "failed",
    gateway_url: location.origin,
    webview_loaded: true,
    login: { ok: false, status: 0 },
    me: { ok: false, status: 0 },
    list_read: { ok: false, status: 0 },
    websocket: { channel: "health", status: "not_attempted", session_ready: false, fallback: null },
    errors: [],
    started_at: new Date().toISOString(),
  };
  const errors = report.errors;
  const t0 = performance.now();
  const readJson = async (response) => { try { return await response.json(); } catch (error) { return {}; } };
  const invoke = () => {
    const core = window.__TAURI__ && window.__TAURI__.core;
    if (!core || typeof core.invoke !== "function") {
      return Promise.reject(new Error("tauri_ipc_unavailable"));
    }
    return core.invoke("report_selftest", { payload: report });
  };
  const finish = async () => {
    report.elapsed_ms = Math.round(performance.now() - t0);
    report.finished_at = new Date().toISOString();
    report.outcome = (report.login.ok && report.me.ok && report.list_read.ok
      && report.websocket.session_ready) ? "passed" : "failed";
    PASSWORD = "";
    try {
      await invoke();
    } catch (error) {
      document.title = "SELFTEST_IPC_FAILED";
    }
  };
  const describe = (error) => String(error && error.message ? error.message : error).slice(0, 200);

  let token = "";
  try {
    const loginResponse = await fetch("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ username: USERNAME, password: PASSWORD }),
    });
    report.login.status = loginResponse.status;
    const loginBody = await readJson(loginResponse);
    token = typeof loginBody.access_token === "string" ? loginBody.access_token : "";
    report.login.ok = loginResponse.ok && token.length > 0;
    if (!report.login.ok) {
      errors.push("login failed with HTTP " + loginResponse.status
        + (loginBody.code ? " code " + loginBody.code : ""));
    }
  } catch (error) {
    errors.push("login request failed: " + describe(error));
  }

  if (token) {
    try {
      const meResponse = await fetch("/api/v1/auth/me", { headers: { Authorization: "Bearer " + token } });
      report.me.status = meResponse.status;
      const meBody = await readJson(meResponse);
      report.me.ok = meResponse.ok;
      if (!report.me.ok) {
        errors.push("me failed with HTTP " + meResponse.status + (meBody.code ? " code " + meBody.code : ""));
      }
    } catch (error) {
      errors.push("me request failed: " + describe(error));
    }
    try {
      const listResponse = await fetch("/api/v1/health", { headers: { Authorization: "Bearer " + token } });
      report.list_read.status = listResponse.status;
      const listBody = await readJson(listResponse);
      report.list_read.ok = listResponse.ok && Array.isArray(listBody.components);
      if (report.list_read.ok) {
        report.list_read.items = listBody.components.length;
      } else {
        errors.push("authorized list read failed with HTTP " + listResponse.status
          + (listBody.code ? " code " + listBody.code : ""));
      }
    } catch (error) {
      errors.push("authorized list read failed: " + describe(error));
    }

    const attempt = (channel, path, resource) => new Promise((resolve) => {
      const result = { channel: channel, status: "error", session_ready: false };
      let settled = false;
      let socket;
      const settle = (extra) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        Object.assign(result, extra || {});
        try { if (socket) socket.close(); } catch (error) {}
        resolve(result);
      };
      const timer = setTimeout(() => settle({ status: "timeout", error: "no SESSION_READY within 8000ms" }), 8000);
      try {
        socket = new WebSocket("wss://" + location.host + path);
      } catch (error) {
        settle({ status: "connect_failed", error: describe(error) });
        return;
      }
      socket.onopen = () => {
        try {
          socket.send(JSON.stringify({
            type: "hello",
            access_token: token,
            last_sequence: 0,
            scope: { resources: [{ kind: resource.kind, id: resource.id }] },
          }));
        } catch (error) {
          settle({ status: "send_failed", error: describe(error) });
        }
      };
      socket.onmessage = (event) => {
        let frame;
        try {
          frame = JSON.parse(event.data);
        } catch (error) {
          settle({ status: "invalid_frame", error: "first frame is not JSON" });
          return;
        }
        if (frame && frame.type === "SESSION_READY") {
          settle({ status: "ready", session_ready: true, error: null });
        } else {
          settle({ status: "unexpected_frame", error: "first frame type " + String(frame && frame.type ? frame.type : "missing") });
        }
      };
      socket.onerror = () => {
        if (!settled) result.status = "error";
      };
      socket.onclose = (event) => {
        if (!settled) {
          settle({ status: "closed", close_code: event.code, error: event.reason ? String(event.reason).slice(0, 200) : null });
        }
      };
    });

    report.websocket = await attempt("health", "/ws/health", { kind: "RESOURCE_CATALOG", id: "control" });
    if (!report.websocket.session_ready) {
      errors.push("health channel did not reach SESSION_READY: status " + report.websocket.status
        + (typeof report.websocket.close_code === "number" ? " close " + report.websocket.close_code : ""));
      const control = await attempt("control", "/ws/control?owner_service=control",
        { kind: "RESOURCE_ACCOUNT", id: "control" });
      report.websocket.fallback = control;
      errors.push("control channel did not reach SESSION_READY: status " + control.status
        + (typeof control.close_code === "number" ? " close " + control.close_code : "")
        + (control.error ? " error " + control.error : ""));
    }
  } else {
    errors.push("skipped me/authorized-read/websocket because login produced no access token");
  }

  await finish();
})();
"#;

#[cfg(test)]
mod tests {
    use super::{find_repository_root, iso8601_from_epoch_seconds, parse_args, read_password};

    #[test]
    fn iso8601_formats_known_epochs() {
        assert_eq!(iso8601_from_epoch_seconds(0), "1970-01-01T00:00:00Z");
        assert_eq!(
            iso8601_from_epoch_seconds(1_700_000_000),
            "2023-11-14T22:13:20Z"
        );
    }

    #[test]
    fn parse_args_defaults_to_self_test_and_repository_layout() {
        let arguments = ["--self-test", "--timeout-secs", "30"]
            .iter()
            .map(|value| (*value).to_string());
        let config = parse_args(arguments).expect("arguments should parse");
        assert!(config.self_test);
        assert_eq!(config.gateway_url, "https://localhost:8443");
        assert_eq!(config.username, "administrator");
        assert_eq!(config.timeout.as_secs(), 30);
        assert!(config
            .password_file
            .ends_with("data/desktop/secrets/admin-password"));
        assert!(config
            .record_file
            .ends_with("data/desktop/run/l0-selftest.json"));
    }

    #[test]
    fn parse_args_rejects_unknown_and_missing_values() {
        for arguments in [
            vec!["--bogus".to_string()],
            vec!["--gateway-url".to_string()],
            vec!["--timeout-secs".to_string(), "zero".to_string()],
            vec!["--timeout-secs".to_string(), "0".to_string()],
        ] {
            assert!(parse_args(arguments.into_iter()).is_err());
        }
    }

    #[test]
    fn read_password_trims_only_trailing_newlines() {
        let directory =
            std::env::temp_dir().join(format!("kiarabot-desktop-test-{}", std::process::id()));
        std::fs::create_dir_all(&directory).expect("temp dir");
        let path = directory.join("admin-password");
        std::fs::write(&path, b"secret-value\n\n").expect("password file");
        assert_eq!(read_password(&path).expect("password"), "secret-value");
        std::fs::write(&path, b"   \n").expect("password file");
        assert!(read_password(&path).is_err());
        let _ = std::fs::remove_file(&path);
        let _ = std::fs::remove_dir(&directory);
    }

    #[test]
    fn finds_repository_root_when_cwd_is_inside_the_repository() {
        let current = std::env::current_dir().expect("cwd");
        let root = find_repository_root(&current);
        // Unit tests run from the crate directory or the repository root; the
        // marker exists somewhere above in both cases.
        assert!(root.join("scripts/desktop/gateway.py").is_file() || root == current);
    }
}
