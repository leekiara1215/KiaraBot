# 启动器（Launcher）模块设计

> **文档定位与状态**：本文描述 KiaraBot 的外层运维/桌面启动器模块（`launcher/`）的职责、边界、
> 数据目录、安装状态机、资源校验、单实例锁、CLI 契约、稳定错误码与安全边界。当前状态：
> **W1 部分实施（2026-11-08，`feat/cross-platform-launcher`）**——只交付启动器核心（Rust workspace）
> 与本文档；Tauri 桌面壳、安装包、真实 Compose 安装以及 Native 后端均未实现。另：本机 macOS arm64
> 已交付 **W2/W3 桌面原生试用版（`scripts/desktop/`，Python 实现）**，其边界与证据见 §15；真实 QQ
> 单账号/单会话已于 2026-11-09 由用户扫码完成入站→回复验证（三平台与 L2-09 矩阵未验证）。完整产品目标与
> 阶段划分以[跨平台启动器与可安装应用实施方案](../plans/cross-platform-launcher.md)为唯一设计来源，
> 可执行任务拆分见[任务拆分文档](../plans/cross-platform-launcher-tasks.md)。本文只登记已冻结的
> 接口契约与当前实现边界；实现细节以 `launcher/` 代码为准，不得把本文或实施方案中的设计目标
> 当作已验收能力。

## 2026-11-29 内测实现说明

本次桌面交付使用原生后端，完全禁止 Docker；上文及后续 W1 阶段描述保留为历史范围。
最新可见行为由以下独立实现文档说明，不以旧“规划/未实现”段落判断本次包状态：
[产品操作](desktop-product.md)、[桌面壳](desktop-shell.md)、[QQ 组件](desktop-qq.md)、
[打包](desktop-packaging.md)。实际验证命令及结果见[交付记录](../plans/macos-beta-delivery.md)。
用户数据固定为独立 Beta 目录，版本化资源身份允许移动应用后重用原数据，不自动导入
开发实例。外层运维不成为第二个插件 supervisor；所有受管插件归 Host。

## 1 模块定位与职责

启动器属于**外层运维/桌面模块**，不是第七个业务服务，也不进入六服务内部调用链：

- 环境检查与诊断：操作系统/架构支持矩阵、数据目录可创建/可写、磁盘余量、安装状态存在性；
- 安装状态机：持久记录每个安装步骤的 intent 与观测结果（`install-state.json`，schema v1），
  区分可继续、阻塞与结果未知，禁止崩溃后盲目重跑；
- 发布资源校验：对 staging 目录按清单逐文件校验路径安全、大小与 SHA-256，拒绝符号链接越界；
- 生命周期编排（规划）：按依赖图启动/停止自有进程或容器，具体动作委托可插拔后端（先 Compose，
  后 Native）；W1 只有 Compose 只读检查与 dry-run 安装计划，真实启停/安装属 L1；
- 单实例互斥：同一数据目录只允许一个启动器实例持有锁；
- 稳定错误码与可操作诊断：本层错误码独立于 Core 稳定错误码，供 CLI/未来桌面壳统一展示；
- 后续规划（本文明确**未实现**）：Tauri 2 桌面壳、托盘、受限 native IPC、本机 HTTPS 网关与
  同源代理、安装/升级/备份向导、NapCat 接入向导、三平台安装包与签名。

非职责（必须遵守）：

- **不写业务库**：不直接 INSERT/UPDATE Identity、Runtime、Scheduler、Model 的 PostgreSQL 库；
  正常业务管理继续经 Control API 与各 owner 服务；
- **不存口令/秘密**：`install-state.json` 只保存阶段、资源 ID、版本与文件引用，不保存口令、
  token、私钥或 QQ 登录材料；密钥/密码使用 OS 安全存储或严格私有文件（未来实现）；
- **不是插件 supervisor**：Plugin Host 继续独占受管插件进程生命周期，启动器只管理 Host 服务本身，
  不成为插件的第二个 supervisor；
- **不代理业务权限**：安装状态、诊断结果不伪装成 Core/Identity 的授权或业务状态；
- **不按进程名/端口杀进程**：锁定/认领要核对实例 UUID、进程启动标识与资源所有权，停止只针对
  自己登记的进程/容器；
- **不改写 Core 错误语义**：启动器本地错误码只作为外层上下文报告，不替换 `proto/` 或 `api/` 的稳定错误码。

## 2 与六服务、插件、面板与部署脚本的边界

| 对象 | 启动器关系 |
| --- | --- |
| Control / Identity / Runtime / Scheduler / Model / Plugin Host | 规划为按依赖图检查与启停这些服务单元（W1 只有只读检查与计划）；不解析其业务契约、不直连其数据库、不取代其职责；运行期业务操作仍走 Control API |
| Plugin Host 与插件 | Host 是受管插件进程的唯一 supervisor；启动器只管理 Host 服务及包/profile/凭据准备，不拉插件进程、不重复维护执行代次 |
| Adapter / NapCat | NapCat 是独立可选组件；启动器只做连接诊断与显式托管（规划），不保存 QQ 账号密码、不代填登录验证；NapCat 不进入 Core/安装包默认内容 |
| 控制面板 | 未来由本机网关托管 `panel/dist` 并代理 Control API（规划）；启动器不缓存权限、不写业务数据，远程业务页不获得启动器 shell/任意文件/任意进程能力 |
| PostgreSQL | 私有集群只属于当前安装实例（规划），不与系统 PG/其他应用共用；运行时不直接查业务表，安装时只调用显式离线初始化 CLI |
| `deploy/`、`scripts/` | `scripts/local/start.py` 等是开发/reference 入口，不是产品安装调用链；启动器不复用测试夹具的清库/临时凭据行为 |
| `proto/`、`api/` | 启动器不新增业务 RPC/HTTP 契约；本机安装状态不是新的业务 API 状态 |

## 3 `launcher/` 目录结构与 crate 职责

```text
launcher/
├── Cargo.toml            Rust workspace（members = core/backend/cli；edition 2021、resolver 2）
├── rust-toolchain.toml   Rust stable 通道（当前实际 1.99.1），组件 rustfmt + clippy
├── core/                 kiarabot-launcher-core（确定性、平台感知的基础能力）
│   └── src/
│       ├── lib.rs        模块声明、re-export、random_hex、new_instance_id
│       ├── error.rs      LauncherError / ErrorCode 稳定错误码
│       ├── platform.rs   OS/架构检测与支持矩阵
│       ├── paths.rs      Environment 与三平台数据目录解析、布局创建
│       ├── state.rs      安装状态机（schema v1）、原子持久化与崩溃恢复
│       ├── manifest.rs   发布资源清单路径安全/大小/SHA-256 校验
│       ├── instance_lock.rs 单实例目录锁
│       └── diagnostics.rs   doctor 的本地诊断检查
├── backend/              kiarabot-launcher-backend（生命周期后端）
│   └── src/
│       ├── lib.rs        模块声明与 re-export
│       ├── compose.rs    Compose 环境检查（docker/compose/context/project）与安装计划生成
│       ├── plan.rs       InstallRequest / InstallPlan / PlannedStep / CommandPreview
│       └── runner.rs     CommandRunner 端口、CommandOutput、SystemRunner
└── cli/                  kiarabot-launcher（CLI 二进制：doctor/status/install --dry-run/version）
```

| crate | 职责 | 当前状态（W1） |
| --- | --- | --- |
| `kiarabot-launcher-core` | 与外部副作用隔离的确定性构件：错误码、平台矩阵、数据目录、安装状态机、资源校验、实例锁、本地诊断 | 已实现，含模块内联单元测试与 `launcher/core/tests/install_flow.rs` 集成测试 |
| `kiarabot-launcher-backend` | 把安装/启停意图翻译为 Compose（后续 Native）操作并暴露诊断；含可注入 `CommandRunner`，测试不执行真实 docker | Compose 只读环境检查与 dry-run 安装计划已实现；启停/备份/升级尚未实现（刻意不伪造），NativeBackend 未实现 |
| `kiarabot-launcher` | CLI：`doctor`、`status`、`install --dry-run`、`version`；`--json` 稳定输出与退出码 | 已实现四命令、JSON 契约与退出码（10 单元 + 18 集成测试）；W1 在 macOS arm64 本机验证，Windows 未编译验证 |

平台相关实现只出现在外层 crate：`core` 的 Unix 分支使用 `libc`（磁盘探测）与 `cfg(unix)` 权限位，
不把 Win32/Rust 类型带入业务内层；`backend` 才调用外部命令。

## 4 平台矩阵

矩阵来源：[`launcher/core/src/platform.rs`](../../launcher/core/src/platform.rs)。`Supported` 表示 W1
启动器核心在该目标编译/运行的范围内，**不表示已有安装包或通过真实桌面验收**；`Planned` 表示
产品已批准但平台层/原生打包未实现，不得描述为可用或已验证。

| OS | 架构 | 支持级别 | 说明 |
| --- | --- | --- | --- |
| macOS | `aarch64`、`x86_64` | Supported | 启动器核心与数据目录规则可用；.app 打包、签名、公证未实现 |
| Linux | `x86_64` | Supported | 启动器核心可用；`.deb`/AppImage 与桌面依赖未实现 |
| Linux | `aarch64` | Planned | 未验证的目标；镜像/原生资源未准备 |
| Windows | `x86_64`、`aarch64` | Planned | 平台层未实现：文件安全（DACL/reparse point）、进程生命周期（CreateProcessW/Job Object）、实例锁与磁盘探测均待 L4 |

当前 Windows 分支的磁盘探测返回 `platform_unsupported`，实例锁在 Windows 上未实现（属 L4），
不得把 Windows 列入“已支持”。W1 集成验收只在 macOS arm64 开发机完成（cargo fmt/clippy/test 通过）；
Linux 目标未编译验证，Windows 目标未构建。

三平台 WebView/运行时、启动后端与依赖差距的完整冻结矩阵（L0-05，2026-11-09）见
[`deploy/desktop/platform-matrix.md`](../../deploy/desktop/platform-matrix.md)。该矩阵必须与本节及
[`launcher/core/src/platform.rs`](../../launcher/core/src/platform.rs) 的 `SupportLevel` 逐项一致：
`Supported` 只表示启动器核心目标范围，不代表安装包/WebView/桌面验收；`Planned` 不得写成可用。
Windows 容器版不能替代 Windows 原生验收，非 Ubuntu 发行版不得因 Linux `x86_64 = Supported` 被暗示
支持，macOS 13+ 最低版本待依赖构建定案；任何矩阵变化需同时改代码、本节与该矩阵。

## 5 数据目录与安装状态文件

规则来源：[`launcher/core/src/paths.rs`](../../launcher/core/src/paths.rs)。应用资源只读、按版本存放；
用户数据独立，升级和普通卸载默认保留（资源版本化与备份目录属后续阶段）。

| OS | 实例/状态根 | 配置 | 数据（tls/secrets/postgres/host/adapters/packages/backups） | 日志 |
| --- | --- | --- | --- | --- |
| macOS | `~/Library/Application Support/KiaraBot` | `<root>/config` | `<root>/...` | `~/Library/Logs/KiaraBot` |
| Windows | `%LOCALAPPDATA%\KiaraBot` | `<root>\config` | `<root>\...` | `<root>\logs` |
| Linux | `${XDG_STATE_HOME:-~/.local/state}/kiarabot` | `${XDG_CONFIG_HOME:-~/.config}/kiarabot` | `${XDG_DATA_HOME:-~/.local/share}/kiarabot/...` | `<state-root>/logs` |

- 逻辑目录固定为：`config/`、`tls/`、`secrets/`、`postgres/`、`host/`、`adapters/`、`packages/`、
  `backups/`、`logs/`，加上 `install-state.json`、`release-state.json`、`instance.lock`；
- `--data-dir <PATH>` 覆盖三平台默认规则：所有路径都落在该目录下（`DataPaths::with_root`），供
  测试和运维显式安装使用；必须是绝对路径，相对路径返回 `path_invalid`；
- `create_layout()` 幂等创建整个布局，从不删除或重写已有内容；Unix 下 `tls/` 与 `secrets/`
  创建后收紧为 `0700`，Windows 的等价 DACL 约束属 L4，当前不声称已实现；
- `install-state.json` 原子写入：同目录临时文件 + `fsync` + `rename`（Unix 另同步目录项），
  Unix 权限 `0600`；状态文档禁止出现口令、token、私钥或消息正文；
- `Environment::current()` 读取 `HOME`/`USERPROFILE`、XDG 变量与 `LOCALAPPDATA`；缺失必需变量返回
  `environment_missing`。当前 Linux 的 `instance_root` 取 state 根，因此锁与状态文件位于
  XDG_STATE_HOME 下；
- 目前只创建目录与状态文档，**不创建真实 PostgreSQL 集群、证书或服务配置**——那属于 L1/L3 的
  显式安装任务。

## 6 安装状态机（schema v1）

实现见 [`launcher/core/src/state.rs`](../../launcher/core/src/state.rs)。

`install-state.json` 顶层字段：`schema_version`（固定 `1`）、`install_id`（UUIDv4，非秘密）、
`backend`（`compose` | `native`）、`release_version`、`phase`、`steps[]`、`created_at_ms`、
`updated_at_ms`。每个步骤 `StepRecord`：`id`、`phase`、`status`、可选 `started_at_ms`/
`finished_at_ms`/`detail`/`error_code`。

| 枚举 | 取值（JSON snake_case） | 语义 |
| --- | --- | --- |
| `InstallPhase` | `preparing`、`resources_verified`、`secrets_ready`、`cluster_ready`、`databases_ready`、`identity_ready`、`published`、`complete`、`blocked`、`unknown_outcome` | 安装阶段；`blocked`/`unknown_outcome` 是需人工处理的终态阻塞 |
| `StepStatus` | `pending`、`running`、`succeeded`、`failed`、`unknown` | 单步状态；`failed`/`unknown` 属阻塞 |

状态机规则：

1. 步骤只能按顺序推进：`begin_step` 只接受 `pending`（其他状态 → `state_step_blocked`），未知步骤
   ID → `state_malformed`；安装已 `complete` 时返回 `state_not_resumable`，已 `blocked`/
   `unknown_outcome` 时拒绝启动任何步骤（`state_step_blocked`），**不允许盲重跑**；
   `finish_step` 只接受 `running`，`failed` 结果必须携带非空稳定错误码（否则 `state_malformed`），
   结束时间不早于开始时间（时钟回拨时取开始时间）；
2. `derive_phase()` 由步骤状态推导：无步骤 → `preparing`；任一步骤 `unknown` → `unknown_outcome`；
   任一步骤 `failed` → `blocked`；全部 `succeeded` → `complete`；否则取第一个未成功步骤的阶段；
3. `next_actionable_step()` 在 `complete`/`blocked`/`unknown_outcome` 或已有 `running` 步骤时返回
   `None`，否则返回第一个 `pending` 步骤；同一状态文档最多允许一个 `running` 步骤（由
   `validate_state` 强制）；
4. **崩溃恢复不得盲重跑**：加载"非干净退出"的状态文档后必须调用
   `mark_interrupted_as_unknown()`，把所有 `running` 步骤改写为 `unknown`（保留已开始时间与
   脱敏说明），使安装进入 `unknown_outcome` 并阻塞；重开安装前先查询真实 schema、原始 CLI
   结果和资源所有权，匹配且已完成的部分可继续，无法证明的先保持 `unknown`；
5. `is_resumable()` 仅在未完成且不存在 `failed`/`unknown`/`running` 步骤时为真；
6. `validate_state()` 校验 schema 版本（`state_unsupported_schema`）、非空 `install_id`、非空且
   不重复的步骤 ID、`pending` 无时间戳、`running` 有开始且无结束、最多一个 `running`、终态步骤
   开始/结束时间完整且 `started <= finished`、`failed`/`unknown` 带非空稳定错误码、
   `updated_at_ms >= created_at_ms`、`phase` 与步骤状态完全一致，其余违反返回 `state_malformed`；
7. `load_state()`：文件缺失 → `state_missing`，JSON 非法/不变量违反 → `state_malformed`，
   版本不支持 → `state_unsupported_schema`；`save_state()` 先校验再原子写入，失败 →
   `state_write_failed`。

`backend = native` 只是枚举值；NativeBackend 本身未实现（规划 L3/L4），不得因此认为存在原生
生命周期实现。安装成功也不代表业务可用：业务登录/授权/reachability 仍以六服务真实 readiness 为准。

## 7 发布资源清单与 staging 校验

接口见 [`launcher/core/src/manifest.rs`](../../launcher/core/src/manifest.rs)（schema v1）：

- `ResourceManifest`：`schema_version`、`release_version`、`platform{os, arch}`、`files[]`；
- `ResourceFile`：`path`（相对 staging 根、使用 `/` 分隔）、`size`（精确字节数）、`sha256`
  （十六进制；比较时大小写不敏感，启动器自身写小写）、`executable`（Unix 是否保留可执行位）；
- 路径安全规则：非空、非绝对路径、`/` 分隔、不允许空/`.`/`..` 组件、不允许反斜杠与 NUL、
  不允许以 `/` 结尾；`require_safe_relative_path` 违规返回 `manifest_path_unsafe`；
- `ResourceManifest::load` 只读取并解析文档（上限 8 MiB，超限 → `manifest_malformed`；文件不存在/
  非普通文件/读取失败 → `manifest_read_failed`），**不做平台/路径校验**；`validate(expected)` 单独
  校验 schema 版本（必须为 1）、目标平台（不匹配 → `manifest_unsupported_platform`）、非空
  `release_version`、非空文件列表、路径安全且不重复、摘要为 64 位十六进制，其余 →
  `manifest_malformed`；
- `verify_staged_dir` 在**解包/安装之前**对 staging 目录逐文件校验：规范化 staging 根，拒绝绝对
  路径与父目录穿越、符号链接（含通过符号链接父目录逃逸 staging 根）、非普通文件，再比较精确
  大小与 SHA-256；返回 `VerificationReport{files_verified, total_bytes}`；任一失败返回对应
  `manifest_*` 错误码，不写、不删、不改 staging 内容；
- `sha256_file` 以 64 KiB 缓冲流式计算摘要，避免把大文件整块读入内存；
- 下载、签名验证、在线续传、磁盘不足诊断与离线包管理属于后续安装任务（L1/L5），当前只实现
  清单结构与 staging 校验，不包含获取流程。

> 实现状态：schema v1 清单解析/校验/staging 校验/流式摘要已实现，并在
> [`launcher/core/src/manifest.rs`](../../launcher/core/src/manifest.rs) 内联测试与
> [`launcher/core/tests/install_flow.rs`](../../launcher/core/tests/install_flow.rs) 集成测试中覆盖。

## 8 单实例锁

接口见 [`launcher/core/src/instance_lock.rs`](../../launcher/core/src/instance_lock.rs)：

- 锁文件为状态目录下的 `instance.lock`（`DataPaths::lock_file`），与 `install-state.json` 同级；
- `LockOwner{install_id, pid, process_name, acquired_at_ms}` 只保存非秘密的持有者描述，写入 JSON；
- `InstanceLock::acquire(path, owner)` 非阻塞获取独占锁：Unix 以 `0600` 打开/创建锁文件后调用
  `flock(LOCK_EX|LOCK_NB)`，先持锁再写入 owner 描述（截断旧内容）；已有实例持锁返回
  `instance_lock_busy`（错误说明只提示用 `read_owner` 查看，不回显 install_id），其他 I/O 失败
  返回 `instance_lock_failed`；锁在 drop（文件关闭）时由内核释放；
- `read_owner(path)` 只读检查当前持有者：不存在/空/全空白文件返回 `Ok(None)`，owner JSON 损坏、
  超过 64 KiB 或读取失败返回 `instance_lock_failed`；供二次启动提示"激活已有窗口"而不是抢占；
- W1 实现 Unix `flock`；**非 Unix（含 Windows）明确返回 `instance_lock_failed`** 并说明原生锁属
  L4 平台层，不会退化为按进程名或端口杀进程；不得把 Windows 描述为已支持单实例。

> 实现状态：Unix `flock` 实现、owner 描述与 `read_owner` 已完成，并在
> [`launcher/core/src/instance_lock.rs`](../../launcher/core/src/instance_lock.rs) 内联测试与
> [`launcher/core/tests/install_flow.rs`](../../launcher/core/tests/install_flow.rs) 中覆盖
> （首次获取、重复获取 busy、drop 后重新获取、旧文件截断、损坏 owner、0600 权限、目录缺失等）。

## 9 Compose 后端与安装计划（W1）

实现见 [`launcher/backend/src/`](../../launcher/backend/src/lib.rs)。backend crate 隔离所有外部副作用，
只通过可注入端口执行命令：

- `CommandRunner` 端口：`run(&mut self, program, args) -> Result<CommandOutput>`；直接执行、不经过
  shell、继承当前环境、stdin 关闭，stdout/stderr 各截断到 8 KiB；可执行文件不存在 →
  `backend_unavailable`，存在但无法启动 → `backend_command_failed`；**非零退出不是错误**，由调用方
  决定诊断级别。测试注入假 runner，绝不执行真实 docker；生产实现为 `SystemRunner`；
- `ComposeBackend`（[`compose.rs`](../../launcher/backend/src/compose.rs)）：默认 Compose 文件
  `deploy/compose.target.yml`、env 文件 `deploy/target.env`，可用 `with_compose_file`/
  `with_env_file`/`with_context`/`with_runner` 覆盖；`project_name` 是资源所有权范围（对应
  `com.docker.compose.project` label），不得操作其他 Compose 项目的容器/网络/卷；
- `check()` 只读执行 `docker version --format {{.Client.Version}}`、`docker compose version --short`、
  `docker context show`；缺少容器引擎是预期且可修复的环境缺口，记录为可操作诊断而不是进程崩溃；
- `ComposeCheck` 字段：`docker_present`、`compose_version`、`compose_version_ok`、`context`、
  `checks`；检查 id 为 `docker_cli`、`docker_compose`（要求 Docker Compose ≥ **2.24**，版本无法解析
  时给 Warn）、`docker_context`、`compose_project`（项目名必须小写字母/数字开头，仅含小写字母、
  数字、`-`、`_`，长度 ≤63）；`has_failures()` 汇总阻塞项；
- `install_plan(&InstallRequest)` 只生成计划、不执行任何命令：计划含 `install_id`、
  `backend = compose`、`project_name`、`data_dir`、`release_version`、`platform`、`steps[]`；
  每个 `PlannedStep` 含 `id`、`phase`、`description`、`commands[{program,args}]`；步骤顺序按
  实施方案 §5.1（共 14 步）：`resources.verify` → `dirs.create` → `secrets.generate` →
  `tls.generate` → `pg.cluster.init` →（四库逐库）`db.initialize.{identity,runtime,scheduler,model}`
  （非原子，逐库记录）→ `identity.bootstrap` → `config.publish` → `service.start`（Identity →
  Runtime/Scheduler/Model → Control/Panel 三段）→ `service.start.deferred_host` →
  `service.start.deferred_adapter`；
- `pg.cluster.init` 是 **Compose 语义**：命令预览为
  `docker compose --env-file … -f … --project-name … up -d postgres`，集群由固定版本的 postgres 镜像
  在实例 project-scoped Compose volume 内初始化；launcher 只记录归属/label，**没有 host `initdb`**，
  也不假设 NativeBackend；因此 `service.start` 不再包含 postgres（它已在上一阶段启动）；
  `service.start.deferred_host`/`service.start.deferred_adapter` 是延后步骤：Host 等插件包/launch
  profile/凭据就绪，Adapter 等 QQ 登录与账号/recipient 绑定材料，首次安装不等待 QQ；
- 命令预览带显式 `--env-file`/`-f`/`--project-name`（可选 `--context`），默认 Compose/env 路径由 CLI
  从当前目录逐级向上探测仓库根 `deploy/` 并转为绝对路径（见 §10）；
- 计划中的命令只用占位路径（如 `<data_dir>/secrets/...`），不含口令、root key、token 或
  bootstrap 明文；dry-run 也**不写** `install-state.json`；`step_records()` 可把步骤映射为待执行的
  `StepRecord`，供后续真实安装任务持久化；
- 若先前 `check()` 已确认 Compose 版本低于 2.24，`install_plan` 返回 `backend_version_too_old`；
  版本未知/无法解析不阻断计划，由诊断给出警告；
- `LifecycleBackend` trait 目前只有 `check` 与 `install_plan`：启动、停止、备份、升级刻意不提供，
  不伪造实现；NativeBackend 未实现。真实 Compose 安装/启停/备份/升级属 L1，当前 dry-run 计划
  不代表命令已执行或安装已成功。

> 实现状态：Compose 检查、`CommandRunner` 端口与 dry-run 安装计划已实现并通过门禁（23 项 backend
> 测试，macOS arm64 本机验证；Windows 未编译验证）；测试使用脚本化假 runner，不访问
> 网络或真实 Docker。单命令超时尚未实现，真实安装执行链路（含超时、取消、输出脱敏）在 L1 补齐。

## 10 CLI 契约（W1 冻结）

CLI 二进制为 `kiarabot-launcher`（[`launcher/cli/src/`](../../launcher/cli/src/main.rs)），使用手写
参数解析、不引入 clap。命令面与 `--json` 结构由 W1 冻结；文本模式为人类可读摘要，JSON 模式只输出
机器可读结构（不得混入日志或密钥）。

| 命令 | 作用 | `--json` 输出 |
| --- | --- | --- |
| `version` | 打印启动器名称/版本与当前平台 | `{"name":"kiarabot-launcher","version":"0.1.0","platform":{"os","arch"}}` |
| `doctor` | 合并 core 本地检查与 Compose 后端检查，输出可操作修复建议 | `{"platform":{"os","arch"},"overall":"pass\|warn\|fail","checks":[…]}` |
| `status` | 只读报告安装状态文档 | `{"installed":bool,"state":<install-state 对象或 null>,"resumable":bool,"blocked_reason":string 或 null}` |
| `install --dry-run` | 只生成并输出安装计划，不执行任何安装操作 | 见下方 install 结构 |

- 全局选项：`--json`、`--data-dir <PATH>`（必须是绝对路径，相对路径 → `path_invalid`，见 §5）、
  `-h`/`--help`（打印用法并以**退出码 0** 退出；未知命令/未知参数才是用法错误，退出码 2）；
- `checks[]` 每项含 `id`、`status`（`pass`/`warn`/`fail`/`info`）、`summary`，可选 `detail` 与
  `remediation`；`overall` 取 fail > warn > pass（`info` 不参与）。`doctor` 合并本地检查
  （`platform_support`、`data_directory`、`disk_space`、`install_state`，见
  [`diagnostics.rs`](../../launcher/core/src/diagnostics.rs)）与 Compose 检查（`docker_cli`、
  `docker_compose`、`docker_context`、`compose_project`，见 §9）；存在阻塞检查时退出码为 1；
- `status` 的 `state` 即 `install-state.json` 文档（schema v1，见 §6）或 `null`；`blocked_reason` 在
  安装处于 `blocked`/`unknown_outcome` 等不可继续状态时给出原因并以退出码 3 退出；`status` **只读**：
  发现遗留 `running` 步骤（上次启动器异常退出）时，在报告中按 `unknown_outcome` 显示并提示人工核对，
  **不落盘改写**状态文件；真正的“标记 unknown 并保存”只在真实安装提交流程中发生，W1 未实现该流程；
- `install --dry-run` 的 JSON 顶层为：`{"dry_run":true,"install_id":"…","backend":"compose",
  "data_dir":"…","release_version":"…","steps":[{"id","phase","description",
  "commands":[{"program","args"}]}],"diagnostics":[…]}`。`steps` 即安装计划本身，**没有**额外的
  `plan` 包装层；`diagnostics` **只含 Compose 后端检查**（`docker_cli`/`docker_compose`/
  `docker_context`），**不含**本地目录/磁盘检查（本地检查只由 `doctor` 输出）；dry-run 零副作用：
  不写 `install-state.json`、不创建数据目录布局、不执行任何命令；
- `install` 选项：`--release-version <VER>`（默认 `0.0.0-dev`）、`--backend <compose|native>`
  （默认 `compose`；`native` 返回 `backend_not_implemented` 并以退出码 3 退出）、
  `--manifest <FILE>` 与 `--staging-dir <DIR>`（必须同时提供；提供后用 §7 的清单校验 staging 并在
  计划的 `resources.verify` 步骤中记录校验结果，缺少时该步骤标记为待校验）；默认 Compose/env 文件
  路径从**仓库根** `deploy/` 解析为绝对路径：从当前目录逐级向上探测 `deploy/compose.target.yml`，
  找不到时退回当前目录（因此在 `launcher/` 目录运行也能指向真实部署文件）；
- 真实安装（无 `--dry-run`）在 W1 返回 `backend_not_implemented` 退出码 3，不产生副作用；计划里的
  命令只是预览，不代表已执行；
- 错误：JSON 模式下 stdout 输出 `{"error":{"code","detail"}}`，`code` 为 §11 的稳定错误码、`detail`
  已脱敏；文本模式输出同义的可读错误（用法错误附带用法文本，走 stderr）；
- 退出码：`0` 成功；`1` 运行失败（检查失败、I/O/后端故障等）；`2` 用法错误（`usage_invalid`）；
  `3` 需要人工处理/阻塞（`blocked`/`unknown_outcome`/不可恢复状态、后端未实现或版本过旧、实例锁被
  占用等，此时不得建议盲重跑）；
- 本地诊断默认要求至少 2 GiB 空闲空间，只做幂等建目录、写短生命周期探针文件与磁盘探测，不启动
  外部进程、不接触业务数据或秘密；Compose 检查只读执行 docker 命令（见 §9）。

> 实现状态：`doctor`/`status`/`install --dry-run`/`version` 与 `--json`/退出码已实现并通过门禁
> （`cargo fmt/clippy/test`；10 项 CLI 单元测试 + 18 项集成测试，见
> [`launcher/cli/tests/cli.rs`](../../launcher/cli/tests/cli.rs)）。验证环境为 macOS arm64 本机；
> Windows 未编译验证（本就不在 W1 支持范围）。`cargo run -p kiarabot-launcher -- <命令>` 需先准备
> Rust 工具链（见[工具链规范](../spec/toolchain.md)）。`scripts/quality/check-launcher.sh` 已随 W1
> 提供（封装 fmt/clippy/test），但 launcher 尚未接入 `./scripts/check-toolchain.sh` 与 CI。

## 11 稳定错误码

错误码唯一来源是 [`launcher/core/src/error.rs`](../../launcher/core/src/error.rs)。字符串形式
（`ErrorCode::as_str`，snake_case）是 CLI JSON 与测试的一部分，未附兼容性说明不得改名；人类可读
文本放 `LauncherError::detail`，不得包含秘密。启动器错误码**只属于外层**，不得替换或改写 Core
稳定错误码，只能作为上下文报告。

| 分组 | 稳定码 |
| --- | --- |
| 平台与环境 | `platform_unsupported`、`environment_missing` |
| 路径 | `path_invalid`、`path_not_writable` |
| 安装状态 | `state_missing`、`state_malformed`、`state_unsupported_schema`、`state_write_failed`、`state_step_blocked`、`state_unknown_outcome`、`state_not_resumable` |
| 资源清单 | `manifest_malformed`、`manifest_unsupported_platform`、`manifest_path_unsafe`、`manifest_file_missing`、`manifest_size_mismatch`、`manifest_digest_mismatch`、`manifest_symlink_rejected`、`manifest_read_failed` |
| 实例锁 | `instance_lock_busy`、`instance_lock_failed` |
| 后端 | `backend_unavailable`、`backend_version_too_old`、`backend_command_failed`、`backend_not_implemented` |
| 通用 | `usage_invalid`、`io_failed`、`random_failed` |

`LauncherError` 保留底层 `source` 供诊断，但 `Display` 只输出 `错误码: 脱敏说明`；诊断包/日志同样
不得包含 token、密码、私钥、bootstrap 凭据或消息正文。

## 12 安全边界

- **秘密不落地**：安装状态、日志、CLI 输出、诊断包不含口令/token/私钥/QQ 登录材料；未来密码与
  密钥使用 OS 安全存储或严格私有文件，CA 私钥与业务进程凭据分离；
- **数据所有权**：启动器不写业务库、不建第二套中央状态；业务数据只属于六服务各自 owner；
- **生命周期所有权**：只停止自己登记/拥有并核对过实例 UUID、进程启动标识的资源，不按进程名或
  端口杀进程，不接管外部 NapCat/系统 PG/其他 Docker 资源；
- **资源边界**：清单路径安全 + 符号链接拒绝，防止解包越界覆盖数据目录；staging 先校验后安装；
- **权限不代理**：本机安装接口不成为业务权限后门；未来浏览器模式安装操作需要独立本机会话与
  Origin/CSRF 防护，默认不暴露通用安装 HTTP API，远程业务页/NapCat WebUI 不获得启动器 shell、
  任意文件访问或任意进程执行能力；
- **TLS 不降级**：不得以全局忽略证书错误、`verify_none` 或关闭 WSS 校验换取"能连上"；WebView
  信任方案（本实例证书 pinning/一次性本机信任）属 L0 PoC，当前未实现；
- **诊断脱敏**：本地诊断只报告路径、错误码与修复建议，不回显秘密或原始异常正文；
- **命令执行边界**：外部命令只经 `CommandRunner` 直接执行（不经 shell、stdin 关闭、输出有界
  截断），安装计划只含占位路径与命令预览，不含口令/root key/token；dry-run 不执行命令、不写状态。

## 13 测试与质量

- `core` 共 93 项模块内联单元测试与 1 项集成测试：覆盖三平台数据目录解析、私有目录
  `0700`、平台矩阵、清单路径安全/摘要/大小/符号链接、单实例锁 busy/损坏 owner、状态机正常/幂等/
  损坏/未知阻塞路径、诊断严重级与磁盘阈值等；`launcher/core/tests/install_flow.rs` 串起
  “清单校验 → 获取实例锁 → 状态机推进 → 崩溃恢复”的集成路径；
- `backend` 共 23 项测试，注入脚本化 `CommandRunner` 假实现，覆盖 docker/compose 缺失、版本过旧/
  无法解析、context、项目名、计划步骤顺序与命令预览；**不访问网络、不运行真实 Docker**；
- `cli` 共 10 项单元测试 + 18 项集成测试，使用 `std::process::Command` 与 `CARGO_BIN_EXE_` 覆盖
  version 冻结文档、未安装/可恢复/中断阻塞 status、损坏状态错误、doctor JSON 稳定性、dry-run 计划
  输出、无副作用与退出码；
- W1 最终门禁（Lead 在 macOS arm64 本机实际运行）：`cargo fmt --check`、`cargo clippy --workspace
  --all-targets -- -D warnings`、`cargo test --workspace` 全部通过（共 145 项：core 93+1、
  backend 23、cli 10+18）；Windows 目标未编译验证；
- W1 本机 E2E（Lead 实际运行）：`doctor --json` 在 Docker 引擎未启动时 `overall=warn` 并带
  remediation、退出码 0；`status --json` 未安装时 `installed=false`、退出码 0；遗留 `running` 的
  中断状态只读显示 `unknown_outcome`、退出码 3 且状态文件 sha256 不变；`install --dry-run` 输出
  14 步且零副作用，合法清单 3 个文件/89 字节校验通过，篡改清单返回 `manifest_size_mismatch`、
  退出码 1；
- 所有测试使用 `tempfile` 与注入环境，不依赖系统时间或本机绝对数据目录；
- 质量命令（在 `launcher/` 下运行，固定工具链见[工具链规范](../spec/toolchain.md)）：

```bash
cd launcher
cargo fmt --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
```

- 仓库封装脚本 [`scripts/quality/check-launcher.sh`](../../scripts/quality/check-launcher.sh) 依次执行
  上述三项（缺 `cargo` 时明确失败）；必须单独运行，因为统一检查不覆盖 launcher；
- **本阶段未接入** `./scripts/check-toolchain.sh` 与 CI：统一检查不覆盖 Rust/launcher，CI 也没有
  launcher job；接入统一检查/CI 属于后续发布阶段任务。不得声称 launcher 已纳入统一质量门禁。

## 14 W1 已实现 / 未实现清单

已交付（以代码为准；W1 在 macOS arm64 本机验证，Windows 未编译验证）：

- Rust workspace（`launcher/Cargo.toml`、`launcher/Cargo.lock`、`rust-toolchain.toml`、
  `.gitignore` 忽略 `launcher/target/`）与质量入口 `scripts/quality/check-launcher.sh`
  （未接入统一检查/CI）；
- `kiarabot-launcher-core`：
  - 稳定错误码（28 个 snake_case 码）、`LauncherError` 脱敏详情；
  - 平台矩阵与 `Platform`/`Os`/`Arch`/`SupportLevel`；
  - `Environment`/`DataPaths` 三平台数据目录解析、幂等布局创建、Unix `tls`/`secrets` `0700`；
  - 安装状态机 schema v1：阶段/步骤、原子持久化（fsync+rename、`0600`）、校验、崩溃时
    `running → unknown` 阻塞恢复、禁止盲重跑；
  - 发布资源清单 schema v1：解析（8 MiB 上限）、平台/重复/摘要校验、staging 大小/SHA-256/路径
    安全/符号链接拒绝、流式摘要；
  - Unix `flock` 单实例锁与 `read_owner` owner 描述；
  - `doctor` 本地诊断（平台/目录/磁盘/状态）、`random_hex`、UUIDv4 实例 ID；
- `kiarabot-launcher-backend`：可注入 `CommandRunner`（无 shell、输出有界）、`SystemRunner`、
  `ComposeBackend` 只读检查（docker/compose ≥2.24/context/project）与 dry-run `InstallPlan`
  （四库逐库、identity bootstrap、分阶段启动顺序、命令预览不含秘密）；`LifecycleBackend` 只有
  `check` 与 `install_plan`；
- `kiarabot-launcher` CLI：`doctor`/`status`/`install --dry-run`/`version`、`--json` 冻结结构、退出码
  0/1/2/3 与 `{"error":{code,detail}}`；`install` 无 `--dry-run` 与 `--backend native` 明确返回
  `backend_not_implemented` 退出码 3，`--manifest`/`--staging-dir` 可触发 staging 校验。

未实现（不得在 README/文档/对话中当作可用）：

- 真实安装执行（`install` 无 `--dry-run` 一律返回 `backend_not_implemented`）与 Native 后端规划；
- Tauri 2 桌面壳、托盘、单实例二次启动激活窗口、受限 native IPC；
- 本机 HTTPS 网关、WebView TLS 信任/证书 pinning、同源静态托管与 API/WS 代理；
- 真实的 Compose 安装/启停/备份/升级执行（`up -d`、初始化命令、容器读取与停止）、命令超时/
  取消与输出脱敏执行链路；当前只有只读检查与 dry-run 计划；
- NativeBackend（内置私有 PG、Python 运行时、六服务原生进程）与 macOS/Linux 原生安装包；
- 安装向导与编排：证书/私有 PG 集群/四库 schema/初始身份授权/配置发布的真实执行；
- NapCat 引导安装与 QQ 接入向导、Adapter 绑定/凭据交付闭环；
- Windows 平台层（DACL/reparse point、Job Object、文件安全语义、实例锁）；
- 三平台安装包、签名、公证、SBOM、自动更新/回滚、升级迁移；
- `release-state.json` 的写读流程、备份/恢复 CLI、诊断包导出；
- launcher 接入统一检查/CI 与发布流水线。

## 15 桌面原生试用版（scripts/desktop，W2/W3，2026-11-08）

> **状态**：本机 macOS arm64 原生试用栈（W2 安装/编排/网关 + W3 业务闭环）已由 Lead 真实验收；
> **真实 QQ 单账号/单会话已验证（2026-11-09）**：用户扫码登录后，指定会话入站消息 → 插件回复 →
> adapter OneBot 发送成功（OneBot message_id=270851872）；三平台与 L2-09 完整矩阵未验证，KiaraBot 不代扫码。
> 本节记录试用版与 W1 Rust launcher 的关系和最终事实；完整技术方案、里程碑与证据见
> [desktop-trial-wave2.md](../plans/desktop-trial-wave2.md)、运维命令见
> [scripts/desktop/README.md](../../scripts/desktop/README.md)。
>
> 本节只登记事实，不改变 §1–§14 的 W1 契约与未实现清单。**W1 的 Tauri 壳、安装包、真实 Compose
> 安装与 NativeBackend 仍未实现**（W4 L0 已有 `launcher/desktop` 壳/信任 PoC，见 §16；W1 范围与
> 平台矩阵未变）；“Native 本机先行”是实施顺序调整（先交付本机原生可用栈），
> 不改变方案文档 L0–L5 的目标与验收口径。

### 15.1 定位与边界

`scripts/desktop/` 是**外层运维/桌面模块**，不是第七个业务服务，也不进入六服务内部调用链：它用
Python 标准库 + 既有目标栈构建产物，在本机安装/启动/停止六服务（本批实际为 PostgreSQL + 五个服务；
Plugin Host 进程未启动）+ 本机同源 HTTPS 网关 + 面板，并通过 Control API/官方离线工具完成业务闭环。

| 维度 | 本机试用版（scripts/desktop） | W1 Rust launcher（launcher/） |
| --- | --- | --- |
| 定位 | 可运行的本机原生试用实现（安装/启停/网关/业务闭环） | 外层契约与只读 CLI（诊断/dry-run 计划/安装状态机） |
| 语言/入口 | Python 3.11（`kiarabot.py`、`provision.py`、`chain.py`、`tests/e2e_real_stack.py`） | Rust workspace（`kiarabot-launcher` CLI，145 测试） |
| `install-state.json` | 写入 schema v1（`backend=native`、11 步） | 只读兼容校验；不写业务/安装状态以外内容 |
| 生命周期 | `install`/`start`/`stop`/`status`/`doctor`/`gateway`/`smoke`/`publish-configs` | 只有检查与 dry-run 计划；真实启停未实现 |
| 退出码 | 沿用 W1：0 成功 / 1 失败 / 2 用法 / 3 需人工处理（blocked/unknown/未实现） | 同左 |

### 15.2 命令

```bash
# 安装（幂等、可恢复；--retry-blocked 是显式人工重开路径）
python3 scripts/desktop/kiarabot.py install [--data-dir <绝对路径>]
# 启停与状态（start 会拉起 PG/五服务/网关并以真实 probe 确认 readiness）
python3 scripts/desktop/kiarabot.py start|stop|status|doctor|gateway [--data-dir <绝对路径>]
# 一键真实冒烟：install -> start -> 登录 -> 面板/健康/WS -> stop
python3 scripts/desktop/kiarabot.py smoke
# 业务闭环（W3）：账号/安装/实例/精确授权/凭据交付/adapter 绑定
python3 scripts/desktop/provision.py provision --platform-account-id 10001 --data-dir data/desktop
python3 scripts/desktop/chain.py up|down|status|e2e|napcat [--data-dir data/desktop]
# 真栈验收（--fresh 会删除/重建 <repo>/data/desktop，属受控破坏性入口）
python3 scripts/desktop/tests/e2e_real_stack.py [--fresh|--adapter-only|--napcat-setup]
```

`--data-dir` 必须是绝对路径（相对路径按 W1 `path_invalid` 语义拒绝）。退出码与错误码沿用 W1 契约；
`status` 在安装 blocked/unknown 时退出码 3，不盲目重跑。

### 15.3 数据目录

默认 `data/desktop/`（`<repo>/data/desktop`，被 `.gitignore` 忽略；数据根 0700，秘密/私钥/状态
文件 0600）：

```text
data/desktop/
├── install-state.json     # W1 launcher schema v1，backend=native，11 步，0600
├── desktop-owner.json     # 目录归属 marker；非空且无 marker 时拒绝接管
├── config/                # endpoints/installation/enrollment/gateway/服务配置（非秘密）
├── secrets/               # 0700：admin-password、PG 角色密码、identity/model 密钥
│   └── tls/               # 实例 CA、服务/网关叶证书、PG 服务器证书（私钥 0600）
├── postgres/              # 私有 PG cluster 与 socket（仅回环）
├── adapters/              # W3：adapter 实例目录（实例目录 0700）与本地 outbox（非秘密）
├── chain/                 # W3：fake OneBot/链路状态（非秘密）
├── logs/                  # supervisor/服务/网关日志（脱敏）
└── run/                   # processes.json / gateway.json（自有进程登记）
```

- **与 W1 `DataPaths` 的差异**：试用版把 TLS 材料收敛到 `secrets/tls/`（而非数据根 `tls/`），
  且不创建 `host/`、`packages/`、`backups/`、`instance.lock`、`release-state.json`；这些已在本节
  与试用方案中登记为“桌面原生试用版”约定/未实现项，**不改变 W1 契约**；
- **兼容性已验证**：`build/lt-lead/debug/kiarabot-launcher status --json --data-dir "$PWD/data/desktop"`
  返回 `installed=true`、`phase=complete`、11/11 步 succeeded、`backend=native`（§15.6 复跑记录）；
- 安装成功不代表业务可用；业务登录/授权/消息闭环以真实 readiness 与 fake OneBot/真实 QQ 结果为准。

### 15.4 端口与网关 / CA 信任

默认全部绑定 `127.0.0.1`，端口被占用时在 +32 有界窗口回退，最终值以
`data/desktop/config/endpoints.json` 与 `status` 为准（本机验收实例回退 +2：网关 **8445**、Control
**18445**、PG **55434** 等；默认值为 8443/18443/55432）：

| 用途 | 默认端口 |
| --- | --- |
| 本机同源网关 HTTPS | 8443 |
| Control HTTPS / probe | 18443 / 56041 |
| Identity gRPC / probe | 56001 / 56002 |
| Runtime gRPC / probe / bridge | 56011 / 56012 / 56013 |
| Scheduler gRPC / probe | 56021 / 56022 |
| Model gRPC / probe | 56031 / 56032 |
| 私有 PostgreSQL | 55432 |
| NapCat WebUI / OneBot WS（容器，仅回环） | 6099 / 3001 |

- 浏览器只访问一个源 `https://localhost:<gateway>`：`/` 托管 `panel/dist`，`/api/*`、`/health/*`
  反代 Control HTTPS，`/ws/*` 逐字节隧道并保留浏览器 `Origin`（Control `websocket_origins` 精确
  匹配该 HTTPS origin）；网关只做静态托管与代理，不缓存权限、不写业务数据；
- 实例 CA：`data/desktop/secrets/tls/ca.pem`，`CN=KiaraBot Desktop Instance CA`（10 年）；服务/网关
  叶证书试用期 30 天（**轮换未实现**）；PG 使用独立自签服务器证书。Lead 验收时为方便浏览器访问，
  验收时曾把当时实例的 CA **手动导入本机 login keychain**（人工步骤，可按需移除）；脚本不自动导入系统信任，也不使用
  `verify_none`/忽略证书错误绕过验证；
- 默认不暴露公网、不支持远程/多用户；本机单用户试用。

### 15.5 插件、Host 与 NapCat 人工步骤

- **外部插件 vs Host 托管**：本批 Plugin Host 进程未启动；插件实例为 `externally_managed`，
  由 `chain.py` 以部署运维身份启动真实 SDK Runner 并连接真实 PluginBridge。Host-managed 插件路径
  依赖的 Runtime→Host 部署映射缺口（G5）未补，属后续任务；Host 证书/`host_id`/Runtime allowlist
  材料已预生成但不启用 Host；
- **NapCat**：独立可选组件，不进入 KiaraBot 源码/默认安装包。本机人工步骤：
  1. `python3 scripts/desktop/tests/e2e_real_stack.py --napcat-setup`（准备容器并打印 WebUI URL；
     若本机 colima/docker 未运行需先启动）；
  2. 打开 WebUI `http://127.0.0.1:6099/webui/`，密码在 `data/napcat-qq/webui-password`（0600），
     用手机 QQ **扫码/设备验证**（用户完成，KiaraBot 不代扫、不保存 QQ 密码）；
  3. `python3 scripts/desktop/chain.py napcat --data-dir data/desktop` 读取真实 `self_id`（状态
     `awaiting_user_login` 表示仍需扫码）；
  4. `python3 scripts/desktop/provision.py provision --platform-account-id <self_id> --data-dir data/desktop`；
  5. `python3 scripts/desktop/chain.py up --source napcat --data-dir data/desktop`；
  6. 用户指定测试会话后只观测收发，不自动外发消息。
  **真实 QQ 单账号/单会话已验证（2026-11-09）**（见 §15.5 证据）；“WebUI HTTP 200”不等于 QQ 在线。

### 15.6 已验证 / 未验证 / 未实现

**已验证（Lead 验收 2026-11-08，本机 macOS arm64；耗时/rc 来源见试用方案 §7.3）**：

- `e2e_real_stack.py --fresh` rc=0（约 53.4s）；同数据目录幂等复跑 rc=0（约 44.6s）；`--adapter-only`、
  `--napcat-setup` rc=0；
- fake OneBot 闭环：真实 adapter → 真实 Runtime AdapterBridge → 真实 `plugins/local-reply` 插件
  （SDK Runner / 真实 PluginBridge）→ Action → fake 平台收到 `收到：hello-desktop-w3-1`，`replies=1`；
- W3 C++ targeted CTest 通过（Lead 记录）：control `p12_control_owner_gateway`/
  `p12_bootstrap_delivery_e2e`/`p12_secret_delivery`/`p04_control_auth_https`；runtime
  `p05_postgres_bootstrap_delivery`/`p05_runtime_bootstrap_delivery`/`p12_bootstrap_delivery_e2e`；
  identity `p04_identity_offline_assignments`/`p04_identity_bootstrap_offline_assignments` 等；
- 文档收口时本地复跑：`.venv/bin/python -m pytest scripts/desktop/tests -q` → **148 passed, 4 skipped**
  （11.78s）；launcher 兼容读取 rc=0（见 §15.3）。

**已验证（2026-11-09，单账号/单会话）**：真实 QQ 扫码登录 self_id=3461773261（Mirai），指定会话入站
消息 → local-reply 插件 → adapter 经 OneBot 发送成功（action `1faa6e75…` terminal，message_id=270851872）。

**未验证**：三平台真实 QQ、L2-09 完整矩阵（换号/失效 Token/丢 ACK/断线重启）；Windows/Linux 平台。

**未实现（不得当作可用）**：托盘/多窗口/安装向导、`.app`/安装包/签名/公证（W4 L0 只有单文件
ad-hoc 样机，见 §16）、证书轮换
（30 天叶证书到期需重装/重生成）、备份/恢复/升级/卸载、Host-managed 插件路径（G5）、Windows/Linux、
target 契约状态翻转（`adapter-bindings`/`plugin-state`/`instance bootstrap delivery` 仍
`not_implemented`）、CI 接入；Compose 后端真实安装仍属 L1。

### 15.7 与 W1 实施顺序的关系

方案文档先 Compose 过渡版、后 Native 正式版；本批为尽快获得本机可用闭环，选择 **Native 本机先行**
（仅 macOS arm64），Compose 真实安装仍按 L1 推进。这是实施顺序调整，不改变 L0–L5 目标、平台矩阵与
验收口径；W1 的 Rust launcher 契约（数据目录/状态机/错误码/CLI）仍是唯一已冻结契约来源，试用版
只作为其“Native 本机试用”实现，不新增第二套安装状态语义。

## 16 L0 桌面壳 PoC（launcher/desktop，W4，2026-11-09）

> **状态**：本机 macOS arm64 上 **L0-01/L0-04 壳 PoC 已验证**（Tauri 2 壳加载同源网关并在
> WKWebView 内完成真实登录/REST/WSS 自检）；L0-03 信任工具与 L0-06 签名/资源样机**部分完成**
> （ad-hoc 签名/资源样机通过，Developer ID 签名/公证外部阻塞）。本节只登记 L0 事实，**不是三平台/
> 安装包/发布验收**；W4 任务状态由规划员/Lead 回填任务拆分文档。平台支持级别以 §4 与
> [`deploy/desktop/platform-matrix.md`](../../deploy/desktop/platform-matrix.md) 为准，不因本节改变。

### 16.1 壳工程与运行方式

- 工程：`launcher/desktop/`（独立 Cargo 项目，`Cargo.toml` 内空 `[workspace]`，不加入 `launcher/`
  workspace；`Cargo.lock` 已生成）。版本：Tauri 2.12.5、tauri-build 2.7.4、wry 0.57.1、tao 0.37.2；
  Rust stable 1.99.1；macOS 26.6.2 arm64 系统 WKWebView（WebKit 21624）。`bundle.active=false`
  （PoC 不产安装包）。
- 行为：创建单窗口加载外部 URL `https://localhost:8443`（`--gateway-url` 可覆盖）；`--self-test`
  模式在 WebView 内执行 login → `/auth/me` → 授权读（`/api/v1/health` 组件列表）→ WSS `/ws/health`
  （`RESOURCE_CATALOG/control` scope）自检，再通过唯一 IPC 命令 `report_selftest` 回传结果并退出。
- 安全边界：仅 1 个 IPC 命令；capability `remote.urls` 仅 `https://localhost:8443` 与
  `https://127.0.0.1:8443`；无 shell/任意文件/任意进程 IPC；管理员密码从 0600 文件读入内存后注入
  JS，仅用于一次登录，不写日志/argv/结果；TLS 校验不关闭。
- 命令（工具链前置见 §13 与[工具链规范](../spec/toolchain.md)）：

```bash
# 直接运行（cargo 工程目录内）
export RUSTUP_HOME=$PWD/build/rust-home CARGO_HOME=$PWD/build/cargo-home
export PATH="$CARGO_HOME/bin:$PATH" CARGO_TARGET_DIR=$PWD/build/tauri-target
cd launcher/desktop && cargo run -- --self-test     # 正常窗口模式：cargo run

# 或从仓库根运行封装脚本（运行 + 结果字段校验）
tests/launcher/run-l0-selftest.sh
```

运行细节、选项与安全边界见 [tests/launcher/README.md](../../tests/launcher/README.md)。

### 16.2 自检结果（已验证，2026-11-09，本机 macOS arm64）

`tests/launcher/run-l0-selftest.sh` rc=0；`data/desktop/run/l0-selftest.json`（0600）关键字段：

| 字段 | 实测值 |
| --- | --- |
| `outcome` / `webview_loaded` | `passed` / `true` |
| `login` / `me` / `list_read` | 200 / 200 / 200（`list_read.items=4` 个 health 组件） |
| `websocket` | `channel=health`、`status=ready`、`session_ready=true` |
| `elapsed_ms` / `errors` | 593 / `[]` |
| TLS | 未降级（WebView 真实校验证书；实例 CA 由用户一次性信任） |

限制：`/ws/control` 聚合频道未实现（按 asyncapi 返回 1011；自检用 `/ws/health`，回退未触发）；
单窗口；无安装包/公证。

### 16.3 信任工具（L0-03）

```bash
python3 scripts/desktop/kiarabot.py trust-ca --json [--timeout 10] [--dry-run]
python3 scripts/desktop/kiarabot.py untrust-ca --json [--yes] [--dry-run]
security verify-cert -c data/desktop/secrets/tls/gateway.pem
```

- `trust-ca`：先 `security verify-cert` 检测；已信任则返回 `trusted` 且不重复导入。需要导入时执行
  `security add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db <ca.pem>`，以独立
  进程组 + `--timeout`（默认 6s）硬边界；超时/需人工授权返回 `interactive_authorization_required`
  （退出码 3）而不是挂死。本机由用户一次性授权后验证成功（`verify-cert` 通过、系统 curl 200）。
- `untrust-ca`：只移除本实例 CA 的信任设置，默认 dry-run，`--yes` 才执行；**本次真实移除未执行**，
  卸载/信任清理验收归 L5-06。
- 边界：仅本实例 CA；不关闭/忽略 TLS。PoC-only 端点 `POST/GET /__l0_selftest`（loopback-only、
  字段白名单、0600 原子写）只供 L0 自检回传，不是产品默认面。命令细节见
  [scripts/desktop/README.md](../../scripts/desktop/README.md)。

### 16.4 网关同源 PoC 的实现路径偏离（L0-02）

设计建议新增 `launcher/desktop/gateway/`†；本次 L0-02 的同源网关能力实际复用
[`scripts/desktop/gateway.py`](../../scripts/desktop/gateway.py)（W2 实现：`panel/dist` 静态/SPA、
`/api/*` 反代 Control、`/ws/*` 逐字节隧道并保留 Origin），Tauri 壳作为其 WebView 客户端。公开 URL
（`https://localhost:8443`）、同源与认证语义与设计 §6 一致；路径偏离不改变契约或平台矩阵，记录为
W4 路径选择。

### 16.5 签名与资源装载样机（L0-06，部分完成）

- **ad-hoc 签名通过**：`codesign --force --deep -s -` exit 0；`codesign --verify --deep --strict`
  valid；`codesign -dv` 显示 `Signature=adhoc`、`TeamIdentifier=not set`。
- **Gatekeeper/公证外部阻塞**：`spctl -a -vv` → `rejected`；本机无 Apple Developer ID
  （`security find-identity` 为 0）。`.app` 打包、嵌套可执行签名与公证属 L3-07/L5-08，发布验收未通过。
- **资源装载样机通过**：`env -i PATH=/usr/bin:/bin` 下六服务 + `kiarabot-identity-bootstrap --help`
  exit 0；PG 16.4 / OpenSSL 3.5.0 版本命令正常；`otool -L` 仅系统库；Adapter venv import 通过。
- **不可分发项**：Adapter venv 的 `bin/python` 是指向 uv 绝对路径的符号链接，不能作为随包运行时
  （L3-03 输入）；干净机器安装、`cargo tauri build`、`.app` 未做。
- 详细命令与输出见 [signing-resource-notes.md](../../deploy/desktop/signing-resource-notes.md)。

### 16.6 未做项与边界

- 托盘、多窗口、受控 native IPC 骨架、安装向导、自动更新均未做（属后续 L0/L1 任务）；
- `.app`/`.dmg` 打包、Developer ID 签名、公证、SBOM 未做（L3/L5）；
- Windows WebView2 / Linux WebKitGTK 的壳与信任未验证（L4-07/L3-07）；三平台未验收；
- `/ws/control` 聚合频道未实现（1011，符合 asyncapi 当前状态）；Electron 回退未触发（macOS 首选
  路径已通过，Windows/Linux 待验证）。

### 16.7 与 W1/W2/W3 的关系

- 本节 PoC **不替代** W1 的 Rust launcher 契约（CLI/状态机/数据目录/错误码仍是唯一冻结契约），也
  **不替代** W2/W3 的 `scripts/desktop` 原生试用栈（supervisor/网关/业务闭环仍由它提供）；
- Tauri 壳是 `scripts/desktop` 同源网关的客户端：W2/W3 负责服务与网关，L0 只证明 WebView 能真实加载
  并完成认证链路；
- L0 结论仅在本机 macOS arm64 成立，不改变平台支持级别（§4 与平台矩阵）与 L0–L5 验收口径；
- W4 任务状态（L0-01/02/03/04/06）由规划员/Lead 在任务拆分文档回填，本节只记录事实。

## 17 相关文档

- [跨平台启动器与可安装应用实施方案](../plans/cross-platform-launcher.md)：产品目标、L0–L5 阶段、
  目录/数据隔离、安装流程、NapCat 接入与验收边界；
- [任务拆分文档](../plans/cross-platform-launcher-tasks.md)：L0–L5 任务目录与 W1 冻结任务说明；
- [平台支持矩阵与 WebView/依赖差距清单](../../deploy/desktop/platform-matrix.md)：L0-05 三平台矩阵、
  WebView/TLS 现状与差距任务归属；
- [macOS 签名/资源装载样机记录](../../deploy/desktop/signing-resource-notes.md)：L0-06 结论、
  外部阻塞与 L3/L5 输入；
- [L0 桌面壳自检说明](../../tests/launcher/README.md)：`launcher/desktop` 运行/自检命令与安全边界；
- [桌面原生试用版方案](../plans/desktop-trial-wave2.md)：W2/W3 里程碑、验收矩阵与证据；
- [桌面业务链路缺口报告](../plans/desktop-messaging-gaps.md)：Control API/契约缺口与最小补齐任务；
- [scripts/desktop/README.md](../../scripts/desktop/README.md)：试用版运维命令、端口、trust-ca 与
  NapCat 步骤；
- [架构总览](../architecture.md)：外层运维/启动器在整体架构中的位置（§2/§3）；
- [工具链规范](../spec/toolchain.md)：Rust stable 通道与当前实际版本记录、launcher 检查命令；
- [任务与文档同步流程](../spec/task-workflow.md)：文档影响判断与交付要求；
- [Plugin Host 模块](host.md)：受管插件进程与 Host 维护边界；
- [基础设施模块](infrastructure.md)：PG schema/初始化、部署材料与运维约束。
