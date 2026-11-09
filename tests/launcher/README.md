# L0 desktop shell PoC（W4-01，macOS arm64）

`launcher/desktop/` 是独立于 `launcher/` workspace 的 Tauri 2 工程（`Cargo.toml` 内含空
`[workspace]`，`Cargo.lock` 随工程提交）。它只用于 L0 门禁：证明桌面壳能加载**运行中的真实**
同源网关页面，并在 WebView 内完成真实登录、REST 读取和 WSS `SESSION_READY` 自检。

## 结论（2026-11-09，本机真实运行）

- 网关页面在 WKWebView 内通过系统信任的实例 CA 加载成功（TLS 校验未关闭）。
- 自检结果 `outcome=passed`：`login=200`、`me=200`、`list_read=200`（health 组件 4 个）、
  `websocket=health:ready session_ready=true`；耗时约 0.6s。
- 进程退出码 0；结果 `data/desktop/run/l0-selftest.json` 为 `0600`、原子写入、不含 token/密码。

真实结果（节选字段）：

```json
{
  "outcome": "passed",
  "gateway_url": "https://localhost:8443",
  "webview_loaded": true,
  "login": { "ok": true, "status": 200 },
  "me": { "ok": true, "status": 200 },
  "list_read": { "ok": true, "status": 200, "items": 4 },
  "websocket": { "channel": "health", "status": "ready", "session_ready": true, "error": null },
  "errors": [],
  "elapsed_ms": 605
}
```

## 运行

前置条件：本机目标栈 + 同源网关运行于 `https://localhost:8443`，实例 CA 已被系统信任
（`security verify-cert -c data/desktop/secrets/tls/gateway.pem` 成功），
`data/desktop/secrets/admin-password`（0600）存在。

```bash
# 工具链
export RUSTUP_HOME=$PWD/build/rust-home CARGO_HOME=$PWD/build/cargo-home
export PATH="$CARGO_HOME/bin:$PATH"
export CARGO_TARGET_DIR=$PWD/build/tauri-target

# 冒烟：启动壳、注入自检脚本、写结果、退出 0/1
cd launcher/desktop
cargo run -- --self-test

# 或使用封装脚本（含结果字段校验）
tests/launcher/run-l0-selftest.sh

# 普通模式：只打开壳窗口加载网关页面（不写结果）
cargo run
```

可选项：`--gateway-url <URL>`、`--username <NAME>`、`--password-file <PATH>`、
`--record-file <PATH>`、`--timeout-secs <N>`（默认 60）。默认路径从仓库根探测
（向上最多 8 层找 `scripts/desktop/gateway.py`）。

## 安全边界（PoC）

- 只暴露一个 Tauri IPC 命令 `report_selftest`（`permissions/l0-selftest.toml` 中的 app
  permission + `capabilities/l0-selftest.json` 的 `remote.urls`，仅 `https://localhost:8443`
  与 `https://127.0.0.1:8443` 可调用）；没有 shell、任意文件访问或任意进程命令。
- 管理员密码由 Rust 从 0600 文件读入内存后注入 WebView JS，仅用于一次 login 请求；
  不写日志、不进 argv、不进结果 JSON；结果文档由白名单字段构成。
- 不关闭/忽略 TLS 校验；证书不受信任时页面加载失败，超时报告会写 `webview_loaded=false`
  并给出证书/TLS 诊断。
- 自检只读：除结果文件外不修改数据目录，不重启任何服务。

## 版本

| 组件 | 版本 |
| --- | --- |
| Tauri | 2.12.5 |
| wry / tao | 0.57.1 / 0.37.2 |
| Rust | 1.99.1（`launcher/rust-toolchain.toml` 的 stable 通道） |
| macOS / WKWebView | macOS 26.6.2（WebKit 21624） |

## 已知限制 / 后续

- 只做最小单窗口；托盘、多窗口、受限 native IPC 骨架、安装向导均未实现（属后续 L0/L1 任务）。
- `--self-test` 的 WSS 主路径是 `/ws/health` + `RESOURCE_CATALOG/control` scope；`/ws/control`
  仅作为失败时的精确记录回退（target 聚合频道未实现时按契约返回 1011，已用独立 WS 探针确认），
  真实运行中 health 成功，故回退分支未被触发。
- `launcher/desktop/.cargo/config.toml` 是本机构建期镜像（crates.io sparse index 在本机
  约 59 KB/s，无法在时间盒内完成）；该文件仅本机保留并被 `.gitignore` 忽略，仓库默认回到
  crates.io；Cargo.lock 为 crates.io 锁定版本，不依赖镜像。
- 当前 DSH 沙箱下 WKWebView 会在 stderr 打印 `~/Library/WebKit/...` 目录权限告警；不影响
  页面加载与自检（真实桌面会话无此限制）。
- 未做 RUST_LOG/结构化日志、未接入 scripts/quality 门禁（launcher Rust 门禁属 W1-10）。
