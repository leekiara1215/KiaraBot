//! Local desktop management surface. Business pages never receive native IPC.

mod backend;
mod poc;

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use backend::{failure, run_product, Backend, Options};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, State, WebviewUrl, WebviewWindowBuilder};

struct DesktopState {
    backend: Backend,
    operation: Mutex<Option<String>>,
    shutting_down: AtomicBool,
    self_test_record: Option<PathBuf>,
    self_test_completed: AtomicBool,
    _instance_lock: std::fs::File,
}

fn main() {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    if arguments.iter().any(|argument| argument == "--self-test") {
        poc::main();
        return;
    }
    if arguments.iter().any(|argument| argument == "--help") {
        println!("KiaraBot Beta\n  --resource-root PATH  bundled runtime root\n  --data-dir PATH       private instance directory\n  --python PATH         development interpreter override\n  --shell-self-test     test the real local WebView and IPC\n  --record-file PATH    self-test report location\n  --self-test           historical gateway login/REST/WSS test");
        return;
    }
    let options = Options::parse(arguments).unwrap_or_else(|error| {
        eprintln!("KiaraBot: {error}");
        std::process::exit(2);
    });
    let self_test = options.self_test;
    let record_file = options.record_file.clone();
    let builder = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            product_action,
            shell_info,
            choose_file,
            open_destination,
            report_shell_test
        ])
        .setup(move |app| {
            let resources = if options.resource_root.is_some() {
                PathBuf::new()
            } else {
                app.path().resource_dir().unwrap_or_else(|_| {
                    std::env::current_exe()
                        .ok()
                        .and_then(|path| {
                            path.parent().and_then(Path::parent).map(Path::to_path_buf)
                        })
                        .unwrap_or_default()
                        .join("Resources")
                })
            };
            let backend = Backend::resolve(&options, resources)?;
            let lock = match backend::instance_lock(&backend.data_dir) {
                Ok(lock) => lock,
                Err(error) => {
                    eprintln!("KiaraBot: {error}");
                    if self_test {
                        let _ = backend::write_report(&record_file, &json!({"outcome":"failed", "code":"instance_lock_failed"}));
                    } else {
                        backend::startup_error_dialog();
                    }
                    app.handle().exit(1);
                    return Ok(());
                }
            };
            app.manage(Arc::new(DesktopState {
                backend,
                operation: Mutex::new(None),
                shutting_down: AtomicBool::new(false),
                self_test_record: self_test.then_some(record_file),
                self_test_completed: AtomicBool::new(false),
                _instance_lock: lock,
            }));
            let mut window =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("KiaraBot")
                    .inner_size(1220.0, 820.0)
                    .min_inner_size(980.0, 680.0)
                    .on_navigation(|url| {
                        matches!(url.scheme(), "tauri" | "asset")
                            || (url.scheme() == "http" && url.host_str() == Some("tauri.localhost"))
                    });
            if self_test {
                window = window.initialization_script("window.__KIARABOT_SHELL_TEST__ = true; window.addEventListener('error', (e) => { document.title = 'UI error: ' + e.message; }); window.addEventListener('securitypolicyviolation', (e) => { document.title = 'CSP error: ' + e.violatedDirective + ' ' + e.blockedURI; });").on_document_title_changed(|_, title| { eprintln!("[shell-test] {title}"); });
            }
            let window = window.build()?;
            let handle = app.handle().clone();
            window.on_window_event(move |event| {
                if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    request_shutdown(handle.clone());
                }
            });
            if self_test {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_secs(90));
                    let state = handle.state::<Arc<DesktopState>>();
                    if let Some(path) = &state.self_test_record {
                        if !state.self_test_completed.load(Ordering::SeqCst) {
                            let _ = backend::write_report(
                                path,
                                &json!({"outcome":"failed", "code":"shell_selftest_timeout"}),
                            );
                            handle.exit(1);
                        }
                    }
                });
            }
            Ok(())
        });
    match builder.build(application_context()) {
        Ok(app) => app.run(|handle, event| {
            if let tauri::RunEvent::ExitRequested { api, code, .. } = event {
                if code.is_none() {
                    api.prevent_exit();
                    request_shutdown(handle.clone());
                }
            }
        }),
        Err(error) => {
            eprintln!("KiaraBot: {error}");
            backend::startup_error_dialog();
            std::process::exit(1);
        }
    }
}

#[tauri::command]
async fn product_action(
    state: State<'_, Arc<DesktopState>>,
    action: String,
    payload: Value,
) -> Result<Value, String> {
    if !backend::action_allowed(&action) {
        return Ok(failure(
            "action_not_allowed",
            "此操作不在桌面应用的权限范围内。",
        ));
    }
    if !payload.is_object() || payload.to_string().len() > 65_536 {
        return Ok(failure(
            "request_invalid",
            "请求必须是小于 64 KiB 的 JSON 对象。",
        ));
    }
    if state.shutting_down.load(Ordering::SeqCst) {
        return Ok(failure(
            "shutdown_in_progress",
            "正在安全停止服务，请稍候。",
        ));
    }
    {
        let mut operation = state
            .operation
            .lock()
            .map_err(|_| "operation_lock_failed")?;
        if operation.is_some() {
            return Ok(failure(
                "operation_in_progress",
                "上一项操作尚未完成，请稍候。",
            ));
        }
        *operation = Some(action.clone());
    }
    let owned = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let result = run_product(&owned.backend, &action, &payload);
        if let Ok(mut operation) = owned.operation.lock() {
            *operation = None;
        }
        result
    })
    .await
    .map_err(|_| "backend_worker_failed".to_string())
}

#[tauri::command]
fn shell_info(state: State<'_, Arc<DesktopState>>) -> Value {
    let operation = state.operation.lock().ok().and_then(|value| value.clone());
    json!({
        "version": env!("CARGO_PKG_VERSION"),
        "platform": "macOS Apple Silicon",
        "data_dir": state.backend.data_dir,
        "resources_available": state.backend.resources_available(),
        "operation": operation,
        "shutting_down": state.shutting_down.load(Ordering::SeqCst),
    })
}

#[tauri::command]
async fn choose_file(kind: String) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || backend::choose_file(&kind))
        .await
        .map_err(|_| "file_dialog_failed".to_string())?
}

#[tauri::command]
async fn open_destination(
    state: State<'_, Arc<DesktopState>>,
    destination: String,
) -> Result<Value, String> {
    let owned = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        backend::open_destination(&owned.backend, &destination)
    })
    .await
    .map_err(|_| "open_failed".to_string())
}

#[tauri::command]
fn report_shell_test(
    app: AppHandle,
    state: State<'_, Arc<DesktopState>>,
    payload: Value,
) -> Result<(), String> {
    let path = state
        .self_test_record
        .as_ref()
        .ok_or("selftest_not_enabled")?;
    let allowed = [
        "outcome",
        "page_loaded",
        "ipc_ready",
        "status_received",
        "invalid_action_rejected",
        "errors",
    ];
    let object = payload.as_object().ok_or("selftest_report_invalid")?;
    if object.keys().any(|key| !allowed.contains(&key.as_str()))
        || payload.to_string().len() > 4096
        || !matches!(payload["outcome"].as_str(), Some("passed" | "failed"))
    {
        return Err("selftest_report_invalid".into());
    }
    backend::write_report(path, &payload).map_err(|_| "selftest_write_failed".to_string())?;
    state.self_test_completed.store(true, Ordering::SeqCst);
    app.exit(if payload["outcome"] == "passed" { 0 } else { 1 });
    Ok(())
}

fn request_shutdown(app: AppHandle) {
    let state = Arc::clone(&app.state::<Arc<DesktopState>>());
    if state.shutting_down.swap(true, Ordering::SeqCst) {
        return;
    }
    let pending = state.operation.lock().is_ok_and(|value| value.is_some());
    let _ = app.emit(
        "shutdown-progress",
        if pending {
            "正在等待当前操作完成，随后安全停止服务。下载期间请保持应用开启…"
        } else {
            "正在停止 KiaraBot 的自有服务…"
        },
    );
    std::thread::spawn(move || {
        let started = Instant::now();
        while state.operation.lock().map_or(true, |value| value.is_some()) {
            if started.elapsed() > Duration::from_secs(1800) {
                state.shutting_down.store(false, Ordering::SeqCst);
                let _ = app.emit("shutdown-error", "当前操作仍在运行，请等它结束后再退出。");
                return;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        let _ = app.emit("shutdown-progress", "正在停止 KiaraBot 的自有服务…");
        if !state.backend.data_dir.join("desktop-owner.json").is_file() {
            app.exit(0);
            return;
        }
        let result = run_product(&state.backend, "stop", &json!({}));
        if result["ok"] == true {
            app.exit(0);
        } else {
            state.shutting_down.store(false, Ordering::SeqCst);
            let message = format!(
                "服务未能全部停止（{}）。请在诊断页检查后重试退出。",
                result["code"].as_str().unwrap_or("stop_failed")
            );
            let _ = app.emit("shutdown-error", message);
        }
    });
}

fn application_context() -> tauri::Context<tauri::Wry> {
    tauri::generate_context!()
}
