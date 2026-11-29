# macOS beta.2 增量验收（2026-11-29）

本版修复 QQ 登录与业务连接状态混淆：显示实际 QQ 号、昵称、保存绑定、adapter readiness，
提供退出并切换及新二维码；扫码后自动接入并准备固定回复，模型配置启用后切换普通文本 AI
回复。新增当前绑定账号最近七天的 Core 收发记录、方向/状态/会话筛选、分页与错误定位。
延续无 Docker、私有 QQ 环境、隐藏自有 QQ 宿主 Dock 图标及可替换模块边界。

## 发行与安装

- 最终源码 `fb5e20ad`；功能源码 `c675f28c`。后者之后仅修订桌面 Cargo/锁文件/Tauri 版本号。
- 安装包 `build/beta-package/KiaraBot-0.1.0-beta.2-macos-arm64.dmg`。
- SHA-256：`54bd2cd42be9c67abcb21ad444be9b0edb87d9a1f9580f882ba4784a4084e658`。
- 目标仍为 macOS 27.2+ Apple Silicon，ad-hoc 签名未公证；不创建公开 Release。
- 从验证过的 DMG 安装到 `/Applications/KiaraBot Beta.app`；原应用保留在本地 build 备份，
  现有 Application Support 数据目录保留，不迁移数据库 schema，不修改系统 QQ。

## 实际检查

| 范围 | 实际结果 |
| --- | --- |
| C++ 全量构建 | `cmake -S . -B build/full-locked -DVCPKG_MANIFEST_INSTALL=OFF`、`cmake --build build/full-locked --parallel 6` 通过；沿用锁定依赖，既有 warning 未扩大 |
| 相关 CTest | 8/8：消息历史应用、RPC 正文投影、真实 PG 查询、Control owner、proto roundtrip/descriptor、Identity 方法授权/RPC |
| Python 桌面 | `adapters/nonebot/.venv/bin/python -m pytest -q scripts/desktop/tests`：273 passed、6 skipped；跳过为原有可选场景，不算通过 |
| 随附插件 | AI 32、Local 32、Reminder 8，共 72 项通过；包括自身消息防回环、slash 命令隔离、原子配置、重复事件不重复模型调用 |
| 桌面前端/Rust | UI 23 项、Rust 11 项、fmt、clippy `-D warnings`、release 通过；纯版本修订另过 `cargo check --locked` 与 release |
| 静态检查 | 三个新增消息历史 C++ 实现用锁定 clang-tidy 22.1.8、clang-analyzer-*、warnings-as-errors 通过；新增代码 clang-format 16 通过 |
| 契约/文档 | target API 68 owner operations、schema/WS/Host 边界、contract status、9 项 evidence scopes、依赖边界、135 个本地文档链接和 diff 空白检查通过；OpenAPI 有 12 项既有 warning |
| 源码真实产品链 | 11 项通过：配置应用/拒绝回滚、回复、历史收发/分页筛选、重启、重复停止、备份恢复/凭据查询、卸载重装 |
| 源码 AI/提醒链 | 9 项通过：模型配置不调用供应商、AI 接管停用固定回复、普通文本模型回复、无双回复、防重、提醒创建/到期/状态 |
| 包外独立运行 | `.app` 移至源码目录外含空格路径，以包内 Python、仅系统 PATH、全新数据目录运行；首次连接自动安装就绪的固定回复、真实 Core/Host/adapter 收发及历史分页筛选通过；AI/提醒同样 9 项通过 |
| 最终包一致性 | 5543 个运行资源与独立运行验收基线逐项比较，仅 `release.json` 与许可证目录的 Cargo.lock 变化；业务二进制、Python、插件与资源逐字节一致 |
| 真正 WebView | 最终安装版 `--shell-self-test` 通过：页面、IPC、状态读取、非法动作拒绝；签名 deep/strict、资源清单与 DMG 校验通过 |

新增测试验证精确 ACCOUNT + message.read 授权、跨账号拒绝、游标过滤绑定、7 天范围、
UNKNOWN 不冒充成功、UTF-8 正文截断、媒体 URI 剥离、页面预算续页不跳项；产品测试覆盖
账号回执隔离、退出后不重启旧 adapter、切换失败停止候选实例后才恢复原模式，以及
停止结果未知时不冒险同时启用两个处理器。UI 测试覆盖退出时旧在线快照、单次自动接入、
手动重试、当前回复模式、XSS、标准大写消息分段及截断标记。

新增 RPC 必须同步更新 Identity 的编译内协议描述符；只更新 Runtime/Control 会得到
INVALID_ARGUMENT，本次全服务已统一重编并在真实链路验证。完整 216 项基线 CTest 的先前
结果见 [beta.1 验收](macos-beta-acceptance.md)；本增量未无理由重复所有无关测试。

## 验收边界与文档影响

本地 OneBot 和模型 HTTP 替身仅替代外部平台，其余数据库、TLS、身份、Core、Host、SDK
及 adapter 均真实运行。没有代用户发送真实 QQ 测试消息或调用付费供应商；真实扫码、
私聊/群聊收发、平台风控、外部模型可用性和另一台干净 Mac 仍由用户验证。
私有 QQ 的退出/重启已实测返回 awaiting_login，未删除账号数据或声称注销其他设备。

同步文档：`docs/architecture.md`、`docs/macos-beta-user-guide.md`、
`docs/modules/{core-runtime,infrastructure,control-api,desktop-product,desktop-qq,desktop-shell,bundled-plugins}.md`、
`docs/plans/message-records-and-account-ui.md` 与本文；跨语言/HTTP唯一来源相应同步
`proto/kiarabot/v1/runtime.proto`、`api/openapi.yaml` 及契约证据登记。
未改 AsyncAPI：原消息 WebSocket 仍仅元数据；未改数据库 schema、Model/Scheduler 领域、
SDK 公共能力与 QQ/OneBot wire 格式，因此不重写对应模块协议文档。

复验入口：`scripts/desktop/tests/product_e2e.py` 与 `product_model_tasks_e2e.py`，均支持
`--resource-root <App>/Contents/Resources/runtime`。本地证据位于 `build/message-*`、
`build/beta2-*`，汇总归档随本版 DMG 提供；不包含用户消息、QQ 二维码或任何凭据。
