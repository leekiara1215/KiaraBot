# 跨平台启动器任务拆分（L0–L5、W1 冻结任务与 W2/W3/W4 实施记录）

> **文档定位**：本文是 [`cross-platform-launcher.md`](cross-platform-launcher.md) 的可执行任务拆分。
> 设计文档是**唯一设计来源**（决策、边界、错误语义、平台范围与验收目标），本文只回答“拆成哪些
> 任务、各写哪些路径、依赖谁、怎么验收、何时同步文档”。本文不新增设计目标，也不把设计写成已实现。
>
> **设计来源**：[`docs/plans/cross-platform-launcher.md`](cross-platform-launcher.md)（563 行，
> 2026-11-08 提案，设计代码基点 `5366d094`）。
> **任务起点**：`HEAD 138d33df`，分支 `feat/cross-platform-launcher`；本批次只执行 W1。
> **实施状态（2026-11-08 回填）**：W1 已由 Lead 在 macOS arm64 本机（分支
> `feat/cross-platform-launcher` 工作树，无 commit）完成并验收：`cargo fmt --check`、
> `cargo clippy --workspace --all-targets -- -D warnings`、`cargo test --workspace` 全部通过
> （共 145 项测试），`scripts/quality/check-launcher.sh` PASS，CLI E2E 已验证 0/1/2/3 退出码与
> 零副作用 dry-run。§9 状态为实施后回填事实；本文仍不代表 L0–L5 已实施。
> **W2/W3 本机试用版（2026-11-08）**：Native 先行试用栈与 fake OneBot 真栈闭环已交付并验收，
> 记录见 §14；L1/L2/L3 仅部分任务标“部分实现（W2/W3 trial）”，L4/L5 保持待开始，均不构成
> 整体验收。
> **W4 L0 桌面 PoC（2026-11-09）**：Tauri 壳真链自检、实例 CA 信任导入/清理、平台矩阵冻结与
> 签名/资源装载样机已回填；L0 6 条中 4 条完成、2 条部分完成（L0-01、L0-06 外部阻塞），详见 §15。
> **写入范围**：本文件是本次唯一写入的仓库文件；W1/W2/W3/W4 状态已按验收事实回填，其余 L 任务
> 按各自冻结范围执行；本文仍不代表 L1–L5 整体验收。

## 1. 文档定位、编号与冻结规则

### 1.1 本文与设计文档的关系

- **唯一设计来源**：[`cross-platform-launcher.md`](cross-platform-launcher.md)。平台范围（Windows 11
  x64、macOS 13+ 双架构、Linux x86_64 起步）、产品边界、TLS/同源方案、NapCat 接入顺序、
  证书/更新/备份/卸载语义，均以设计文档为准，本文不复述也不改写。
- **本文职责**：把设计文档 §4–§9 与 §10 拆成可执行任务（L0–L5，共 47 条），并把本分支实际执行
  的 W1（12 条）冻结到“允许修改的文件 + 验收命令 + 文档同步”级别；W1/W2/W3 实施后回填状态与
  证据（§9、§14）。
- **不构成承诺**：设计文档中的支持范围、工期、平台能力都是产品目标；L0/L4/L5 仍为“待开始”，
  L1/L2/L3 部分任务为“部分实现（W2/W3 trial）”（§14.6），W1 状态见 §9.0。任务完成只能以对应
  验收证据（命令输出/测试记录）为准，不能以本文存在或代码骨架存在推导为“已实现”。
- **遵守的规范**：[`AGENTS.md`](../../AGENTS.md)、[`docs/spec/task-workflow.md`](../spec/task-workflow.md)
  第 1 节任务模板与第 4–5 节文档同步规则、[`docs/spec/toolchain.md`](../spec/toolchain.md)、
  [`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

### 1.2 编号规则

| 编号 | 含义 | 执行边界 |
| --- | --- | --- |
| `L0-xx` | 产品 PoC 与兼容基线（Tauri 样机、同源/TLS 信任、三平台差距） | 设计 §10 L0；只做隔离样机，不改业务实现 |
| `L1-xx` | 可恢复初始化与三平台容器启动器（Compose 后端） | 设计 §10 L1；不改业务规则 |
| `L2-xx` | NapCat 与开箱业务流程（账号/绑定/凭据/插件闭环） | 设计 §10 L2；不越过 AdapterBridge/Core 边界 |
| `L3-xx` | macOS/Linux 原生后端（CMake install、NativeBackend、PG/Python/网关打包） | 设计 §10 L3 |
| `L4-xx` | Windows 原生闭环（§8 B 平台层、MSVC、安装包） | 设计 §10 L4 |
| `L5-xx` | 正式发布与维护（release CI、签名、SBOM、升级/备份/卸载） | 设计 §10 L5 |
| `W1-xx` | 本分支（`feat/cross-platform-launcher`）实际执行的冻结任务 | 只交付启动器核心 + CLI，不含壳/信任/真实安装 |

- 编号永不复用；任务取消时保留编号并注明“取消（原因）”。
- 每个 L 任务开工前，按 §10.3 规则重新冻结允许文件与依赖版本后再改代码。
- `†` 表示任务拆分时**建议新增的路径**；W1-10/11/12 已落地（如 `docs/modules/launcher.md`、
  `deploy/desktop/`、`scripts/quality/check-launcher.sh`），以工作区实际状态为准；未标 `†` 的路径均已在
  当前工作区核实存在。

### 1.3 状态词表与验证入口标记

| 状态 | 含义 |
| --- | --- |
| 已完成 | 验收命令已真实运行通过，并有可复现输出记录 |
| 部分完成 | 任务的主要 PoC/子集已真实运行，但验收要点中仍有未交付部分；不得写成已完成 |
| 部分完成/外部阻塞 | 已完成可验证部分，剩余验收依赖外部条件（签名身份、runner、公证等），不是代码未做 |
| 进行中 | 已有部分产物落盘，但验收命令尚未全部通过或未集成 |
| 部分实现（W2/W3 trial） | 该任务的**本机 macOS arm64 子集**已在本轮真实运行验证；Compose/打包/真实 QQ/三平台等整体验收未通过，不得据此说任务完成 |
| 待开始 | 尚未产生实现产物；或只有接口占位 |
| 未实现/未验收 | 明确不在当前批次范围（见 §12） |

验证入口一律写成“真实存在的命令”或显式标 **待实现**；不把尚不存在的脚本写成可直接执行。
本轮基线回归入口（真实存在）：`cmake --preset full-locked -DCMAKE_EXPORT_COMPILE_COMMANDS=ON`、
`cmake --build --preset full-locked --parallel 4`、
`ctest --preset full-locked --no-tests=error --output-on-failure`、
`python3 scripts/quality/check-dependency-lock.py`、`python3 scripts/quality/check-architecture.py --inner`、
`./scripts/check-toolchain.sh`；面板入口 `npm --prefix panel run lint|test|build|check:contracts`；
适配器入口 `adapters/nonebot/.venv/bin/python -m pytest -q adapters/nonebot/tests`。
launcher 入口（W1 已实测通过）`cd launcher && cargo fmt --check` /
`cargo clippy --workspace --all-targets -- -D warnings` / `cargo test --workspace`，以及
`scripts/quality/check-launcher.sh`（PASS，含 `--locked`）；复跑需 rustup（`stable` 通道，当前解析
1.99.1）与 rustfmt/clippy 组件（§10.2）。

### 1.4 每项实现前的冻结规则（task-workflow §1）

任何任务开工前必须先在本文件中写清并冻结：

1. **允许修改**的精确文件/目录（含“建议新增”标注）与**禁止修改**目录；
2. 契约影响：Protobuf/OpenAPI/AsyncAPI 是否涉及；不涉及必须写明“不涉及”及理由；
3. 稳定错误码/退出码/状态名清单与文档唯一来源；
4. 依赖版本、生成命令、构建/测试命令、验收命令；
5. 文档同步清单（必须更新/无需更新及理由/更新顺序/校验命令）。

冻结后若需扩大范围，先改本文件对应任务并报告 Lead，不得直接改契约头文件或 `launcher/core/src/lib.rs`。

## 2. 任务总表

### 2.1 分层统计

| 层 | 任务数 | 覆盖设计章节 | 阶段验收（设计 §10） |
| --- | --- | --- | --- |
| L0 | 6 | §3.2、§4.1、§6、§8A、§11 | Tauri 同源页面登录、REST/WSS 真链路、三平台差距与平台清单 |
| L1 | 10 | §3.3、§4.3、§5、§8A、§8C | 干净目录首装、断电恢复、二次双击、中文/空格目录、无引擎等故障矩阵 |
| L2 | 9 | §7、§8D | fake OneBot 全自动 → 三平台真实 QQ；不泄密、不重复未知 Action |
| L3 | 7 | §4.2、§5.3、§8B/§8C | 隐藏开发机 PATH 后原生安装、重启、QQ 接入、睡眠/证书恢复 |
| L4 | 7 | §8B | 无 WSL/Docker 的干净 Windows 11 全链路；PID 复用/崩溃/UNACL 等 |
| L5 | 8 | §9、§8C、§11 | 签名包离线/在线安装、轮换、保数据卸载重装、升级中断恢复 |
| **合计** | **47** | 设计 §4–§9、§10、§11 | 每层结论必须来自命令输出/测试记录，不能来自静态页面 |

> **当前统计（2026-11-09）**：L0 6 条中 **4 条已完成**（L0-02/03/04/05）、**2 条部分完成**
> （L0-01、L0-06 外部阻塞，见 §15）；L1/L2/L3 中 15 条为“部分实现（W2/W3 trial）”（§14）；
> L4 7 条、L5 8 条未开始。上述状态不改变各层阶段验收结论。

### 2.2 总表（47 条）

| ID | 目标（一句话） | 主要写路径 | 依赖 | 验收入口 | 状态 |
| --- | --- | --- | --- | --- | --- |
| L0-01 | 建隔离样机目录与 Tauri 2 壳骨架（不接真实安装） | `launcher/desktop/`†、`deploy/desktop/`†、`tests/launcher/`† | W1-02 | `tests/launcher/run-l0-selftest.sh` rc=0（W4，§15）；壳内自检 JSON | 部分完成 |
| L0-02 | 本机网关同源静态托管/反代 PoC（`/`、`/api/*`、`/ws/*`） | `launcher/desktop/gateway/`†、`deploy/desktop/`† | L0-01 | `scripts/desktop/gateway.py` + 壳内真链验证（W4，§15）；`/__l0_selftest` PoC | 已完成 |
| L0-03 | 实例专用本地 HTTPS 证书与一次性系统信任导入/清理 PoC | `launcher/desktop/trust/`†、`deploy/desktop/`† | L0-01 | `trust-ca`/`untrust-ca` + `security verify-cert`（W4，§15） | 已完成 |
| L0-04 | Tauri 同源页面真实登录 + REST/WSS 真链路 PoC | `launcher/desktop/`†、`tests/launcher/`† | L0-02、L0-03 | `run-l0-selftest.sh` outcome=passed（W4，§15） | 已完成 |
| L0-05 | 三平台平台矩阵、WebView/依赖差距清单与支持级别冻结 | `launcher/core/src/platform.rs`、`deploy/desktop/platform-matrix.md`† | W1-03 | `deploy/desktop/platform-matrix.md` 242 行 + `cargo test … platform`（W4，§15） | 已完成 |
| L0-06 | macOS 签名/嵌套可执行/Python+PG 资源装载样机与壳选型决策门 | `launcher/desktop/`†、`deploy/desktop/`† | L0-04、L0-05 | `codesign` ad-hoc 通过、`spctl` rejected（外部阻塞，§15） | 部分完成/外部阻塞 |
| L1-01 | 安装状态机扩展到每步 intent/结果与崩溃恢复（UNKNOWN 阻塞） | `launcher/core/src/state.rs`、`launcher/core/tests/`† | W1-04 | cargo 测试（W1 状态机已通过；L1 恢复扩展待实现） | 部分实现（W2/W3 trial） |
| L1-02 | 发布资源下载/staging 完整流程（续传、签名、清理、磁盘诊断） | `launcher/core/src/manifest.rs`、`launcher/backend/src/resources.rs`†、`deploy/desktop/`† | W1-05、L0-05 | cargo 测试 + 本地假 HTTP 服务（待实现） | 待开始 |
| L1-03 | Compose 环境检查、context/project/卷 label 保存与引擎缺失向导 | `launcher/backend/src/compose.rs`（W1-07 已创建）、`deploy/docker/*.Dockerfile`、`deploy/compose.target.yml`（只读参考） | W1-07 | fake `CommandRunner` 测试（待实现） | 部分实现（W2/W3 trial） |
| L1-04 | 安装计划生成：四库逐库、角色分离、身份 bootstrap、分阶段启动 | `launcher/backend/src/plan.rs`（W1-07 已创建）、`launcher/cli/` | W1-07 | `install --dry-run --json`（待实现） | 待开始 |
| L1-05 | 生成实例 CA/叶证书/服务证书/PG TLS 与秘密材料存储 | `launcher/backend/src/certs.rs`†、`deploy/desktop/`† | L1-01、L0-03 | 证书 SAN/权限/卸载清理验收（待实现） | 部分实现（W2/W3 trial） |
| L1-06 | 创建私有 PG cluster 与四库/migration-runtime 角色（逐库记录） | `launcher/backend/src/postgres.rs`†、`scripts/deploy/target-initialize.sh`（复用参考） | L1-05 | `p03_service_database`、`p04_identity_application` | 部分实现（W2/W3 trial） |
| L1-07 | 调用离线 Identity bootstrap，建立首个管理员/平台 peer/精确 assignment | `launcher/backend/src/bootstrap.rs`†、`scripts/deploy/target_host_credential.py`（复用参考） | L1-06 | `p12_bootstrap_delivery_e2e` | 部分实现（W2/W3 trial） |
| L1-08 | 本机网关与 Control Origin/浏览器侧 TLS（Compose 版） | `deploy/docker/panel-nginx.conf.template`、`deploy/docker/panel.Dockerfile`、`deploy/compose.core.yml` | L0-02、L1-04 | `npm --prefix panel run build` + 同源验收 | 部分实现（W2/W3 trial） |
| L1-09 | Compose supervisor 启停：readiness、120s 预算、重启上限、停机排空 | `launcher/backend/src/supervisor.rs`†、`launcher/cli/` | L1-03、L1-04 | fake runner 测试 + `docker compose ps` | 部分实现（W2/W3 trial） |
| L1-10 | L1 故障与恢复验收（断电、二次双击、中文/空格、端口、权限、无引擎） | `tests/launcher/`†、`deploy/desktop/`† | L1-01…L1-09 | `tests/launcher/`（待实现） | 待开始 |
| L2-01 | 连接已有 NapCat 的带认证只读诊断（`get_login_info/get_status`） | `launcher/backend/src/napcat.rs`†、`tests/launcher/`† | W1-07、L1-09 | fake OneBot WS（参考 `p07_adapter_e2e`） | 待开始 |
| L2-02 | 引导安装/检测登记所选 NapCat（不捆绑、不改用户 QQ） | `launcher/backend/src/napcat_install.rs`†、`launcher/desktop/`† | L2-01 | 三平台手工验收记录 | 待开始 |
| L2-03 | 创建平台 `qq` Account 与精确资源授权（含必要 Control 接线） | `control/api/`、`api/openapi.yaml`（仅新增端点时）、`panel/src/api/` | L2-02 | `check-openapi.sh` + owner 测试 | 部分实现（W2/W3 trial） |
| L2-04 | 固定 `bootstrap_recipient_id` 登记与 `PUT /adapter-bindings/{accountId}` | `control/api/`、`deploy/control/secret-recipients.example.json`（模板参考）、`launcher/backend/` | L2-03 | `p12_bootstrap_delivery_e2e` | 部分实现（W2/W3 trial） |
| L2-05 | 凭据交付状态展示与 PENDING/UNKNOWN/reissue 恢复 | `launcher/backend/`、`panel/src/views/`、`control/api/` | L2-04 | `p12_bootstrap_delivery_e2e` + 状态回归 | 部分实现（W2/W3 trial） |
| L2-06 | Adapter supervisor 启动注入（环境变量、Token 文件、容器网络） | `launcher/backend/`、`adapters/nonebot/src/kiarabot_adapter_nonebot/__main__.py` | L2-05 | `adapters/nonebot/.../pytest`、`p07_adapter_e2e` | 部分实现（W2/W3 trial） |
| L2-07 | 分层 readiness 与诊断展示（NapCat/WebUI/QQ/OneBot/Bridge） | `launcher/backend/`、`launcher/cli/`、`panel/src/` | L2-06 | `p08_host_bridge_e2e`、`status --json` | 部分实现（W2/W3 trial） |
| L2-08 | 面板向导：账号/绑定/交付/授权/目录/插件/健康（去掉手填 scope） | `panel/src/App.tsx`、`panel/src/main.tsx`、`panel/src/views/p12-live.tsx`、`panel/src/api/`、`panel/src/stream/` | L2-03…L2-07 | `npm --prefix panel run check:contracts` 等 | 待开始 |
| L2-09 | 插件启用 + 指定会话试运行 + 换号/失效 Token/断线/丢 ACK 验收 | `tests/launcher/`†、`adapters/nonebot/tests/` | L2-08 | fake OneBot → 真实 QQ（专用账号） | 部分实现（W2/W3 trial） |
| L3-01 | CMake release/platform 预设、平台源选择、生产 `install()` 与运行库收集 | `CMakePresets.json`、`CMakeLists.txt`、`cmake/` | L1-02 | `cmake --preset full-locked` 基线不回归 | 待开始 |
| L3-02 | 补齐 macOS/Linux/Windows 运行时归档锁与来源（PG server/OpenSSL/wheels/时区/CA） | `dependencies/architecture/`、`scripts/quality/check-dependency-lock.py`（扩展） | L3-01 | `python3 scripts/quality/check-dependency-lock.py` | 待开始 |
| L3-03 | 可重定位 Python 运行时/插件包（CI 锁构建，不复制开发 `.venv`） | `adapters/nonebot/pyproject.toml`、`uv.lock`、`sdk/python/`、`deploy/desktop/`† | L3-02 | `pytest adapters/nonebot/tests` + 打包脚本（待实现） | 部分实现（W2/W3 trial） |
| L3-04 | NativeBackend 生命周期（检查/准备/初始化/启停/备份/升级） | `launcher/backend/src/native.rs`† | L3-01、L1-09 | cargo 测试 + L3-07 | 部分实现（W2/W3 trial） |
| L3-05 | 私有 PG 打包与生命周期（initdb/pg_ctl/pg_dump/pg_restore） | `dependencies/architecture/`、`deploy/desktop/`†、`launcher/backend/src/postgres.rs`† | L3-02、L1-06 | PG 工具版本/备份恢复（待实现） | 待开始 |
| L3-06 | 原生版本机网关与静态面板（TLS 语义与 Compose 版一致） | `launcher/backend/`、`panel/`、`deploy/desktop/`† | L0-02、L3-04 | `npm --prefix panel run build` + L3-07 | 待开始 |
| L3-07 | macOS/Linux 原生安装验收（隐藏 PATH、睡眠恢复、24h 证书、签名） | `tests/launcher/`†、`deploy/desktop/`† | L3-03…L3-06 | `tests/launcher/`（待实现）、`p14_native_single_host` 参考 | 待开始 |
| L4-01 | Windows 进程生命周期：CreateProcessW/受控句柄/Job Object/PID+创建时间 | `core/include/kiarabot/core/runtime/platform/host_process.hpp`、`core/src/runtime/platform/host_process.cpp`、`core/app/host_composition.cpp` | L3-04 | Windows 单测（待 runner） | 待开始 |
| L4-02 | 探针/socket/停止通知适配（受保护本机停止通道，强杀≠drain） | `core/src/runtime/platform/service_process.cpp`、`core/src/runtime/platform/service_config.cpp` | L4-01 | Windows 单测（待 runner） | 待开始 |
| L4-03 | Windows 安全文件/路径层：UTF-16、盘符、长路径、DACL、reparse、句柄独占、原子替换 | `core/src/runtime/platform/service_config.cpp`、`sealed_instance_delegation_source.cpp`、`core/app/identity_bootstrap_main.cpp`、`infrastructure/postgres/migrate/initialize_main.cpp`、`infrastructure/postgres/src/database.cpp`、`infrastructure/identity_crypto/src/key_files.cpp` | L4-02 | `p03_service_database`、`p04_identity_application` 回归 | 待开始 |
| L4-04 | Control 固定 recipient 凭据受控交付的 Windows 等价语义 | `control/api/src/target/secret_file_delivery.cpp`、`control/api/src/target/owner_gateway/bootstrap.cpp` | L4-03 | `p12_secret_delivery`、`p12_bootstrap_delivery_e2e` | 待开始 |
| L4-05 | Adapter Windows 安全文件（DACL 校验）与 Token 文件/停止适配 | `adapters/nonebot/src/kiarabot_adapter_nonebot/bridge.py`、`__main__.py`、`adapters/nonebot/tests/` | L4-03 | `pytest adapters/nonebot/tests`（POSIX）+ Windows（待 runner） | 待开始 |
| L4-06 | MSVC 构建、Windows 平台源选择与运行库收集 | `CMakeLists.txt`、`CMakePresets.json`、`cmake/` | L4-01、L4-03 | MSVC 构建（待 runner） | 待开始 |
| L4-07 | Windows 原生安装包（NSIS/WebView2）与干净 Win11 全链路验收 | `launcher/desktop/`†、`deploy/desktop/`†、`tests/launcher/`† | L4-04…L4-06 | `tests/launcher/`（待实现） | 待开始 |
| L5-01 | release manifest 记录跨组件兼容范围并拒绝混装版本 | `deploy/desktop/`†、`launcher/core/src/manifest.rs`、`launcher/backend/` | L4-07 | cargo 测试 + manifest 生成脚本（待实现） | 待开始 |
| L5-02 | 证书续期/轮换受控流程（CA/叶、allowlist、PG TLS、计划内短停机） | `launcher/backend/src/certs.rs`†、`deploy/desktop/`†、`scripts/`（离线工具，待新增） | L5-01、L1-05 | 轮换剧本验收（待实现） | 待开始 |
| L5-03 | 升级与回滚 CLI（schema 不变路径；schema 升级后禁止只退二进制） | `launcher/cli/`、`launcher/backend/`、`deploy/desktop/`† | L5-01、L3-04 | `tests/launcher/` 升级剧本（待实现） | 待开始 |
| L5-04 | 版本化迁移 CLI 与升级测试（schema 改变的前置） | `infrastructure/postgres/`（迁移 CLI）、`launcher/backend/` | L5-03 | 新增迁移测试（待实现） | 待开始 |
| L5-05 | 协调备份/恢复 CLI（四库+journals+配置+密钥，敏感材料加密） | `scripts/deploy/backup.sh`（参考）、`launcher/backend/`、`deploy/desktop/`† | L5-03、L5-04 | 备份/恢复剧本（待实现） | 待开始 |
| L5-06 | 卸载/重装与信任材料清理（默认保留数据，彻底删除独立显式） | `launcher/desktop/`†、`launcher/cli/`、`deploy/desktop/`† | L5-05 | 三平台卸载清单（待实现） | 待开始 |
| L5-07 | 脱敏诊断包（版本/阶段/错误；不含 Token、CA 私钥、密钥、正文） | `launcher/cli/`、`launcher/core/`、`tests/` | L5-06 | 泄露扫描测试（待实现） | 待开始 |
| L5-08 | Release CI：OS/arch runner、签名先于整包、SBOM/来源/测试证据、干净机器验收 | `.github/workflows/`、`deploy/desktop/`†、`scripts/ci/` | L5-01…L5-07 | `scripts/ci/check-workflows.sh`、新 workflow（待实现） | 待开始 |

> L4/L5 全部为“待开始”；L0 的 2 条“部分完成”与 L1/L2/L3 的 15 条“部分实现（W2/W3 trial）”都只
> 覆盖各自子集（L0 见 §15，L1–L3 见 §14.6），**整体验收仍未通过**。W1 与 L 层的关系是“W1 冻结
> 基础构件，L 层在后续分支上补齐真实外部效果”。

## 3. L0：产品 PoC 与兼容基线（6 条）

> 设计依据：§3.2 技术选型、§4.1 发布范围、§6 同源与 TLS、§8A 启动器目录、§11 后续验证入口。
> L0 只做隔离样机，不接真实安装、不改业务实现；失败时先调壳/信任方案，不推进大规模 UI（设计 §10 L0）。
>
> **实施状态（2026-11-09，W4 回填）**：L0 6 条中 **4 条已完成**（L0-02/03/04/05）、**2 条部分完成**
> （L0-01：壳 PoC 完成，托盘/多窗口/受控 IPC 骨架/安装向导未做；L0-06：签名样机完成，Developer ID/
> 公证外部阻塞）。证据、路径偏离与外部阻塞见 §15；部分完成不得写成完成。

### L0-01 隔离样机目录与 Tauri 2 壳骨架（部分完成）

- **目标**：建立可启动的 Tauri 2 桌面壳与隔离样机目录，加载同源占位页面，不接真实安装。
- **范围/允许修改**：`launcher/desktop/`（Tauri 2.12.5 独立 Cargo 工程，已交付）、`deploy/desktop/`、`tests/launcher/`（冒烟脚本，已交付）；不修改 `core/`、`control/api/`、`proto/`、`api/`。
- **依赖**：W1-02；建议同时推进 L0-05（平台矩阵输入）。
- **验收要点**：壳可启动并渲染同源页面；不开放任意文件/进程 IPC；setup 页与业务页分离；样机记录落盘且不显示“已连接”占位结果（设计 §10 L0）。
- **验证入口**：`tests/launcher/run-l0-selftest.sh`（rc=0，W4 已跑）；`cargo run -- --self-test`（壳内自检）；`npm --prefix panel run build`（真实）。
- **实施状态（W4）**：Tauri 2.12.5 壳（wry 0.57.1 / tao 0.37.2）可启动并加载运行中的同源网关；仅暴露 1 个 IPC 命令 `report_selftest`（`permissions/l0-selftest.toml` + `capabilities/l0-selftest.json` 限定 `https://localhost:8443`/`https://127.0.0.1:8443`）；**托盘、多窗口、受控 IPC 骨架、安装向导未做**，故为“部分完成”。
- **文档同步**：`docs/modules/launcher.md`（桌面壳章节，另一文档任务收口中）、[`docs/architecture.md`](../architecture.md) §10 外层运维、`README.md` 安装章节延后到 L5。

### L0-02 本机网关同源静态托管/反代 PoC（已完成）

- **目标**：验证 `https://localhost:<固定端口>/` 同源结构：`/` 托管 `panel/dist`，`/api/*` 反代 Control HTTPS，`/ws/*` 反代 WSS 且保留浏览器 Origin。
- **范围/允许修改**：`scripts/desktop/gateway.py`（W2 已实现；原计划 `launcher/desktop/gateway/` 的路径偏离已登记，见 §15.5）、`launcher/desktop/`（壳内加载验证）、`deploy/desktop/`；`deploy/docker/panel-nginx.conf.template` 仅参考；不新增 Control CORS。
- **依赖**：L0-01；L0-03（TLS 证书）。
- **验收要点**：面板构建显式 `VITE_API_MODE=live`；token 只经请求头/WS 首帧，不进 URL；网关不缓存权限、不写业务数据（设计 §6）；WebSocket 断线可由面板既有恢复逻辑处理。
- **验证入口**：`python3 scripts/desktop/kiarabot.py gateway`（W2 已实现）；`tests/launcher/run-l0-selftest.sh`（壳内真链，W4 已跑 rc=0）；`/__l0_selftest`（PoC 端点）。
- **实施状态（W4）**：已完成——同源网关由 `scripts/desktop/gateway.py` 实现（W2-01 交付），W4-01 在 Tauri 壳内加载运行中的网关并完成真实登录/REST/WSS；`/__l0_selftest` 仅 L0 验收用 PoC 端点。限定本机 macOS arm64，未验证跨平台/公网。
- **文档同步**：`docs/modules/launcher.md`、[`docs/modules/control-panel.md`](../modules/control-panel.md)（部署/同源章节，L0 只写 PoC 结论）、`README.md`（延后）。

### L0-03 实例专用本地 HTTPS 证书与系统信任导入/清理 PoC（已完成）

- **目标**：为安装实例生成独立本地 CA 与覆盖 `localhost/127.0.0.1` 的叶证书，验证“用户同意后一次性导入系统/WebView 信任、记录归属、卸载可清理”的完整路径。
- **范围/允许修改**：`scripts/desktop/kiarabot.py` 的 `trust-ca`/`untrust-ca` 子命令（macOS `security`，bounded；原计划 `launcher/desktop/trust/` 的路径偏离已登记，见 §15.5）、`deploy/desktop/`；不默认修改系统全局信任策略；不使用 `verify_none`、全局忽略证书错误或关闭 WSS 校验。
- **依赖**：L0-01。
- **验收要点**：CA 私钥与业务进程凭据分离； macOS Keychain 信任记录可解释、可拒绝、可回滚；另做“限定实例证书的 WebView 信任适配”备选 PoC（不假定 Tauri 自带 pinning）；两项都不通过时按设计 §3.2 重新评估 Electron。
- **验证入口**：`python3 scripts/desktop/kiarabot.py trust-ca`（未信任 → `interactive_authorization_required`；已信任不重复导入）；`untrust-ca`（默认 dry-run）；`security verify-cert -c data/desktop/secrets/tls/gateway.pem`（用户一次性授权后成功）；系统 `curl` 访问网关 200。
- **实施状态（W4）**：已完成（macOS login keychain）——用户一次性授权后 `security verify-cert` 成功、系统 `curl https://localhost:8443` 200；新增 36 个信任/自检单测（`scripts/desktop/tests/test_l0_trust_selftest.py`）。Windows 证书存储与 Linux 信任库仍归 L4/L3（外部环境，未验证）。
- **文档同步**：`docs/modules/launcher.md`、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)（签名/信任材料门禁，L5 扩展）。

### L0-04 Tauri 同源页面真实登录 + REST/WSS 真链路 PoC（已完成）

- **目标**：在壳/浏览器内完成真实登录、REST 调用与 WSS 首帧认证，证明同源 + TLS 信任方案可用。
- **范围/允许修改**：`launcher/desktop/`、`tests/launcher/`；只读使用运行中的本机目标栈 + 同源网关，不改业务代码。
- **依赖**：L0-02、L0-03；现有六服务目标栈可运行（W2 Native 试用栈）。
- **验收要点**：登录/`/auth/me`/列表读/WS `SESSION_READY` 成功；错误区分 WebView/证书/权限/缺产物，不显示“已连接”占位；`/ws/control` 聚合频道不可用时按既有 REST 权威快照恢复（设计 §6）。
- **验证入口**：`tests/launcher/run-l0-selftest.sh`（rc=0）；结果 `data/desktop/run/l0-selftest.json`（`outcome=passed`）；`npm --prefix panel run check:contracts`（真实）。
- **实施状态（W4）**：已完成——壳内自检 `outcome=passed`：`login=200`、`/auth/me=200`、授权读取 200（items=4）、`/ws/health` hello（scope `RESOURCE_CATALOG/control`）→`SESSION_READY`；`elapsed_ms=593`（≈0.6s）；TLS 未降级。`/ws/control` 回退分支未被触发（health 主路径成功）。
- **文档同步**：`docs/modules/launcher.md`、[`docs/modules/control-panel.md`](../modules/control-panel.md)（同源/WS 结论）、[`docs/architecture.md`](../architecture.md) §10。

### L0-05 三平台平台矩阵、WebView/依赖差距清单与支持级别冻结（已完成）

- **目标**：冻结首期支持矩阵（OS × 架构 × WebView × 容器/原生要求），列出 Windows 安全文件/进程、macOS 签名、Linux WebKitGTK、容器虚拟化等差距。
- **范围/允许修改**：`launcher/core/src/platform.rs`（矩阵来源，不改语义）、`deploy/desktop/platform-matrix.md`（W4-03 冻结，242 行）、`tests/launcher/`（清单自检）；不改 `proto/`/`api/`。
- **依赖**：W1-03（矩阵初版已冻结）。
- **验收要点**：明确 Supported/Planned/Unsupported 与理由；Windows arm64、Linux arm64、非 Ubuntu 发行版不被暗示已支持；每条差距有对应 L3/L4 任务 ID；不把容器版当 Windows 原生验收。
- **验证入口**：`cargo test -p kiarabot-launcher-core platform`（W4 通过）；`deploy/desktop/platform-matrix.md` 清单评审。
- **实施状态（W4）**：已完成——矩阵冻结 Supported/Planned/Unsupported、18 条差距映射 L0/L3/L4/L5、WebView/TLS 表与外部阻塞；与 `launcher/core/src/platform.rs` **6/6 一致**。矩阵不表示安装包/平台验收。
- **文档同步**：`docs/modules/launcher.md`（平台矩阵）、[`docs/spec/toolchain.md`](../spec/toolchain.md)（平台/构建矩阵）、`README.md` 系统要求（L5 更新）。

### L0-06 macOS 签名/嵌套可执行/Python+PG 资源装载样机与壳选型决策门（部分完成/外部阻塞）

- **目标**：验证 macOS 代码签名/公证样机、所有嵌套可执行签名、随包 Python/PG 资源在无开发环境机器上装载；给出 Tauri vs Electron 决策记录。
- **范围/允许修改**：`launcher/desktop/`（PoC 打包/签名）、`deploy/desktop/signing-resource-notes.md`（W4-04 已落盘）；不修改 `.github/workflows/`（L5-08 接入 CI）。
- **依赖**：L0-04、L0-05；需要 Apple Developer ID 身份（§10.1，外部阻塞）。
- **验收要点**：`.app` 签名链完整、嵌套可执行全部签名；`spctl`/公证通过；Python/PG 资源不依赖系统 PATH；TLS 信任 PoC 通过则维持 Tauri（否则重新评估 Electron）。
- **验证入口**：`codesign --force --deep -s -` + `--verify --deep --strict`（ad-hoc，W4 通过）；`spctl -a -vv`（rejected，预期外部阻塞）；`env -i PATH=/usr/bin:/bin …` 资源装载样机（W4 通过）；`cargo tauri build`（待 L3/L5）。
- **实施状态（W4）**：部分完成/外部阻塞——PoC 二进制 ad-hoc 签名 + 校验通过，`spctl` rejected（无 Developer ID/公证）；资源装载样机通过（最小 PATH 下六服务/identity-bootstrap `--help`、PG/OpenSSL、adapter venv `import` 正常；`otool -L` 仅系统库）；开发 venv `python` 为绝对符号链接、不可分发，输入 L3-03。TLS 信任 PoC 通过，**维持 Tauri、无需转向 Electron**；`.app` 打包/嵌套签名/公证/干净机器属 L3/L5。
- **文档同步**：`docs/modules/launcher.md`（打包/签名）、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)（签名门禁预留）、[`docs/plans/cross-platform-launcher.md`](cross-platform-launcher.md) 状态由 W1-12/L5 维护。

## 4. L1：可恢复初始化与三平台容器启动器（10 条）

> 设计依据：§3.3 两种后端、§4.3 目录隔离、§5 首次安装与日常启动、§8A、§8C。L1 不改业务规则，
> 只做启动器安装编排与 Compose 后端；初始化失败必须能恢复或阻塞，不能以“重新初始化”补救。

### L1-01 安装状态机扩展与崩溃恢复

- **目标**：把 W1 状态机扩展到“每步 intent + 实际结果 + 重开校验”，支持逐库记录与 UNKNOWN/半初始化阻塞。
- **范围/允许修改**：`launcher/core/src/state.rs`、`launcher/core/tests/`†；不新增秘密字段。
- **依赖**：W1-04。
- **验收要点**：重开先查询真实 schema/CLI 结果/资源所有权再决定继续；空库初始化器拒绝重复执行时转换为“已完成/阻塞”而非盲重跑；四库分别记录，第四库失败不清前三库；不写口令/token（设计 §5.1/§5.2）。
- **验证入口**：`cargo test -p kiarabot-launcher-core state`（W1 状态机测试已通过）；L1-10 恢复剧本（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（状态机契约）、[`docs/modules/infrastructure.md`](../modules/infrastructure.md)（初始化 CLI 幂等约束引用）。

### L1-02 发布资源下载/staging 完整流程

- **目标**：实现完整/签名在线引导包下载与 staging：签名、大小、SHA-256、OS/arch/版本校验，中断续传、失败清理、磁盘不足诊断，解包前禁止越界/符号链接/覆盖数据目录。
- **范围/允许修改**：`launcher/core/src/manifest.rs`（扩展）、`launcher/backend/src/resources.rs`†、`deploy/desktop/`†。
- **依赖**：W1-05、L0-05。
- **验收要点**：两种交付（完整离线包不含 NapCat/QQ；签名在线引导包）；离线安装成功不代表无需网络登录 QQ；staging 失败可清理且不污染数据目录；下载端不访问非指定 URL；测试用本地假 HTTP 服务，不访问外网（设计 §4.2）。
- **验证入口**：`cargo test -p kiarabot-launcher-core manifest`（W1 已通过）；backend 资源下载测试（待实现）；样例清单由 W1-11 提供。
- **文档同步**：`docs/modules/launcher.md`†（下载/staging）、`README.md`（离线包说明，W1-12/L5）、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)（manifest 生成门禁）。

### L1-03 Compose 环境检查、context/project/卷 label 保存与引擎缺失向导

- **目标**：ComposeBackend 明确选择并保存 Docker context、项目名、卷与资源 label；检查 Compose ≥2.24；无引擎时给出安装向导与“继续”入口。
- **范围/允许修改**：`launcher/backend/src/compose.rs`（W1-07 已创建，L1 扩展）、`launcher/cli/`；`deploy/docker/{suite,adapter,panel}.Dockerfile`（过渡版固定 digest、去 amd64 硬编码、arm64 验证、Host 追加 Python/SDK 资源、按需启动 Adapter，设计 §8C）；`deploy/compose.target.yml` 只读参考。
- **依赖**：W1-07；L1-02 提供资源校验。
- **验收要点**：只使用发布镜像、不在用户机 `docker build`；不污染用户默认 project/volume；无引擎/引擎停机有可操作诊断；Windows/macOS 虚拟化/授权/重启要求如实提示，不宣传“免环境安装”（设计 §3.3）。
- **验证入口**：`docker compose version`（真实，本机 5.6.1）；`docker compose -f deploy/compose.target.yml config`（真实）；fake `CommandRunner` 测试（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（Compose 后端）、[`docs/modules/infrastructure.md`](../modules/infrastructure.md)（部署拓扑补充）、`README.md`（系统要求）。

### L1-04 安装计划生成：四库逐库、角色分离、身份 bootstrap、分阶段启动

- **目标**：由安装计划驱动首装：固定安装 ID/目录/端口/后端 → 资源校验 → 证书/密钥 → PG cluster → 四库逐库 → Identity bootstrap → 发布配置并启动。
- **范围/允许修改**：`launcher/backend/src/plan.rs`（W1-07 已创建，L1 扩展）、`launcher/cli/`；`scripts/deploy/target-initialize.sh`（复用/参考，不改变其对外语义）。
- **依赖**：W1-07、L1-01。
- **验收要点**：四库不是一笔事务；migration role 与 runtime role 分离且运行账户无 DDL/superuser/跨库；bootstrap 在四库之后；启动顺序 PG → Identity → Runtime → Scheduler/Model → Control/网关，Host/Adapter 在包/profile/凭据就绪后启动；计划不含明文秘密（设计 §5.1）。
- **验证入口**：`install --dry-run --json`（W1 已提供 dry-run 计划）；`cargo test -p kiarabot-launcher-backend`（W1 已通过）；L1 真实安装步骤（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（安装阶段/步骤）、[`docs/modules/infrastructure.md`](../modules/infrastructure.md)（初始化/启动顺序）。

### L1-05 生成实例 CA/叶证书/服务证书/PG TLS 与秘密材料存储

- **目标**：为实例生成随机独立密码、Model 根密钥、委托签名密钥、服务 CA/证书和 PG TLS 材料，并按 OS 私有权限/安全存储保存。
- **范围/允许修改**：`launcher/backend/src/certs.rs`†、`deploy/desktop/`†；复用 `scripts/deploy/target_host_credential.py` 的文件边界要求，不复制测试夹具的临时凭据行为。
- **依赖**：L1-01、L0-03。
- **验收要点**：CA 私钥不入业务服务、不进日志；葉证书 SAN 限定本实例；secrets 目录 0700/文件 0600 或 OS 安全存储；随机源 CSPRNG ≥256 位；运行服务只取得自身需要的材料；网关证书与内部服务证书用途分离（设计 §5.1/§6/§9.1）。
- **验证入口**：`openssl x509 -noout -text` 人工核对（真实工具）；`cargo test` 权限/路径断言（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（材料清单/权限）、[`docs/modules/infrastructure.md`](../modules/infrastructure.md)（密码学与密钥装载）、[`docs/architecture.md`](../architecture.md) §6。

### L1-06 私有 PG cluster 与四库/角色初始化（逐库记录）

- **目标**：仅创建本实例拥有的 PG cluster（SCRAM/TLS/主机名校验/channel binding），创建四库与独立 migration/runtime role，逐库调用 `kiarabot-pg-initialize --initialize-empty` 并校验 manifest。
- **范围/允许修改**：`launcher/backend/src/postgres.rs`†；`infrastructure/postgres/migrate/initialize_main.cpp`（调用，不改）；`scripts/deploy/target-initialize.sh`（复用参考）。
- **依赖**：L1-05；L1-04 提供计划。
- **验收要点**：运行账户不授予 DDL/superuser/cross-db；重复初始化/未知/半初始化按稳定错误拒绝；四库分别记录结果；不连接系统默认数据库、不修改系统 PG（设计 §5.1/§3.3）。
- **验证入口**：`ctest --preset full-locked -R 'p03_service_database|p04_identity_application' --no-tests=error --output-on-failure`（真实注册）；真实 PG/TLS 夹具由 `infrastructure/postgres/tests/run_database_test.py` 提供。
- **文档同步**：`docs/modules/infrastructure.md`（空库初始化契约，权威）、`docs/modules/launcher.md`†（逐库步骤/错误展示）。

### L1-07 调用离线 Identity bootstrap，建立首个管理员/平台 peer/精确 assignment

- **目标**：调用既有离线 `kiarabot-identity-bootstrap` 安装首个管理员与平台 peer，配置 catalog、服务调用所需精确 assignment、Host 身份/证书与 initial enrollment。
- **范围/允许修改**：`launcher/backend/src/bootstrap.rs`†、`launcher/backend/src/plan.rs`†；`scripts/deploy/target_host_credential.py`（复用参考）。
- **依赖**：L1-06。
- **验收要点**：不依靠 `admin` 名称隐式拥有所有权限；首次授权与后续新资源授权都有正规路径（先验 catalog 创建权限，再经 Control 创建并精确授权）；`/assignments` 转发/权限链缺失时报告诊断，不用测试夹具 `INSERT accounts/assignments` 当捷径；bootstrap 明文只在一次响应/受控 0600 文件出现且不落日志（设计 §5.1）。
- **验证入口**：`ctest --preset full-locked -R 'p12_bootstrap_delivery_e2e' --no-tests=error --output-on-failure`（真实注册）；`tests/architecture/bootstrap_delivery_e2e.py`（真实路径）。
- **文档同步**：`docs/modules/launcher.md`†、[`docs/modules/identity.md`](../modules/identity.md)（引用，不改）、[`docs/architecture.md`](../architecture.md) §6。

### L1-08 本机网关与 Control Origin/浏览器侧 TLS（Compose 版）

- **目标**：Compose 版由 nginx/网关提供浏览器侧 TLS 与同源静态站点，Control 登记精确 `https://localhost:<port>` Origin。
- **范围/允许修改**：`deploy/docker/panel-nginx.conf.template`、`deploy/docker/panel.Dockerfile`、`deploy/compose.core.yml`（panel/control 同源与端口）、`deploy/desktop/`†（网关资源）。
- **依赖**：L0-02、L1-04。
- **验收要点**：固定安装端口（动态端口先完成配置再启动 Control）；`/api/*`、`/ws/*` 代理保留 Origin；网关不缓存权限、不写业务数据；token/密码不进 URL/localStorage/日志；浏览器模式安装操作需要独立本机会话与 Origin/CSRF 防护，默认不暴露通用安装 HTTP API（设计 §6）。
- **验证入口**：`npm --prefix panel run build`（真实）；`docker compose -f deploy/compose.target.yml config`（真实）；同源登录 E2E（待实现）。
- **文档同步**：`docs/modules/control-panel.md`（部署/同源）、`docs/modules/infrastructure.md`（部署拓扑）、`README.md`。

### L1-09 Compose supervisor 启停：readiness、预算、重启上限、停机排空

- **目标**：按依赖图启动/停止 Compose 栈；探测真实 readiness，120s 级等待预算内显示步骤，崩溃自动重启有上限，停机按维护流程排空。
- **范围/允许修改**：`launcher/backend/src/supervisor.rs`†、`launcher/cli/`。
- **依赖**：L1-03、L1-04。
- **验收要点**：不用固定 sleep；区分“环境已就绪/控制面可用/QQ 在线/Adapter 已授权/插件可执行”；本机启动等待预算建议 120s（不含下载/授权/QQ 登录）；持续崩溃最多 3 次/5 分钟后停止自动重启；配置/权限/schema 错误不自动重试，传输故障退避；停机先关闭新准入、排空 Host、停 Adapter、保留 outbox/action journal，再停依赖方/Runtime/Identity/PG，Control 排空期间保持可用；无法证明结束的执行保留 UNKNOWN（设计 §5.3）。
- **验证入口**：fake `CommandRunner` 单测（待实现）；`docker compose ps`（真实）；L1-10 故障剧本。
- **文档同步**：`docs/modules/launcher.md`†（启停/故障语义）、`docs/modules/infrastructure.md`（启停/备份顺序）、[`docs/architecture.md`](../architecture.md) §10。

### L1-10 L1 故障与恢复验收

- **目标**：以真实 Compose 环境验收首装与故障恢复矩阵，证明“已有数据不变”和“UNKNOWN 不被盲重试”。
- **范围/允许修改**：`tests/launcher/`†、`deploy/desktop/`†（验收脚本/清单）。
- **依赖**：L1-01…L1-09。
- **验收要点**：干净目录首次安装；逐步断电/杀进程恢复；二次双击（复用 W1-06 锁）；目录含中文/空格；端口占用；权限拒绝；无引擎/引擎停机；镜像下载失败；UID/volume 权限问题均有可操作诊断；已有数据不被清空或重新初始化（设计 §10 L1）。
- **验证入口**：`tests/launcher/`†（待实现）；参考夹具 `tests/architecture/p14_native_single_host.py`（真实，仅参考，不复用其临时清库行为）；`scripts/deploy/target-smoke.sh`（真实脚本）。
- **文档同步**：`docs/modules/launcher.md`†（故障矩阵）、`docs/modules/infrastructure.md`、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)（验收注册）。

## 5. L2：NapCat 与开箱业务流程（9 条）

> 设计依据：§7 NapCat 接入（位置/两种模式/平台策略/向导顺序/断线更新）、§8D Python Adapter 与面板。
> L2 只经 AdapterBridge / Control API 接入，NapCat 不进入 Core、SDK 或 Host 插件进程。

### L2-01 连接已有 NapCat 的带认证只读诊断

- **目标**：用户提供地址/Token 后，经受限渠道做带认证的 `get_login_info/get_status` 只读诊断，取得真实 QQ self_id。
- **范围/允许修改**：`launcher/backend/src/napcat.rs`†、`launcher/cli/`、`tests/launcher/`†；不改 Core 平台对象边界。
- **依赖**：W1-07、L1-09。
- **验收要点**：只读、不自动向好友/群发消息；已有 NapCat 的安装/版本/进程归用户，退出 KiaraBot 不停止它；远程实例用受保护隧道或 `wss`，不把带 Token 的明文 WS 暴露公网；WebUI 可访问不等于 QQ 在线（设计 §7.2/§7.4）。
- **验证入口**：fake OneBot WS（参考 `tests/architecture/p07_adapter_e2e.py`，真实路径，不改）；`cargo test`（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（连接模式/诊断语义）、`docs/modules/nonebot-adapter.md`（OneBot 连接边界）、`README.md`。

### L2-02 引导安装/检测登记所选 NapCat（不捆绑、不改用户 QQ）

- **目标**：跳转官方组件安装入口，由用户完成第三方安装与授权；启动器检测并登记所选组件位置/版本/摘要，只对明确托管的资源做启停。
- **范围/允许修改**：`launcher/backend/src/napcat_install.rs`†、`launcher/desktop/`†、`deploy/desktop/`†（上游入口说明）。
- **依赖**：L2-01。
- **验收要点**：NapCat 不进入 KiaraBot 源码、安装包或默认镜像；QQ 账号密码/登录验证交给 QQ/NapCat，不由 KiaraBot 保存或代填；macOS 不静默改 `/Applications/QQ.app`；上游许可证的用途/分发限制另行确认，不能认为“改成首次下载”就解决（设计 §7.2/§7.3）。
- **验证入口**：三平台手工验收记录（待环境）；`THIRD_PARTY_NOTICES.md`（真实，核对声明）。
- **文档同步**：`docs/modules/launcher.md`†、`README.md`（系统要求/第三方组件）、`THIRD_PARTY_NOTICES.md`（仅当分发策略变化且维护者确认时）。

### L2-03 创建平台 `qq` Account 与精确资源授权（含必要 Control 接线）

- **目标**：经 Control 创建平台为 qq 的 Account 取内部 UUID，并通过正规权限链建立该账号所需精确授权；必要处补齐 Control 的 owner 管理接口（类型化代理）。
- **范围/允许修改**：`control/api/`（仅新增向导必需 owner 管理接口）、`api/openapi.yaml`（若新增/修改端点，先改契约）、`panel/src/api/`、`launcher/backend/`。
- **依赖**：L2-02。
- **验收要点**：平台 QQ 数字 ID、Account UUID、Adapter instance UUID 分别保存不混用；先验证 catalog 创建权限与 `/assignments` 转发/Identity 权限链；缺接口时按 OpenAPI/权限边界单独设计，不临时增加匿名管理员入口；不把测试夹具 INSERT 当生产路径（设计 §5.1/§7.4）。
- **验证入口**：`./scripts/quality/check-openapi.sh`（真实）；`ctest --preset full-locked -R 'p12_control_owner_gateway|p12_audit_logs_rest'`（真实注册）；面板 `npm --prefix panel run check:contracts`。
- **文档同步**：`api/openapi.yaml`（唯一来源，先改）、`docs/modules/control-api.md`、`docs/modules/control-panel.md`、`docs/modules/launcher.md`†。

### L2-04 固定 `bootstrap_recipient_id` 登记与 `PUT /adapter-bindings/{accountId}`

- **目标**：supervisor 预先生成 Adapter UUID，建立固定 recipient 登记，随后调用既有绑定接口携带 `expected_version`、幂等键与 `bootstrap_recipient_id`。
- **范围/允许修改**：`control/api/`（受控 sink）、`deploy/control/secret-recipients.example.json`（模板参考）、`launcher/backend/`、`adapters/nonebot/`（读取侧，Windows 适配另见 L4-05）。
- **依赖**：L2-03。
- **验收要点**：registry 是离线材料，先原子更新并受控重启 Control 后验证再绑定；首期接受短暂重登录，不假设热更新；路径由受控 registry 固定，网页请求不能指定凭据文件路径；不省略 recipient 后试图从 REST 获取明文 bootstrap；delivery PENDING/UNKNOWN 用原身份查询恢复（设计 §7.4 step 5–7）。
- **验证入口**：`ctest --preset full-locked -R 'p12_bootstrap_delivery_e2e'`（真实注册）；`api/openapi.yaml` 路径 `/adapter-bindings/{accountId}`（真实存在，约 line 1488）。
- **文档同步**：`docs/modules/infrastructure.md`（受控交付）、`docs/modules/control-api.md`、`docs/modules/nonebot-adapter.md`、`docs/modules/launcher.md`†。

### L2-05 凭据交付状态展示与 PENDING/UNKNOWN/reissue 恢复

- **目标**：UI 只显示交付状态（PENDING/UNKNOWN/已交付），提供 deliver 查询与明文丢失时的授权 reissue，不新建账号补救。
- **范围/允许修改**：`launcher/backend/`、`panel/src/views/`、`control/api/`（状态查询）。
- **依赖**：L2-04。
- **验收要点**：delivery 状态与消息执行结果分别展示；sink report/ACK 丢失可收敛；reissue 走授权流程；明文只出现在受控 0600 文件，不进日志/诊断/面板；不泄露秘密（设计 §7.4 step 7）。
- **验证入口**：`ctest --preset full-locked -R 'p12_bootstrap_delivery_e2e|p12_host_control_chain_e2e'`（真实注册）；`npm --prefix panel run test`。
- **文档同步**：`docs/modules/infrastructure.md`、`docs/modules/control-api.md`、`docs/modules/control-panel.md`、`docs/modules/launcher.md`†。

### L2-06 Adapter supervisor 启动注入（环境变量、Token 文件、容器网络）

- **目标**：由 supervisor 依受控 registry 启动 Adapter，注入 `BRIDGE_ENDPOINT/CA_FILE/SERVER_NAME`、`BRIDGE_BOOTSTRAP_CREDENTIAL_FILE`、`ADAPTER_INSTANCE_ID`、`ACCOUNT_ID`、`ONEBOT_SELF_ID`、`ONEBOT_WS_URL/ACCESS_TOKEN`、`OUTBOX_PATH`。
- **范围/允许修改**：`launcher/backend/`、`adapters/nonebot/src/kiarabot_adapter_nonebot/__main__.py`（Token 文件装载/停止适配）、`deploy/docker/adapter-entrypoint.sh`（参考/复用）。
- **依赖**：L2-05。
- **验收要点**：Token 优先文件装载或容器 entrypoint，不进 argv，不与 WebUI 密码/Bridge bootstrap 混同；容器内 `127.0.0.1` 是自身，宿主 NapCat 逐平台验证 gateway/回环；不把 OneBot/WebUI 无限制发布公网；避免为等 QQ 登录阻塞安装完成（设计 §7.4 step 8–9、§5.3）。
- **验证入口**：`adapters/nonebot/.venv/bin/python -m pytest -q adapters/nonebot/tests`（真实 venv）；`ctest --preset full-locked -R p07_adapter_e2e`（真实注册）。
- **文档同步**：`docs/modules/nonebot-adapter.md`（配置清单权威）、`docs/modules/launcher.md`†、`docs/modules/infrastructure.md`。

### L2-07 分层 readiness 与诊断展示

- **目标**：分别显示 NapCat 进程、WebUI、QQ 在线、OneBot 认证、Bridge 授权、Adapter readiness，以及环境/控制面/插件可执行状态。
- **范围/允许修改**：`launcher/backend/`、`launcher/cli/`、`panel/src/`（健康页增强）。
- **依赖**：L2-06。
- **验收要点**：避免一个“运行中”掩盖配置错误；Model/Scheduler 故障按既有 API 语义显示降级，Identity 无法验证则关闭业务授权；启动器本地故障码不改写 Core 稳定错误码；不靠容器 running / WebUI HTTP 200 宣称可用（设计 §5.3/§7.5/§11）。
- **验证入口**：`curl 127.0.0.1:8081/health/ready`（适配器健康端口约定，真实实现）；`ctest --preset full-locked -R p08_host_bridge_e2e`（真实注册）；`status --json`（待实现）。
- **文档同步**：`docs/modules/control-panel.md`、`docs/modules/nonebot-adapter.md`（健康门禁）、[`docs/architecture.md`](../architecture.md) §10、`docs/modules/launcher.md`†。

### L2-08 面板向导：账号/绑定/交付/授权/目录/插件/健康

- **目标**：在现有 React 面板补齐账号创建/绑定、recipient 交付状态、精确授权/目录选择、插件启用与真实健康诊断流程，移除安装用户手填 scope JSON 的需要。
- **范围/允许修改**：`panel/src/App.tsx`、`panel/src/main.tsx`、`panel/src/views/p12-live.tsx`、`panel/src/api/`、`panel/src/stream/`、`panel/tests/`；`control/api/` 只做类型化代理（契约先行）。
- **依赖**：L2-03…L2-07。
- **验收要点**：优先消费安装生成的非秘密选择信息与既有 API；确需新增发现接口时按 OpenAPI/权限边界单独设计；mock 与 live 共用 `ApiClient`，不绕鉴权；`VITE_API_MODE=live` 构建；旧 `/ws/control` 未接线时不当作一键可用证明（设计 §6/§8D）。
- **验证入口**：`npm ci --prefix panel`、`npm --prefix panel run generate`、`npm --prefix panel run check:contracts`、`npm --prefix panel run lint`、`npm --prefix panel test`、`npm --prefix panel run build`（均为真实脚本）。
- **文档同步**：`docs/modules/control-panel.md`、`api/openapi.yaml` / `api/asyncapi.yaml`（仅新增时）、`docs/modules/launcher.md`†。

### L2-09 插件启用 + 指定会话试运行 + 换号/失效 Token/断线/丢 ACK 验收

- **目标**：配置插件安装/实例、精确授权、白名单与 ActionPolicy 后启用收发；用户指定测试会话并主动点击试运行，验证事件入站与一次回复。
- **范围/允许修改**：`tests/launcher/`†、`adapters/nonebot/tests/`（fake OneBot 复用）；`tests/acceptance/run.sh`（参考，不改变其语义）。
- **依赖**：L2-08。
- **验收要点**：先 fake OneBot 全自动，再三平台真实 QQ；覆盖跳过 QQ、换号、失效 Token、sink report/ACK 丢失、Adapter/NapCat 断线重启；不泄露秘密、不重复执行未知 Action；真实 QQ 用专用测试账号/会话，CI 不默认发送外部消息；连接诊断本身不自动发消息（设计 §7.4 step 9、§10 L2）。
- **验证入口**：`tests/launcher/`†（待实现）；`ctest --preset full-locked -R 'p07_adapter_e2e|p06_client_e2e'`（真实注册）；`tests/acceptance/run.sh`（真实脚本）。
- **文档同步**：`docs/modules/nonebot-adapter.md`、`docs/modules/launcher.md`†、[`docs/architecture.md`](../architecture.md) §11（平台验收残余）、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

## 6. L3：macOS/Linux 原生后端（7 条）

> 设计依据：§4.2 随包资源、§5.3 启停故障语义、§8B 平台层、§8C 构建与资源打包、§10 L3。
> 目标是不依赖 Docker/开发环境的可运行安装包；先 macOS/Linux，Windows 由 L4 完成。

### L3-01 CMake release/platform 预设、平台源选择、生产 `install()` 与运行库收集

- **目标**：新增 release/platform 预设、Ninja/MSVC 配置、平台源选择、生产组件 `install()` 和运行库收集；reference 构建保留但不进产品包。
- **范围/允许修改**：`CMakePresets.json`、根 `CMakeLists.txt`、`cmake/`；不改业务源码。
- **依赖**：L1-02（资源清单格式）。
- **验收要点**：`full-locked` 基线不回归；产品包不含 `core/reference/`；安装布局与 L1 资源清单一致；不把开发机绝对路径写入配置（设计 §8C）。
- **验证入口**：`cmake --preset full-locked -DCMAKE_EXPORT_COMPILE_COMMANDS=ON`、`cmake --build --preset full-locked --parallel 4`、`ctest --preset full-locked --no-tests=error --output-on-failure`（真实存在）；新预设（待实现）。
- **文档同步**：`docs/spec/toolchain.md`（预设/平台矩阵，权威）、`docs/spec/ci-gates.md`、[`docs/architecture.md`](../architecture.md) §10。

### L3-02 补齐运行时归档锁与来源（PG server/OpenSSL/wheels/时区/CA）

- **目标**：为 macOS arm64/x86_64、Linux x86_64/arm64 补齐运行时归档锁与来源，明确 PG server、OpenSSL CLI、Python native extensions、时区与 CA 资源。
- **范围/允许修改**：`dependencies/architecture/`、`scripts/quality/check-dependency-lock.py`（扩展校验）；不添加开发机绝对路径。
- **依赖**：L3-01。
- **验收要点**：锁文件离线校验通过；归档摘要/来源可审计；PG 客户端库不等于 PG server，不能遗漏 server；Python wheel 逐平台（grpcio 等）齐全；时区/CA 资源有版本与来源（设计 §4.2/§8C）。
- **验证入口**：`python3 scripts/quality/check-dependency-lock.py`（真实脚本）；新增归档校验（待实现）。
- **文档同步**：`docs/spec/toolchain.md`（依赖锁章节）、`docs/spec/ci-gates.md`、`dependencies/architecture/` 内说明。

### L3-03 可重定位 Python 运行时/插件包（CI 锁构建，不复制开发 `.venv`）

- **目标**：CI 以锁构建离线依赖目录/可重定位 Python 环境与受验收插件包、固定 launch profile；用户机不执行生成、`npm install`、`uv sync` 或 CMake。
- **范围/允许修改**：`adapters/nonebot/pyproject.toml`、`adapters/nonebot/uv.lock`、`sdk/python/`、`deploy/desktop/`†；仅为运行分发所需调整，不改 SDK 业务接口。
- **依赖**：L3-02。
- **验收要点**：不复制开发者 `.venv`；用户插件单独管理、不混入系统解释器；逐平台 wheel 可用；插件路径/停止能力受管（设计 §4.2/§8D）。
- **验证入口**：`uv sync --locked --python 3.11.18 --project adapters/nonebot`（工具链文档命令，需 uv）；`adapters/nonebot/.venv/bin/python -m pytest -q adapters/nonebot/tests`（真实 venv）；打包脚本（待实现）。
- **文档同步**：`docs/modules/nonebot-adapter.md`、`docs/spec/toolchain.md`、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

### L3-04 NativeBackend 生命周期

- **目标**：实现 NativeBackend 的检查/准备/初始化/启动/状态/停止/备份/升级，使用安装包内绝对资源路径，不依赖用户 PATH。
- **范围/允许修改**：`launcher/backend/src/native.rs`†、`launcher/core/src/`（若需扩展生命周期 trait，先报告 Lead/文档冻结）。
- **依赖**：L3-01、L1-09。
- **验收要点**：不修改系统 Python/PG、不连接默认系统数据库、不把用户 QQ 主进程认作自有服务；切换后端不静默搬迁或重建数据（导出/恢复另验）；与 ComposeBackend 共用安装阶段/诊断/UI（设计 §3.3）。
- **验证入口**：`cargo test -p kiarabot-launcher-backend`（待实现）；L3-07 E2E。
- **文档同步**：`docs/modules/launcher.md`†（后端对比/切换）、`docs/modules/infrastructure.md`。

### L3-05 私有 PG 打包与生命周期（initdb/pg_ctl/pg_dump/pg_restore）

- **目标**：随包私有 PostgreSQL server 与工具链，由 NativeBackend 启停/备份/恢复，不触碰系统 PG。
- **范围/允许修改**：`dependencies/architecture/`（PG 归档）、`deploy/desktop/`†（布局）、`launcher/backend/src/postgres.rs`†、`launcher/backend/src/native.rs`†。
- **依赖**：L3-02、L1-06。
- **验收要点**：使用 PG 官方工具与匹配版本；PG16.4 等开发基点不自动视为长期生产版本，需安全版本审查与重新验证；不对运行中的 PG 目录随意复制（设计 §4.2/§9.2）。
- **验证入口**：打包产物 `pg_ctl --version`（待实现）；`build/pg-16.4-install/`（开发机现有构建产物，仅作开发参考，不作为发布证据）。
- **文档同步**：`docs/modules/infrastructure.md`（PG 生命周期/备份）、`docs/modules/launcher.md`†、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

### L3-06 原生版本机网关与静态面板（TLS 语义与 Compose 版一致）

- **目标**：Native 版复用固定版本网关资源或启动器内置代理，托管 `panel/dist` 并提供 `/api/*`、`/ws/*` 代理，公开 URL/认证语义与 Compose 版一致。
- **范围/允许修改**：`launcher/backend/`、`panel/`（构建配置）、`deploy/desktop/`†。
- **依赖**：L0-02、L3-04。
- **验收要点**：只托管静态文件与代理，不缓存权限、不写业务数据；信任方案与 L0 结论一致；浏览器模式安装操作仍需本机会话/Origin 防护（设计 §6）。
- **验证入口**：`npm --prefix panel run build`（真实）；L3-07 E2E。
- **文档同步**：`docs/modules/control-panel.md`、`docs/modules/launcher.md`†、`docs/modules/infrastructure.md`。

### L3-07 macOS/Linux 原生安装验收

- **目标**：在隐藏开发机 PATH/无 Docker 的干净机器或 VM 上完成安装、启动、QQ 接入与插件回复，验证睡眠恢复与证书到期恢复。
- **范围/允许修改**：`tests/launcher/`†、`deploy/desktop/`†；CI 接入延后到 L5-08。
- **依赖**：L3-03…L3-06。
- **验收要点**：卸载/隐藏开发机 PATH 后仍可完整安装、重启、QQ 接入和插件回复；睡眠恢复及超过 24h 后启动可恢复证书；arm64/x86_64 动态库与 macOS 所有嵌套可执行文件签名（设计 §10 L3）。
- **验证入口**：`tests/launcher/`†（待实现）；`p14_native_single_host`（CTest，真实，仅逻辑参考）；macOS `otool -L`/`codesign`（真实工具）。
- **文档同步**：`docs/modules/launcher.md`†、`README.md`（系统要求/数据目录）、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)、[`docs/architecture.md`](../architecture.md) §11。

## 7. L4：Windows 原生闭环（7 条）

> 设计依据：§8B C++ 平台层、§4.3 目录隔离、§10 L4。Windows 工作量最大的是进程/句柄/安全文件语义，
> 不是替换 `unistd.h`；不得以条件编译跳过授权、fence 或 UNKNOWN 测试来完成此任务。

### L4-01 Windows 进程生命周期：CreateProcessW/受控句柄/Job Object/PID+创建时间

- **目标**：保留 ProcessSupervisor 语义，按平台选择 POSIX/Windows 外层实现；Windows 使用 CreateProcessW、受控句柄与 Job Object，记录 PID+创建时间并验证退出事实。
- **范围/允许修改**：`core/include/kiarabot/core/runtime/platform/host_process.hpp`、`core/src/runtime/platform/host_process.cpp`、`core/app/host_composition.cpp`。
- **依赖**：L3-04（生命周期语义冻结）。
- **验收要点**：明确父进程崩溃时插件关闭/认领策略，不伪造 Exited；PID 复用不误判；不让 Win32 类型进入纯业务内层（设计 §8B）。
- **验证入口**：`ctest --preset full-locked -R 'p08_host_journal|p08_managed_host_e2e'`（真实注册，POSIX 回归）；Windows 单测（待 runner，§10.1）。
- **文档同步**：`docs/modules/host.md`（进程生命周期权威）、[`docs/architecture.md`](../architecture.md) §3、`docs/spec/toolchain.md`（MSVC）。

### L4-02 探针/socket/停止通知适配（受保护本机停止通道，强杀≠drain）

- **目标**：拆分探针/socket、停止通知与信号适配；Windows 提供受保护的本机停止通道或等价事件。
- **范围/允许修改**：`core/src/runtime/platform/service_process.cpp`、`core/src/runtime/platform/service_config.cpp`（探针部分）。
- **依赖**：L4-01。
- **验收要点**：强杀不等于优雅 drain；停止通道不被任意本机进程滥用；服务配置路径判断不假设 `/` 开头（设计 §8B）。
- **验证入口**：`ctest --preset full-locked -R 'p04_identity_application|p03_service_database'`（真实，POSIX 回归）；Windows 单测（待 runner）。
- **文档同步**：`docs/modules/infrastructure.md`、[`docs/architecture.md`](../architecture.md) §10。

### L4-03 Windows 安全文件/路径层（UTF-16、盘符、长路径、DACL、reparse、句柄独占、原子替换）

- **目标**：提取外层安全文件/路径能力，为 `0600/geteuid/O_NOFOLLOW/openat/flock/fsync` 等文件语义提供 Windows 等价实现。
- **范围/允许修改**：`core/src/runtime/platform/service_config.cpp`、`core/src/runtime/platform/sealed_instance_delegation_source.cpp`、`core/app/identity_bootstrap_main.cpp`、`infrastructure/postgres/migrate/initialize_main.cpp`、`infrastructure/postgres/src/database.cpp`、`infrastructure/identity_crypto/src/key_files.cpp`。
- **依赖**：L4-02。
- **验收要点**：UTF-16/盘符/空格/长路径/DACL/reparse point/句柄独占/原子替换/持久化逐项覆盖；不接受“简单跳过权限检查”的实现；只在运行时/基础设施适配层改，不让 Win32 进入业务内层（设计 §8B）。
- **验证入口**：`ctest --preset full-locked -R 'p03_service_database|p04_identity_application'`（真实，POSIX 回归）；Windows DACL 测试（待 runner）。
- **文档同步**：`docs/modules/infrastructure.md`（密钥装载/文件边界）、`docs/modules/identity.md`（引用）、[`docs/architecture.md`](../architecture.md) §3。

### L4-04 Control 固定 recipient 凭据受控交付的 Windows 等价语义

- **目标**：为固定 recipient、同 owner、抗链接替换、原子交付与恢复证据提供 Windows 实现，维持既有不泄密语义。
- **范围/允许修改**：`control/api/src/target/secret_file_delivery.cpp`、`control/api/src/target/owner_gateway/bootstrap.cpp`。
- **依赖**：L4-03。
- **验收要点**：recipient 目录仍由离线映射固定，请求不能选路径；secret 明文只出现在受控 0600/等价 DACL 文件；delivery 状态与恢复证据不泄漏内容（设计 §8B/§7.4）。
- **验证入口**：`ctest --preset full-locked -R 'p12_secret_delivery|p12_bootstrap_delivery_e2e'`（真实注册）；Windows 测试（待 runner）。
- **文档同步**：`docs/modules/control-api.md`、`docs/modules/infrastructure.md`。

### L4-05 Adapter Windows 安全文件（DACL 校验）与 Token 文件/停止适配

- **目标**：为 `bridge.py` 增加 Windows 安全文件实现（DACL 校验，不调用 `chmod(0600)` 或跳过检查），为 `__main__.py` 增加原生安装的 Token 文件装载/停止适配。
- **范围/允许修改**：`adapters/nonebot/src/kiarabot_adapter_nonebot/bridge.py`、`adapters/nonebot/src/kiarabot_adapter_nonebot/__main__.py`、`adapters/nonebot/tests/`。
- **依赖**：L4-03。
- **验收要点**：保持 TLS、Fence、outbox、UNKNOWN 与平台 ID 校验；秘密不落日志；仅做运行分发所需调整，不改公共 Bridge 协议或 SDK 业务接口（设计 §8D）。
- **验证入口**：`adapters/nonebot/.venv/bin/python -m pytest -q adapters/nonebot/tests`（POSIX 回归，真实 venv）；Windows 测试（待 runner）。
- **文档同步**：`docs/modules/nonebot-adapter.md`（安全文件/配置权威）、`docs/modules/launcher.md`†。

### L4-06 MSVC 构建、Windows 平台源选择与运行库收集

- **目标**：MSVC 配置、平台源选择、运行库收集与生产 `install()` 在 Windows 可用。
- **范围/允许修改**：`CMakeLists.txt`、`CMakePresets.json`、`cmake/`、`dependencies/architecture/`。
- **依赖**：L4-01、L4-03。
- **验收要点**：Windows 构建不依赖 WSL/Docker；动态库与运行库随包；CMake 缓存切换编译器需重新配置（工具链文档约束）。
- **验证入口**：Windows MSVC 构建（待 runner）；`python3 scripts/quality/check-dependency-lock.py`（真实，锁校验）。
- **文档同步**：`docs/spec/toolchain.md`、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

### L4-07 Windows 原生安装包（NSIS/WebView2）与干净 Win11 全链路验收

- **目标**：输出签名 NSIS `.exe`（MSI 后续），处理 WebView2 在线/离线部署，在无 WSL/Docker 的干净 Windows 11 上完成全链路。
- **范围/允许修改**：`launcher/desktop/`†（安装器配置）、`deploy/desktop/`†、`tests/launcher/`†；`.github/workflows/` 由 L5-08 接入。
- **依赖**：L4-04…L4-06。
- **验收要点**：CreateProcess/Job 生命周期、PID 复用、崩溃恢复、不确定停止、DACL/reparse point、原子秘密交付、正常退出与升级时文件占用；不使用条件编译跳过授权/fence/UNKNOWN 测试（设计 §10 L4）。
- **验证入口**：`tests/launcher/`†（待实现）；Windows runner（待 CI，§10.1）。
- **文档同步**：`README.md`（系统要求/安装）、`docs/modules/launcher.md`†、[`docs/architecture.md`](../architecture.md) §11、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

## 8. L5：正式发布与维护（8 条）

> 设计依据：§9 证书/更新/备份/卸载、§8C 构建与资源打包、§10 L5、§11 最终验收。
> L5 的每个结论都要有发布证据；不能把设计目标、镜像 running 或 WebUI 200 当作验收。

### L5-01 release manifest 记录跨组件兼容范围并拒绝混装版本

- **目标**：release manifest 同时记录应用/六服务/协议 descriptor/schema/Python/插件/渠道兼容范围，supervisor 拒绝混装版本；更新包签名校验与 OS 签名都覆盖。
- **范围/允许修改**：`deploy/desktop/`†（manifest schema/样例）、`launcher/core/src/manifest.rs`、`launcher/backend/`、`scripts/`（生成脚本，待新增）。
- **依赖**：L4-07。
- **验收要点**：manifest 校验先于安装；签名与摘要双校验；渠道兼容范围固定 QQ/NapCat/OneBot 能力组合，不以 `latest` 自动覆盖已工作实例（设计 §9.2/§7.3）。
- **验证入口**：`cargo test -p kiarabot-launcher-core manifest`（W1 已通过）；manifest 生成脚本（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（manifest 契约）、`docs/modules/infrastructure.md`、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)。

### L5-02 证书续期/轮换受控流程

- **目标**：启动器拥有受控的签发/轮换流程；睡眠/离线数天后启动先检查证书；轮换协调 Identity peer、allowlist、PG TLS 与服务重启。
- **范围/允许修改**：`launcher/backend/src/certs.rs`†、`deploy/desktop/`†、`scripts/`（离线受控工具，待新增）。
- **依赖**：L5-01、L1-05。
- **验收要点**：不签十年叶证书、不改系统时间、不跳过时间校验；CA 私钥不交给业务服务，签发限定本实例与批准 SAN；保留旧材料短过渡、更新登记与白名单、按依赖顺序重启、旧身份移除；若当前配置不支持安全热轮换，首期用计划内短停机和离线受控工具，不直接 SQL 改凭据；轮换不能撤销用户主动禁用的身份；网关证书与内部服务证书用途分离（设计 §9.1）。
- **验证入口**：轮换剧本（待实现）；`openssl x509 -noout -dates`（真实工具）；`p04_identity_application` 回归。
- **文档同步**：`docs/modules/infrastructure.md`（证书权威）、`docs/modules/identity.md`（引用）、`docs/modules/launcher.md`†、[`docs/architecture.md`](../architecture.md) §6。

### L5-03 升级与回滚 CLI

- **目标**：实现 schema 不变时的升级路径：下载 staging → 校验 → 排空 → 协调备份 → 切换版本 → 健康检查；不兼容即停止。
- **范围/允许修改**：`launcher/cli/`、`launcher/backend/`、`deploy/desktop/`†。
- **依赖**：L5-01、L3-04。
- **验收要点**：schema 已升级时不能仅退旧二进制（要么有验收过的回退迁移，要么停止全部写入/副作用并恢复完整协调备份）；恢复可能丢失备份后业务事实，必须提示恢复点与重新核验步骤；首个版本可只做“检查更新+下载+引导安装”，不做无感自动更新（设计 §9.2）。
- **验证入口**：`tests/launcher/`† 升级剧本（待实现）；复用 L1-10 故障夹具。
- **文档同步**：`docs/modules/launcher.md`†（升级/回滚）、`docs/modules/infrastructure.md`（迁移/备份）、`README.md`。

### L5-04 版本化迁移 CLI 与升级测试（schema 改变的前置）

- **目标**：先建设显式、版本化的迁移 CLI 与升级测试，才允许会改变 schema 的升级；当前只有空库初始化，不能把“清空重装”当升级。
- **范围/允许修改**：`infrastructure/postgres/`（迁移 CLI 与测试）、`launcher/backend/`；先改 CLI 契约/文档再实现。
- **依赖**：L5-03。
- **验收要点**：无迁移的版本只能拒绝并说明原因；迁移失败语义明确且可恢复；多版本跨越测试；不得自动迁移 daemon（设计 §9.2/§5.1）。
- **验证入口**：`ctest --preset full-locked -R 'p03_service_database|migrate_cli'`（真实注册，reference `migrate_cli` 为单元测试）；新增迁移测试（待实现）。
- **文档同步**：`docs/modules/infrastructure.md`（首要）、[`docs/architecture.md`](../architecture.md) §5、`docs/modules/launcher.md`†。

### L5-05 协调备份/恢复 CLI

- **目标**：备份覆盖四库、Host/Adapter journals、配置及解密所需密钥；敏感材料备份加密；恢复按协调停机/快照流程执行。
- **范围/允许修改**：`scripts/deploy/backup.sh`（现有脚本，参考/扩展）、`launcher/backend/`、`deploy/desktop/`†。
- **依赖**：L5-03、L5-04。
- **验收要点**：不对运行中的 PG 目录随意复制；使用匹配 PG 工具；恢复需停止新副作用、协调备份点、轮换运行 epoch 并校验收据/未决动作；备份/恢复演练属环境验收项（设计 §9.2、infrastructure 已知限制）。
- **验证入口**：`scripts/deploy/backup.sh`（真实脚本，先核对用法）；备份/恢复剧本（待实现）。
- **文档同步**：`docs/modules/infrastructure.md`（备份权威）、`docs/modules/launcher.md`†、`README.md`。

### L5-06 卸载/重装与信任材料清理

- **目标**：普通卸载移除应用、自己创建的启动项、信任材料与资源；默认保留数据并说明位置；“彻底删除数据”为独立显式操作。
- **范围/允许修改**：`launcher/desktop/`†（卸载器）、`launcher/cli/`、`deploy/desktop/`†。
- **依赖**：L5-05。
- **验收要点**：彻底删除核对实例 marker；不删除外部 NapCat/QQ、系统 PG、其他 Docker 卷/context 或其他应用证书；重装可保留数据；信任材料清理不误删其他证书（设计 §9.3）。
- **验证入口**：三平台卸载清单（待实现）；`tests/launcher/`†。
- **文档同步**：`docs/modules/launcher.md`†、`README.md`、[`docs/architecture.md`](../architecture.md) §10。

### L5-07 脱敏诊断包（版本/阶段/错误；不含密钥与正文）

- **目标**：诊断包只含版本、脱敏阶段与错误，不含 Token、CA 私钥、Model 根密钥、Provider secret、bootstrap、QQ 登录材料或消息正文。
- **范围/允许修改**：`launcher/cli/`、`launcher/core/`、`tests/launcher/`†。
- **依赖**：L5-06。
- **验收要点**：与现有日志脱敏规则一致；导出内容可被泄露扫描测试覆盖；路径中的用户名等本机信息按规则脱敏；诊断包不能用于恢复密码/凭据（设计 §9.3）。
- **验证入口**：`tests/launcher/`† 泄露扫描测试（待实现）；`cargo test`（W1 core/cli 测试已通过）；泄露扫描测试（待实现）。
- **文档同步**：`docs/modules/launcher.md`†（诊断包字段）、`docs/modules/infrastructure.md`（可观测性/脱敏）、`README.md`。

### L5-08 Release CI：OS/arch runner、签名先于整包、SBOM/来源/测试证据、干净机器验收

- **目标**：新增 desktop 构建/安装验收 CI；各 OS/arch 原生 runner 分别构建，动态库扫描与签名先于整包签名，产物带 release manifest/SBOM/来源与测试证据。
- **范围/允许修改**：`.github/workflows/`（新增 desktop workflow；`ci.yml`/`release.yml` 现有流程参考）、`deploy/desktop/`†、`scripts/ci/`。
- **依赖**：L5-01…L5-07。
- **验收要点**：macOS 签名/公证与 Windows 签名先于整包；每个受支持 OS/arch 至少一台干净机器/VM 验证并记录准确 OS/QQ/NapCat 版本；SBOM 与 `THIRD_PARTY_NOTICES.md` 一致；CI 不默认发送外部 QQ 消息（设计 §8C/§10 L5/§11）。
- **验证入口**：`scripts/ci/check-workflows.sh`（真实脚本）；`python3` YAML 解析（CI workflow-lint 现有做法）；新 workflow（待实现）。
- **文档同步**：[`docs/spec/ci-gates.md`](../spec/ci-gates.md)（首要）、`docs/spec/toolchain.md`、`README.md`、`THIRD_PARTY_NOTICES.md`（SBOM/第三方声明）。

## 9. W1 冻结任务（本分支实际执行，12 条）

> W1 只交付“启动器核心 + CLI”的可验证基础构件，不交付 Tauri 壳、系统信任、真实 Compose 安装/启停、
> 证书/PG/身份初始化、NapCat 向导、安装包或签名。以下 W1 任务按
> [`docs/spec/task-workflow.md`](../spec/task-workflow.md) 第 1 节模板冻结。

### 9.0 W1 状态快照（2026-11-08 实施后回填）

| ID | 任务 | 状态 | 验收证据（Lead 集成验收） |
| --- | --- | --- | --- |
| W1-01 | 执行边界与分支重命名 | 已完成 | 分支 `feat/cross-platform-launcher`；工作树交付，无 commit |
| W1-02 | Rust workspace 与工具链骨架 | 已完成 | 三 crate workspace + `Cargo.lock`；`cargo fmt/clippy/test` PASS |
| W1-03 | 平台矩阵与三平台数据目录解析 | 已完成 | `platform.rs`/`paths.rs`；随 core 93 unit + 1 integration 通过 |
| W1-04 | 安装状态机与原子持久化 | 已完成 | `state.rs` + `core/tests/install_flow.rs`；145 项测试通过 |
| W1-05 | 发布资源清单与 staging 校验 | 已完成 | `manifest.rs`；3 files/89 bytes staging 校验通过，篡改 → `manifest_size_mismatch` |
| W1-06 | 单实例锁与 owner 描述 | 已完成 | flock + owner 描述；单实例/二次获取 busy 测试通过 |
| W1-07 | Compose 后端检查与安装计划生成 | 已完成 | compose/plan/runner 已接线；backend 23 测试；dry-run 14 步、Compose 语义 |
| W1-08 | CLI：doctor/status/install --dry-run/version | 已完成 | CLI 10 unit + 18 integration；E2E 0/1/2/3、`--help` 0、dry-run 零副作用 |
| W1-09 | 本地诊断 | 已完成 | `diagnostics.rs`；`doctor --json` overall=warn（docker engine 未启动）+remediation，exit 0 |
| W1-10 | 质量门禁脚本与测试入口 | 已完成 | `scripts/quality/check-launcher.sh` 交付并 PASS（含 `--locked`）；未接入统一检查/CI（L5） |
| W1-11 | deploy/desktop 资源清单样例与目录约定 | 已完成 | `deploy/desktop/{README.md,resource-manifest.example.json}`；样例非安装产物 |
| W1-12 | 文档同步 | 已完成 | `docs/modules/launcher.md` 新建 + README/architecture/toolchain/设计状态行同步；75 个本地链接 0 断链 |

> 本表是 2026-11-08 Lead 集成验收后的回填事实（macOS arm64 本机，分支工作树，无 commit）；
> W1 全部完成；L0/L4/L5 仍为待开始，L1/L2/L3 部分任务为“部分实现（W2/W3 trial）”。最终门禁与
> E2E 证据见 §13，W2/W3 记录见 §14。

### 9.0.1 W2/W3 增补（详见 §14）

W1 之后的本轮 wave（W2/W3，2026-11-08）已把交付推进到“本机 macOS arm64 Native 试用版”：

- W2-01（安装引擎 + 私有 PG + 五服务 + 同源网关 + CLI）、W2-02（NapCat/QQ 业务闭环组件 + 缺口
  报告）、W2-03（技术方案）、W2-04（Lead 集成验收）——已完成；
- W3-01（G1 离线 assignment 工具 + G2 首绑修复）、W3-02（全链路 provision/chain + fake OneBot
  真栈闭环）、W3-03（plugin create-with-recipient report）、W3-04（Runtime report 授权回退）、
  W3-05（文档收口）、W3-06（本文回填）、W3-07（e2e/provision 孤儿进程清理）——已完成。
  W2/W3 合计 11 条（W2-01…04 + W3-01…07）**全部完成**。

真实证据、缺口与 L1/L2/L3 子集映射见 §14；W1 状态不因此改变。

### W1-01 执行边界与分支重命名（Lead，已完成）

- **目标**：把本次交付冻结为“仅启动器核心 + CLI 的 W1 分支”，分支重命名为 `feat/cross-platform-launcher`，明确不在本批的事项。
- **允许修改**：无仓库文件（仅分支重命名与元信息记录）。
- **禁止修改**：设计文档正文、`proto/`、`api/`、`docs/modules/`、任何业务源码。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**——本任务只做流程与范围冻结，不改变任何公共契约。
- **文档同步**：无需更新既有文档（分支名与边界记录在本文件 §1、§9、§12）；文档影响判断：无。
- **运行语义**：不涉及（无运行时行为）。
- **依赖和命令**：无前置。验证：`git branch --show-current`、`git rev-parse --short HEAD`、`git status --short`。
- **验收标准**：
  - [x] 分支为 `feat/cross-platform-launcher`
  - [x] 任务拆分基线 HEAD 记录为 `138d33df`（设计文档基点 `5366d094` 保持引用）
  - [x] 本文 §12 明确 W1 不含项

### W1-02 Rust workspace 与工具链骨架（Lead，已完成）

- **目标**：建立 `launcher/` 三 crate workspace（`core`/`backend`/`cli`），固定可复现的 Rust 工具链与 lint 配置，占位代码可编译，构建产物不入库。
- **允许修改**：`launcher/Cargo.toml`、`launcher/rust-toolchain.toml`、`launcher/core/Cargo.toml`、`launcher/backend/Cargo.toml`、`launcher/cli/Cargo.toml`、`launcher/core/src/lib.rs`、`launcher/backend/src/lib.rs`、`launcher/cli/src/main.rs`、`launcher/Cargo.lock`（建议提交）、`.gitignore`。
- **禁止修改**：`core/`、`control/`、`infrastructure/`、`adapters/`、`panel/`、`proto/`、`api/`、`docs/`（文档由 W1-12 负责）；不引入 `clap`、网络、异步运行时依赖；不提交 `launcher/target/`。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**——launcher 是独立本机外层模块，不新增跨进程或浏览器契约。本机契约：workspace `resolver = "2"`、三成员、`edition = "2021"`、`license = "MIT"`、`publish = false`、release profile `lto = "thin"`/`strip = "symbols"`；`core` 的公共 re-export 与 `ErrorCode` 由本任务冻结，后续任务不得擅自改动。
- **工具链**：`launcher/rust-toolchain.toml` 采用 `channel = "stable"`（`profile = "minimal"`、`components = ["rustfmt", "clippy"]`）；当前 stable 解析为 rustc/cargo 1.99.1。**不用“精确版本命名的 toolchain”来锁定**，版本以 `rustc --version` / `cargo --version` 实测输出为准；stable 后续漂移时按 toolchain 升级规则重新验收。
- **文档同步**：必须更新 `docs/modules/launcher.md`†（workspace 结构/工具链）、[`docs/spec/toolchain.md`](../spec/toolchain.md)（Rust stable 通道与 cargo 命令、CI 尚未接入的说明）；无需更新 `proto/`/`api/`/`docs/modules/*`（理由：未改变业务契约）。唯一来源：workspace 清单；顺序为先清单后文档。
- **运行语义**：无网络要求（依赖从 crates.io 获取并锁定 `Cargo.lock`）；`cargo fmt/clippy/test` 均在工作区根 `launcher/` 执行；不修改系统 Rust。
- **依赖和命令**：无前置。验证：`cd launcher && cargo fmt --check`、`cargo clippy --workspace --all-targets -- -D warnings`、`cargo test --workspace`、`cargo metadata --no-deps`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**：
  - [x] 三 crate 可编译、`cargo metadata --no-deps` 成功
  - [x] `rustc --version` / `cargo --version` 实测输出与工具链配置一致（当前解析 1.99.1）
  - [x] `launcher/Cargo.lock` 已生成（提交时入库）；`launcher/target/` 被 `.gitignore` 忽略；无生成物/密钥入库
  - [x] `check-launcher.sh` 可重复运行（W1-10 已交付并 PASS）

### W1-03 平台矩阵与三平台数据目录解析（已完成）

- **目标**：实现 `Platform`/`Arch`/`SupportLevel` 与 macOS/Linux/Windows 数据目录解析，把 10 个逻辑目录与 `install-state.json`/`release-state.json`/`instance.lock` 路径集中解析，并支持测试注入环境。
- **允许修改**：`launcher/core/src/platform.rs`、`launcher/core/src/paths.rs`、`launcher/core/tests/paths_*.rs`（建议新增）。
- **禁止修改**：`launcher/core/src/lib.rs` re-export 签名（如需改先报告 Lead）、其他 crate、`docs/`（W1-12）。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。本机 API：`Platform::current/support_level/support_note`、`Environment::current/from_lookup`、`DataPaths::resolve/with_root/directories/create_layout`；稳定错误码：`platform_unsupported`、`environment_missing`、`path_invalid`、`path_not_writable`、`io_failed`。支持矩阵：macOS aarch64/x86_64 = `Supported`；Linux x86_64 = `Supported`；Windows 与 Linux aarch64 = `Planned`（W1 不宣称可安装）。
- **文档同步**：必须更新 `docs/modules/launcher.md`†（平台矩阵/目录表）、`README.md`（数据目录，W1-12）、[`docs/spec/toolchain.md`](../spec/toolchain.md)（平台矩阵）；无需改 `proto/`/`api/`。
- **运行语义**：解析不创建目录；`create_layout` 幂等、`tls/` 与 `secrets/` 在 Unix 为 0700、不删除已有内容；Windows 缺 `LOCALAPPDATA` 返回 `environment_missing`；路径含中文/空格保留；测试不得依赖真实 HOME（通过 lookup 注入）。
- **依赖和命令**：W1-02。验证：`cd launcher && cargo test -p kiarabot-launcher-core paths`（过滤器以实际测试名为准）、`cargo fmt --check`、`cargo clippy --all-targets -- -D warnings`、`cargo test`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**：
  - [x] 三平台路径解析单测（注入 HOME/XDG/LOCALAPPDATA，不读本机真实目录）
  - [x] 10 个目录 + 3 个状态/锁文件路径断言；含中文/空格路径用例
  - [x] 私有目录 0700（Unix）、布局幂等、已有内容不被删除
  - [x] 缺环境/不可写分别映射稳定错误码；Planned 平台不被渲染为“已支持”

### W1-04 安装状态机与原子持久化（已完成）

- **目标**：实现 `install-state.json` schema v1 的安装状态机与原子持久化，支持重开恢复、UNKNOWN/阻塞语义，不保存任何秘密。
- **允许修改**：`launcher/core/src/state.rs`、`launcher/core/tests/state_*.rs`（建议新增）。
- **禁止修改**：`lib.rs`/`error.rs`（契约冻结）；不写业务库；不把安装状态伪装成新的业务 API 状态。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。持久文档契约：`InstallState{schema_version=1, install_id(UUIDv4), backend(compose|native), release_version, phase, steps[], created_at_ms, updated_at_ms}`；`InstallPhase`：`preparing/resources_verified/secrets_ready/cluster_ready/databases_ready/identity_ready/published/complete/blocked/unknown_outcome`；`StepStatus`：`pending/running/succeeded/failed/unknown`。稳定错误码：`state_missing`、`state_malformed`、`state_unsupported_schema`、`state_write_failed`、`state_step_blocked`、`state_unknown_outcome`、`state_not_resumable`。CLI 退出码不涉及（W1-08）。
- **文档同步**：必须更新 `docs/modules/launcher.md`†（状态机/文件格式/UNKNOWN 语义）；[`docs/modules/infrastructure.md`](../modules/infrastructure.md) 只读引用（空库初始化器拒绝重复执行的约束）；无需改 `proto/`/`api/`。唯一来源：launcher 状态文档；顺序：模块文档 → 实现/测试。
- **运行语义**：同目录临时文件 + `fsync` + `rename` + 目录 `fsync`；Unix 0600；进程崩溃导致 `running` 的步骤在重开时转为 `unknown`；`failed/unknown` 阻塞且不自动重跑；不自动清库、不重置管理员/安装 ID；时间戳与 phase 一致性校验。
- **依赖和命令**：W1-02/W1-03。验证：`cd launcher && cargo test -p kiarabot-launcher-core state`、`cargo clippy --all-targets -- -D warnings`、`cargo test`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**：
  - [x] 合法顺序推进 phase；非法回退/跳步被拒绝
  - [x] 模拟崩溃后 `running → unknown`；`blocked/unknown_outcome` 阻塞
  - [x] 原子写：残留临时文件不破坏旧状态；写失败返回 `state_write_failed`
  - [x] 损坏 JSON/未知 schema/不变量破坏分别返回明确错误码
  - [x] 文件权限 0600（Unix）；断言状态文档不含口令/token/私钥

### W1-05 发布资源清单与 staging 校验（已完成）

- **目标**：实现 `ResourceManifest`（schema v1）解析与 staging 校验：文件存在、大小、SHA-256、路径穿越、符号链接拒绝，作为后续下载/安装的唯一验证入口。
- **允许修改**：`launcher/core/src/manifest.rs`、`launcher/core/tests/manifest_*.rs`（建议新增）。
- **禁止修改**：`lib.rs`/`error.rs`；本任务不实现网络下载、解包、安装（属 L1-02）。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。文档契约：`ResourceManifest{schema_version=1, release_version, platform, files[{path,size,sha256,executable}]}`；`VerificationReport`；错误码 `manifest_malformed`、`manifest_unsupported_platform`、`manifest_path_unsafe`、`manifest_file_missing`、`manifest_size_mismatch`、`manifest_digest_mismatch`、`manifest_symlink_rejected`、`manifest_read_failed`。路径规则：非空、非绝对、`/` 分隔、无空/dot/parent 段、无反斜杠/NUL、不以 `/` 结尾。CLI 退出码不涉及。
- **文档同步**：必须更新 `docs/modules/launcher.md`†（清单格式/校验规则）、`deploy/desktop/README.md`†（样例说明，W1-11）、`README.md`（发布资源说明，W1-12）；无需 `proto/`/`api/`。
- **运行语义**：先校验 manifest 自身（schema/platform/路径合法/路径唯一），再逐文件流式 SHA-256；符号链接一律拒绝；错误按“首个违规条目 + 稳定错误码 + 脱敏路径”返回；不写入、不删除 staging；大文件不得整块读入。
- **依赖和命令**：W1-02/W1-03。验证：`cd launcher && cargo test -p kiarabot-launcher-core manifest`、`cargo clippy --all-targets -- -D warnings`、`cargo test`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**：
  - [x] 正常清单 + staging 样本通过，并报告文件数与字节数
  - [x] 大小/摘要不匹配、缺文件返回对应错误码
  - [x] `../`、绝对路径、反斜杠、NUL、`.`/`..` 段被拒
  - [x] 符号链接文件/目录被拒（`manifest_symlink_rejected`）
  - [x] 流式读取大文件、读失败映射 `manifest_read_failed`

### W1-06 单实例锁与 owner 描述（已完成）

- **目标**：实现 Unix `flock` 单实例锁与 `LockOwner` 描述（`install_id`/`pid`/`process_name`/`acquired_at_ms`），第二次启动能识别并提示激活现有窗口，而不是接管或杀进程。
- **允许修改**：`launcher/core/src/instance_lock.rs`、`launcher/core/tests/instance_lock_*.rs`（建议新增）。
- **禁止修改**：`lib.rs`/`error.rs`；本任务不实现 Windows 锁原语（随 L4-03 平台安全文件层落地）。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。锁文件路径为 `DataPaths::lock_file`（`state_dir/instance.lock`）；`LockOwner` JSON 字段固定；错误码 `instance_lock_busy`、`instance_lock_failed`、`platform_unsupported`；非阻塞获取；不按进程名/端口杀进程（设计 §4.3）。
- **文档同步**：必须更新 `docs/modules/launcher.md`†（单实例/二次双击语义）、`README.md`（单实例说明，W1-12）；无需 `proto/`/`api/`。
- **运行语义**：`flock(LOCK_EX|LOCK_NB)`；进程退出/崩溃由内核释放；owner 描述写入后 `fsync`；`read_owner` 不获取锁；二次启动遇 busy 返回可操作提示（激活现有窗口由 L0 壳实现）；不删除他人锁文件。
- **依赖和命令**：W1-02/W1-03。验证：`cd launcher && cargo test -p kiarabot-launcher-core instance_lock`、`cargo clippy --all-targets -- -D warnings`、`cargo test`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**：
  - [x] 首次获取成功；同进程/子进程第二次获取返回 `instance_lock_busy`
  - [x] 持锁进程异常退出后可重新获取
  - [x] owner 描述可读且不含秘密；缺失/空文件时 `read_owner` 返回 `None`
  - [x] 并发测试不出现两个同时成功

### W1-07 Compose 后端检查与安装计划生成（已完成）

- **目标**：实现 ComposeBackend 的只读环境检查（Docker CLI、Compose ≥2.24、context、project 资源范围）与 dry-run 安装计划生成（四库逐库、身份 bootstrap、分阶段启动），全部通过可注入 `CommandRunner`，测试不依赖真实 Docker。
- **允许修改**：`launcher/backend/src/{lib,compose,plan,runner}.rs`、`launcher/backend/Cargo.toml`、`launcher/backend/tests/`（如有）。
- **禁止修改**：`launcher/Cargo.toml`（workspace 依赖需 Lead 批准）、`launcher/core/**`；不执行真实 docker 写操作、不 `docker build`、不 `up -d`；不新增 Core RPC。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。本机契约：`CommandRunner` 端口（直接执行不经 shell，stdout/stderr 各截断 8 KiB；可执行文件不存在 → `backend_unavailable`，无法启动 → `backend_command_failed`；非零退出由调用方决定诊断级别）、`ComposeCheck{docker_present,compose_version,compose_version_ok,context,checks}`、`InstallPlan{install_id,backend,project_name,data_dir,release_version,platform,steps[]}` 与 `PlannedStep{id,phase,description,commands[{program,args}]}`；检查 id 为 `docker_cli`、`docker_compose`（≥2.24，版本不可解析给 warn）、`docker_context`、`compose_project`；错误码 `backend_unavailable`、`backend_version_too_old`、`backend_command_failed`、`backend_not_implemented`。
- **文档同步**：`docs/modules/launcher.md`（W1-12 已新建：Compose 后端/检查项/计划格式）、`docs/modules/infrastructure.md`（部署编排引用，只读）；无需 `proto/`/`api/`。
- **运行语义**：检查只读；project name 是资源所有权范围（`com.docker.compose.project` label），不得操作其他 Compose 项目的容器/网络/卷；计划 14 步：`resources.verify` → `dirs.create` → `secrets.generate` → `tls.generate` → `pg.cluster.init` → 四库逐库 `db.initialize.{identity,runtime,scheduler,model}`（非原子、逐库记录）→ `identity.bootstrap` → `config.publish` → `service.start`（Identity → Runtime/Scheduler/Model → Control/Panel 三段）→ `service.start.deferred_host` → `service.start.deferred_adapter`；`pg.cluster.init` 是 **Compose 语义**（`docker compose … up -d postgres`，无 host `initdb`），`service.start` 不再包含 postgres；默认 `deploy/compose.target.yml`/`deploy/target.env` 从 cwd 逐级向上探测仓库根并绝对化；计划不含秘密；dry-run 不写 `install-state.json`、不执行命令。单命令超时与真实执行链路属 L1，W1 未实现且不伪造。
- **依赖和命令**：W1-02/W1-04/W1-05。验证：`cd launcher && cargo test --workspace`（backend 23 项通过）、`cargo clippy --workspace --all-targets -- -D warnings`、`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**（2026-11-08 Lead 集成验收，见 §13）：
  - [x] 假 runner 覆盖 Compose ≥2.24 通过、<2.24 → `backend_version_too_old`
  - [x] 无 docker/引擎未启动 → 可操作诊断（本机 `doctor --json` overall=warn，docker engine 未启动，带 remediation）
  - [x] 计划含四库逐库、bootstrap、三段 `service.start`；`install --dry-run --json` 输出 14 步、零副作用
  - [x] 测试不访问网络、不执行真实 docker、不写数据目录；单命令超时与真实执行属 L1

### W1-08 CLI：doctor/status/install --dry-run/version（已完成）

- **目标**：实现 `kiarabot-launcher` 四个命令、稳定 `--json` 结构与 `0/1/2/3` 退出码；doctor 合并本地检查与 Compose 检查并输出可操作 remediation；`--help` 显式成功（退出 0）。
- **允许修改**：`launcher/cli/src/{main,args,doctor,install,output,status}.rs`、`launcher/cli/tests/cli.rs`、`launcher/cli/Cargo.toml`；`launcher/backend/**` 仅为 CLI 所需公开 API。
- **禁止修改**：core 契约签名（`lib.rs`/`error.rs`）、workspace `Cargo.toml`；不引入 clap/网络/异步；不新增业务 HTTP API。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。CLI 契约（W1 冻结，与 `docs/modules/launcher.md` §10 一致）：
  - `version --json`：`{"name":"kiarabot-launcher","version":"…","platform":{"os","arch"}}`；
  - `doctor --json`：`{"platform":{…},"overall":"pass|warn|fail","checks":[…]}`，`checks[]` 含 `id`/`status`/`summary` 与可选 `detail`/`remediation`；合并本地检查（`platform_support`/`data_directory`/`disk_space`/`install_state`）与 Compose 检查（`docker_cli`/`docker_compose`/`docker_context`/`compose_project`）；
  - `status --json`：`{"installed":bool,"state":<install-state 文档或 null>,"resumable":bool,"blocked_reason":string|null}`；
  - `install --dry-run --json`：`{"dry_run":true,"install_id":"…","backend":"compose","data_dir":"…","release_version":"…","steps":[{"id","phase","description","commands":[{"program","args"}]}],"diagnostics":[…]}`，**没有 `plan` 包装层**；`diagnostics` 只含 Compose 检查；
  - 退出码：`0` 成功；`1` 运行失败（检查失败、I/O/后端故障）；`2` 用法错误（未知命令/参数）；`3` 需人工处理（blocked/unknown 状态、后端未实现或过旧、实例锁被占用）；`--help`/`-h` 退出 `0`。
  - `--manifest <FILE>` 与 `--staging-dir <DIR>` 必须同时提供；提供后调用 W1-05 校验 staging 并在 `resources.verify` 步骤记录结果；`--backend native` 与无 `--dry-run` 的 `install` 在 W1 返回 `backend_not_implemented`（退出 3）且不产生副作用。
- **文档同步**：`docs/modules/launcher.md`（W1-12 已新建：CLI/退出码/JSON 契约）、`README.md`（命令用法，W1-12）、`docs/spec/toolchain.md`（launcher 命令入口）；无需 `proto/`/`api/`。
- **运行语义**：不等待网络；`status` 只读——发现遗留 `running` 步骤时按 `unknown_outcome` 显示并提示人工核对，**不落盘改写**（状态文件 sha256 不变）并退出 3；`install --dry-run` 零副作用（不写 `install-state.json`、不创建数据目录布局、不执行命令）；`--json` 时 stdout 只输出单个 JSON 文档（错误为 `{"error":{"code","detail"}}`），人类可读信息走 stderr。
- **依赖和命令**：W1-02…W1-09。验证：`cd launcher && cargo test --workspace`（cli 10 unit + 18 integration 通过）、`cargo run -p kiarabot-launcher -- version` / `-- doctor --json` / `-- status --json` / `-- install --dry-run --json` / `-- --help` / `-- --manifest … --staging-dir …`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**（2026-11-08 Lead 集成验收，见 §13）：
  - [x] `version --json` 输出 `{name,version,platform}`，退出码 0
  - [x] 未安装 `status --json`：`installed=false`、退出 0；含 `running` 步骤的状态只读显示 `unknown_outcome`、退出 3、状态文件 sha256 不变
  - [x] `doctor --json` 本机 overall=warn（docker engine 未启动，带 remediation）退出 0；`--help`/`-h` 退出 0；未知参数退出 2
  - [x] `install --dry-run --json` 输出 14 步、`diagnostics` 仅 Compose 检查、零副作用（全新目录 0 条目、不写 `install-state.json`）
  - [x] 无 `--dry-run` 的 `install` → `backend_not_implemented` 退出 3；合法 staging（3 files/89 bytes）校验通过，篡改为 `manifest_size_mismatch` 退出 1

### W1-09 本地诊断（已完成）

- **目标**：实现平台/目录可写/磁盘/安装状态四类本地检查，输出 pass/warn/fail/info 与 remediation，不执行外部命令、不读写业务数据。
- **允许修改**：`launcher/core/src/diagnostics.rs`、`launcher/core/tests/diagnostics_*.rs`（建议新增）。
- **禁止修改**：`lib.rs`/`error.rs`；不执行 docker/网络；不创建证书/秘密材料；不修改安装状态。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。本机契约：`CheckStatus{pass,warn,fail,info}`、`DiagnosticCheck{id,status,summary,detail?,remediation?}`、`DiagnosticReport{platform,checks[]}`、`DiagnosticOptions{min_disk_bytes = 2 GiB}`；check id 稳定（平台矩阵/目录可写/磁盘空间/安装状态）；退出码由 W1-08 决定。
- **文档同步**：必须更新 `docs/modules/launcher.md`†（诊断项/remediation 语义）、`README.md`（doctor 输出，W1-12）；无需 `proto/`/`api/`。
- **运行语义**：磁盘阈值 2 GiB；探测文件短生命周期写在实例根目录，不触碰 `secrets/`/`tls/`；聚合规则 fail > warn > pass（info 忽略）；summary/detail/remediation 不含秘密。
- **依赖和命令**：W1-02/W1-03/W1-04。验证：`cd launcher && cargo test -p kiarabot-launcher-core diagnostics`、`cargo clippy --all-targets -- -D warnings`、`cargo test`；`scripts/quality/check-launcher.sh`（W1-10 已交付并 PASS）。
- **验收标准**：
  - [x] 不支持平台 → fail + remediation；Planned 平台 → warn
  - [x] 只读目录 → fail；磁盘不足 → warn/fail 分级
  - [x] 状态缺失 → 非 fail（未安装）；状态损坏 → fail
  - [x] 检查不执行外部命令、不读写 secrets/tls（测试断言）

### W1-10 质量门禁脚本与测试入口（已完成）

- **目标**：新增 `scripts/quality/check-launcher.sh` 作为 launcher 单一质量门禁（fmt/clippy/test，失败即非零），并说明后续 `tests/launcher/` 集成测试入口的约定。
- **允许修改**：`scripts/quality/check-launcher.sh`（W1-10 新建，可执行）；`docs/spec/toolchain.md`（与 W1-12 协调）。
- **禁止修改**：其他 quality 脚本、`.github/workflows/`（属 L5-08）、launcher 源码（脚本暴露的格式问题回派对应 owner）。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。脚本契约：从仓库根运行，`set -euo pipefail`；依次执行 `cargo fmt --check`、`cargo clippy --workspace --all-targets --locked -- -D warnings`、`cargo test --workspace --locked`（`cd launcher`）；缺 cargo 时输出明确前置错误并非零退出，不伪造通过；不改工作区文件。**未接入** `./scripts/check-toolchain.sh` 与 CI（属后续 L5）。
- **文档同步**：必须更新 [`docs/spec/toolchain.md`](../spec/toolchain.md)（统一检查/单独检查命令）、`docs/modules/launcher.md`†（本地验证命令）；[`docs/spec/ci-gates.md`](../spec/ci-gates.md) 的 CI 接入在 L5-08；无需 `proto/`/`api/`。
- **运行语义**：幂等只读；任一子命令失败即退出非零并显示失败步骤；单次运行时间不设硬超时（无缓存时编译可能较久）；输出步骤起止。
- **依赖和命令**：W1-02…W1-08。验证：`bash -n scripts/quality/check-launcher.sh`、`./scripts/quality/check-launcher.sh`（已交付并 PASS，含 `--locked`）。
- **验收标准**：
  - [x] 脚本存在且可执行；`bash -n` 通过
  - [x] 正常 workspace 全绿退出 0
  - [x] 人为注入 fmt/clippy/test 失败分别非零退出并指出失败步骤
  - [x] 缺 cargo 时给安装提示且非零退出（不伪造通过）

### W1-11 deploy/desktop 资源清单样例与目录约定（已完成）

- **目标**：建立 `deploy/desktop/` 目录约定与 release manifest 样例（JSON），说明资源布局，不提交真实二进制；为 W1-05 校验与 L2/L3 打包对齐。
- **允许修改**：`deploy/desktop/README.md`†、`deploy/desktop/resource-manifest.example.json`†（W1-11 已落盘）、`deploy/desktop/data-layout.md`†（可选）。
- **禁止修改**：`deploy/compose.*.yml`、`deploy/docker/*`；不提交任何二进制/证书/密钥/真实产物；不修改 `THIRD_PARTY_NOTICES.md`。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**。样例 manifest 必须符合 `ResourceManifest` schema v1（`size`/`sha256` 为示例值，注明“示例非发布数据”）；路径相对 staging 根且 `/` 分隔；平台取值 `macos/linux/windows × aarch64/x86_64`；目录布局与 `DataPaths` 一致（`config/`、`tls/`、`secrets/`、`postgres/`、`host/`、`adapters/`、`packages/`、`backups/`、`logs/`、`install-state.json`、`release-state.json`）。
- **文档同步**：必须更新 `deploy/desktop/README.md`†、`docs/modules/launcher.md`†（目录约定）、`README.md`（数据目录，W1-12）；无需 `proto/`/`api/`。
- **运行语义**：样例只作文档与测试夹具，**不是安装产物**，不得被 supervisor 当作真实发布清单；大文件/秘密不入库；示例值不得用于任何真实安装。
- **依赖和命令**：W1-05（校验器）、W1-03（目录）。验证：`python3 -c 'import json;json.load(open("deploy/desktop/resource-manifest.example.json"))'`；`cargo run -p kiarabot-launcher -- install --dry-run --json --manifest deploy/desktop/resource-manifest.example.json --staging-dir <阶段目录>`（E2E 已验证合法 staging 3 files/89 bytes 通过，篡改 → `manifest_size_mismatch`）。
- **验收标准**：
  - [x] 样例 JSON 可解析、字段符合 schema v1
  - [x] 目录约定与 `DataPaths`/设计 §4.3 一致，无越界/符号链接示例
  - [x] 无二进制/秘密入库；README 明确“示例非发布数据”

### W1-12 文档同步（已完成）

- **目标**：按 task-workflow §5 同步 W1 文档：新建 launcher 模块文档，更新 README/architecture/toolchain/设计计划状态，保持“已实现/未实现”边界准确。
- **允许修改**：`docs/modules/launcher.md`†（W1-12 新建）、`README.md`（仓库结构/开发命令/边界）、[`docs/architecture.md`](../architecture.md)（§2 分层表运维层、§10 外层拓扑规划；不得写成已实现桌面产品）、[`docs/spec/toolchain.md`](../spec/toolchain.md)（Rust stable/命令/CI 未接入）、[`docs/plans/cross-platform-launcher.md`](cross-platform-launcher.md)（状态改为“部分实施：W1 启动器核心”并链接本文）。
- **禁止修改**：`proto/`、`api/`、[`docs/spec/coding-standard.md`](../spec/coding-standard.md)、[`docs/spec/boundaries.md`](../spec/boundaries.md)、[`docs/spec/task-workflow.md`](../spec/task-workflow.md)、[`docs/spec/ci-gates.md`](../spec/ci-gates.md)、其他 `docs/modules/*.md`。
- **契约**：Protobuf / OpenAPI / AsyncAPI 均**不涉及**——W1 未改变公共业务契约，只新增外层运维模块。文档契约：launcher 模块文档是启动器 CLI/状态机/错误码/目录的唯一说明；“未实现”清单必须包含 Tauri 壳、WebView TLS 信任、真实 Compose 安装/启停、证书生成、PG 集群、身份 bootstrap、NapCat 向导、安装包、签名。
- **文档同步**：必须更新上述 5 个文件；无需更新 `proto/`/`api/`/其他模块文档（理由：未改业务契约）。唯一来源与顺序：先 launcher 模块文档 → README/architecture/toolchain → 设计计划状态；校验命令：`git diff --check` + 内联 Python 标准库检查相对 Markdown 链接与代码围栏成对。
- **运行语义**：不涉及运行时；文档不得把 Planned 平台写为 Supported；命令必须真实存在或标“待实现”；相对链接必须真实；不夸大 W1 交付。
- **依赖和命令**：W1-02…W1-11。验证：`git diff --check`、`python3` 内联检查（链接/围栏）、人工核对“已实现/未实现”清单。
- **验收标准**：
  - [x] `docs/modules/launcher.md` 含职责/目录/状态机/CLI/错误码/安全边界/已实现-未实现清单
  - [x] README 加入 launcher 结构与开发命令，并声明“当前不是可安装产品”
  - [x] architecture/toolchain 更新且不夸大；设计文档状态更新并链接本文
  - [x] 链接/围栏/`git diff --check` 通过；无生成物/密钥

> 实施后回填：5 个同步文档（launcher 模块、README、architecture、toolchain、设计计划状态）共 75 个本地链接、0 断链；`git diff --check` OK。

## 10. 外部前置与阻塞

### 10.1 硬阻塞（没有它就无法完成验收）

| 前置条件 | 阻塞任务 | 当前现状 | 解除条件 |
| --- | --- | --- | --- |
| Windows 11 x64 构建机/runner | L4-01…L4-07、L5-08 | 现有 `.github/workflows/` 的 job 全部为 `ubuntu-24.04`；无 Windows runner | 接入 Windows runner 或自建构建机（需 VC++/MSVC/NSIS） |
| macOS x86_64 构建机/runner | L3-01、L3-07、L5-08 | 开发机为 macOS arm64（`build/architecture-installed/arm64-osx`）；无 x86_64 构建记录 | 增加 x86_64 runner/自建机；分架构构建 |
| Apple Developer ID 与公证凭据 | L0-06、L3-07、L5-08 | 未配置 | 发布者提供证书与 notarytool 凭据（不进仓库） |
| Windows 代码签名证书 | L4-07、L5-08 | 未配置 | 发布者提供 EV/OV 签名身份 |
| 真实 QQ 专用测试账号/会话 | L2-09、L5-08 | 未提供；现有验收仅 reference 纯文本群聊首轮 | 专用测试账号/会话；CI 不默认发外部消息 |
| Docker 引擎（含 Compose ≥2.24） | L1-03、L1-09、L1-10 | 本机 Docker 29.9.2 / Compose 5.6.1 可用；CI 无 Windows/macOS 容器验收 | 交付环境提供引擎；无引擎时走安装向导路径 |
| Tauri GUI 与系统信任交互测试环境 | L0-03、L0-06 | 只有 macOS 开发机；无三平台 WebView 矩阵 | 三平台 GUI 会话/VM，可执行系统授权提示 |
| 每 OS/arch 至少一台干净机器/VM | L3-07、L4-07、L5-08 | 未准备 | 干净机器/VM 清单与访问方式 |
| NapCat 上游许可证/分发策略确认 | L2-02 | 默认“不捆绑、不进入镜像”；上游许可证含用途/分发限制 | 按所选版本与授权条件确认后再决定分发方式 |
| PG/Python 归档来源与安全版本审查 | L3-02、L3-05 | `dependencies/architecture/` 尚未覆盖全部平台 | 归档锁、来源、摘要与安全审查记录 |

### 10.2 工具链与环境前置

- **Rust**：`launcher/rust-toolchain.toml` 使用 `channel = "stable"`（profile=minimal、rustfmt/clippy），实际 rustc/cargo 1.99.1。W1 的 `cargo fmt/clippy/test` 与 `check-launcher.sh` 已由 Lead 在带 cargo 的环境（macOS arm64 本机）实际运行通过（145 项测试 + 脚本 PASS）；复跑仍需 rustup 与 rustfmt/clippy 组件。Windows 未在 W1 编译验证（本就不在 W1 支持范围）。
- **Docker**：`docker compose version`（本机 5.6.1）与 `docker --version`（29.9.2）为 L1 实机验收前提；W1-07 的测试必须使用 fake `CommandRunner`，不得依赖真实 Docker。
- **现有基线工具**：Python 3.9+、Node 20.19+/npm 10+、CMake 3.24+、ripgrep 等要求见 [`docs/spec/toolchain.md`](../spec/toolchain.md) 的“要求/统一检查”章节；基线命令见 §1.3。
- **GitHub Actions**：现有 CI 只跑 `ubuntu-24.04`；desktop 构建矩阵（macOS arm64/x86_64、Windows、Linux arm64）需要新增 runner 与 workflow（L5-08），本分支不接入。

### 10.3 每项实现开始前重新冻结允许文件的规则

设计 §10 要求“每项实现开始前再冻结允许文件、版本及构建命令”。本文件把该规则具体化为：

1. 从 §2 总表取任务条目，在本文件或独立任务卡中写明：目标、允许修改的精确路径、禁止修改目录、契约影响、依赖版本、验证命令、文档同步清单；
2. 若允许修改与总表不一致，先改本文件并报告 Lead，再开工；不允许“顺手”扩大范围或格式化无关文件；
3. 涉及公共契约时先改唯一来源（`proto/` 或 `api/`）与模块文档，再改实现与测试；不涉及则在任务卡显式写“不涉及”及理由（例：W1 全部本机契约均不涉及 `proto/`/`api/`）;
4. 每项完成后报告实际运行的检查、未运行检查的原因与文档影响判断；验收证据不能只用“代码存在”替代。

## 11. 追溯矩阵

### 11.1 设计章节 → 任务 ID

| 设计章节 | 任务 ID |
| --- | --- |
| §1 推荐决策（Tauri + React + 六服务 + 两阶段） | L0-01、L0-06、L3-04、L4-07 |
| §2 当前工程差距 | L0-05（差距清单）、L1-01、L4-03（文件/进程语义） |
| §3.1 启动器职责 | L0-01、L1-01…L1-09、L2-01 |
| §3.2 Tauri 技术选型/Electron 备选 | L0-01、L0-03、L0-06 |
| §3.3 两种运行后端 | L1-03、L3-04 |
| §4.1 发布范围（Win x64/macOS 13+/Ubuntu） | L0-05、L5-08 |
| §4.2 随包资源与两种交付包 | L3-01、L3-02、L3-03、L5-01 |
| §4.3 安装资源与用户数据隔离 | W1-03、W1-06、L1-01、L1-05 |
| §5 首次安装与日常启动流程 | L1-01…L1-10 |
| §5.1 显式安装任务（六步） | L1-04、L1-05、L1-06、L1-07 |
| §5.2 幂等与失败恢复 | W1-04、L1-01、L1-10 |
| §5.3 服务启动/停止与故障语义 | L1-09、L2-07 |
| §6 Web 界面、同源与 TLS | L0-02、L0-03、L0-04、L1-08、L3-06 |
| §7.1 NapCat 架构位置 | L2-01、L2-06 |
| §7.2 两种接入模式 | L2-01、L2-02 |
| §7.3 平台策略 | L2-02、L2-09 |
| §7.4 QQ 接入向导的准确顺序（9 步） | L2-03、L2-04、L2-05、L2-06、L2-07、L2-08 |
| §7.5 断线和版本更新 | L2-05、L2-07、L2-09、L5-01 |
| §8A 启动器与安装编排 | L0-01、W1-02…W1-11、L1-10、L2-08 |
| §8B C++ 平台层 | L4-01、L4-02、L4-03、L4-04 |
| §8C 构建与资源打包 | L3-01、L3-02、L1-03、L5-08 |
| §8D Python Adapter 与 Web 面板 | L2-03、L2-06、L2-08、L3-03、L4-05 |
| §9.1 证书续期 | L1-05、L5-02 |
| §9.2 更新与回滚 | L5-01、L5-03、L5-04 |
| §9.3 卸载和诊断 | L5-06、L5-07 |
| §10 L0 | L0-01…L0-06 |
| §10 L1 | L1-01…L1-10 |
| §10 L2 | L2-01…L2-09 |
| §10 L3 | L3-01…L3-07 |
| §10 L4 | L4-01…L4-07 |
| §10 L5 | L5-01…L5-08 |
| §11 构建、测试与最终验收 | W1-10、L0-04、L1-10、L2-09、L3-07、L4-07、L5-08 |
| §12 文档影响 | W1-12、L5-08 |

### 11.2 设计 §8 具体文件清单 → 任务

| 设计 §8 文件/目录 | 任务 |
| --- | --- |
| `launcher/`（建议新增：Tauri 壳、状态机、supervisor、后端、网关、IPC、托盘、单实例、诊断） | W1-02…W1-10（核心/后端/CLI/锁/诊断）、L0-01、L1-01、L1-09、L3-04 |
| `deploy/desktop/`（建议新增：资源描述、安装模板、平台布局） | W1-11、L1-03、L1-04、L3-01、L5-01 |
| `tests/launcher/`（建议新增：真实安装/恢复/故障验收） | L1-10、L2-09、L3-07、L4-07、L5-03、L5-07 |
| `scripts/deploy/target_host_credential.py`（复用文件边界） | L1-05、L1-07、L4-04（复用，不改其语义） |
| `scripts/local/start.py`、`scripts/local/napcat.py`（保持开发用途） | 不纳入产品调用链；基线不修改（设计 §8A） |
| `core/include/kiarabot/core/runtime/platform/host_process.hpp` | L4-01 |
| `core/src/runtime/platform/host_process.cpp` | L4-01 |
| `core/app/host_composition.cpp` | L4-01 |
| `core/src/runtime/platform/service_process.cpp` | L4-02 |
| `core/src/runtime/platform/service_config.cpp` | L4-02、L4-03 |
| `core/src/runtime/platform/sealed_instance_delegation_source.cpp` | L4-03 |
| `core/app/identity_bootstrap_main.cpp` | L4-03 |
| `infrastructure/postgres/migrate/initialize_main.cpp` | L4-03 |
| `infrastructure/postgres/src/database.cpp` | L4-03 |
| `infrastructure/identity_crypto/src/key_files.cpp` | L4-03 |
| `control/api/src/target/secret_file_delivery.cpp` | L4-04 |
| `control/api/src/target/owner_gateway/bootstrap.cpp` | L4-04 |
| `CMakePresets.json`、根 `CMakeLists.txt`、`cmake/` | L3-01、L4-06 |
| `dependencies/architecture/` | L3-02、L3-05、L4-06 |
| `deploy/docker/{suite,adapter,panel}.Dockerfile`、`compose.*.yml` | L1-03（过渡版固定 digest/arm64/按需 Adapter）、L1-08（浏览器侧 TLS） |
| `.github/workflows/` | L5-08 |
| `adapters/nonebot/.../bridge.py` | L4-05 |
| `adapters/nonebot/.../__main__.py` | L2-06（Token 文件装载）、L4-05（Windows 停止适配） |
| `adapters/nonebot/pyproject.toml`、`uv.lock`、`sdk/python/` | L3-03 |
| `panel/src/App.tsx`、`main.tsx`、`src/views/p12-live.tsx`、`src/api/`、`src/stream/` | L2-08 |
| `control/api/`（补向导必需 owner 管理接口） | L2-03（契约先行） |

### 11.3 W1 → 设计章节

| W1 | 设计依据 |
| --- | --- |
| W1-01 | §10 前言“每项实现开始前再冻结” |
| W1-02 | §3.1、§8A |
| W1-03 | §4.3、§10 L0（平台清单基础） |
| W1-04 | §4.3、§5.1、§5.2 |
| W1-05 | §4.2 |
| W1-06 | §4.3 |
| W1-07 | §3.3、§5.1 |
| W1-08 | §3.1、§5.3（诊断/状态入口） |
| W1-09 | §3.1、§5.3 |
| W1-10 | §11 |
| W1-11 | §4.2、§8A |
| W1-12 | §12 |

### 11.4 本文未单列的任务及理由

- **工期估算（设计 §10 的 43–77 人日）**：属排期，不是可执行任务；不纳入任务表。
- **Electron 备选方案的独立任务**：并入 L0-03/L0-06 的决策门（TLS 信任 PoC 未通过时触发），不单列。
- **跨主机部署/断网演练、高可用、多副本**：设计 §1/§11 明确延期或非目标，不纳入 L0–L5。
- **Tauri 托盘菜单/设置页等 GUI 细节**：分散到 L0-01（壳）、L1-09（关闭收托盘/退出并停止）、L5-06（卸载/信任清理），不单列以免过度设计。
- **现有六服务基线的回归命令**：作为 §1.3 验证入口引用，不新建任务（既有 CTest/脚本已是证据）。
- **NapCat 上游许可证/商业分发法务确认**：外部前置（§10.1），不是代码任务；需要维护者决策。
- **模型 Provider/真实计费、私聊/审批/撤回等既有残余项**：超出启动器范围，沿用设计 §11 的残余项登记，不在本任务表重复。

## 12. W1 未实现/未验收边界

### 12.1 W1 实际交付（本分支，2026-11-08 已完成）

- 状态：W1-01…W1-12 **全部完成并通过验收**，交付于分支 `feat/cross-platform-launcher` 工作树，**无 commit**（由 Lead 决定）；验收证据见 §13。
- `launcher/` Rust workspace：`core`（平台矩阵、三平台数据目录、安装状态机、资源清单校验、单实例锁、本地诊断）、`backend`（Compose 环境检查与 14 步 dry-run 安装计划，可注入命令执行器）、`cli`（`version`/`doctor`/`status`/`install --dry-run`，`--json` 与 0/1/2/3 退出码）。
- 质量门禁：`cargo fmt/clippy/test` 全绿（145 项测试）+ `scripts/quality/check-launcher.sh` PASS（含 `--locked`）；launcher 尚未接入 `check-toolchain.sh`/CI（属 L5）。
- 文档：`docs/modules/launcher.md` 新建；README、architecture、toolchain 与设计计划状态行同步完成（`git diff --check` OK、5 文档 75 本地链接 0 断链）。
- 发布资源样例：`deploy/desktop/{README.md,resource-manifest.example.json}`（W1-11，非安装产物）。

### 12.2 明确不在 W1（不得在交付说明中暗示已具备）

- **Tauri 桌面壳、托盘、单实例窗口激活、受限 IPC、安装向导 UI**：L0-01 起，后续 L 层。
- **WebView/系统 TLS 信任导入与清理、本机网关实际代理**：L0-02/L0-03/L1-08。
- **真实 Compose 安装/启停**：W1 只做只读检查与 dry-run 计划，不执行 `docker build`/`up -d`，不生成证书/PG/身份材料。
- **证书生成/轮换、私有 PG cluster、四库初始化、Identity bootstrap**：L1-05…L1-07、L5-02。
- **NapCat 引导安装/接入向导、账号创建、绑定与凭据交付**：L2 全部任务。
- **NativeBackend、Windows 平台层、安装包（NSIS/.dmg/.deb/AppImage）、签名/公证/SBOM**：L3–L5。
- **升级/备份/恢复/卸载 CLI、诊断包**：L5-03…L5-07。
- **真实 QQ/NapCat 三平台验收、CI desktop 构建 job**：L2-09、L5-08。
- 设计文档中的支持范围、工期与平台结论仍是设计目标；W1 的 `Platform::support_level` 只表达“launcher 核心矩阵”，不表达“该平台可安装”。

### 12.3 状态维护约定

1. W1 状态（§9.0）已由 Lead 集成验收后回填为“已完成”，并记录命令与输出摘要（§13）；若后续复跑失败，改回“进行中”并记录失败命令与输出，不得只改状态不记录证据。
2. L0–L5 状态（§2.2）在对应任务开工时由 owner 改为“进行中”，验收通过后改为“已完成”；任务状态变更不修改设计文档结论。
3. 若实现与设计冲突：先以设计文档与公共契约为准，在同一变更中修正文档/实现，并在交付说明中报告差异；不得用代码注释掩盖不一致。
4. 本文与设计文档冲突时：设计文档是唯一设计来源，本文按设计更新；本文的任务拆分错误按“改任务卡 + 报告 Lead”处理。
5. “部分实现（W2/W3 trial）”不是“已完成”：只有该 L 任务的全部验收项（含 Compose/打包/真实 QQ/
   三平台/故障矩阵等）通过后才能改为“已完成”；W2/W3 证据只作为子集证据，整体验收结论以 §2.2
   与设计 §10 为准（记录见 §14）。
6. “部分完成/外部阻塞”只能记录已完成部分与阻塞条件（如 Apple Developer ID/公证、Windows/Linux
   runner、干净机器）；外部条件具备并补跑对应验收后才能改“已完成”，不得把外部阻塞写成代码未做
   （记录见 §15）。

## 13. 本文自检记录

本节记录任务拆分文档的自检，以及 W1、W2/W3 与 W4/L0 实施后的最终验收证据（2026-11-08 / 2026-11-09）。

### 13.1 文档自检（文档负责人）

```bash
git diff --check
git diff --no-index --check /dev/null docs/plans/cross-platform-launcher-tasks.md
python3 内联检查（标准库：相对链接 / 代码围栏 / 任务编号）
```

- 结果：`git diff --check` 通过；相对 Markdown 链接全部存在（W4 回填后复跑：**75 个相对链接
  0 断链**）、代码围栏成对、L0–L5 总表 47 条 = 明细 47 条、W1 明细 12 条、W2/W3 任务 11 条、
  W4 任务 6 条、无重复 ID。
- 相关文档同步检查：`docs/modules/launcher.md`、`README.md`、`docs/architecture.md`、
  `docs/spec/toolchain.md`、`docs/plans/cross-platform-launcher.md` 共 5 个文档、**75 个本地链接
  0 断链**；`git diff --check` OK。

### 13.2 W1 最终质量门禁（Lead 在带 cargo 的环境实际运行）

```bash
cd launcher
cargo fmt --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
../scripts/quality/check-launcher.sh
```

- 结果：全部 PASS；`cargo test --workspace` 共 **145 项**：core 93 unit + 1 integration、
  backend 23、cli 10 unit + 18 integration；`check-launcher.sh` PASS（含 `--locked`）。
- 工具链：`launcher/rust-toolchain.toml` `channel = "stable"`（profile=minimal、rustfmt/clippy），
  实际 rustc/cargo 1.99.1；环境为 macOS arm64 本机，Windows 未在 W1 编译验证。

### 13.3 CLI E2E 证据（真实的 `kiarabot-launcher` 二进制）

- `doctor --json`：`overall=warn`（docker engine 未启动，带 remediation），退出码 0；
- `status --json`：未安装 `installed=false`，退出码 0；含 `running` 步骤的状态只读显示
  `unknown_outcome`，退出码 3，状态文件 sha256 不变；
- `install --dry-run --json`：14 步，零副作用（全新目录 0 条目、不写 `install-state.json`）；
  `diagnostics` 只含 Compose 检查（`docker_cli`/`docker_compose`/`docker_context`/`compose_project`）；
- `--help`/`-h` 退出 0；未知参数退出 2；`install`（无 `--dry-run`）→ `backend_not_implemented` 退出 3；
- `--manifest/--staging-dir`：合法 staging 校验 3 files/89 bytes 通过；篡改 → `manifest_size_mismatch` 退出 1。

- 未运行：真实 Docker Compose 安装/启停、Tauri 壳、三平台安装包、真实 QQ；这些明确不在 W1（§12）。
- 原“本机无 cargo 的风险”已由 Lead 的验收环境消除；复跑 Rust 命令仍需具备 rustup 的环境。
- 本文引用的路径均已核实；标注 `†` 的路径是任务拆分时的建议新增，W1-10/11/12 已部分落地（以工作区为准），
  其余 `tests/launcher/` 等仍待 L 层创建。

### 13.4 W2/W3 真实门禁与端到端证据（Lead 验收，2026-11-08）

- **桌面单测（最新）**：`scripts/desktop/tests` **148 passed / 4 skipped**（Lead 最新实跑；此前
  快照 75 passed / 6 skipped 保留，以最新为准；更早 W2 缺口报告 §11.1 的 52 项为早期口径）。
- **C++ targeted ctest**（W3-01 修复证据，均为真实注册名）：`p04_identity_offline_assignments`、
  `p04_identity_bootstrap_offline_assignments`、`p12_control_owner_gateway`、`p12_secret_delivery`、
  `p12_bootstrap_delivery_e2e`。
- **真栈闭环**：`python3 scripts/desktop/tests/e2e_real_stack.py --fresh` 退出码 0（≈53s）；
  同数据目录幂等复跑退出码 0（≈45s）；`--adapter-only` 退出码 0。
- **Lead 独立复跑**：幂等 e2e 也 exit 0（`reply_text=收到：hello-desktop-w3-1`、plugin credential
  `state=BOOTSTRAP_DELIVERY_DELIVERED`、adapter readiness `READY`、资源 `reused=true`）。
- **业务证据**：fake OneBot 收到 `send_group_msg` 文本“收到：hello-desktop-w3-1”，replies=1；
  网关默认 `https://localhost:8443`（默认端口 8443/18443；本机某次因残留进程自动回退 +2 到
  8445/18445/55434，已清理，实际端口以 `data/desktop/config/endpoints.json` 为准）；实例 CA 已
  导入本机 login keychain；admin 密码文件为 `data/desktop/secrets/admin-password`（0600）。
- **NapCat**：容器运行、WebUI `http://127.0.0.1:6099/webui/`、状态 `awaiting_user_login`（待用户
  扫码，脚本不代扫）；**真实 QQ 单账号/单会话已于 2026-11-09 验证**（见 §14.7）；三平台与 L2-09 矩阵未验证。
- **已验证（2026-11-09）**：真实 QQ 单账号/单会话消息闭环（用户扫码登录 self_id=3461773261，入站→回复；见 §14.7）。
- **未运行/未验收**：三平台真实 QQ、L2-09 完整矩阵、安装包/签名/公证、证书轮换、升级/备份/卸载、
  真实 Compose 安装启停；这些仍归 L0/L1/L2/L3/L4/L5（§14.6）。
- **Lead 最终复跑**：幂等 e2e rc=0、desktop pytest 148 passed / 4 skipped、全量 `cmake --build`
  通过。

### 13.5 W4/L0 质量门禁与证据（2026-11-09）

- **Rust**：`launcher/` workspace 与 `launcher/desktop/` 独立工程（`[workspace]` 空声明，不加入
  `launcher/` workspace）均通过 `cargo fmt --check` / `cargo clippy --all-targets -- -D warnings` /
  `cargo test`；desktop 工程 `Cargo.lock` 随工程交付。
- **Python**：`scripts/desktop/tests` 最新 `pytest 195 passed / 4 skipped`，其中 W4-02 新增 36 个
  信任/自检单测（`test_l0_trust_selftest.py`）。
- **Tauri 真链自检**：`tests/launcher/run-l0-selftest.sh` 退出码 0；`data/desktop/run/l0-selftest.json`
  为 `outcome=passed`（`login=200`、`me=200`、`list_read=200 items=4`、`websocket=health
  session_ready=true`、`elapsed_ms=593`、TLS 未降级）。
- **签名样机**：ad-hoc `codesign --force --deep -s -` 与 `--verify --deep --strict` 通过；
  `spctl -a -vv` 为 `rejected`（无 Developer ID/公证，外部阻塞，非代码缺陷）。
- **未运行/未验收**：三平台（Windows/Linux WebView 与信任库）、Developer ID 真签名与公证、
  Tauri `.app` 打包、干净机器/VM、安装包与发布验收；这些仍归 L3/L4/L5。

## 14. W2/W3 本机试用版实施记录（2026-11-08）

> **本章定位**：W2/W3 是 W1 之后本轮新增的 wave 编号（2026-11-08），**不是**原任务文档
> L0–L5 编号的替代，也不改变 W1 记录。本章如实回填 W2/W3 的实施状态、真实证据、剩余缺口，以及
> 它们对 L1/L2/L3 的**子集覆盖**；W2/W3 的 trial 结论只在本机 macOS arm64 开发环境成立。
>
> **与设计/任务的关系**：设计来源仍是 [`cross-platform-launcher.md`](cross-platform-launcher.md)；
> Native 先行的顺序理由与 M1–M5 里程碑见 [`desktop-trial-wave2.md`](desktop-trial-wave2.md) §3、§4；
> 业务能力缺口与逐项核对见 [`desktop-messaging-gaps.md`](desktop-messaging-gaps.md)。
> 为不改动既有章节编号，本章作为实施记录附录放在文末；§9.0.1 与 §13.4 交叉引用本章。
>
> **不构成整体验收**：L1/L2/L3 中只有部分子集被 W2/W3 trial 覆盖（§14.5），**没有任何 L 任务
> 因本章改为“已完成”**；L0/L4/L5 全部保持“待开始”。真实 QQ 单账号/单会话已验证（2026-11-09）、无安装包/签名、无三平台、
> 无 Compose 真实安装、无证书轮换/升级/备份/卸载。

### 14.1 W2/W3 任务表

| ID | 目标 | 状态 | 证据（2026-11-08） | 剩余缺口 / 归属 |
| --- | --- | --- | --- | --- |
| W2-01 | Native 目标栈第一层：`scripts/desktop/` 安装引擎（目录/证书/私有 PG/四库/离线身份 bootstrap/五服务配置）、最小 supervisor、同源 HTTPS 网关、CLI（`install`/`start`/`stop`/`status`/`doctor`/`gateway`/`smoke`/`publish-configs`） | 已完成 | [`scripts/desktop/README.md`](../../scripts/desktop/README.md)；默认 `https://localhost:8443`（默认 8443/18443，实际以 `config/endpoints.json` 为准）面板可登录；admin 密码 `data/desktop/secrets/admin-password`（0600）；`kiarabot.py smoke` 通过 | 不含 Host 进程、Tauri 壳、安装包；Compose 后端未验证（L1） |
| W2-02 | NapCat/QQ 业务闭环调研与组件：`scripts/desktop/{messaging,adapter,plugin,host,napcat}.py` + 缺口报告 | 已完成 | [`desktop-messaging-gaps.md`](desktop-messaging-gaps.md) §11（fake OneBot 闭环 exit 0、逐项真实联调记录）；定位 G1/G2/G3/G5/G6 等 | 业务闭环依赖 W3 修复；真实 QQ 单账号/单会话已验证（2026-11-09，见 §14.7），L2-09 完整矩阵未验证 |
| W2-03 | 技术方案与实施记录：`docs/plans/desktop-trial-wave2.md` | 已完成 | 文档已落盘，含 §1 事实、§3 Native 先行理由、§4 里程碑、§5 事实 | 最终文档收口由 W3-05 文档任务覆盖 |
| W2-04 | Lead 集成、真实验收与修复 | 已完成 | 本章 §14.3、§13.4 的证据；W3 缺口修复详情见 §14.4 | 真实 QQ 单账号/单会话已验证（2026-11-09） |
| W3-01 | G1 离线精确身份授权工具（`kiarabot-identity-bootstrap --assignments FILE`）+ G2 Control 首绑 `expected_version` 语义修复 | 已完成 | [`core/app/identity_bootstrap_main.cpp`](../../core/app/identity_bootstrap_main.cpp)（assignments 模式）；`control/api/src/target/owner_gateway/accounts.cpp` 首绑转发、Runtime 做 CAS 决策；C++ targeted ctest 见 §13.4 | 在线子资源授权 API 仍缺（G1 在线路径）；target 契约状态翻转未做 |
| W3-02 | 全链路 provision/chain + fake OneBot 真栈闭环：[`provision.py`](../../scripts/desktop/provision.py)、[`chain.py`](../../scripts/desktop/chain.py)、[`e2e_real_stack.py`](../../scripts/desktop/tests/e2e_real_stack.py) | 已完成 | `e2e_real_stack.py --fresh` rc=0（≈53s）；幂等复跑 rc=0（≈45s）；`--adapter-only` rc=0；Lead 独立复跑幂等 e2e 也 exit 0（reply_text=收到：hello-desktop-w3-1、plugin credential `state=BOOTSTRAP_DELIVERY_DELIVERED`、adapter readiness `READY`、资源 `reused=true`）；desktop 单测最新 148 passed / 4 skipped（此前 75/6 快照保留，见 §13.4） | 真实 QQ 单账号/单会话已验证（2026-11-09）；G5/G6/G8 未修；试运行/换号/失效 Token 矩阵未验（L2-09）；e2e 孤儿进程清理见 W3-07 |
| W3-03 | Control plugin create-with-recipient 的 report 复用创建命令委托 | 已完成 | `control/api/src/target/owner_gateway/bootstrap.cpp` 移除 report 重新委托；e2e 中 plugin bootstrap delivery `state=BOOTSTRAP_DELIVERY_DELIVERED`、receipt/GET 复核一致 | 无（plugin delivery 已闭环） |
| W3-04 | Runtime plugin report instance 授权失败时按 `CreateInstance` 方法策略回退安装级授权 | 已完成 | `core/src/application/target/runtime_resources/bootstrap.cpp`；首次 authorize 失败按创建命令方法策略复核 delegated 权限/scope；adapter 分支、sink/CAS/明文擦除语义不变 | Host 托管路径（G5/G9）仍未闭环 |
| W3-05 | 文档收口（launcher 模块、README、`desktop-trial-wave2.md` 等，另一文档任务） | 已完成 | 对应文档任务与 W3 记录收口完成（以工作区文档为准） | 无（后续文档改动按常规同步规则） |
| W3-06 | 任务拆分文档 W2/W3 实施记录与 L1–L3 状态回填（本章 + §9.0.1 + §13.4） | 已完成 | 本章、§2.2/§9.0/§12.3/§13 更新；Lead 最终复核通过 | 无（本次不 commit） |
| W3-07 | e2e/provision 孤儿进程清理（desktop-messaging）：PID 跟踪清理替代全局扫描（已删 `pkill`/`pgrep` 模式），每次运行 `finally` 全量清理 control/gateway 等残留 | 已完成 | 五路径真实复跑全部 rc=0 且 `cleanup=ok`：`--fresh` 54.3s、幂等 43.3s、`--adapter-only` 26.8s、`--napcat-setup` 2.8s、`--fail-stage provision` 8.4s、`--fail-stage chain` 27.7s；`recorded_pids={}`、11 个 guarded 端口全关、只读 `pgrep` 为空；单测 86 OK（新增 `test_cleanup.py`）。此前残留导致端口回退 8445/18445（55434），已由 Lead 清理 | 清理失败必须暴露为失败/非零退出，不得静默掩盖 |

> **W2/W3 统计**：共 11 条（W2-01…04 + W3-01…07），**全部已完成**；本节只记录 trial 事实，
> 不改变 L0–L5 状态（L1/L2/L3 部分实现见 §14.5，整体验收仍未通过）。

### 14.2 实施顺序调整说明（Native 先行）

原方案建议顺序是 L0 → L1 → L2 → L3 → L4 → L5（设计 §10）。本轮的**实施顺序**调整为：先做
Native 本机栈（W2-01，对应 L3 的“本机原生可运行”子集），同期做 L2 业务闭环（W2-02/W3），
Tauri GUI 与 Compose 后端后补。理由引用 [`desktop-trial-wave2.md`](desktop-trial-wave2.md) §3.3：

1. **Compose 路径在 Apple Silicon 上验证成本高**：`deploy/docker/suite.Dockerfile` 固定 `x64-linux`、
   多个 Compose 服务固定 `linux/amd64`（设计 §2 已记录），本机需仿真/交叉构建，且容器内核语义
   （UID/volume 权限、bind mount 的 0600 等价）还要逐项重验；既慢又不构成最终桌面形态。
2. **Native 才是最终桌面形态**：设计 §1/§3.3 明确正式桌面默认 NativeBackend；先打通 Native 可尽早
   暴露 PG TLS/SCRAM、四库逐库初始化、身份 bootstrap、服务 readiness、同源/TLS 与进程编排问题。
3. **用户目标是“可使用”而不是“先覆盖全部阶段”**：设计 §10 本身建议先完成 L0–L2 作为可试用版本；
   把 Native 本机子集提前，让“登录面板 + 消息闭环 + 停止无残留”尽早成为可验证事实。
4. **复用 W1 契约**：数据目录布局（`launcher/core/src/paths.rs`）、`install-state.json` schema v1、
   稳定错误码/退出码已冻结，Native 安装器直接对齐，成本低且为后续 NativeBackend 留接口。

**这是实施顺序调整，不是验收结论变更**（同 `desktop-trial-wave2.md` §3.4）：L0 的 Tauri/系统信任、
L1 的 Compose 故障矩阵、L2 的三平台真实 QQ、L3 的安装包/资源锁/NativeBackend、L4/L5 均未完成；
本章不据此宣称任何 L 阶段通过。

### 14.3 真实证据与未验证边界

**已验证（本机 macOS arm64，2026-11-08）**

- 安装/启停/冒烟：`python3 scripts/desktop/kiarabot.py install|start|status|stop|doctor|smoke` 可用；
  服务 readiness 为真实 probe（非固定 sleep），停止后无残留子进程（README 命令与 W2-01 实现）。
- 同源网关：默认 `https://localhost:8443`（默认端口 8443/18443；本机某次因残留进程自动回退
  +2 到 8445/18445/55434，已清理；实际端口以 `data/desktop/config/endpoints.json` 为准）；实例 CA
  已导入本机 **login keychain**；面板静态托管 + `/api/*`、`/ws/*` 反代；admin 登录密码只从
  `data/desktop/secrets/admin-password`（0600）读取。
- fake OneBot 真栈闭环（`e2e_real_stack.py --fresh` rc=0 ≈53s）：install → start → provision →
  真实 Adapter 连真实 Runtime AdapterBridge → 真实 `plugins/local-reply` 经真实 SDK/PluginBridge →
  fake OneBot 收到 `send_group_msg` 文本 **“收到：hello-desktop-w3-1”**（replies=1）→ stop 无残留。
- 幂等复跑（同数据目录）rc=0 ≈45s：account/installation/instance 复用、离线 assignment no-op、
  binding/凭据复用，不重复创建或授权。Lead 独立复跑幂等 e2e 也 exit 0（`reply_text=收到：
  hello-desktop-w3-1`、plugin credential `state=BOOTSTRAP_DELIVERY_DELIVERED`、adapter readiness
  `READY`、资源 `reused=true`）。
- 单元测试：`scripts/desktop/tests` 最新 **148 passed / 4 skipped**（Lead 最新实跑；此前
  75 passed / 6 skipped 快照保留，以最新为准；§13.4）。
- NapCat：容器运行、WebUI `http://127.0.0.1:6099/webui/`、状态 `awaiting_user_login`（待用户扫码）。

**未验证（不得暗示已具备）**

- 真实 QQ 三平台与 L2-09 完整矩阵（换号、失效 Token、丢 ACK、断线重启）；单账号/单会话本机验证已通过（§14.7）；
  sink report/ACK 丢失、Adapter/NapCat 断线重启矩阵（L2-09）。
- 三平台（Windows/Linux 任一）、安装包/签名/公证、PATH 隔离、Tauri 壳与系统信任导入（L0/L3/L4/L5）。
- 真实 Compose 安装/启停、故障与恢复矩阵（L1）；证书轮换/续期、升级/回滚、备份/恢复、卸载
  与信任清理（L5）。
- target 契约翻转：adapter-bindings、plugin-state、desired-state 等 OpenAPI `x-contract-status`
  与 registry target override 仍与源码实现不一致，未翻转（见 §14.4）。

### 14.4 缺口清单（G 系列）与修复状态

来源：[`desktop-messaging-gaps.md`](desktop-messaging-gaps.md) §9（G1–G9）+ 本轮 W3 修复。
“已修”只表示该缺口在本机 trial 的产品路径上闭环，**不**表示对应 L 任务完成。

| 缺口 | 级别 | 状态 | 说明/证据 | 后续归属 |
| --- | --- | --- | --- | --- |
| G1 新建资源的“精确子资源授权”无在线登记路径 | P0 | 已修（离线路径） | W3-01 提供 `kiarabot-identity-bootstrap --assignments FILE`（批量/原子/版本 CAS/审计）；`provision.py` 用它做 A/B 两次授权窗口。在线 assignments API 仍缺 | 在线路径 → L2-03（Control 接线 + 契约） |
| G2 首次 Adapter 绑定语义矛盾（Control 强制 `expected_version` vs Runtime 创建） | P0 | 已修 | W3-01：Control 转发“带/不带 `expected_version`”两种形状，由 Runtime CAS 返回稳定 `CONFLICT`/`INVALID_ARGUMENT`；首绑走创建语义 | L2-04 |
| plugin bootstrap delivery 的 report 被重新委托后 fail-closed | P0 | 已修 | W3-03/W3-04：report 复用创建命令委托；Runtime 首次 authorize 失败按 `CreateInstance` 方法策略复核；e2e 中 `BOOTSTRAP_DELIVERY_DELIVERED` | L2-05 |
| G3 Control↔Runtime owner 通道缺配置 | P0 | 本机 trial 已解决（通用部署仍待） | `scripts/desktop/config.py` 生成的 `control.json` 含 `runtime/scheduler/model_endpoint`；`publish-configs` + 受控重启生效 | Compose/通用部署 → L1-04/L1-07 |
| G4 recipient 登记只能离线 + 重启 | P1 | 部分缓解 | 本机 trial 用 registry 文件 + `publish-configs` + 受控重启；热更新未做 | L2-04 |
| G5 Runtime→Host 命令缺部署映射（launch_profile/environment_names/arguments） | P1 | **未修** | 插件以 `externally_managed` 绕过 Host 托管；W3 e2e 明确记录该绕过 | L2-07/L3-04 |
| G6 Adapter OneBot Token 只支持环境变量 | P1 | **未修** | `adapters/nonebot/.../__main__.py` 的文件装载未做；W3 chain 把 0600 文件读入子进程环境 | L2-06 |
| G7 插件启用链 package sha 部署对齐 | P1 | **未修** | 启用/托管链仍受 G1/G5 与包哈希对齐影响 | L2-08 |
| G8 无试运行 API | P2 | **未修** | 试运行只能由脚本/人工观测，不自动外发 | L2-09 |
| G9 Host 不在 W2-01 五服务范围 | P2 | 设计边界 | W2-01 只起 PG + 五服务；Host 由 W3 chain 显式管理（或 externally_managed 绕过） | L2-09/L3-04 |
| target 契约状态未翻转（adapter-bindings/plugin-state/desired-state 等） | P0 | **未修** | 先补真实 target 证据测试再翻转 OpenAPI `x-contract-status`/registry，防止把源码存在误当契约可用 | 契约任务 → L2-03/L2-04（先契约后实现） |
| 证书轮换/续期 | P1 | **未修** | 本机 trial 叶证书有效期有限，到期需重装或等 L5 续期实现 | L5-02 |

### 14.5 W2/W3 trial → L1/L2/L3 子集映射

以下任务在 §2.2 中状态改为“部分实现（W2/W3 trial）”；未列出的 L1/L2/L3 任务仍为“待开始”。

| L 任务 | 新状态 | 本轮覆盖的子集 | 仍未覆盖（整体验收所需的其余部分） |
| --- | --- | --- | --- |
| L1-01 | 部分实现（W2/W3 trial） | `data/desktop/install-state.json` 与 Rust launcher schema v1 兼容；安装幂等/阻塞/恢复在本机 install 实现 | Compose 后端安装状态、四库失败恢复矩阵、断电演练 |
| L1-03 | 部分实现（W2/W3 trial） | Native 环境检查先行为 trial 提供**环境检查实现参考** | 真实 Compose 检查/context/project/卷 label（未做真实 Compose） |
| L1-05 | 部分实现（W2/W3 trial） | 实例 CA/服务叶证书/PG TLS/秘密文件已由 `scripts/desktop/pki.py` 生成（0700/0600） | 浏览器/系统信任导入（L0）、卸载清理、轮换 |
| L1-06 | 部分实现（W2/W3 trial） | 私有 PG cluster（回环、SCRAM+TLS）+ 四库逐库初始化 + migration/runtime 角色分离已在 native 实现 | Compose 路径、容量/满盘/多 writer 压测 |
| L1-07 | 部分实现（W2/W3 trial） | 离线 `kiarabot-identity-bootstrap` 管理员/平台 peer/精确 assignment；W3-01 补 `--assignments` 工具 | Compose 编排接入、在线授权路径 |
| L1-08 | 部分实现（W2/W3 trial） | 本机同源网关（静态 + `/api`/`/ws` 反代、Origin 保留）完成；CA 导入本机 login keychain | Compose nginx 浏览器侧 TLS、L0 系统信任方案与卸载清理 |
| L1-09 | 部分实现（W2/W3 trial） | 五服务+PG+网关的启动顺序/真实 readiness/停止无残留（Native） | Compose 启停、故障矩阵、Host/Adapter 由 chain 管理而非 supervisor |
| L2-03 | 部分实现（W2/W3 trial） | 平台 `qq` Account 创建（Control API）+ 离线精确授权（W3-01） | 在线 assignments 路径、契约翻转、panel 向导 |
| L2-04 | 部分实现（W2/W3 trial） | 固定 recipient registry + `PUT /adapter-bindings/{accountId}`（首绑修复 G2） | 契约翻转、热更新、三平台 |
| L2-05 | 部分实现（W2/W3 trial） | 凭据交付（`BOOTSTRAP_DELIVERY_DELIVERED`）、plugin delivery 闭环、GET 复核 | UI 展示、PENDING/UNKNOWN reissue 全矩阵、丢弃 ACK 演练 |
| L2-06 | 部分实现（W2/W3 trial） | Adapter 真实进程启动注入（P07 环境变量/0700/0600 秘密文件/readiness） | Token 文件装载（G6）、容器网络矩阵、换号 |
| L2-07 | 部分实现（W2/W3 trial） | Adapter/Bridge readiness 与分层状态在本机 trial 中可见 | NapCat/WebUI/QQ 在线/OneBot 认证独立展示、Host 托管链 |
| L2-09 | 部分实现（W2/W3 trial） | fake OneBot 真栈闭环：账号→绑定→凭据→adapter→插件→回复（收到“收到：hello-desktop-w3-1”） | 真实 QQ 指定会话试运行、换号/失效 Token/断线/丢 ACK、G8 试运行 API |
| L3-03 | 部分实现（W2/W3 trial） | macOS arm64 本机先行运行时（本机构建产物 + 本机 `.venv`）跑通 | 可重定位 Python 运行时、逐平台 wheel、安装包内布局 |
| L3-04 | 部分实现（W2/W3 trial） | Native 安装/启停/状态/诊断的本机脚本实现 | Rust NativeBackend、备份/升级、跨平台、PATH 隔离验收 |

### 14.6 外部前置与后续任务归属

**外部前置（当前不具备或需人工完成）**

- **真实 QQ 登录/扫码**：由用户在 NapCat WebUI 完成；CI 不默认发送外部消息，需要专用测试账号/会话。
- **Windows 11 x64 与 macOS x86_64 构建机/runner、Apple/Windows 签名身份、公证凭据**：未具备，
  阻塞 L3/L4/L5 的真实安装包与发布验收。
- **Docker/colima**：本机用于 NapCat 容器与 WebUI（`http://127.0.0.1:6099/webui/`）；它不是桌面栈
  的运行依赖，也不是 Compose 后端验收。
- **干净机器/VM、发布 CI**：未准备，阻塞 L3-07/L4-07/L5-08 的干净环境验收。

**后续归属**

- Tauri 壳、系统信任导入、同源壳层 PoC → L0-01…L0-06；
- Compose 真实安装/启停、故障与恢复矩阵、在线 assignments/契约翻转 → L1-01…L1-10、L2-03/L2-04；
- 真实 QQ、换号/失效 Token/丢 ACK、试运行 API、panel 向导 → L2-06…L2-09；
- NativeBackend、CMake install、资源锁、可重定位 Python、安装包 → L3-01…L3-07；
- Windows 平台层 → L4-01…L4-07；
- e2e/provision 运行后的孤儿进程清理与端口回归保护 → W3-07（desktop-messaging，已完成）；
  清理失败必须暴露为失败/非零退出，不得静默掩盖。
- 证书轮换、升级/回滚、备份/恢复、卸载/信任清理、release CI/SBOM → L5-01…L5-08。

**维护规则**：本章只记录 W2/W3 trial 事实；任何 L 任务开始前仍按 §1.4、§10.3 重新冻结允许文件、
版本与验收命令。本次回填只改本文，不 commit；W2/W3 代码变更的提交由 Lead 决定。

### 14.7 真实 QQ 验证补记（2026-11-09）

- 用户在 NapCat WebUI 扫码登录真实 QQ（`self_id=3461773261`，昵称 `Mirai`）；`qq_online=true`、
  `onebot_authenticated=true`。
- `provision.py provision --platform-account-id 3461773261` 经 Control API 创建真实 qq 账号、插件安装/
  外部实例与固定 recipient 凭据交付（`BOOTSTRAP_DELIVERY_DELIVERED`）；`chain.py up --source napcat`
  启动真实 adapter（readiness `READY`）与外部插件。
- 用户从另一 QQ 账号/会话发送消息后：插件执行 reply，adapter 经 OneBot 成功发出回复。证据：
  adapter outbox `acked`、action `1faa6e75-0ffd-555c-b2a3-b7fa668a735e` 为 terminal、
  `own_messages.message_id=270851872`（conversation 346679447）。
- 边界：仅本机 macOS arm64、单账号/单会话；换号、失效 Token、丢 ACK、断线重启与三平台验收仍未验证。

## 15. W4 实施记录（2026-11-09）

> **本章定位**：W4 是 L0 桌面 PoC 的 wave 编号（2026-11-09，分支 `feat/cross-platform-launcher`，
> 代码基点 `c522d7a7` 之后的 W4 工作区，**无 commit**），**不是**新 L 编号，也不改变 L1–L5。
> 本章回填 W4 任务、真实证据、外部阻塞与路径偏离；L0 各任务的最终状态以 §2.2/§3 为准
> （L0 6 条：4 完成、2 部分完成）。所有证据只在本机 macOS arm64 成立。
>
> **相关记录**：平台矩阵与差距清单 → [`deploy/desktop/platform-matrix.md`](../../deploy/desktop/platform-matrix.md)（W4-03，242 行冻结）；
> 签名/资源装载样机 → [`deploy/desktop/signing-resource-notes.md`](../../deploy/desktop/signing-resource-notes.md)（W4-04）；
> 壳工程 → [`launcher/desktop/Cargo.toml`](../../launcher/desktop/Cargo.toml)；验收脚本 →
> [`tests/launcher/run-l0-selftest.sh`](../../tests/launcher/run-l0-selftest.sh)。

### 15.1 任务表 W4-01…W4-06

| ID | 目标 | 状态 | 证据（2026-11-09） | 剩余缺口 / 归属 |
| --- | --- | --- | --- | --- |
| W4-01 | Tauri 2 桌面壳 PoC + 壳内真链自检（L0-01/L0-04） | 已完成 | Tauri 2.12.5 / wry 0.57.1 / tao 0.37.2 独立 Cargo 工程（`launcher/desktop/`）可启动并加载运行中同源网关；`tests/launcher/run-l0-selftest.sh` rc=0；`data/desktop/run/l0-selftest.json`：`outcome=passed`、`login=200`、`/auth/me=200`、授权读取 200（items=4）、`/ws/health` hello（scope `RESOURCE_CATALOG/control`）→`SESSION_READY`、`elapsed_ms=593`、TLS 未降级；仅 1 个 IPC 命令 `report_selftest`；密码只从 0600 文件读入内存，不进日志/argv/结果 JSON | 托盘、多窗口、受控 IPC 骨架、安装向导未做（L0-01 仍“部分完成”）；Windows/Linux WebView 矩阵未验（L4/L3） |
| W4-02 | 实例 CA 信任导入/清理 PoC（L0-03） | 已完成 | `python3 scripts/desktop/kiarabot.py trust-ca` / `untrust-ca`（macOS `security`，bounded；未信任→`interactive_authorization_required`；已信任不重复导入；`untrust-ca` 默认 dry-run）；网关 `/__l0_selftest` PoC 端点（loopback-only、schema 白名单、大小有界）；用户一次性授权后 `security verify-cert` 成功、系统 `curl` 200；36 个新单测（`pytest 195 passed / 4 skipped`） | Windows 证书存储与 Linux 信任库未验证（L4/L3 外部环境）；`untrust-ca` 真实清理未在干净机器复验 |
| W4-03 | 平台矩阵与差距冻结（L0-05） | 已完成 | [`deploy/desktop/platform-matrix.md`](../../deploy/desktop/platform-matrix.md) 242 行冻结：Supported/Planned/Unsupported、18 条差距映射 L0/L3/L4/L5、WebView/TLS 表、外部阻塞；与 `launcher/core/src/platform.rs` **6/6 一致** | 矩阵不表示安装包/平台验收；Windows/Linux 项仍外部阻塞 |
| W4-04 | L0-06 签名与资源装载样机 | 部分完成/外部阻塞 | [`deploy/desktop/signing-resource-notes.md`](../../deploy/desktop/signing-resource-notes.md)；ad-hoc `codesign --force --deep -s -` + `--verify --deep --strict` 通过；`spctl -a -vv` rejected（无 Developer ID/公证）；`env -i PATH=/usr/bin:/bin` 下资源装载样机通过（六服务/identity-bootstrap `--help`、PG/OpenSSL、adapter venv `import`；`otool -L` 仅系统库）；开发 venv `python` 为绝对符号链接、不可分发 → L3-03 | Apple Developer ID/公证、`.app` 打包与嵌套签名、干净机器验收（L5-03/L3-05/L5-05） |
| W4-05 | 文档同步（`platform-matrix.md`、`docs/modules/launcher.md` 等，task-21） | 进行中 | 对应文档任务进行中；本文不写这两个文件 | 完成后由 Lead 回填 |
| W4-06 | tasks 文档 L0 状态回填与 W4 实施记录（本章） | 进行中（本文回填完成，待 Lead 复核） | 本章 + §2.1/§2.2/§3/§12.3/§13.5 | 待 Lead 复核；本次不 commit |

### 15.2 关键证据（命令 / rc / 字段 / 路径）

```bash
# 1) 壳内真链自检（macOS arm64，需目标栈+网关运行、实例 CA 已信任）
tests/launcher/run-l0-selftest.sh                    # rc=0
# 结果文件 data/desktop/run/l0-selftest.json（0600、原子写入、白名单字段）：
#   outcome=passed; login=200; me=200; list_read=200(items=4);
#   websocket=health session_ready=true; elapsed_ms=593; TLS 未降级
# 注意：网关默认 8443/18443；本机某次因残留进程回退 +2（8445/18445/55434）已清理，
#      实际端口以 data/desktop/config/endpoints.json 为准。

# 2) 信任导入/清理（macOS login keychain）
python3 scripts/desktop/kiarabot.py trust-ca          # bounded；未信任→interactive_authorization_required
python3 scripts/desktop/kiarabot.py untrust-ca        # 默认 dry-run
security verify-cert -c data/desktop/secrets/tls/gateway.pem   # 用户授权后成功

# 3) 平台矩阵
wc -l deploy/desktop/platform-matrix.md               # 242
cargo test -p kiarabot-launcher-core platform         # 通过（与矩阵 6/6 一致）

# 4) 签名/资源装载样机
codesign --force --deep -s - build/tauri-target/debug/kiarabot-desktop   # exit 0
codesign --verify --deep --strict --verbose=2 build/tauri-target/debug/kiarabot-desktop  # 通过
spctl -a -vv build/tauri-target/debug/kiarabot-desktop                   # rejected（预期，外部阻塞）
env -i PATH=/usr/bin:/bin build/full-locked/bin/kiarabot-identity --help  # exit 0
```

### 15.3 外部阻塞

- **Apple Developer ID Application 身份与公证凭据（notarytool）**：未提供，阻塞 L0-06 的发布级签名/
  公证、L5-03 的 macOS 签名门禁。
- **Windows 11 x64 与 Linux 构建机/runner、Windows/Linux WebView 与信任库**：未具备，阻塞 L0-01/
  L0-03 的跨平台结论与 L4/L3 验收。
- **干净机器/VM 与发布 CI**：未准备，阻塞 L0-06 的“无开发环境”资源装载复验与 L5 发布验收。

### 15.4 路径偏离与未做项

- **L0-02 网关实现位置偏离**：原计划 `launcher/desktop/gateway/`，实际由 W2 交付的
  `scripts/desktop/gateway.py` 实现，并在 W4-01 壳内完成真链验证；偏离已登记，不重复造第二份网关。
- **L0-03 信任工具位置偏离**：原计划 `launcher/desktop/trust/`，实际为 `scripts/desktop/kiarabot.py`
  的 `trust-ca`/`untrust-ca` 子命令（macOS `security`，bounded）。
- **壳工程形态**：`launcher/desktop/` 为独立 Cargo 工程（`Cargo.toml` 空 `[workspace]`，`build.rs`
  为 Tauri 构建脚本），不并入 `launcher/` workspace；`Cargo.lock` 随工程提交；
  `launcher/desktop/.cargo/config.toml` 仅本机镜像、已被 `.gitignore` 忽略。
- **未做**：托盘、多窗口、受控 native IPC 骨架、安装向导（L0-01 剩余）；Windows/Linux 信任库；
  Tauri `.app` bundle 打包、嵌套签名、公证（L3/L5）；Electron 备选未启用（TLS 信任 PoC 已通过，
  维持 Tauri）。

### 15.5 统计与后续归属

- **L0**：6 条中 4 条已完成（L0-02/03/04/05）、2 条部分完成（L0-01 壳 PoC 完成但骨架未做；
  L0-06 外部阻塞）；整体 L0 验收尚未完成。
- **L1/L2/L3**：既有 15 条“部分实现（W2/W3 trial）”状态不变（§14.5）；**L4/L5** 未开始。
- 后续归属：托盘/多窗口/受控 IPC/安装向导 → L0-01 后续与 L1；系统信任跨平台 → L4/L3；`.app` 打包
  与签名/公证 → L3-05/L5-03；矩阵维护 → L0-05/L3-02；证据与状态回填 → W4-06（本章）。
- 维护规则：按 §12.3；本次回填只改本文，不 commit。
