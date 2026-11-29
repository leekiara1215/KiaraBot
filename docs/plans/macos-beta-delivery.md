# macOS Apple Silicon 内测交付（2026-11-29）

## 已确认范围

基于 `feat/cross-platform-launcher` 的 `2c0647ee`，开发分支
`codex/macos-beta-installer`。用户确认交付 macOS Apple Silicon DMG，完全禁止
Docker；KiaraBot 自带数据库、Python 与六服务，QQ/NapCat 检测已有安装，缺失时
在私有环境联网准备。真实 QQ 与付费模型由用户后续验收。

首次安装、设置管理员、启动、QQ 接入引导、插件管理（固定回复/AI/提醒）、状态与
诊断、停止重启保留配置、备份恢复为内测验收范围。模块通过公共契约/端口替换，
允许受控重启；不建设插件市场、无停机热替换、跨主机与旧开发库迁移。
独立数据目录 `~/Library/Application Support/KiaraBot Beta`，不得改变现有实例。
允许 ad-hoc 签名未公证内测包；交付本地安装包与 SHA-256、说明、测试证据，推送
独立分支并创建 PR，不合并主分支、不公开发布 Release。

## 模块、并行边界与输入输出

- 集成/打包：`scripts/desktop/layout.py`、`scripts/package/`、`deploy/desktop/` 的
  打包文件、质量脚本、本文、README/架构/运维说明。输入固定源码和锁定运行时，
  输出独立 `.app`/`.dmg`、资源清单、校验与测试证据。
- 原生 QQ：`scripts/desktop/native_qq.py`、专属测试/资源清单/模块说明；输入组件
  来源与已安装组件，输出私有安装、待扫码/连接状态与稳定诊断，不自动发送真实消息。
- 产品运行：`scripts/desktop/product.py` 与现有运维编排、必要 SDK/Host 接线；
  固定动作 + stdin JSON → 单个 `{ok,code,data,message?}` JSON，秘密不放 argv。
  插件由 Host 管理，业务操作经 Control/正式离线 CLI，不能写业务 SQL。
- 桌面：`launcher/desktop/` 与必要 `panel/`；本地页面持有封闭运维 IPC，业务页面
  只经 HTTPS Control API；外部页面不获得进程/文件能力。

各代理共享工作树，目录责任不重叠，集成者统一提交。任何依赖失败必须保留 typed
错误与实际状态；禁止以 mock、reference 或旧二进制通过冒充当前目标架构验收。

## 文档影响

必须同步：本文、`README.md`、`docs/architecture.md`、`docs/modules/launcher.md`、
`docs/modules/infrastructure.md`、`docs/spec/toolchain.md`、`docs/spec/ci-gates.md`，
以及新增 shell/product/QQ/packaging 模块说明。
涉及 Host/SDK 可见行为时同步相应模块。未改变业务 wire 语义时不改 `proto/`、
`api/`，不重写其他业务模块说明；若发现必须改契约，先协议后模块再实现与测试。

## 验证入口

原生 C++：`cmake --preset full-locked`、`cmake --build --preset full-locked --parallel 6`、
`ctest --preset full-locked --output-on-failure`；相关格式/架构/协议门禁。
Python：`adapters/nonebot/.venv/bin/python -m pytest scripts/desktop/tests` 及 SDK/插件测试。
前端：`npm --prefix panel run lint`、`npm --prefix panel test`、live 构建。
Rust：workspace/desktop 的 `cargo fmt --check`、`cargo clippy --locked --all-targets -- -D warnings`、
`cargo test --locked`。打包后使用移出源码目录的包、最小 PATH、全新数据目录，真实运行
安装→启动→登录→消息测试→停止→重启；验证失败诊断、资源校验、签名与 DMG 挂载。

## 当前状态与接续

- 已读取规范、检查远端并拉取最新启动器分支；原 main 工作区干净。
- 已用锁定 C++ 依赖重编全服务；最终全量 CTest 216 项通过，后续增量改动执行相关回归。
- 原生 QQ 私有安装已在最小 PATH 下实测生成二维码、停止、重新启动，无登录和发送。
  原官方发行资产已不可用，固定社区历史归档及证据边界见 `desktop-qq.md`。
- 真实受管插件回复、配置 Applied/Rejected 与回滚、启停、备份恢复、卸载后重装已通过；
  桌面真实 WKWebView 自检通过。AI 实际模型网关调用与事件防重、提醒到期回送已跑通。
- 最终 `ed5f43ce` 源码包已完成源码外重定位、最小环境与全新数据目录验收：固定回复、
  配置回滚、重启、备份恢复及凭据查询、卸载重装、AI 防重、提醒和原生 QQ 待扫码均通过。
  安装包、签名、校验值、真实检查与人工验收边界见[最终验收记录](macos-beta-acceptance.md)。

实际新增契约说明包括 GetResourceState 的合法 scope 元数据、Host 部署 profile 和
Plugin SDK 私有诊断选项；配置状态的 target 实现登记与非空配置校验同步到 `proto/tests/`
和 `api/openapi.yaml`。Identity、Host、Scheduler、Control、Runtime、SDK、随附插件的行为
说明已按所属模块同步。未改变的 Model 领域、适配器 wire 格式与数据库 schema 不另改文档。

## 实现分析与架构决策

原有实现已具备 protobuf 契约、六服务拆分、Core 端口与 PostgreSQL 适配、SDK、
NoneBot 适配器、业务面板、安装状态机和桌面 PoC；尚缺面向内测用户的完整资源包与
运维界面。实际联调还发现 Host 启动 profile 接线、插件入口参数、配置 ACK、安全重启
代次和短期父委托等跨进程接线缺口，本次按所属层修复。

| 层 | 责任 | 替换边界 |
| --- | --- | --- |
| 本地桌面壳 | 首次安装、组件准备、状态、诊断、备份交互 | 固定 JSON 动作，不允许任意 shell |
| 外层运维 | 资源完整性、进程归属、路径、启停和官方管理调用 | `Layout`/product 动作/原生 QQ 组件 |
| Control 与业务面板 | 管理 API、认证、状态投影 | OpenAPI/AsyncAPI，不直连数据库 |
| Identity/Runtime/Scheduler/Model/Host | 身份、编排、任务、模型、受管插件执行 | protobuf 跨进程契约 |
| Core 应用与领域 | 生命周期、权限、配置事实和事件规则 | Core 定义的端口 |
| 基础设施/适配器 | PostgreSQL、模型 HTTP、QQ/OneBot 转换 | 端口与 AdapterBridge |
| 业务插件 | 固定回复、AI、提醒及后续第三方能力 | PluginSDK/PluginBridge，禁止直接访问平台和数据库 |

本版选择受控重启应用插件变更；不是运行时热替换任意二进制。实现可在协议相容前提下
独立替换，发布时重新构建、签名、执行对应契约与闭环验收。资源包和用户数据分开，
QQ 原始签名包与自有宿主分开，避免在 Core 中出现平台特定对象。
