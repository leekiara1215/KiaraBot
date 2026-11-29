# macOS 内测桌面界面

## 本轮任务与边界

目标是把 `launcher/desktop` 的网关 PoC 扩展为离线可加载的原生启动器，面向 macOS
Apple Silicon（本次产物最低 macOS 27.2，由随包二进制最低系统版本决定；旧系统未验收）。允许修改本目录、必要的 `panel` 表现层和本文；不修改六服务内部实现。
安装资源由打包层提供，运维操作委托 `scripts/desktop/product.py`，业务仍通过 Control
API。产品路径不调用 Docker。

文档影响：本文定义本地 IPC、窗口和错误语义；主协调者同步 `README.md`、启动器、架构
与发布说明。`proto/`、`api/` 无需变化，因为本地运维 IPC 不增加业务协议。

## 本地 IPC

本地 `main` 窗口从打包资源加载，不连接远程脚本。只有该窗口可以调用：

- `product_action(action, payload)`：固定动作白名单；JSON 请求通过内置 Python stdin
  传递，秘密不进入 argv。输出为 `{ok, code, data, message?}`，由产品 CLI 定义业务行为。
- `shell_info()`：版本、资源位置、数据目录和当前操作标识。
- `choose_file(kind)`：固定用途的系统文件选择器，只返回用户选择的路径。
- `open_destination(destination)`：仅打开本实例面板、QQ WebUI 或固定数据/日志目录。
- `report_shell_test(payload)`：仅在显式 `--shell-self-test` 启动时可用，写入指定验证报告。

动作执行通过后台线程，串行化安装与生命周期修改；输入最多 64 KiB，stdout 最多 4 MiB。
下载最多 30 分钟，普通动作最多 10 分钟；超时报告结果未知，不自动重放写操作。
本地窗口禁止导航到 HTTP(S)。业务面板与 QQ 页面在系统默认浏览器打开，无法调用启动器
IPC。TLS 校验不关闭；面板通过显式信任步骤使用本实例 CA。

## 数据与生命周期

默认数据位于 `~/Library/Application Support/KiaraBot Beta`。应用资源从
`Contents/Resources/runtime` 发现，内置解释器为 `python/bin/python3`；开发验证可用
`--resource-root`、`--python` 和 `--data-dir` 明确覆盖，不把开发路径写入安装配置。
相同数据目录只允许一个桌面窗口持有文件锁。关闭窗口和退出应用先等待当前操作结束，
再委托产品后端停止自有进程；停止失败显示可定位错误，不宣称已经干净退出。

## 界面与验收

中文桌面导航包括总览、QQ 接入、插件、模型、诊断与备份。界面只展示后端返回的真实状态，
无法取得状态显示未知。安装设置管理员密码；QQ 扫码与真实模型调用由用户完成。
错误显示稳定码与修复建议；密码/令牌表单使用密码字段，提交后清空，不写浏览器存储。

应用图标唯一设计源为 `launcher/desktop/icons/icon.svg`。在 macOS 执行
`launcher/desktop/icons/generate.sh` 使用系统 AppKit 渲染 PNG 与 ICNS，无额外图形依赖；
打包器将 ICNS 放入应用 Resources 并设置 `CFBundleIconFile`。

验证命令：

```sh
cargo fmt --manifest-path launcher/desktop/Cargo.toml --check
cargo clippy --manifest-path launcher/desktop/Cargo.toml --all-targets --locked -- -D warnings
cargo test --manifest-path launcher/desktop/Cargo.toml --locked
cargo build --manifest-path launcher/desktop/Cargo.toml --release --locked
node --test launcher/desktop/tests/ui.test.cjs
```

`--shell-self-test --record-file <绝对路径>` 从真实 WebView 调用本地 IPC，校验页面、版本、
状态读取与非法动作拒绝，写入脱敏报告。历史 `--self-test` 保留网关登录/REST/WSS 验证。
本次实际验证（2026-11-29）：Rust 单元测试 11 项通过，clippy 严格检查、格式检查和
release 构建通过；界面测试 7 项通过，包括秘密清空、失败状态、注入文本转义、诊断检查
和停服失败禁止备份。真实 WKWebView 的 `build/shell-selftest-final.json` 检查本地页面、
IPC、产品状态与非法动作拒绝均通过。原生首装及 QQ 页截图分别保存于
`build/beta-shell-preview.png`、`build/beta-qq-preview.png`（构建证据，不提交）。

面板相关校验：TypeScript 检查通过；89 项测试通过、2 项旧参考栈集成测试因缺少对应
构建服务而跳过；live 构建通过。真实 QQ 用户扫码/收发与付费模型调用仍由用户验收。
最终安装包另由发布流程做同包验证，开发资源测试不替代安装包验证。
