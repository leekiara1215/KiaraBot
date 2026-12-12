//! Restricted local process boundary. No shell evaluation, free-form command,
//! database access or remote URL can be supplied by the WebView.

use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

const MAX_OUTPUT: u64 = 4 * 1024 * 1024;
const ACTIONS: &[&str] = &[
    "status",
    "install",
    "start",
    "stop",
    "doctor",
    "diagnostics",
    "backup",
    "restore",
    "admin-password",
    "trust-ca",
    "plugin-list",
    "plugin-import",
    "plugin-enable",
    "plugin-disable",
    "plugin-uninstall",
    "plugin-config",
    "model-config",
    "model-status",
    "model-catalog",
    "model-switch",
    "qq-detect",
    "qq-install",
    "qq-start",
    "qq-stop",
    "qq-status",
    "qq-connect",
    "qq-login-view",
    "qq-logout",
    "qq-save-adapter",
    "qq-start-adapter",
    "qq-stop-adapter",
    "message-list",
    "persona-list",
    "persona-import",
    "persona-save",
    "persona-select",
];

pub struct Options {
    pub resource_root: Option<PathBuf>,
    pub python: Option<PathBuf>,
    pub data_dir: PathBuf,
    pub self_test: bool,
    pub record_file: PathBuf,
}

impl Options {
    pub fn parse(arguments: Vec<String>) -> Result<Self, String> {
        let home = std::env::var_os("HOME").ok_or("HOME is unavailable")?;
        let default_data = PathBuf::from(home).join("Library/Application Support/KiaraBot Beta");
        let mut options = Self {
            resource_root: None,
            python: None,
            data_dir: default_data.clone(),
            self_test: false,
            record_file: default_data.with_file_name("KiaraBot Beta-shell-selftest.json"),
        };
        let mut arguments = arguments.into_iter();
        while let Some(argument) = arguments.next() {
            if argument == "--shell-self-test" {
                options.self_test = true;
                continue;
            }
            if !matches!(
                argument.as_str(),
                "--resource-root" | "--data-dir" | "--python" | "--record-file"
            ) {
                return Err(format!("unknown option: {argument}"));
            }
            let path = PathBuf::from(
                arguments
                    .next()
                    .ok_or_else(|| format!("{argument} requires a path"))?,
            );
            if !path.is_absolute() {
                return Err(format!("{argument} requires an absolute path"));
            }
            match argument.as_str() {
                "--resource-root" => options.resource_root = Some(path),
                "--data-dir" => options.data_dir = path,
                "--python" => options.python = Some(path),
                "--record-file" => options.record_file = path,
                _ => unreachable!(),
            }
        }
        Ok(options)
    }
}

#[derive(Clone)]
pub struct Backend {
    pub resource_root: PathBuf,
    pub python: PathBuf,
    pub data_dir: PathBuf,
}

impl Backend {
    pub fn resolve(options: &Options, resources: PathBuf) -> std::io::Result<Self> {
        let root = options
            .resource_root
            .clone()
            .unwrap_or_else(|| resources.join("runtime"));
        let python = options
            .python
            .clone()
            .unwrap_or_else(|| root.join("python/bin/python3"));
        Ok(Self {
            resource_root: root,
            python,
            data_dir: options.data_dir.clone(),
        })
    }

    pub fn resources_available(&self) -> bool {
        self.python.is_file()
            && self
                .resource_root
                .join("scripts/desktop/product.py")
                .is_file()
    }
}

pub fn action_allowed(action: &str) -> bool {
    ACTIONS.contains(&action)
}

pub fn failure(code: &str, message: &str) -> Value {
    json!({"ok":false,"code":code,"message":message,"data":{}})
}

pub fn run_product(backend: &Backend, action: &str, payload: &Value) -> Value {
    if !action_allowed(action) {
        return failure("action_not_allowed", "操作未获授权。");
    }
    if !backend.resources_available() {
        return failure(
            "resources_missing",
            "应用运行资源不完整，请重新安装完整的 KiaraBot 安装包。",
        );
    }
    let encoded = match serde_json::to_vec(payload) {
        Ok(value) if payload.is_object() && value.len() <= 65_536 => value,
        _ => return failure("request_invalid", "请求格式或大小不正确。"),
    };
    let mut command = Command::new(&backend.python);
    command
        .arg(backend.resource_root.join("scripts/desktop/product.py"))
        .arg(action)
        .arg("--data-dir")
        .arg(&backend.data_dir)
        .current_dir(&backend.resource_root)
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONNOUSERSITE", "1")
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        // Product returns structured, redacted errors on stdout. Do not expose
        // a dependency traceback or inherited subprocess stderr to the UI.
        .stderr(Stdio::null());
    let mut child = match command.spawn() {
        Ok(child) => child,
        Err(_) => {
            return failure(
                "backend_spawn_failed",
                "无法启动内置运行环境，请重新安装并运行环境检查。",
            )
        }
    };
    if child
        .stdin
        .take()
        .and_then(|mut input| input.write_all(&encoded).ok())
        .is_none()
    {
        let _ = child.kill();
        let _ = child.wait();
        return failure(
            "backend_input_failed",
            "无法向运行环境传递请求，操作结果尚未确认。",
        );
    }
    let output = child.stdout.take().expect("stdout is piped");
    let reader = std::thread::spawn(move || {
        let mut bytes = Vec::new();
        output
            .take(MAX_OUTPUT + 1)
            .read_to_end(&mut bytes)
            .map(|_| bytes)
    });
    let deadline = Duration::from_secs(match action {
        "qq-install" => 1800,
        "model-catalog" => 15,
        _ => 600,
    });
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break Some(status),
            Ok(None) if started.elapsed() < deadline => {
                std::thread::sleep(Duration::from_millis(100));
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
        }
    };
    let bytes = match reader.join() {
        Ok(Ok(bytes)) if bytes.len() as u64 <= MAX_OUTPUT => bytes,
        _ => {
            return failure(
                "backend_output_invalid",
                "运行环境返回内容过大或不可读取，请导出诊断。",
            )
        }
    };
    let Some(status) = status else {
        return failure(
            "backend_outcome_unknown",
            "操作超过时限，结果尚未确认。请先查看状态与诊断，不要重复提交。",
        );
    };
    match serde_json::from_slice::<Value>(&bytes) {
        Ok(value) if valid_response(&value) && (status.success() || value["ok"] == false) => value,
        _ => failure(
            "backend_output_invalid",
            "运行环境未返回有效结果，请运行诊断并保留错误码。",
        ),
    }
}

fn valid_response(value: &Value) -> bool {
    value.is_object()
        && value.get("ok").is_some_and(Value::is_boolean)
        && value.get("code").is_some_and(Value::is_string)
        && value.get("data").is_some_and(Value::is_object)
}

pub fn instance_lock(data_dir: &Path) -> std::io::Result<File> {
    let parent = data_dir
        .parent()
        .ok_or_else(|| std::io::Error::other("data directory has no parent"))?;
    std::fs::create_dir_all(parent)?;
    let name = data_dir
        .file_name()
        .ok_or_else(|| std::io::Error::other("invalid data directory"))?;
    let mut name = name.to_os_string();
    name.push(".desktop.lock");
    let path = parent.join(name);
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
        // Darwin O_NOFOLLOW. This product target is macOS only; refusing a
        // symlink here prevents a lock descriptor from touching another file.
        #[cfg(target_os = "macos")]
        options.custom_flags(0x0000_0100);
    }
    let file = options.open(path)?;
    file.try_lock().map_err(|_| {
        std::io::Error::other("KiaraBot is already running for this data directory")
    })?;
    Ok(file)
}

pub fn choose_file(kind: &str) -> Result<Option<String>, String> {
    let script = match kind {
        "plugin" => "POSIX path of (choose file with prompt \"选择 KiaraBot 插件 ZIP 包\")",
        "restore" => "POSIX path of (choose file with prompt \"选择 KiaraBot 备份文件\")",
        "persona" => "POSIX path of (choose file with prompt \"选择人设文件\")",
        _ => return Err("file_dialog_kind_invalid".into()),
    };
    let output = Command::new("/usr/bin/osascript")
        .args(["-e", script])
        .stdin(Stdio::null())
        .output()
        .map_err(|_| "file_dialog_failed")?;
    if !output.status.success() {
        return Ok(None);
    }
    let path = String::from_utf8(output.stdout).map_err(|_| "file_dialog_encoding")?;
    let path = path.trim_end_matches(['\r', '\n']);
    if path.is_empty() {
        Ok(None)
    } else {
        Ok(Some(path.to_owned()))
    }
}

fn safe_loopback_url(raw: &str, https_only: bool) -> Option<String> {
    let url = url::Url::parse(raw).ok()?;
    if !matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "[::1]"))
        || !url.username().is_empty()
        || url.password().is_some()
        || !(url.scheme() == "https" || (!https_only && url.scheme() == "http"))
    {
        return None;
    }
    Some(url.to_string())
}

pub fn open_destination(backend: &Backend, destination: &str) -> Value {
    let path_or_url = match destination {
        "billing-openai" => {
            "https://platform.openai.com/settings/organization/billing/overview".into()
        }
        "billing-gemini" => "https://aistudio.google.com/billing".into(),
        "billing-qwen" => "https://expenses.console.aliyun.com/".into(),
        "data" | "logs" | "backups" => {
            let path = if destination == "data" {
                backend.data_dir.clone()
            } else {
                backend.data_dir.join(destination)
            };
            if !path.is_dir() {
                return failure("directory_missing", "目录尚未创建，请先完成安装或备份。");
            }
            path.to_string_lossy().into_owned()
        }
        "panel" | "qq" => {
            let status = run_product(
                backend,
                if destination == "panel" {
                    "status"
                } else {
                    "qq-status"
                },
                &json!({}),
            );
            if status["ok"] != true {
                return status;
            }
            let raw = if destination == "panel" {
                status.pointer("/data/gateway_url").and_then(Value::as_str)
            } else {
                status.pointer("/data/webui_url").and_then(Value::as_str)
            };
            let Some(url) = raw.and_then(|raw| safe_loopback_url(raw, destination == "panel"))
            else {
                return failure(
                    "endpoint_unavailable",
                    "本机页面尚未就绪，请先启动对应服务。",
                );
            };
            url
        }
        _ => return failure("destination_not_allowed", "不允许打开此目标。"),
    };
    match Command::new("/usr/bin/open")
        .arg(&path_or_url)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
    {
        Ok(status) if status.success() => json!({"ok":true,"code":"opened","data":{}}),
        _ => failure(
            "open_failed",
            "无法打开页面或目录，请检查系统默认浏览器与文件访问权限。",
        ),
    }
}

pub fn startup_error_dialog() {
    let _ = Command::new("/usr/bin/osascript").args(["-e", "display dialog \"KiaraBot 未能打开。请检查应用是否已运行；若尚未运行，请从完整安装包重新安装。\" with title \"KiaraBot\" buttons {\"好\"} default button \"好\""]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status();
}

pub fn write_report(path: &Path, report: &Value) -> std::io::Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| std::io::Error::other("report has no parent"))?;
    std::fs::create_dir_all(parent)?;
    let temp = path.with_extension(format!("tmp-{}", std::process::id()));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&temp)?;
    file.write_all(&serde_json::to_vec_pretty(report)?)?;
    file.sync_all()?;
    std::fs::rename(temp, path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_commands_and_path_arguments_from_the_webview() {
        for action in [
            "sh",
            "../start",
            "install --retry-blocked",
            "stop; open /",
            "",
        ] {
            assert!(!action_allowed(action));
        }
        assert!(action_allowed("plugin-import"));
        assert!(action_allowed("trust-ca"));
        assert!(action_allowed("qq-logout"));
        assert!(action_allowed("message-list"));
    }

    #[test]
    fn only_local_http_urls_may_be_opened() {
        for url in [
            "https://example.com",
            "file:///tmp",
            "javascript:alert(1)",
            "https://localhost.example.com",
            "https://admin:pw@localhost:8443",
            "http://127.0.0.1:8443",
        ] {
            assert!(safe_loopback_url(url, true).is_none(), "{url}");
        }
        assert!(safe_loopback_url("https://localhost:8443/", true).is_some());
        assert!(safe_loopback_url("http://127.0.0.1:6099/", false).is_some());
    }

    #[test]
    fn requires_absolute_cli_paths_and_known_options() {
        for arguments in [
            vec!["--python", "python"],
            vec!["--data-dir"],
            vec!["--bogus"],
        ] {
            assert!(Options::parse(arguments.into_iter().map(str::to_string).collect()).is_err());
        }
        let options = Options::parse(vec![
            "--shell-self-test".into(),
            "--data-dir".into(),
            "/tmp/kiarabot".into(),
        ])
        .unwrap();
        assert!(options.self_test);
        assert_eq!(options.data_dir, Path::new("/tmp/kiarabot"));
    }

    #[test]
    fn malformed_backend_output_is_not_a_success() {
        for value in [
            json!({}),
            json!({"ok":true}),
            json!({"ok":"true","code":"ok","data":{}}),
            json!({"ok":true,"code":"ok","data":null}),
        ] {
            assert!(!valid_response(&value));
        }
        assert!(valid_response(&failure("no", "unavailable")));
    }

    #[test]
    fn same_instance_cannot_open_two_windows_and_lock_is_released() {
        let root = std::env::temp_dir().join(format!("kiarabot-shell-lock-{}", std::process::id()));
        let data = root.join("instance");
        let first = instance_lock(&data).unwrap();
        assert!(instance_lock(&data).is_err());
        drop(first);
        drop(instance_lock(&data).unwrap());
        std::fs::remove_file(root.join("instance.desktop.lock")).unwrap();
        std::fs::remove_dir(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn child_receives_json_on_stdin_and_nonzero_cannot_claim_success() {
        let root =
            std::env::temp_dir().join(format!("kiarabot-shell-child-{}", std::process::id()));
        std::fs::create_dir_all(root.join("scripts/desktop")).unwrap();
        let script = root.join("scripts/desktop/product.py");
        // /bin/sh is only a deterministic test double for the bundled Python
        // executable; production never executes a shell or payload as code.
        std::fs::write(
            &script,
            "IFS= read -r request || :\nif [ \"$1\" != status ] || [ \"$2\" != --data-dir ]; then exit 2; fi\nif [ \"$request\" != '{\"credential\":\"stdin-only\"}' ]; then exit 3; fi\nprintf '%s' '{\"ok\":true,\"code\":\"ok\",\"data\":{\"stdin_received\":true}}'\n",
        )
        .unwrap();
        let backend = Backend {
            resource_root: root.clone(),
            python: PathBuf::from("/bin/sh"),
            data_dir: root.join("state with spaces"),
        };
        let response = run_product(&backend, "status", &json!({"credential":"stdin-only"}));
        assert_eq!(response["ok"], true);
        assert_eq!(response["data"]["stdin_received"], true);
        std::fs::write(
            &script,
            "printf '%s' '{\"ok\":true,\"code\":\"ok\",\"data\":{}}'\nexit 1\n",
        )
        .unwrap();
        let response = run_product(&backend, "status", &json!({}));
        assert_eq!(response["ok"], false);
        assert_eq!(response["code"], "backend_output_invalid");
        std::fs::write(
            &script,
            "printf '%s' 'secret traceback must not reach the UI'\nexit 1\n",
        )
        .unwrap();
        let response = run_product(&backend, "status", &json!({}));
        assert_eq!(response["code"], "backend_output_invalid");
        assert!(!response.to_string().contains("secret traceback"));
        std::fs::remove_dir_all(root).unwrap();
    }
}
