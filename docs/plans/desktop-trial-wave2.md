# 桌面原生试用版（W2）技术方案与实施记录

> **文档定位**：本文是“可使用桌面试用版”（W2）的技术方案与实施记录，回答“本批做什么、按什么顺序、
> 每个里程碑的输入/输出/验收命令与证据、契约与安全边界、风险与缺口、交付物状态”。它不是新的设计
> 来源，不替代[跨平台启动器与可安装应用实施方案](cross-platform-launcher.md)（下称“方案文档”）与
> [任务拆分文档](cross-platform-launcher-tasks.md)；设计目标、平台范围、TLS/同源语义的最终依据仍是
> 方案文档，L0–L5 任务编号与状态仍由任务文档维护。
>
> **状态**：已完成（W3 收口，2026-11-08，分支 `feat/cross-platform-launcher`，基点 `8c0c6216`；
> 2026-11-09 真实 QQ 单账号/单会话扫码登录与消息回复已验证；三平台/L2-09 矩阵未验证，见下文）。
> W2 桌面原生试用栈（`scripts/desktop/`：安装引擎 / supervisor / 同源 HTTPS 网关 / CLI）与 W3 业务闭环
> （账号 / 绑定 / 凭据交付 / Adapter / externally-managed 插件 / NapCat 接入）已由 Lead 在本机
> macOS arm64 真实验收，W3 C++ 修复（Control 首绑版本语义 G2、离线 assignment 工具 G1、插件
> bootstrap report 复用与 Runtime 回退）已在工作区落地并通过 targeted CTest 与 E2E。本文 §4.1–§4.7、
> §7、§8 已按最终事实回填；**真实 QQ 已于 2026-11-09 由用户扫码完成单账号/单会话验证**（证据见 §7.3）；其余未验证项：三平台、L2-09 完整矩阵（换号/失效 Token/丢 ACK/断线重启），见 §4.5、§7.2。§1.3 保留写作时点事实快照；§5/§6 中仍标
> “待冻结/待验证”的表述以 §4.7、§7 的最终事实为准。
>
> **唯一设计来源**：[方案文档](cross-platform-launcher.md)（563 行，2026-11-08 提案，设计基点
> `5366d094`）；**任务目录**：[任务拆分文档](cross-platform-launcher-tasks.md)（L0–L5 共 47 条、W1 12 条）；
> **W1 已交付契约**：[launcher 模块文档](../modules/launcher.md)。
>
> **本次文档同步写入范围（W3-05）**：本文件回填，`docs/modules/launcher.md` 新增“桌面原生试用版”
> 章节，`README.md` 新增试用版快速开始，`docs/modules/control-api.md` 补一句首绑版本语义。
> `docs/plans/cross-platform-launcher.md`、`docs/plans/cross-platform-launcher-tasks.md` 由规划员/Lead
> 维护，本文件不改。所有“已验证”均指本机 macOS arm64 上 Lead 验收记录或本文 §10 的收口复跑，不是
> 三平台/安装包验收结论。

## 1. 文档定位、状态口径与执行边界

### 1.1 与设计文档、任务文档、W1 交付的关系

| 文档/构件 | 关系 | 本批是否修改 |
| --- | --- | --- |
| [方案文档](cross-platform-launcher.md) | 产品目标、L0–L5 阶段、TLS/同源、NapCat 接入顺序、验收边界的唯一设计来源 | 否（由规划员维护） |
| [任务拆分文档](cross-platform-launcher-tasks.md) | L0–L5 47 条任务与 W1 12 条冻结任务；状态回填约定 | 否（由规划员/Lead 回填） |
| [launcher 模块文档](../modules/launcher.md) | W1 已交付的 Rust 启动器契约：数据目录、状态机 schema v1、CLI、错误码、安全边界 | 本轮否；Lead 确认后追加章节 |
| `scripts/desktop/`（部分已落盘） | 本批新增的桌面原生运维/试用模块（W2-01/W2-02） | 由对应实现任务写入；本文只引用 |
| [launcher/core/src/paths.rs](../../launcher/core/src/paths.rs) | 数据目录布局与 `install-state.json` 兼容性的唯一来源 | 否 |
| [launcher/backend/src/plan.rs](../../launcher/backend/src/plan.rs) | W1 dry-run 安装计划步骤顺序（本批 Native 安装步骤的对照基线） | 否 |

本文的“目标拓扑”沿用[架构总览](../architecture.md)的六服务 + 私有 PG + 面板，不新增第七个业务服务：
`scripts/desktop/` 是外层运维/桌面模块，不是业务进程，也不进入六服务内部调用链。

### 1.2 状态词表

本文所有“能力/命令/验收项”必须带以下标记之一；不得用“计划中”冒充“已验证”。

| 标记 | 含义 |
| --- | --- |
| 已验证 | 本轮（W2）有真实运行证据：命令、退出码、输出摘要或测试通过记录 |
| 待验证 | 实现可能已落盘或仅来自既有夹具/交接说明，本轮尚未取得端到端证据 |
| 待实现 | 脚本/命令尚不存在（或只存在于并行任务的写范围内），不得当作可执行入口 |
| 待冻结 | 契约值（端口归属、SAN、步骤 ID、请求体字段等）尚未由最终实现确认，以落盘代码与 Lead 验收为准 |
| 未实现 | 明确不在本批范围（证书轮换、备份、升级、安装包、Windows/Linux 等） |

### 1.3 写作时点已核实的事实（2026-11-08）

> 本节是文档初稿时点的快照（保留以便追溯），其中“尚未落盘/待实现”的描述不代表最终状态；
> W2/W3 最终实施、修复与验收事实见 §4.7、§7、§8、§10。

以下为本轮文档负责人在仓库工作区直接执行 `ls`/`--version`/短命令确认的事实，用于约束本文不写错资源：

- 分支 `feat/cross-platform-launcher`，HEAD `8c0c6216`（W1 启动器核心提交）；工作树在本轮开始时干净。
- 本机构建产物存在（`build/` 被 `.gitignore` 排除，属于本机构建、不是仓库交付物）：
  `build/full-locked/bin/`（`kiarabot-control`、`kiarabot-identity`、`kiarabot-identity-bootstrap`、
  `kiarabot-model`、`kiarabot-plugin-host`、`kiarabot-runtime`、`kiarabot-scheduler` 等）、
  `build/full-locked/infrastructure/postgres/kiarabot-pg-initialize`、
  `build/pg-16.4-install/bin/`（PostgreSQL 16.4，含 `initdb`/`pg_ctl`/`psql`/`pg_isready`）、
  `build/openssl-3.5.0-install/bin/openssl`（OpenSSL 3.5.0）、`build/lt-lead/debug/kiarabot-launcher`。
- 面板静态产物 `panel/dist/` 存在（`index.html` + `assets/`；构建产物不入库，`panel/dist` 不是源码契约）。
- 实测 W1 launcher 二进制可读取空数据目录：
  `build/lt-lead/debug/kiarabot-launcher status --json --data-dir data/desktop` 返回
  `{"installed":false,"state":null,"resumable":false,"blocked_reason":null}`、退出码 0
  （**已验证**：二进制与空目录行为；读取 W2 生成的安装状态见 §7 第 8 项）。
- 既有基线夹具存在：[tests/architecture/p14_native_single_host.py](../../tests/architecture/p14_native_single_host.py)
  （原生目标栈验收夹具；Lead 交接记录为本机约 27s 通过，**本轮文档负责人未复跑**）、
  [tests/architecture/bootstrap_delivery_e2e.py](../../tests/architecture/bootstrap_delivery_e2e.py)、
  [tests/architecture/p07_adapter_e2e.py](../../tests/architecture/p07_adapter_e2e.py)、
  [tests/architecture/p08_managed_host_e2e.py](../../tests/architecture/p08_managed_host_e2e.py)、
  [tests/architecture/p12_host_real_chain_e2e.py](../../tests/architecture/p12_host_real_chain_e2e.py)。
- 参考入口存在：[scripts/local/start.py](../../scripts/local/start.py)（reference 单机演示）、
  [scripts/local/napcat.py](../../scripts/local/napcat.py)（colima + NapCat 容器方案）、
  [scripts/deploy/target-initialize.sh](../../scripts/deploy/target-initialize.sh)、
  [scripts/deploy/target_host_credential.py](../../scripts/deploy/target_host_credential.py)。
- `scripts/desktop/` 在本文初稿时**尚不存在**；修订时点 W2-01 已落盘
  `__init__.py`/`layout.py`/`config.py`/`pki.py`/`state.py`/`identity.py`/`postgres.py`/`services.py`/
  `gateway.py`（以工作区实际为准；`kiarabot.py`/`install.py`/`supervisor.py`/`tests/` 与 W2-02 的
  `messaging.py`/`adapter.py`/`plugin.py`/`napcat.py` 仍可能待落盘）。W2-02 的缺口报告
  [desktop-messaging-gaps.md](desktop-messaging-gaps.md) 在修订时点已落盘（内容以 W2-02 最终交付为准）。
  本文已按已落盘代码校正 §5 的端口/证书/PG/状态机/网关事实；标“待对齐/待冻结/待验证”的项以 Lead
  最终验收为准。

### 1.4 本批执行边界

本批交付“开发机上可真实使用的 macOS arm64 本机原生试用栈”，范围是：

- `scripts/desktop/` 新增的安装引擎、私有 PG、证书、身份 bootstrap、服务配置生成；
- 最小 supervisor（顺序启动、真实 readiness、停止）与 CLI（`install`/`start`/`status`/`stop`/`doctor`）；
- 本机同源 HTTPS 网关（`panel/dist` 静态托管 + `/api/*`、`/ws/*` 反代）；
- 账号/绑定/凭据交付/Adapter/插件业务闭环（尽量走 Control API 与官方 CLI；插件以 `externally_managed` 实例运行，Host 进程本批未启动）；
- NapCat 容器接入到“已登录待扫码/扫码后可回复”的人工步骤边界；
- 本文档与后续 launcher 模块文档/README 的同步。

明确不在本批（不得在交付说明中暗示已具备）：

- Tauri 2 桌面壳、托盘、系统信任导入、二次启动激活窗口（方案 L0）；
- Compose 后端的真实安装/启停/故障矩阵（方案 L1）；
- `.app`/`.dmg`/安装包、签名、公证、SBOM、PATH 隔离验收（方案 L3/L5）；
- Windows / Linux 任一平台（方案 L4 与 L3 的 Linux 部分）；
- 证书到期续签/轮换、备份/恢复、升级/回滚、卸载与信任清理（方案 L5）；
- 远程访问、公网暴露、多主机（本批全部监听 127.0.0.1，见 §5.7）；
- 修改 `proto/`、`api/` 或六服务业务契约。

## 2. 目标与范围

### 2.1 目标

**目标**：在 macOS arm64 本机（无 Docker/WSL 依赖）用**目标轨道**（不是 reference 轨道）跑起
“六服务 + 私有 PostgreSQL + 控制面板 + 本机同源网关”，并提供最小安装/启停/诊断能力，使本机用户
可以：一键安装与启动 → 打开 `https://localhost:<网关端口>` 登录面板 → 完成 fake OneBot 消息闭环 →
在用户自行完成 QQ 扫码后完成真实 QQ 回复；停止后不留本进程管理的残留服务。

“六服务”指 Identity / Runtime / Scheduler / Model / Control / Plugin Host。M1 先交付基础五服务
（不含 Plugin Host）；本批 Plugin Host 进程未启动（端口未分配），插件以 `externally_managed` 实例由
`chain.py` 以部署运维身份启动、走真实 PluginBridge，Host-managed 插件路径（G5）仍属后续任务；
最终目标仍是六服务。

### 2.2 目标拓扑（本机单用户）

```mermaid
flowchart LR
  B[浏览器] -->|HTTPS https://localhost:8443| G[本机同源网关]
  G -->|"/" 静态| PD[panel/dist]
  G -->|"/api/*"| C[Control HTTPS :18443]
  G -->|"/ws/*" + Origin| C
  I[Identity] --- C
  R[Runtime] --- C
  R --- S[Scheduler]
  R --- M[Model]
  R --- H[Plugin Host]
  H --- P[插件包/SDK]
  A[NoneBot Adapter] -->|AdapterBridge mTLS| R
  A -->|OneBot V11 正向 WS| N[NapCat 容器]
  N --- Q[QQ 账号]
  I --- PG[(私有 PostgreSQL 16.4 :55432)]
  R --- PG
  S --- PG
  M --- PG
```

- 所有服务只监听 `127.0.0.1`（回环边界见 §5.7 / §6 R6）；浏览器侧只通过网关访问。
- 私有 PG 只属于当前安装实例，不连接系统 PG、不与其他应用共用；四库逐库初始化（§5.5）。
- NapCat 是独立可选组件，不进入 Core/SDK/Host 进程、不随包分发（§6 R3、方案 §7.2）。

### 2.3 不是 reference 栈：三个入口的边界

本批最容易混淆的是三个“能跑起来”的入口，必须严格区分：

| 入口 | 性质 | 本批关系 |
| --- | --- | --- |
| [scripts/local/start.py](../../scripts/local/start.py) | reference 单机演示：依赖源码目录、本地构建与 venv，是开发/演示入口 | **不复用**；其清库/临时凭据/开发机路径行为不得进入产品链路 |
| [tests/architecture/p14_native_single_host.py](../../tests/architecture/p14_native_single_host.py) 及其子夹具 | 原生目标栈**验收夹具**：临时 PG、临时证书、测试种子、自动清理，跑完即弃 | 只作**行为参考**；产品安装器不得调用其 seed/临时凭据/自动清理作为捷径 |
| `scripts/desktop/`（本批新增，已实现并验收） | 产品试用路径：持久 `data/desktop`、实例 CA/证书、私有 PG cluster、真实 enrollment、可重复 install/start/stop | 本批交付对象（已验证） |

产品路径必须自己生成并持久化材料，不能“跑一次夹具然后留住临时目录”。

### 2.4 非目标（本批不承诺）

- 不承诺“双击应用即用”：本批是 CLI 驱动的试用版，Tauri 壳属 L0；
- 不承诺任意浏览器无证书提示：本批未做系统信任导入，用户需显式信任/使用实例 CA（方案 §6 的信任方案属 L0）；
- 不承诺多用户/远程/公网访问：全部回环绑定；
- 不承诺数据迁移/升级：只支持空库初始化 + 本批生成的数据目录（方案 §5.2、infrastructure 已知限制）；
- 不承诺 NapCat 自动化登录：QQ 扫码/设备验证由用户完成。

## 3. 与方案文档建议顺序的差异

### 3.1 方案文档建议顺序

方案文档 §10 建议：**L0（Tauri PoC 与 TLS/信任兼容基线）→ L1（Compose 可恢复初始化）→ L2（NapCat
与开箱业务流程）→ L3（macOS/Linux 原生后端）→ L4（Windows）→ L5（正式发布）**，并建议“先完成
L0–L2 作为可试用版本，再以 L3–L5 达到三平台原生安装目标”。

### 3.2 本批实际顺序（Native 先行）

为尽快拿到本机可用版本，本批把顺序调整为：

1. **直接做 Native 本机栈**（私有 PG + 五服务 + 身份 bootstrap + 最小 supervisor/CLI）——对应方案 L3 的
   “本机原生”子集，但**不是** L3 验收；
2. **同期做 L2 业务闭环**（账号/绑定/凭据交付/Adapter/插件/Host；NapCat 容器到扫码边界）；
3. **Tauri GUI 与 Compose 后端后补**。

### 3.3 顺序调整的理由（事实与成本）

- **Compose 路径在 Apple Silicon 上验证成本高**：`deploy/docker/suite.Dockerfile` 当前固定
  `x64-linux`，多个 Compose 服务固定 `linux/amd64`（方案 §2 已记录）。本机跑 Compose 需要 Linux
  镜像/仿真或交叉构建，容器内核语义（UID/volume 权限、bind mount 的 0600 vs DACL）还要逐项重新
  验证；在本机 arm64 上既慢又不构成最终桌面形态。
- **Native 才是最终桌面形态**：方案 §1/§3.3 明确正式桌面默认 NativeBackend；先打通 Native 可以
  尽早暴露真实问题（PG TLS/SCRAM、四库逐库初始化、身份 bootstrap、服务 readiness、同源/TLS、
  进程编排），避免后续从 Compose 迁移时重新踩一遍。
- **用户目标是“可使用”而不是“先覆盖全部阶段”**：方案 §10 自己注明 L0–L2 是试用版建议；把 Native
  本机子集提前，是为了让“登录面板 + 消息闭环 + 停止无残留”尽早成为可验证事实。
- **W1 已交付的契约可复用**：数据目录布局（`launcher/core/src/paths.rs`）、`install-state.json` schema v1、
  稳定错误码/退出码已冻结，本批 Native 安装器直接对齐这些契约，成本低且为后续 NativeBackend 留接口。

### 3.4 这是实施顺序调整，不是验收结论变更

| 方案阶段 | 本批覆盖情况 | 本批是否完成该阶段验收 | 说明 |
| --- | --- | --- | --- |
| L0 Tauri 壳 / 同源/TLS 信任 PoC | 只做 Native 版同源网关（非 Tauri；脚本不做系统信任导入，验收时人工导入 login keychain） | 否 | 浏览器信任仍用实例 CA/显式信任；Tauri 壳与自动化信任导入/清理未实现 |
| L1 Compose 可恢复初始化 | 未覆盖 | 否 | Compose 真实安装/启停/故障矩阵仍归 L1 |
| L2 NapCat 与业务闭环 | 覆盖“本机容器 NapCat + fake OneBot + 真实 QQ 扫码”子集 | 否（仅本机 macOS arm64 子集） | 三平台真实验收、换号/失效 Token/丢 ACK 矩阵仍归 L2/L2-09 |
| L3 macOS/Linux 原生后端 | 覆盖“本机原生可运行”子集，无安装包/签名/PATH 隔离 | 否 | 正式安装包、资源锁、NativeBackend、睡眠/证书恢复验收仍归 L3 |
| L4 Windows | 未覆盖 | 否 | — |
| L5 发布/维护 | 未覆盖（本文只登记风险与归属） | 否 | — |

因此：**本批交付 = 开发机上的本机原生试用栈 + CLI，不是安装包，更不是三平台验收结论。** 所有
“已验证”只在本机 macOS arm64 开发环境成立。

### 3.5 后续归属

- Tauri 壳、系统信任、同源 PoC 的壳层验证 → L0-01…L0-06；
- Compose 真实安装/启停/故障矩阵 → L1-01…L1-10；
- NapCat 连接已有实例、引导安装、完整 L2 验收 → L2-01/L2-02/L2-09；
- NativeBackend 正式实现、CMake install、资源锁、安装包 → L3-01…L3-07；
- Windows 平台层 → L4-01…L4-07；
- 证书轮换、备份/恢复、升级/回滚、卸载/信任清理、release CI → L5-01…L5-08。

## 4. 里程碑 M1–M5

### 4.1 总表

| 里程碑 | 目标 | 主要写路径（建议新增） | 输入 | 输出 | 验收入口（状态） | 实施状态 |
| --- | --- | --- | --- | --- | --- | --- |
| M1 | 安装引擎：目录/证书/私有 PG/四库/身份 bootstrap/基础五服务配置 | `scripts/desktop/{layout,state,config,pki,postgres,identity,install}.py` | 本机构建产物、空 `data/desktop` | 可重复安装的 `data/desktop`、`install-state.json`（schema v1, `native`） | install/status 命令 + launcher status 兼容读取 | 已验证 |
| M2 | supervisor + 同源网关 + 面板访问 | `scripts/desktop/{services,supervisor,gateway}.py`、`kiarabot.py start/stop/status` | M1 产物、`panel/dist`、实例 CA | 五服务真实 readiness、`https://localhost:<gateway>` 面板、停止无残留 | start/status/stop + smoke 登录（已验证） | 已验证 |
| M3 | 账号/绑定/凭据交付/Adapter/插件闭环 | `scripts/desktop/{messaging,adapter,plugin,provision,chain}.py`、`docs/plans/desktop-messaging-gaps.md` | M2 栈、fake OneBot、Control API | 账号、adapter binding、bootstrap 凭据文件、Adapter ready、插件启用、fake OneBot 闭环 | `e2e_real_stack.py` / `provision.py` / `chain.py`（已验证，fake OneBot 闭环） | 已验证 |
| M4 | NapCat 容器 + 真实 QQ 扫码后回复 | `scripts/desktop/napcat.py` | M2/M3、colima/docker、NapCat 镜像 | WebUI 登录 → Adapter 在线 → 指定会话收发 | `--napcat-setup` rc=0 + 用户扫码 + 真实入站→回复（**已验证 2026-11-09**：self_id 3461773261、message_id 270851872） | 已验证（单账号/单会话；L2-09 矩阵未验证） |
| M5 | 收口：launcher CLI 兼容、文档、任务状态回填、最终证据 | 本文、`docs/modules/launcher.md`（试用版章节）、`README.md`（快速开始）、`docs/modules/control-api.md`（首绑语义） | M1–M4 证据 | 最终验收记录、文档同步、状态回填 | 见 §7 全表 | 已完成 |

W2 任务映射：

| 任务 | 责任 | 范围 | 当前状态 |
| --- | --- | --- | --- |
| W2-01 | desktop-stack | M1/M2：安装引擎、PG、证书、身份 bootstrap、supervisor、网关、CLI、单测 | 已完成（CLI 全部命令与本机原生栈已实现并通过 E2E；单测见 §10） |
| W2-02 | desktop-messaging | M3/M4：账号/绑定/凭据交付/Adapter/插件/NapCat + 缺口报告 | 已完成（`provision`/`chain`/`e2e_real_stack` 与 fake OneBot 闭环实测；缺口报告在 `docs/plans/desktop-messaging-gaps.md`） |
| W2-03 | desktop-docs（本文） | 本技术方案与实施记录；后续 launcher 模块文档/README 同步 | 已完成（本文已回填；模块/README 同步由 W3-05 完成） |
| W2-04 | Lead | 集成、真实验收、修复、证据与最终交付说明 | 已完成（2026-11-08 本机 macOS arm64 验收） |

### 4.2 M1 安装引擎 + 私有 PG + 身份 bootstrap + 基础五服务配置

**输入**：

- 本机固定构建产物：`build/full-locked/bin/`（identity/runtime/scheduler/model/control 等）、
  `build/pg-16.4-install/bin/`、`build/openssl-3.5.0-install/bin/openssl`、
  `build/full-locked/infrastructure/postgres/kiarabot-pg-initialize`（均为本机构建，不入库；
  换机需按[工具链规范](../spec/toolchain.md)重建）；
- 空的 `data/desktop/`（默认解析为 `<repo>/data/desktop`，可被 `--data-dir` 覆盖）；
- 本机可用的 `openssl` 命令与回环端口。

**输出**：

- 数据目录布局（§5.1）与 `0700/0600` 权限；
- 实例 CA + 各服务叶证书（§5.4）；
- 私有 PG cluster（`data/desktop/postgres/`，回环 `:55432`，SCRAM + TLS）；
- 四库 `kiarabot_identity`/`kiarabot_runtime`/`kiarabot_scheduler`/`kiarabot_model` 逐库初始化（§5.5；
  库名以 `config.py` 当前实现为准）；
- 服务配置 JSON（identity/runtime/scheduler/model/control；Plugin Host 配置本批不发布、进程不启动）、
  `config/enrollment.json`、`secrets/admin-password`（0600）；
- `install-state.json`（schema v1，`backend = native`，阶段推进到 `identity_ready` 或 `published`，
  步骤 ID 以最终 `install.py` 为准，见 §5.3）。

**验收命令**（状态已按 Lead 验收回填；命令与参数以最终实现为准）：

```bash
# 1) 安装（幂等、可恢复）；已验证（E2E --fresh 与幂等复跑均 rc=0）
python3 scripts/desktop/kiarabot.py install --data-dir data/desktop

# 2) 安装状态；已验证
python3 scripts/desktop/kiarabot.py status --json --data-dir data/desktop

# 3) launcher（W1 二进制）读取 W2 状态；已验证（rc=0，installed=true，phase=complete）
build/lt-lead/debug/kiarabot-launcher status --json --data-dir data/desktop

# 4) 私有 PG 存活；已验证（start 期间；安装/停止后 PG 不驻留）
build/pg-16.4-install/bin/pg_isready -h 127.0.0.1 -p 55432

# 5) 四库存在且逐库记录；已验证（install-state 四个 db.initialize 步骤 succeeded）
build/pg-16.4-install/bin/psql -h 127.0.0.1 -p 55432 -U <admin-role> -d postgres \
  -c '\l' -c 'SELECT datname FROM pg_database WHERE datname LIKE $$kiarabot\_%$$ ORDER BY 1;'
```

**通过标准**：命令退出码符合预期；`install-state.json` 能被 launcher 二进制无损读取且阶段/步骤
不变量合法；PG 仅回环监听、非 SSL 连接被拒（pg_hba 为 hostssl）；四库初始化结果分别落账，重复执行
`install` 不重建/清空已存在库，不盲重跑。

**证据位置**：`data/desktop/install-state.json`、`data/desktop/logs/`（服务/安装日志）、PG 日志位置以
`postgres.py` 实现为准；Lead 亦可归档到 `build/w2-evidence/`（建议路径，最终由 Lead 决定）。

**最终事实（2026-11-08）**：admin 角色 `kiarabot_admin`；四库角色 `kiarabot_<service>_migration` /
`kiarabot_<service>_runtime`，密码文件在 `secrets/pg/`（0600）；`install.py` 按 §5.3 的 11 步推进，
成功后 `phase=complete`。**M1 已验证**：`install-state.json` schema v1、`backend=native`、
`install_id=d1887ed4-f966-4e8c-8aeb-1ce5f67fa599`、`release_version=0.1.0`、11/11 步 `succeeded`；
W1 launcher 只读读取返回 `installed=true`、退出码 0（§10）。

### 4.3 M2 supervisor + 同源网关 + 面板

**输入**：M1 产物；`panel/dist`（live 模式构建产物，不入库）；实例 CA/叶证书；端口取
`config/endpoints.json` 持久化值（§5.2）。

**输出**：

- 最小 supervisor：按依赖顺序启动 私有 PG → Identity → Runtime → Scheduler/Model → Control → 网关；
  探测真实 readiness（不使用固定 sleep）；停止按逆序并回收本进程管理的子进程；
- 本机同源网关：`https://localhost:8443`（规则见 §5.7）；
- 面板可访问、可登录（live 模式，非 mock）；`status` 显示分层状态；
- 停止后无本进程管理的残留进程与监听。

**验收命令**（最终实现；状态已回填）：

```bash
# 1) 启动；已验证
python3 scripts/desktop/kiarabot.py start --data-dir data/desktop

# 2) 分层状态；已验证
python3 scripts/desktop/kiarabot.py status --json --data-dir data/desktop

# 3) 真实 readiness 探测（默认端口；实际以 data/desktop/config/endpoints.json 为准；已验证）
#    预期 200 + {"state":"HEALTHY"}
curl -s http://127.0.0.1:56002/health/ready   # Identity probe（gRPC 为 56001）
curl -s http://127.0.0.1:56012/health/ready   # Runtime probe（gRPC 为 56011）
curl -s http://127.0.0.1:56022/health/ready   # Scheduler probe（gRPC 为 56021）
curl -s http://127.0.0.1:56032/health/ready   # Model probe（gRPC 为 56031）
curl -s http://127.0.0.1:56041/health/ready   # Control probe

# 4) 同源网关：/ 返回面板；/api/* 透传 Control；未认证请求稳定 401/403
#    证书路径当前实现为 secrets/tls/ca.pem（契约布局为 tls/ca.pem，见 §5.1 偏差）
CA=data/desktop/secrets/tls/ca.pem
curl --cacert "$CA" -s https://localhost:8443/ | head -n 5
curl --cacert "$CA" -s -o /dev/null -w '%{http_code}\n' \
  https://localhost:8443/api/v1/health

# 5) 登录（密码只从 0600 文件读取，不回显/不写日志）；已验证
TOKEN=$(curl --cacert "$CA" -s \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $(uuidgen)" \
  --data-binary @data/desktop/config/login-request.json \
  https://localhost:8443/api/v1/auth/login | python3 -c 'import json,sys;print(json.load(sys.stdin)["access_token"])')

# 6) 停止并检查残留；已验证（端口取 endpoints.json 实际值）
python3 scripts/desktop/kiarabot.py stop --data-dir data/desktop
lsof -nP -iTCP:8443 -iTCP:18443 -iTCP:55432 -sTCP:LISTEN   # 预期无输出
```

**通过标准**：五服务 probe 真实 `HEALTHY`；网关 `/` 返回 `panel/dist/index.html`；`/api/*` 经实例
CA 验证的 HTTPS 透传 Control，未认证返回稳定错误（不泄露内部地址/证书细节）；登录成功并能访问
授权 API；`stop` 后端口无监听、无归属本安装的子进程；日志不含密码/token/私钥。

**证据位置**：`data/desktop/logs/{supervisor,control,identity,runtime,scheduler,model,gateway}.log`、
`data/desktop/secrets/tls/`（只记录 SAN/有效期，不归档私钥；契约布局为 `data/desktop/tls/`，见 §5.1 偏差）、
Lead 验收输出。

**最终事实（2026-11-08）**：gateway 是独立前台进程（`kiarabot.py gateway`；`start` 拉起并记录
`run/gateway.json`）；服务启动/就绪/停止预算为 `STARTUP_TIMEOUT=45s`/`READINESS_TIMEOUT=90s`/
`STOP_TIMEOUT=20s`（`scripts/desktop/services.py`）；启动按登记 pid 与真实 probe 判定，停止按逆序回收
本安装子进程，不按名称杀进程。**M2 已验证**：`start`→五服务真实 readiness→同源网关→admin 登录→
`stop` 无残留由 `smoke`/E2E 覆盖；本机验收实例因端口占用回退 +2（网关 8445、Control 18445、
PG 55434 等，见 §5.2 与 §7.3），实际 URL 以 `config/endpoints.json` 与 `status` 为准。

### 4.4 M3 账号 / 绑定 / 凭据交付 / Adapter / 插件 / Host

**输入**：M2 栈（Control HTTPS + 网关 + admin 登录）；fake OneBot WS 服务（本机假平台，实现
`get_login_info`/`get_status` 并推送群消息事件、接收 `send_msg`）；Control API（`api/openapi.yaml`
的 target 资源端点）；离线 recipient registry（安装器生成，§5.6/§6 R2）。

**输出**（W3-02 已实现并验证；实际入口为 `provision.py`/`chain.py`/`e2e_real_stack.py`）：

- 通过 Control API 创建平台 `qq` Account，取得内部 UUID（不使用测试 seed 的 SQL INSERT）；
- 创建 Installation 与 Instance（Managed 时需 Host 材料），或明确记录“需接线/未实现”的缺口；
- 生成离线 recipient registry（recipient_id ↔ 固定目录/peer/owner，非秘密），
  通过 `PUT /api/v1/adapter-bindings/{accountId}` 携带 `expected_version`、幂等键与
  `bootstrap_recipient_id` 完成绑定；
- Control 受控 sink 把一次性 bootstrap 凭据写入
  `data/desktop/adapters/<adapter>/<peer_id>.bootstrap`（常规文件，0600，非符号链接），
  REST 响应只回交付状态、不回明文；
- 按既有 env 注入启动 Adapter（参考 [p07_adapter_e2e.py](../../tests/architecture/p07_adapter_e2e.py)）：
  `BRIDGE_ENDPOINT`/`BRIDGE_CA_FILE`/`BRIDGE_BOOTSTRAP_CREDENTIAL_FILE`/`ADAPTER_INSTANCE_ID`/
  `ACCOUNT_ID`/`ONEBOT_WS_URL`/`ONEBOT_ACCESS_TOKEN`/`ONEBOT_SELF_ID`/`OUTBOX_PATH`（以 Adapter 当前
  支持的变量为准）；
- 插件安装/实例/启用：`POST /api/v1/installations`、`POST /api/v1/installations/{id}/instances`、
  `PUT /api/v1/installations/{id}/instances/{id}/plugin-state`；本批实例为 `externally_managed`
  （插件进程由 `chain.py` 以部署运维身份启动、走真实 PluginBridge），**Host 进程未启动**，
  Host-managed 插件路径（G5）未补；请求体与幂等键以 `provision.py` 最终实现为准；
- fake OneBot 闭环：事件入站 → 插件回复 → Action 出站，全链路可复跑。

**验收命令**（已验证；最终入口为 `scripts/desktop/tests/e2e_real_stack.py`、`provision.py`、`chain.py`）：

```bash
# 1) 一键真栈验收：stop -> start -> provision -> fake OneBot 闭环 -> stop；已验证 rc=0（约 53.4s）
python3 scripts/desktop/tests/e2e_real_stack.py --fresh

# 2) 业务链路手工复跑（同一数据目录幂等）；已验证 rc=0（约 44.6s）
python3 scripts/desktop/provision.py provision --platform-account-id 10001 --data-dir data/desktop
python3 scripts/desktop/chain.py e2e --data-dir data/desktop

# 3) 交付文件权限（真实检查）
stat -f '%Sp %N' data/desktop/adapters/*/*.bootstrap   # 预期 -rw-------（0600）

# 4) 缺口报告（W2-02 产物）
test -f docs/plans/desktop-messaging-gaps.md
```

**通过标准**：账号/绑定/交付/Adapter ready/插件启用逐步有真实响应与稳定错误码；bootstrap 明文只出现在
0600 目标文件，不出现在 REST 响应/日志/argv；fake OneBot 中“事件 → 插件 → Action”闭环成功且
幂等重试不产生重复外部调用；无法在现有契约内完成的项写入缺口报告，不以 seed/SQL 捷径替代。

**证据位置**：`data/desktop/logs/{adapter,plugin-host,control}.log`、
`data/desktop/adapters/<adapter>/`、[docs/plans/desktop-messaging-gaps.md](desktop-messaging-gaps.md)
（W2-02 产物，已落盘）、fake OneBot 测试输出。

**最终状态（2026-11-08）**：**已验证（fake OneBot 闭环）**。真实 adapter → 真实 Runtime AdapterBridge
→ 真实 `plugins/local-reply` 插件（SDK Runner / 真实 PluginBridge）→ Action → fake 平台收到
`send_group_msg` 文本 `收到：hello-desktop-w3-1`、`replies=1`；plugin bootstrap delivery
`state=BOOTSTRAP_DELIVERY_DELIVERED`（credential v1）。W3 修复 G2/G1/W3-03/W3-04 已解除本批闭环阻塞
（§4.7）；Host-managed 插件路径与 target 契约状态翻转不在本批，见 §6 R1。

### 4.5 M4 NapCat 容器与真实 QQ 扫码闭环

**输入**：M2/M3 栈；本机 colima/docker（参考 [scripts/local/napcat.py](../../scripts/local/napcat.py) 的
colima profile + `mlikiowa/napcat-docker` 镜像 + 回环端口 6099/3001 + owner label + image digest lock 的既有
方案）；用户自己的 QQ 账号（人工扫码）。

**输出**：

- `scripts/desktop/napcat.py`（独立实现，不改 `scripts/local/napcat.py`）完成容器 prepare 与启动，
  打印 `webui_url`（`http://127.0.0.1:6099/webui/`）与 `password_file`（0600）；
- 用户打开 WebUI、输入独立 WebUI 密码并扫码/设备验证；
- 通过带认证 OneBot WS 调用 `get_login_info`/`get_status` 取得真实 `self_id` 与在线状态；
- Adapter 以该账号绑定/启动，在线后由用户指定测试会话完成一次真实回复；
- 记录“WebUI 可访问 ≠ QQ 在线”“扫码由用户完成”的分层状态。

**验收命令**（NapCat 容器 setup 已验证；真实 QQ 扫码/回复已于 2026-11-09 人工完成并验证）：

```bash
# 1) 容器与 WebUI 就绪，输出等待扫码状态；已验证（--napcat-setup rc=0，awaiting_user_login）
python3 scripts/desktop/kiarabot.py napcat setup --data-dir data/desktop

# 2) 扫码后读 self_id 并继续 provision/chain（2026-11-09 已验证：self_id=3461773261）
python3 scripts/desktop/kiarabot.py napcat login-info --data-dir data/desktop

# 3) 人工步骤（不做自动化）：打开 WebUI → 输入密码 → 扫码 → 确认 QQ 在线
```

**通过标准**：容器仅回环发布 6099/3001，WebUI 密码与 OneBot token 为独立 0600 文件；`get_login_info`
返回真实 `self_id` 且与用户确认的账号一致；Adapter 在线 + Bridge 授权有效；指定会话收到一次真实回复。
未完成扫码时明确显示“等待用户登录”，不把 WebUI HTTP 200 当作可用。

**证据位置**：`data/desktop/logs/napcat.log`（脱敏）、容器 inspect 摘要（不记录 token）、
`get_login_info` 输出（`self_id` 可记录，QQ 密码/扫码材料不落盘）、指定会话回复截图/记录（由用户/Lead 保存）。

**最终状态（2026-11-09）**：**已验证（真实 QQ 单账号/单会话）**。`e2e_real_stack.py --napcat-setup` rc=0，
容器已准备、WebUI `http://127.0.0.1:6099/webui/` 可用、WebUI 密码文件
`data/napcat-qq/webui-password`（0600）。2026-11-09 用户完成扫码登录（self_id=3461773261，昵称 Mirai），
按 §7.2 步骤接真实号；指定会话入站消息 → 插件回复 → adapter 经 OneBot 发送成功（message_id=270851872）。
KiaraBot 不代扫码、不保存 QQ 密码；真实 QQ 消息只观测不外发。

**未决项 / 风险**：NapCat 镜像 tag 漂移与许可证/分发限制（不捆绑，方案 §7.2；§6 R3）、Docker/colima
不存在时的可操作诊断、真实 QQ 登录失效后的重新认证。

### 4.6 M5 收口：launcher CLI 集成、文档、任务状态回填

**输入**：M1–M4 的交付与真实证据。

**输出**：

- launcher（W1 二进制）兼容读取本批 `install-state.json`（`backend = native`，schema v1），
  必要时修正 `scripts/desktop/state.py` 而不是改 launcher；
- 本文 §4/§7/§8 按 Lead 验收事实回填（命令、端口、证据路径、状态）；
- Lead 确认后在 [launcher 模块文档](../modules/launcher.md) 增加“桌面原生试用版”章节，
  在 [README](../../README.md) 增加试用版启动/数据目录/边界小节（见 §9.2）；
- 任务状态回填（由规划员/Lead 在任务文档中完成，本文件不直接改）；
- 清理：`git status` 只包含预期文件；不提交 `data/desktop/`、`build/`、密钥、日志或安装状态。

**验收命令**：

```bash
# 1) launcher 兼容读取；已验证（绝对路径必填）
build/lt-lead/debug/kiarabot-launcher status --json --data-dir data/desktop

# 2) 工作树与 diff 卫生
git status --short
git diff --check

# 3) 文档自检（见 §10）
python3 - <<'PY'
...（本地 Markdown 链接与代码围栏检查，见 §10）
PY
```

**通过标准**：launcher `status` 显示 `installed=true` 且状态文档通过 schema 校验（或明确记录
不兼容点与修复）；文档链接/围栏检查通过；工作树无秘密/构建产物/临时夹具；最终交付说明明确
“已验证/待验证/未实现”三类边界。

**证据位置**：本文 §7.3 登记表、本文 §10、launcher `status --json` 输出（绝对路径
`$PWD/data/desktop`）、`data/desktop/install-state.json`。

**最终状态（2026-11-08）**：**已完成**。launcher 兼容读取已验证；本文 §4/§7/§8 已回填；
[launcher 模块文档](../modules/launcher.md) 已新增“桌面原生试用版”章节；[README](../../README.md) 已新增
快速开始；[control-api 模块文档](../modules/control-api.md) 已补首绑版本语义一句（不翻转契约状态）。

### 4.7 W3 收口修复与最终证据（2026-11-08）

W3 在 W2 栈上补齐业务闭环所需的少量内部修复，**均无 `proto/`/`api/` 契约变更，也未翻转 target
契约状态**：

| 编号 | 修复 | 行为与边界 | 验证（Lead 记录） |
| --- | --- | --- | --- |
| G2 | Control 首绑 creation 版本语义 | `PUT /api/v1/adapter-bindings/{accountId}` 首次创建允许省略 `expected_version`（创建语义）；已有绑定必须携带当前版本做 CAS。Control owner gateway 不再按“缺版本”提前拒绝，交由 Runtime 判定并返回稳定 `CONFLICT`/`INVALID_ARGUMENT` | control targeted CTest：`p12_control_owner_gateway`、`p12_bootstrap_delivery_e2e`、`p12_secret_delivery`、`p04_control_auth_https` |
| G1 | 官方离线 assignment 工具 | `kiarabot-identity-bootstrap --assignments FILE`：严格 JSON、显式 permission/scope、幂等/更新/冲突、整批原子；只限安装器/本机管理员，不是 RPC、不开放网络；文件 0600/非符号链接 | identity targeted CTest：`p04_identity_offline_assignments`、`p04_identity_bootstrap_offline_assignments` 等 |
| W3-03 | plugin create-with-recipient report 复用创建命令委托 | Control 受控交付的 report 复用创建命令的 installation-scope 委托，不再为尚未存在的 instance 重新申请 instance-scope 委托（不增加权限，fail-closed） | runtime/control targeted CTest：`p05_runtime_bootstrap_delivery`、`p12_bootstrap_delivery_e2e` 等 |
| W3-04 | Runtime report 安装级授权回退 | plugin bootstrap delivery report 首次实例级授权失败时，按创建命令方法策略（`CreateInstance`：`PLUGIN_MANAGE` + `RESOURCE_INSTALLATION`）复核同一 delegated 权限/scope；adapter 分支、sink/CAS/明文擦除语义不变 | runtime targeted CTest：`p05_runtime_bootstrap_delivery`、`p05_postgres_bootstrap_delivery`、`p12_bootstrap_delivery_e2e` |

最终证据（Lead 验收，本机 macOS arm64；命令/耗时/关键结果见 §7.3，来源标注见 §10）：

- `python3 scripts/desktop/tests/e2e_real_stack.py --fresh` rc=0（约 **53.4s**）；同数据目录幂等复跑
  rc=0（约 **44.6s**）；`--adapter-only` rc=0；`--napcat-setup` rc=0；
- fake OneBot 闭环：回复文本 `收到：hello-desktop-w3-1`、`replies=1`；plugin bootstrap delivery
  `BOOTSTRAP_DELIVERY_DELIVERED`；
- W3 C++ targeted CTest 通过（Lead 记录）：control `p12_control_owner_gateway`/
  `p12_bootstrap_delivery_e2e`/`p12_secret_delivery`/`p04_control_auth_https`；runtime
  `p05_postgres_bootstrap_delivery`/`p05_runtime_bootstrap_delivery`/`p12_bootstrap_delivery_e2e`；
  identity `p04_identity_offline_assignments`/`p04_identity_bootstrap_offline_assignments` 等；
- 单元测试：Lead W3 时点记录为 75 OK、6 skip（需 docker/websockets 分支的用例）；文档收口时本地复跑
  `.venv/bin/python -m pytest scripts/desktop/tests -q` 为 **148 passed, 4 skipped**（11.78s，
  2026-11-08），以最新工作区为准；
- launcher 兼容读取（文档收口复跑）：`build/lt-lead/debug/kiarabot-launcher status --json
  --data-dir "$PWD/data/desktop"` rc=0、`installed=true`、`phase=complete`、11/11 步、`backend=native`。

边界/未实现：`adapter-bindings`/`plugin-state`/`instance bootstrap delivery` 等字段在
`proto/tests/contract_status.json` 与 OpenAPI 中仍为 target `not_implemented`（未翻转）；Host-managed
插件路径（G5）未补；Tauri 壳、安装包/签名/公证、证书轮换、备份/升级/卸载、Windows/Linux、CI 接入
均未实现；Compose 后端真实安装仍属 L1；**真实 QQ 单账号/单会话已验证（2026-11-09）**（§4.5）；三平台/L2-09 矩阵未验证。

## 5. 契约与安全

### 5.1 数据目录布局

本批默认数据目录为 `data/desktop/`（`<repo>/data/desktop`；被 `.gitignore` 的 `data/` 规则排除），
`--data-dir` 必须是绝对路径（相对路径拒绝，沿用 launcher W1 的 `path_invalid` 语义）。契约要求沿用
[launcher/core/src/paths.rs](../../launcher/core/src/paths.rs) 的 `DataPaths` 逻辑目录，不新增第二套
中央状态；当前 W2-01 已落盘 `layout.py` 实现（可能与最终不同，差异见本节末尾）。

**契约布局（launcher DataPaths）**：

```text
data/desktop/
├── config/              # 服务配置 + 安装选择信息（非秘密）
├── tls/                 # 实例 CA、各服务叶证书与私钥
├── secrets/             # admin-password、PG 角色密码文件、model root key 等
├── postgres/            # 私有 PG cluster（数据、socket、日志）
├── host/                # 受管 Host 状态（M3）
├── adapters/            # Adapter 实例材料、bootstrap 凭据文件、outbox（M3）
├── packages/            # 插件/扩展包（M3）
├── backups/             # 预留：本批不写备份（备份属 L5-05）
├── logs/                # supervisor 与服务日志
├── install-state.json   # launcher schema v1，backend=native（0600）
├── release-state.json   # 预留：本批不写（W1 已定契约，写读属 L5）
└── instance.lock        # 单实例锁（W1 契约；本批未实现，见 §5.1 偏差表）
```

**当前 W2-01 已落盘实现**（[scripts/desktop/layout.py](../../scripts/desktop/layout.py)，修订时点）：

```text
data/desktop/
├── desktop-owner.json   # 所有权 marker：非空目录无 marker 时拒绝接管（data_dir_unowned）
├── config/              # identity/runtime/scheduler/model/control.json
│                        # + endpoints.json + installation.json + enrollment.json + gateway.json
├── secrets/             # 0700
│   ├── tls/             # ca.pem/ca.key、pg-server.pem/key、各服务与 gateway 叶证书
│   ├── identity/        # token/request/receipt hex 文件 + delegation 密钥对
│   ├── model/           # root.key
│   ├── pg/              # 每服务 migration/runtime 密码文件、pg-admin-password
│   ├── admin-password
│   └── pg-admin-password
├── postgres/
│   ├── cluster/         # initdb 私有 cluster 数据
│   └── run/             # PG unix socket 目录
├── logs/                # 服务与 supervisor 日志
├── run/                 # processes.json（自管进程登记）、gateway.json（网关 pid）
└── install-state.json   # state.py 写入（launcher schema v1）
```

| 路径 | 权限 | 内容约束 |
| --- | --- | --- |
| `tls/`、`secrets/`、`postgres/`、`host/`、`adapters/`、`logs/`、`run/` | `0700` | 目录不可被其他用户遍历；拒绝符号链接 |
| 私钥、密码文件、bootstrap 凭据、token | `0600` | 常规文件、非符号链接、非空；内容不进日志/argv/状态文档 |
| 证书链、CA 证书 | `0644` 可接受 | 只含公开材料 |
| `install-state.json` | `0600` | 只含阶段/步骤/资源引用，不含口令/token/私钥 |
| `config/` 下服务 JSON | `0600` | 引用路径与端口，不含明文秘密（秘密只以文件引用出现） |
| 数据目录根 | `0700` | 防止其他用户读取；首次安装写所有权 marker |

**与契约的偏差（待 Lead 验收对齐）**：

| 项 | 契约要求 | 当前实现 | 处理 |
| --- | --- | --- | --- |
| `tls/` 位置 | 数据根下独立 `tls/` | 位于 `secrets/tls/`（把 TLS 私钥与秘密收敛在同一个 0700 树内） | **已登记**为“桌面原生试用版”约定（见 launcher 模块文档）；`install-state.json` schema v1 与 launcher 兼容已实测 |
| `host/`、`adapters/`、`packages/` | 需要（M3 Host/Adapter/插件） | `adapters/` 已由 W3 创建（adapter 实例目录 0700、本地 outbox 为 adapter 非秘密执行日志）；`host/`、`packages/` 未创建（Host 未启动、externally-managed 插件不落包目录） | 已实现部分遵循最小权限；`host/`、`packages/` 与受控凭据目录登记为未实现（Host-managed 插件路径属 G5） |
| `backups/` | 契约目录 | 尚未创建（本批不写备份） | 本批不建、不写备份（L5-05），已在 launcher 模块文档登记 |
| `instance.lock` | W1 契约 | 未实现（`run/processes.json` 记录自有进程、`desktop-owner.json` 记录目录归属） | 登记为未实现；单实例语义暂由归属 marker + 进程登记约束（§6 R11） |
| `release-state.json` | W1 契约 | 未创建（本批不写） | 预留，L5 实现 |

以上偏差已登记到 launcher 模块文档的“桌面原生试用版”章节；`install-state.json` 与 launcher 的兼容读取已验证（§4.7、§10）。

约束：

- 布局创建幂等，不删除/重写已有内容；非空且无所有权 marker 的目录拒绝接管（避免误用其他安装数据）；
  `install` 重复执行不得清库、不得重置管理员、不得轮换 install_id；
- 端口/URL 一旦写入 `config/endpoints.json` 即复用，不得在重跑 `start` 时漂移（§5.2）；
- `--data-dir` 支持指向其他绝对路径（供测试/运维），不得把明文秘密写入状态文档或日志；
- 不把密钥、密码、QQ 登录材料写入 `install-state.json`/`release-state.json`。

### 5.2 端口表

端口默认值来自 [scripts/desktop/layout.py](../../scripts/desktop/layout.py) 的 `DEFAULT_PORTS`：全部绑定
`127.0.0.1`，安装时按真实 bind 可用性解析（占用时在默认值 +32 的有界窗口内回退），并把最终值持久化到
`config/endpoints.json`（含 `gateway_url`/`control_url`），`start`/`status` 复用同一份端口表。浏览器侧
通过网关 `https://localhost:<gateway>` 访问。

| 组件 | 默认端口 | 协议/用途 | 状态 |
| --- | --- | --- | --- |
| 私有 PostgreSQL | 55432 | TCP，SCRAM + TLS，仅 hostssl | 默认值（已验证；实际以 endpoints.json 为准） |
| Identity | gRPC 56001 / probe 56002 | gRPC mTLS / probe HTTP | 默认值（已验证；实际以 endpoints.json 为准） |
| Runtime | gRPC 56011 / probe 56012 | gRPC mTLS / probe HTTP | 默认值（已验证；实际以 endpoints.json 为准） |
| Scheduler | gRPC 56021 / probe 56022 | gRPC mTLS / probe HTTP | 默认值（已验证；实际以 endpoints.json 为准） |
| Model | gRPC 56031 / probe 56032 | gRPC mTLS / probe HTTP | 默认值（已验证；实际以 endpoints.json 为准） |
| Control probe | 56041 | probe HTTP（liveness/readiness） | 默认值（已验证；实际以 endpoints.json 为准） |
| Control HTTPS | 18443 | 浏览器/网关上游 REST + WSS | 默认值（已验证；实际以 endpoints.json 为准） |
| 本机同源网关 | 8443 | 浏览器侧 HTTPS（`https://localhost:8443`） | 默认值（已验证；实际以 endpoints.json 为准） |
| Plugin Host | 未分配/未启动 | probe / gRPC（本批不启动 Host；`pki.py` 已为 `host` 身份签发叶证书，Host-managed 路径属 G5） | 未实现 |
| NapCat 容器 WebUI | 6099 | HTTP，仅回环（`127.0.0.1:6099`） | 既有容器方案约定（scripts/local/napcat.py） |
| NapCat OneBot V11 | 3001 | 正向 WS，仅回环（`127.0.0.1:3001`） | 既有容器方案约定 |

约束：

- 上表为**默认端口**（已验证）；端口被占用时在 +32 有界窗口回退并把最终值写入
  `config/endpoints.json`，**实际生效值以该文件为唯一来源**。本机验收实例因占用回退 +2：网关
  **8445**、Control **18445**、PG **55434**、identity 56005/56006、runtime 56017/56018/56019、
  scheduler 56027/56028、model 56035/56036、control probe 56043——本文其他处出现 8443/18443/55432
  时均指默认值，实际以 `status`/`endpoints.json` 为准；
- `endpoints.json` 一旦生成，`start`/`status` 必须复用；不得每次启动重新解析导致端口漂移；
- 端口冲突只允许调整本安装自有监听，不得终止其他进程/容器；
- 浏览器侧证书 SAN 覆盖 `localhost`/`127.0.0.1`，网关 WS 同源规则见 §5.7。

### 5.3 `install-state.json` 与 launcher 契约兼容

安装状态沿用 W1 已冻结的 schema v1（[launcher/core/src/state.rs](../../launcher/core/src/state.rs)、
[launcher 模块文档 §6](../modules/launcher.md)）：`schema_version=1`、`install_id`（UUIDv4，非秘密）、
`backend="native"`、`release_version`、`phase`、`steps[]`、`created_at_ms`、`updated_at_ms`；
步骤含 `id`、`phase`、`status`、可选时间戳/`detail`/`error_code`。阶段枚举沿用
`preparing/resources_verified/secrets_ready/cluster_ready/databases_ready/identity_ready/published/complete`
（`blocked`/`unknown_outcome` 为阻塞终态）。

当前 [scripts/desktop/state.py](../../scripts/desktop/state.py) 已落盘的步骤计划（11 步；`complete` 由
“全部步骤 succeeded”推导，**没有**单独的 `install.complete` 步骤）：

| 步骤 ID（已落盘） | 阶段 | 说明 |
| --- | --- | --- |
| `resources.verify` | `preparing` | 校验本机构建产物/版本/平台（不下载） |
| `dirs.create` | `resources_verified` | 幂等创建 `data/desktop` 布局、权限与所有权 marker |
| `secrets.generate` | `secrets_ready` | admin 密码、PG 角色密码、identity/model 密钥（0600） |
| `tls.generate` | `secrets_ready` | 实例 CA + PG 服务器证书 + 各服务/gateway 叶证书 |
| `pg.cluster.init` | `cluster_ready` | `initdb` 私有 cluster + SCRAM/TLS/pg_hba |
| `db.initialize.identity` | `databases_ready` | 逐库调用 `kiarabot-pg-initialize --initialize-empty` |
| `db.initialize.runtime` | `databases_ready` | 同上（逐库记录，不合并事务） |
| `db.initialize.scheduler` | `databases_ready` | 同上 |
| `db.initialize.model` | `databases_ready` | 同上 |
| `identity.bootstrap` | `identity_ready` | 离线 `kiarabot-identity-bootstrap` enrollment |
| `config.publish` | `published` | 原子发布服务 JSON / gateway 配置 / endpoints |

兼容性规则：

- 文档必须能被 `build/lt-lead/debug/kiarabot-launcher status --json --data-dir data/desktop` 无损读取
  （W1 CLI 的 `status` 只读、不落盘改写；**已验证**：见 §4.7 与 §10）；
- 崩溃/中断后出现 `running` 步骤时，重开必须按 launcher 语义标记 `unknown` 并阻塞，不得盲重跑；
  已完成的库/证书/身份材料可证明归属时继续，不能证明的保持阻塞并给出恢复路径；
- 安装成功不代表业务可用：业务登录/授权/reachability 仍以真实 readiness 与消息闭环为准。

**最终事实（2026-11-08）**：`data/desktop/install-state.json` 为 schema v1、`backend=native`、11 步全部
`succeeded`、`phase=complete`、`release_version=0.1.0`；W1 launcher 二进制只读读取返回
`installed=true`、退出码 0（§10）。

### 5.4 证书策略

当前实现见 [scripts/desktop/pki.py](../../scripts/desktop/pki.py)（文件名/天数以代码为准，Lead 验收后回填）：

- **实例 CA**：每个安装实例独立生成（EC P-256，自签，`CA:TRUE`），位于 `secrets/tls/ca.pem`/`ca.key`
  （私钥 0600，仅安装器持有；CA 有效期 3650 天）；CA 私钥不交给任何业务服务，服务只取得自己的叶证书、
  私钥与 CA 证书。
- **服务/网关叶证书**：每个身份一张（EC P-256，30 天试用有效期）：`identity`、`runtime`、`scheduler`、
  `model`、`control`、`gateway`，以及为未来 Host 路径预签的 `host`（M1 不启动 Host）。SAN 约定：
  `URI:spiffe://kiarabot/<identity>` + `DNS:localhost` + `IP:127.0.0.1`；EKU 同时带
  `clientAuth,serverAuth`（`service_config.cpp` 按 SSL server 用途校验叶证书，缺 `serverAuth` 会被拒绝）；
  私钥 0600。
- **PG 服务器证书独立于实例 CA**：私有 PostgreSQL 使用单独的自签服务器证书
  `secrets/tls/pg-server.pem`/`pg-server.key`（825 天），避免“签发服务身份的 CA”同时充当数据库 TLS
  信任锚；服务配置的 `database.ca_file` 指向该 PG 服务器证书。
- **试运行有效期**：叶证书按“试运行 30 天”签发；到期后栈必须 fail-closed，不允许跳过证书时间校验、
  不允许全局忽略证书错误。
- **轮换未实现**：本批没有证书续签/轮换流程；30 天到期后需重新生成材料并重新 enrollment/绑定
  （等价于受控重装或手工再生成）。正式轮换（含 Identity peer、Runtime/Host/Control 指纹 allowlist、
  PG TLS 协调重启）属 L5-02，不得用“签长期证书 / 改系统时间 / `verify_none`”绕过。
- **不自动导入系统信任**：脚本不做 macOS 钥匙串导入/清理；Lead 验收时为方便浏览器访问，已将实例 CA
  `CN=KiaraBot Desktop Instance CA` **手动导入本机 login keychain**（人工步骤，可用“钥匙串访问”移除；重装/新实例会换 CA，需重新导入或按浏览器提示临时继续；
  `security dump-trust-settings` 可查看）。自动化信任导入/WebView 适配仍属 L0-03，未实现；curl/CLI
  验收始终用 `--cacert` 实例 CA。
- 内部链路：Control→Identity/Runtime/Scheduler/Model 的 mTLS 统一使用实例 CA；peer 白名单/证书指纹
  登记（如 `control_runtime_peers` 的 `certificate_sha256`）必须按最终配置生成，不得跳过校验。

### 5.5 PostgreSQL：私有集群、SCRAM + TLS、四库逐库初始化

- **集群**：用 `build/pg-16.4-install/bin/initdb` 在 `data/desktop/postgres/cluster/` 初始化本实例私有
  cluster（当前 [postgres.py](../../scripts/desktop/postgres.py)：`--auth-local=scram-sha-256`
  `--auth-host=scram-sha-256`，管理角色 `kiarabot_admin`）；`port=55432`（可被端口分配回退，见 §5.2）、
  `listen_addresses='127.0.0.1'`、`ssl=on`（`ssl_cert_file`/`ssl_key_file` 指向
  `secrets/tls/pg-server.pem`/`.key`）、`password_encryption='scram-sha-256'`、`unix_socket_directories`
  指向 `data/desktop/postgres/run/`；`pg_hba.conf` 当前为 `local scram-sha-256` +
  `hostssl 127.0.0.1/32 scram-sha-256` + `hostnossl 127.0.0.1/32 reject`（IPv6 同规则），即只允许 TLS +
  SCRAM，无 trust/明文路径；`pg_ctl` 日志写 `data/desktop/logs/postgres.log`；初始化/管理密码文件为
  `secrets/pg-admin-password`（0600）。
- **角色**：每库独立 migration/runtime 角色，当前命名约定为 `kiarabot_<service>_migration` 与
  `kiarabot_<service>_runtime`；角色属性沿用既有约束
  `LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`；runtime 角色只按
  schema 授予 `USAGE` + `SELECT/INSERT/UPDATE/DELETE` 与序列使用，不能建表/schema/临时表或跨库访问
  （[infrastructure 模块文档](../modules/infrastructure.md) §7）。当前 [postgres.py](../../scripts/desktop/postgres.py)
  已按此实现：幂等创建/改密角色与数据库，并对每库做 `absent`/`uninitialized`/`initialized`/`partial`
  状态判定，拒绝半初始化盲跑。
- **四库**：当前 [scripts/desktop/config.py](../../scripts/desktop/config.py) 使用
  `kiarabot_identity`、`kiarabot_runtime`、`kiarabot_scheduler`、`kiarabot_model`（不是既有夹具的
  `p03_*` 命名；以最终实现为准）。每库分别执行：

```text
kiarabot-pg-initialize --initialize-empty \
  <service> localhost <pg-port> <db> <migration-role> <runtime-role> <ca-file> <migration-password-file>
```

- **逐库记录、非原子**：四库初始化不是一笔事务；每库结果分别写入 `install-state.json` 的步骤结果。
  任一库失败进入 `blocked`，**不得清空/重建已完成库**；重复执行 `install` 不盲重跑（沿用 W1 状态机语义）。
- **服务连接**：服务配置只接受结构化 `database{host,port,name,migration_role,runtime_role,password_file,ca_file}`
  （见 [infrastructure 模块文档 §6](../modules/infrastructure.md)），不接受任意 DSN；`ca_file` 为
  `secrets/tls/pg-server.pem`，运行期只用 runtime 角色与 0600 密码文件。
- **不连接系统 PG**：使用本机 `build/pg-16.4-install` 的二进制初始化本实例 cluster，不注册为系统服务、
  不改系统 PG 配置、不读取用户已有数据库。

### 5.6 管理员 bootstrap 与初始授权

- **离线 bootstrap CLI**：`build/full-locked/bin/kiarabot-identity-bootstrap`（用法：`--config CONFIG
  --enrollment ENROLLMENT --password-file PASSWORD` 或 `--status`）。安装器在 M1 生成两份非秘密文档与
  一份秘密文件（当前 [scripts/desktop/config.py](../../scripts/desktop/config.py) 已落盘标识符生成逻辑）：
  - `config/installation.json`（本安装的公开标识符）：`schema_version`、`install_id`、
    `administrator_id`、`password_credential_id`、`control_id`、`control_credential_id`、
    `platform_peers`（runtime/scheduler/model/host 的 `principal_id`/`credential_id`，host 另有
    `host_id`）、`resource_catalogs`（accounts/installations/instances/adapters/hosts 五个 catalog UUID）、
    `verification_catalog_id`、`issuer`；
  - `config/enrollment.json`（当前 [identity.py](../../scripts/desktop/identity.py) 已落盘的组装逻辑）：
    `schema_version=1`、`administrator_id`、`password_credential_id`、`username="administrator"`、
    `control_id`/`control_credential_id`、`control_certificate_chain_file`、`control_san`、
    `administrator_assignments`、`control_assignments`、`platform_peers`（runtime/scheduler/model/host 的
    证书链/SAN/精确 assignment）。初始授权按 catalog 族（accounts/installations/instances/adapters/hosts）
    显式授予，不复制夹具的测试数值；字段最终以 CLI 实际 enrollment schema 与
    [identity_bootstrap_test.py](../../core/tests/platform/identity_bootstrap_test.py) 为参考；
  - `secrets/admin-password`：随机生成（32 字节随机十六进制），0600；只经 `--password-file` 传给 CLI，
    不进 argv/日志/状态文档/REST 响应；`secrets/pg-admin-password` 同理用于 PG 管理。
- **初始授权最小且精确**：管理员按方案 §5.1 建立“首个管理员 + 平台 peer + 精确 assignment”；W2 需要的
  业务权限（如 `account.manage`、`plugin.manage`）必须在缺口分析后按最小集合显式授予（业务 catalog 已由
  `installation.json` 固定 `resource_catalogs`）；**禁止**匿名管理员、通配 scope、跳过授权/fence/UNKNOWN
  的“能跑就行”配置。
- **验证**：bootstrap 后用 Control HTTPS `POST /api/v1/auth/login`（用户名 `administrator` +
  密码文件内容）取得 token；再访问 `/api/v1/auth/me`、`/api/v1/health` 等授权端点确认链路。
  **已验证**：安装器生成的 enrollment 与登录/授权链路由 E2E 覆盖（§4.7/§7.3）；新资源的精确子资源
  授权由 G1 离线 assignment 工具在 `provision.py` 中分 A/B 批应用（§4.7）。
- **不重复执行**：bootstrap 是显式安装步骤；重复 `install` 不重置管理员、不重建 enrollment；
  材料丢失只能走显式恢复流程（本批未实现，记录为缺口）。

### 5.7 本机同源网关规则

浏览器只访问一个源：`https://localhost:<gateway>`（默认 8443，实际以 `config/endpoints.json` 为准；由
`panel/src/main.tsx` 的默认行为驱动：REST base `/api/v1`、WS 同源 `/ws/control`）。

| 请求 | 网关行为 | 约束 |
| --- | --- | --- |
| `GET /`、其他静态路径 | 返回 `panel/dist` 内容；未知路径回退 `index.html`（SPA） | 路径逃逸 `panel_dist` 拒绝；不列出目录、不暴露数据目录 |
| `/api/*` | 反向代理到 `https://127.0.0.1:<control_https>` 同路径 | 用实例 CA 校验上游；不改写认证头；不回显内部错误/证书细节 |
| `/health/live`、`/health/ready` | 反代到 Control（面板探活/诊断用） | 同 `/api/*`；不泄露内部证书/地址细节 |
| `/ws/*` | WebSocket 升级并**逐字节双向隧道**到 Control WSS | **原样转发浏览器 `Origin: https://localhost:<gateway>`**，仅把 `Host` 改写为上游；丢弃 hop-by-hop/认证类代理头 |
| 其他非静态请求/不支持方法 | 404/405，不代理 | 默认拒绝，不提供通用安装/文件/进程接口 |

配置要求：

- 网关配置 `config/gateway.json`（当前 [config.py](../../scripts/desktop/config.py) 已落盘）：`listen`、
  `origin`（`https://localhost:<gateway>`）、`control_listen`（`127.0.0.1:<control_https>`）、
  `control_server_name=localhost`、`panel_dist`、证书/私钥/CA 文件引用；
- Control 侧 `control_api.websocket_origins = ["https://localhost:<gateway>"]`，
  `websocket_allow_missing_origin = false`（WS Origin 校验必须在控制面生效；网关不得替浏览器伪造或删除
  Origin）；Origin 必须是 HTTPS origin（配置解析要求 `https://` 前缀）；
- 网关自己用实例 CA/叶证书提供 HTTPS；上游校验不得用 `verify_none`/忽略证书错误；
- 面板必须是 live 模式构建（`VITE_API_MODE=live`；`panel/dist` 为本机构建产物、不入库，构建要求见
  [control-panel 模块文档](../modules/control-panel.md)）；mock 模式页面、“P12 预览（未接线）”不得
  作为可用证据；
- 网关只做静态托管与代理：不缓存权限、不写业务数据、不成为业务权限后门；不暴露通用安装 HTTP API；
- 仅监听 `127.0.0.1`；`https://localhost:8443` 中的 `localhost` 解析到回环，证书 SAN 覆盖
  `localhost` 与 `127.0.0.1`；
- HTTPS 同时满足面板 `crypto.randomUUID()` 的安全上下文要求（[control-panel 已知限制](../modules/control-panel.md)）。

### 5.8 秘密与文件权限

- 秘密清单（全部 0600 常规文件、非符号链接）：实例 CA 私钥、各服务叶私钥、`secrets/admin-password`、
  PG 角色密码文件、Model root key、Adapter bootstrap 凭据文件、NapCat WebUI 密码与 OneBot token；
- 父目录一律 0700；安装器/服务读写秘密时使用 0600 创建语义，不通过 argv/stdout/stderr 传递；
- `install-state.json`、`release-state.json`、日志、CLI `--json` 输出、诊断/报告均不得出现明文秘密；
  需要引用秘密时只写文件引用（路径）与“已配置”状态；
- 日志脱敏：不打印 token、密码、私钥、bootstrap 明文、QQ 登录材料或消息正文；
- 本批不使用 OS 钥匙串/安全存储（试用版限制），仅靠文件权限 + 0700 目录隔离；正式版本按方案 §4.3 /
  L5 决定安全存储方案。

### 5.9 禁止事项（安全红线）

1. **禁止用测试捷径充当产品路径**：不得调用 p14/bootstrap 夹具的 seed 二进制、测试 SQL `INSERT
   accounts/assignments`、临时凭据或自动清理作为安装/绑定/授权实现；只允许走 Control API 或官方 CLI。
2. **禁止匿名化/放宽权限**：不得为“先跑通”增加匿名管理员、通配 scope、跳过授权校验、关闭 fence/
   UNKNOWN/幂等或把服务账号当超级用户。
3. **禁止 TLS 降级**：不得使用 `verify_none`、全局忽略证书错误、关闭 WSS 校验、跳过证书时间校验或签长期
   叶证书来规避信任问题。
4. **禁止越界生命周期**：不按进程名/端口杀进程；只停止本安装登记并核对过（实例 UUID/进程启动标识/
   资源所有权）的进程与容器；不接管用户已有的 NapCat/系统 PG/其他 Docker 资源。
5. **禁止假证据**：静态页面、面板 mock 模式、容器 `running`、WebUI HTTP 200、夹具通过都不能作为
   “桌面试用版可用”的证据；必须来自真实 readiness、Control 登录与指定会话消息闭环。
6. **禁止捆绑/自动分发 NapCat**：不进入 Core/SDK/Host/安装包；只做独立组件的检测、连接诊断与
   用户显式托管（方案 §7.2 与第三方声明）。

## 6. 风险、缺口与依赖

| 编号 | 风险/缺口 | 当前证据 | 影响 | 缓解 | 后续归属 |
| --- | --- | --- | --- | --- | --- |
| R1 | Control 管理 API 缺口：契约声明与 target 实现/证据不一致 | `api/openapi.yaml` 的 `x-contract-status` 仍把 `createAccount`/`bindAdapter`/`createInstallation`/`createInstance`/`setInstancePluginState` 等标为 `not_implemented`；`proto/tests/contract_status.json` 的 `execution_scopes.target` 以 `not_implemented` 为默认、用 overrides 把 `createAccount`/`createInstallation`/`createInstance`/`list*` 等翻为 `implemented`，但 `bindAdapter`/`setInstanceDesiredState`/`setInstancePluginState` **未翻**。源码侧 target Control 已有路由（[accounts.cpp](../../control/api/src/target/owner_gateway/accounts.cpp)、[instances.cpp](../../control/api/src/target/owner_gateway/instances.cpp)），binding 路径被 [bootstrap_delivery_e2e.py](../../tests/architecture/bootstrap_delivery_e2e.py) 以夹具 seed 账号验证过，但不算 target 契约证据（W2-02 报告 [desktop-messaging-gaps.md](desktop-messaging-gaps.md) 逐项记载） | 账号/安装/实例创建在 target 契约内可用；绑定的契约声明、target 证据与“精确子资源授权”缺口会阻塞 M3 端到端 | 以 W2-02 缺口报告为准（已落盘）：逐项区分已可用/需接线/未实现，附 `文件:行` 与 target scope 证据；需接线项按最小 C++/API 任务补齐（先契约/registry 再实现），不得用 seed 兜底 | L2-03/L2-04 与后续 C++/API 接线任务 |
| R2 | Host/Adapter 注册与凭据交付链路复杂 | 生产路径依赖：离线 recipient registry（`control_api.secret_delivery_recipients`）、固定目录 sink、`<peer_id>.bootstrap` 0600 文件、Runtime `BindAdapter` 的 bootstrap 签发、Host 的离线 enrollment（参考 [p08_managed_host_e2e.py](../../tests/architecture/p08_managed_host_e2e.py)、[p12_host_real_chain_e2e.py](../../tests/architecture/p12_host_real_chain_e2e.py)、[target_host_credential.py](../../scripts/deploy/target_host_credential.py)）；Host 的 SQLite/journal/launch profile 还需安装器生成 | M3 的 Adapter/Host 闭环可能卡在注册材料与目录 owner 语义 | 安装器显式生成 registry 与 Host enrollment（目录 0700、owner `euid:egid`）；Adapter 只从受控目录读 bootstrap；PENDING/UNKNOWN 走查询/reissue，不新建账号补救；无法闭环的 Host 部分先降级并记录缺口 | L2-04/L2-05/L2-06/L2-07 |
| R3 | NapCat 分发与登录人工步骤 | 方案 §7.2：NapCat 不进入安装包，[THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) 限制用途/分发；容器方案来自 [scripts/local/napcat.py](../../scripts/local/napcat.py)（colima、`mlikiowa/napcat-docker`、回环 6099/3001）；扫码/设备验证必须用户完成 | M4 无法完全自动化；镜像 tag 漂移或上游许可变化会导致试用流程失效 | 只做独立容器/检测/连接诊断；`image-lock.json` 固定 digest（沿用既有方案）；把“打开 WebUI/扫码/失效重登”写成人工步骤；发布前复核上游许可（L5） | L2-01/L2-02；发布复核 L5-08 |
| R4 | 证书轮换/备份/升级/卸载未实现 | 本批叶证书 30 天试用；W1 只有 `release-state.json` 契约（写读未实现）；只支持空库初始化（[infrastructure §11](../modules/infrastructure.md)） | 30 天后试用栈不可用；误升级/误备份可能破坏数据 | 文档明确到期需重新生成/重装；备份/升级/卸载显式标“未实现”；不在本批承诺数据保留升级 | L5-02（轮换）、L5-03（升级回滚）、L5-05（备份恢复）、L5-06（卸载） |
| R5 | Windows/Linux 未覆盖 | 本批只在 macOS arm64 开发机验证；launcher 平台矩阵 Windows=`Planned`（[launcher 模块文档 §4](../modules/launcher.md)） | 不能宣传跨平台试用 | 文档与交付说明只写 macOS arm64；Windows 平台层、Linux 打包不在本批 | L3-07（macOS/Linux 原生验收）、L4-01…L4-07 |
| R6 | 单机 loopback 边界 | 全部监听 127.0.0.1；网关 `https://localhost:8443`；NapCat 容器只回环发布 | 无法远程/多用户访问，不能当服务器部署 | 明确“本机单用户试用”；远程访问需 HTTPS 反代/隧道且不得暴露匿名安装接口（方案 §4.1/§6） | L3/L5 |
| R7 | 面板 live 能力限制 | [control-panel §11](../modules/control-panel.md)：P12 页要求手工输入 catalog/scope JSON、部分页面只读、target 频道未全消费 | 面板“能登录”不等于“全部管理流程可用”；验收范围受限 | 验收只锁定登录/健康/账号与安装实例等已接线路径；手工 scope 作为已知限制记录；缺口归 L2-08 | L2-08 |
| R8 | `install-state.json` 与 launcher 兼容漂移 | W1 schema v1 有严格校验（阶段/步骤/时间戳/唯一 running）；本批 `state.py` 若写错字段会被 launcher 拒绝 | M5 兼容读取失败或状态误判 | 安装器写状态后立即用 launcher `status` 回读；失败修 `state.py` 而不是改 launcher；单测覆盖状态文档不变量 | 本批 W2-01；W1 契约不变 |
| R9 | 固定端口冲突与端口回退 | 当前 `layout.py` 已实现“默认端口 + 有界回退窗口（+32）+ `config/endpoints.json` 持久化”；占用仍可能影响首次安装/探测 | 首次安装失败或误连其他服务；回退后浏览器 URL/Origin 必须同步 | `doctor` 检测并给出可操作诊断；只改自有监听，不杀其他进程；`endpoints.json` 生成后所有组件/验收命令复用同一份端口表 | L1-10 故障矩阵、L3 |
| R10 | 试用版秘密无 OS 安全存储 | 仅 0600 + 0700 文件权限 | 本机同用户其他进程可读（同一用户边界内） | 明确试用版限制；不把秘密写入日志/状态/argv；正式版本再评估钥匙串/安全存储 | L5 / L4 |
| R11 | 数据目录与 launcher DataPaths 偏差、单实例锁未实现 | `layout.py` 当前把 `tls/` 放在 `secrets/tls/`，且未创建 `host/`/`adapters/`/`packages/`/`backups/`；`install-state.json` 契约兼容已由 `state.py` 镜像，但 `instance.lock` 未实现 | 与 W1 launcher 文档登记的数据目录不一致；同一数据目录二次启动可能缺少锁保护 | Lead 验收时二选一对齐（改 `layout.py` 或登记为桌面试用版约定）；M3 补齐目录；单实例锁补实现或明确记录未实现 | 本批 W2-01；契约来源仍为 launcher 模块文档 |

**W3 收口更新（2026-11-08）**：R1 中影响本批闭环的部分已由 G2/G1/W3-03/W3-04 解除（§4.7）；
`adapter-bindings`/`plugin-state`/`instance bootstrap delivery` 的 target 契约状态仍为
`not_implemented`（未翻转），Host-managed 插件路径（G5）未补（本轮用 `externally_managed` 绕开）；
R11 的目录偏差已按“桌面原生试用版”约定登记（§5.1）。

依赖与外部前置：本机固定构建产物（`build/full-locked/bin`、`build/pg-16.4-install`、
`build/openssl-3.5.0-install`、`kiarabot-pg-initialize`、`panel/dist`）；macOS arm64 + 回环端口可用；
M4 另需 colima/docker 与用户 QQ 账号；Control/Identity/Runtime 的 target 链路需可从本机真实运行
（p14 夹具为既有基线，本批未复跑）。

缺口报告要求（W2-02 产物 [desktop-messaging-gaps.md](desktop-messaging-gaps.md)，已落盘）：逐项列出
“已可用 / 需接线 / 未实现”，附 `文件:行` 与 target scope/registry 证据；给出最小补齐任务（编号建议
沿用 L2-xx / L1-xx）与“本批是否阻塞验收”的结论。该报告是本文 R1/R2 的权威补充，本文不替代它。

## 7. 验收标准

### 7.1 验收矩阵

本批验收目标是“本机原生试用栈可用”，不是安装包验收。下表为 Lead 验收（2026-11-08）后回填的最终状态。

| # | 验收项 | 命令/方式 | 通过标准 | 当前状态 | 证据位置 |
| --- | --- | --- | --- | --- | --- |
| 1 | 一键安装（幂等/可恢复） | `python3 scripts/desktop/kiarabot.py install --data-dir data/desktop` | 首次成功；二次执行不重建/清库；中断后不盲重跑 | **已验证**：E2E --fresh 与幂等复跑 rc=0；11 步落盘，中断/半初始化按状态机阻塞 | `data/desktop/install-state.json`、`logs/` |
| 2 | 私有 PG + 四库 | `pg_isready` + `psql` 列表（§4.2） | 仅回环 hostssl；四库存在；逐库记录 | **已验证**：install-state 四个 `db.initialize.*` 步骤 succeeded；PG 仅回环，安装/停止后不驻留 | install-state 步骤、`logs/postgres.log` |
| 3 | 五服务 readiness | probe 探测（§4.3） | 全部 `/health/ready` = HEALTHY | **已验证**：E2E start 以真实 probe 确认五服务 ready（非固定 sleep） | Lead 验收记录、`logs/` |
| 4 | 同源网关 + 面板登录 | `curl --cacert … https://localhost:<gateway>/` + `POST /api/v1/auth/login` | 返回面板；登录成功；未认证稳定拒绝；WS Origin 正确 | **已验证**（smoke/E2E）：admin 登录与面板/健康/WS 通过；实际端口本机回退 +2（网关 8445） | 网关/Control 日志、Lead 记录 |
| 5 | fake OneBot 消息闭环 | `e2e_real_stack.py` / `chain.py e2e`（§4.4） | 事件入站 → 插件回复 → Action 出站，可复跑；重试不重复外部调用 | **已验证**：fake 平台收到 `收到：hello-desktop-w3-1`，`replies=1`；plugin delivery DELIVERED | fake OneBot 输出、adapter/plugin 日志 |
| 6 | 真实 QQ 扫码后回复 | `--napcat-setup` + 用户扫码 + 指定会话试运行（§4.5） | WebUI 待扫码 → 用户确认 QQ 在线 → Adapter 在线 → 指定会话收到回复 | **已验证（2026-11-09）**：用户扫码登录 self_id=3461773261；指定会话入站 → 插件回复 → adapter OneBot 发送成功（message_id 270851872） | `data/napcat-qq/`、用户/Lead 记录 |
| 7 | 停止无残留 | `kiarabot.py stop` + `lsof`/进程核对（§4.3） | 无本安装监听的端口、无归属子进程；不按名称杀进程 | **已验证**：E2E stop 按登记 pid 逆序回收；收口时 `status` 显示 running=false | supervisor 日志、`lsof`/`status` 输出 |
| 8 | 数据目录可重复使用 | 重复 install/start/stop + launcher status（§4.2/§4.6） | 二次启动复用已有材料；不重新生成 install_id、不重置管理员 | **已验证**：幂等复跑 rc=0（约 44.6s），资源复用、不重复创建/授权 | launcher/E2E 输出 |
| 9 | launcher 兼容读取 | `build/lt-lead/debug/kiarabot-launcher status --json --data-dir "$PWD/data/desktop"` | `installed=true`，状态通过 schema 校验 | **已验证**：rc=0、`installed=true`、`phase=complete`、11/11 步（§10 收口复跑） | launcher 输出 |
| 10 | 秘密不泄露 | 文件权限检查 + 单测断言（未提供独立 grep 门禁脚本） | 无明文密码/token/私钥/bootstrap；秘密文件 0600 | **已验证（抽查+测试断言）**：admin-password、CA/服务私钥、webui-password 等 0600（抽查）；bootstrap 交付文件由 Control sink 以 0600 写入（实现与单测断言）；日志/状态无明文秘密；自动 grep 门禁未实现 | 检查输出、单测 |

验收通过的前提（缺一不可）：

- 上述 1–5、7–10 项已有真实命令输出与退出码（已验证）；第 6 项真实 QQ 仍需用户扫码，本批**不**
  宣称第 6 项通过；
- 第 9 项 launcher 兼容读取已验证（§10）；
- 工作树只含预期文件，无 `data/desktop/`/`build/`/密钥/日志被跟踪；
- 交付说明同时列出“已验证 / 待验证 / 未实现”三类事实，不把计划写成已完成。

### 7.2 人工步骤与保密边界

- 真实 QQ 登录（扫码/设备验证）必须由用户完成；KiaraBot 不保存、不代填 QQ 账号密码；
- WebUI 密码与 OneBot token 由容器/本机文件生成（0600），不进入聊天/日志；
- 指定会话试运行由用户主动点击/执行，连接诊断本身不自动向好友或群发送消息；
- 真实 QQ 测试使用专用测试账号/会话；CI 不默认发送外部消息。

### 7.3 证据登记表（2026-11-08 验收后回填）

| 日期 | 里程碑/验收项 | 命令 | 退出码 | 输出摘要 | 证据路径 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-11-08 | W3-02 真栈 E2E（--fresh） | `python3 scripts/desktop/tests/e2e_real_stack.py --fresh` | 0 | install→start→provision→fake OneBot 闭环→stop；约 53.4s（Lead 记录） | `data/desktop/install-state.json`、`data/desktop/logs/`、Lead 验收记录 | 已验证 |
| 2026-11-08 | 幂等复跑（同数据目录） | `python3 scripts/desktop/tests/e2e_real_stack.py` | 0 | account/installation/instance/adapter binding 复用，不重复创建/授权；约 44.6s | 同上 | 已验证 |
| 2026-11-08 | adapter-only / napcat-setup | `... --adapter-only`；`... --napcat-setup` | 0 / 0 | 真实 adapter 入站被 Runtime ACK；NapCat 容器/WebUI 就绪、`awaiting_user_login` | `data/napcat-qq/`（密码文件 0600）、Lead 记录 | adapter 已验证；真实 QQ 待扫码 |
| 2026-11-08 | 单元测试（文档收口复跑） | `.venv/bin/python -m pytest scripts/desktop/tests -q` | 0 | **148 passed, 4 skipped**（11.78s）；Lead W3 时点记录 75 OK/6 skip | 本文 §10 | 已验证 |
| 2026-11-08 | W3 C++ targeted CTest（Lead 记录） | 见 §4.7 测试名 | 0 | control/runtime/identity 目标测试通过 | Lead 验收记录（构建目录不入库） | 已验证（来源 Lead） |
| 2026-11-08 | launcher 兼容读取（文档收口复跑） | `build/lt-lead/debug/kiarabot-launcher status --json --data-dir "$PWD/data/desktop"` | 0 | `installed=true`、`phase=complete`、11/11 步、`backend=native`、`install_id=d1887ed4-…` | 本文 §10 | 已验证 |
| 2026-11-09 | 真实 QQ 扫码后回复 | `chain.py napcat` → `provision.py provision --platform-account-id 3461773261` → `chain.py up --source napcat` → 用户指定会话发消息 | 0(all) | self_id=3461773261(Mirai)；adapter READY；action `1faa6e75…` terminal、OneBot message_id=270851872；用户确认 QQ 内收到回复 | adapter outbox/actions sidecar、`data/desktop/logs/`、用户确认 | **已验证（单账号/单会话）** |

## 8. 交付物清单与状态表

下表为 Lead 验收（2026-11-08）后的最终状态；未验证/未实现项单独标注，不把计划写成已完成。
本表不改变任何设计目标。

| 交付物 | 类型 | 负责 | 内容 | 状态（2026-11-08 验收后） |
| --- | --- | --- | --- | --- |
| `docs/plans/desktop-trial-wave2.md` | 文档 | W2-03（本文） | 本技术方案与实施记录 | 已完成（W3-05 已回填 §4/§7/§8/§10） |
| `scripts/desktop/kiarabot.py` | CLI | W2-01 | `install`/`start`/`status`/`stop`/`doctor`/`gateway`/`smoke`/`publish-configs` 入口 | 已完成，已验证（E2E/smoke） |
| `scripts/desktop/{layout,state,config}.py` | 安装引擎 | W2-01 | 数据目录/状态机（launcher 兼容）/端口与配置生成 | 已完成，已验证 |
| `scripts/desktop/{pki,postgres,identity,install}.py` | 安装引擎 | W2-01 | 实例 CA/叶证书、私有 PG/四库、身份 bootstrap、安装编排 | 已完成，已验证 |
| `scripts/desktop/{services,supervisor,gateway}.py` | 运行编排 | W2-01 | 五服务启动/readiness/停止、同源 HTTPS 网关 | 已完成，已验证 |
| `scripts/desktop/tests/` | 测试 | W2-01/W2-02 | 路径/权限、状态机、证书 SAN、PG 参数、配置生成、消息闭环测试 | 已完成；文档收口复跑 148 passed/4 skipped，另有 E2E |
| `scripts/desktop/README.md` | 运维说明 | W2-01 | 试用版命令与数据目录说明 | 已完成（命令/端口/数据目录/W3 链路） |
| `scripts/desktop/{messaging,adapter,plugin,napcat}.py`、`provision.py`、`chain.py` | 业务闭环 | W2-02/W3 | 账号/绑定/凭据交付/Adapter/插件/NapCat + 真栈链接编排 | 已完成，已验证（fake OneBot 闭环 + 2026-11-09 真实 QQ 单账号/单会话回复） |
| `docs/plans/desktop-messaging-gaps.md` | 缺口报告 | W2-02 | Control API/契约/实现状态的逐项缺口与最小补齐任务 | 已完成（W3 修复后仍保留；未翻转契约状态） |
| `docs/modules/launcher.md` 新增“桌面原生试用版”章节 | 文档 | W3-05 | 数据目录、命令、端口、网关/CA、边界、已验证/未验证 | 已完成 |
| `README.md` 试用版启动小节 | 文档 | W3-05 | 启动/停止/数据目录/边界/扫码步骤 | 已完成 |
| 最终验收证据 | 记录 | W2-04 Lead | 命令输出、退出码、日志路径、证据归档 | 已完成（Lead 2026-11-08；本文 §4.7/§7.3/§10） |
| `panel/dist`（使用，不修改） | 构建产物 | — | live 模式面板静态文件（不入库） | 既有产物（按需本地构建，不入库） |
| `launcher/`（不修改，仅集成验证） | 既有代码 | — | W1 契约与 `status` CLI | 既有交付（兼容读取已验证） |

不修改清单（本批）：`launcher/`（Rust）、`core/`、`control/`、`infrastructure/`、`adapters/`、`sdk/`、
`plugins/`、`proto/`、`api/`、`tests/`、`panel/`、`scripts/local/`、`deploy/`、`docs/plans/cross-platform-launcher.md`、
`docs/plans/cross-platform-launcher-tasks.md`。

## 9. 文档影响判断与后续同步

### 9.1 文档影响判断（按 [task-workflow §4–5](../spec/task-workflow.md)）

| 变更内容 | 契约影响 | 唯一来源 | 本批处理 |
| --- | --- | --- | --- |
| 新增 `scripts/desktop/` 运维/桌面模块（安装/启停/网关/业务闭环） | **不改变** `proto/` 跨语言契约与 `api/` HTTP/WS 契约；不改六服务业务规则/错误语义；不新增业务稳定错误码；本机安装状态不是业务 API 状态 | 本机契约沿用 launcher W1（数据目录/状态机/退出码）；外部业务契约仍是 `proto/`、`api/openapi.yaml`、`api/asyncapi.yaml` | 新增本文；Lead 确认后同步 launcher 模块文档与 README |
| 数据目录/命令/端口/证书/管理员 bootstrap 等**运行方式**变化 | 对外可见的运行方式变化，需要运维文档 | 本文与最终 `scripts/desktop` 实现一致；launcher 模块文档登记已冻结契约 | 本批先写本文（计划+记录）；Lead 验收后把最终事实写入 launcher 模块文档/README |
| 面板使用方式（同源 HTTPS、live 构建） | 不改面板代码/契约 | `panel/src/main.tsx` 默认同源行为 + `api/asyncapi.yaml` WS 契约 | 无需改 control-panel 模块文档（未改面板行为）；README 试用版小节说明访问方式 |
| `install-state.json`（`backend=native`） | 外层安装状态，非业务 API 状态 | launcher 模块文档 §5/§6（W1 冻结） | 本文引用，不改 launcher 契约 |
| L0–L5 任务状态/顺序理解变化 | 不改变任务编号与验收目标 | 任务拆分文档 | 由规划员/Lead 回填，本文件不改任务文档 |

结论：**本批新增的是外层运维/桌面模块与运行方式，不改变六服务契约；契约唯一来源不变。**
本批不需要修改 `proto/`、`api/`、`docs/architecture.md`、`docs/modules/infrastructure.md`、
`docs/modules/control-panel.md` 与各服务模块文档；理由见 §9.3。

### 9.2 后续同步清单与顺序（等 Lead 确认最终命令/端口/证据后）

> **W3-05 完成状态（2026-11-08）**：第 1–3 项已完成（本文回填、launcher 模块文档“桌面原生试用版”
> 章节、README 快速开始）；任务拆分文档的状态回填由规划员/Lead 负责（本文件不改）。

1. 本文回填：最终 CLI 命令/参数、端口冻结值、里程碑与验收状态、证据路径（§4、§7、§8）；
2. [launcher 模块文档](../modules/launcher.md)：新增“桌面原生试用版”章节，登记
   `scripts/desktop` 的定位、数据目录/端口/证书/网关/边界、已验证与未验证清单、与 `backend=native`
   状态文档的关系；**不得**把未验证能力写成已实现；
3. [README](../../README.md)：新增试用版启动/停止/数据目录/扫码步骤/单机回环边界小节；
4. 任务拆分文档：由规划员/Lead 回填 W2 任务状态与偏差说明（本文不直接改）；
5. 若 M3 缺口报告确认需要新增/调整 Control API 或状态语义：先改 `api/openapi.yaml` /
   `proto/tests/contract_status.json` 等唯一来源，再改实现与模块文档（遵循“先契约后实现再测试”）。

### 9.3 本批未更新的文档及理由

- [方案文档](cross-platform-launcher.md)：设计目标未变，本批是实施顺序调整与子集落地，由规划员维护；
- [任务拆分文档](cross-platform-launcher-tasks.md)：任务编号/状态由规划员/Lead 维护，本文件只引用；
- [架构总览](../architecture.md)：外层运维/启动器定位已在 W1 登记，本批不改变架构边界（`scripts/desktop`
  是外层模块，不是第七个业务服务）；
- [infrastructure 模块文档](../modules/infrastructure.md)：本批只调用既有空库初始化 CLI 与 PG/TLS 约束，
  不改变 schema/初始化语义；
- [control-panel 模块文档](../modules/control-panel.md)：未改面板代码/契约；
- `proto/`、`api/`：无契约变更。

## 10. 自检记录

### 10.1 W3-05 文档收口自检（真实执行，2026-11-08）

```bash
cd /Users/betta/Workspace/KiaraBot
git diff --check
python3 - <<'PY'
import pathlib, re
files = ['docs/plans/desktop-trial-wave2.md', 'docs/modules/launcher.md',
         'README.md', 'docs/modules/control-api.md']
for path in map(pathlib.Path, files):
    text = path.read_text(encoding='utf-8')
    stripped = re.sub(r'```.*?```', '', text, flags=re.S)
    stripped = re.sub(r'`[^`\n]*`', '', stripped)
    links = [m.group(1) for m in re.finditer(r'\[[^\]]*\]\(([^)\s]+)\)', stripped)]
    links = [l for l in links if not l.startswith(('http://', 'https://', '#', 'mailto:'))]
    missing = [l for l in links
               if l.split('#')[0] and not (path.parent / l.split('#')[0]).exists()]
    fences = re.findall(r'^```', text, re.M)
    print(path, 'links=', len(links), 'missing=', missing,
          'fences=', len(fences), 'paired=', len(fences) % 2 == 0)
PY
.venv/bin/python -m pytest scripts/desktop/tests -q
build/lt-lead/debug/kiarabot-launcher status --json --data-dir "$PWD/data/desktop"
git status --short
```

结果（2026-11-08 实际执行）：

- `git diff --check` 通过；4 个改动文档本地 Markdown 链接共 **146 个、0 个缺失**（本文件 96 个；
  launcher 模块文档 32 个；README 15 个；control-api 3 个）；代码围栏本文件 20 个、全部成对；
- `.venv/bin/python -m pytest scripts/desktop/tests -q`：**148 passed, 4 skipped**（11.78s）；4 个
  skip 为需 docker/websockets 分支的用例（Lead W3 时点记录为 75 OK/6 skip，数字以最新工作区为准）；
- launcher 兼容读取：`installed=true`、`phase=complete`、11/11 步 succeeded、`backend=native`、
  `install_id=d1887ed4-f966-4e8c-8aeb-1ce5f67fa599`、退出码 0；
- `data/desktop/install-state.json`（schema 1、11 步全部 succeeded）与
  `data/desktop/config/endpoints.json`（本机实际端口 +2：网关 8445、Control 18445、PG 55434 等）
  已读取核对；`data/desktop/secrets/tls/ca.pem` 存在且 `CN=KiaraBot Desktop Instance CA`，
  `data/napcat-qq/webui-password` 为 0600；
- `git status --short` 显示只有 W2/W3 实现与本次文档改动，无 `data/desktop/`、`build/`、密钥或日志
  被跟踪；本任务未提交 commit。

未运行项及原因：

- W3-02 `e2e_real_stack.py --fresh` 与 W3 targeted CTest 未在文档收口时复跑：`--fresh` 会删除/重建
  `data/desktop`（Lead 验收的受控破坏性入口），本机验收实例保留给用户扫码；C++ 全量重建耗时，且
  Lead 已记录 targeted CTest 通过（§4.7/§7.3）。上述结果均标注“Lead 记录”，不冒充本文复跑；
- 真实 QQ 单账号/单会话已于 2026-11-09 由用户扫码完成入站→回复验证（§4.5/§7.3）；三平台/L2-09 矩阵仍未验证，不得据此宣称整体通过；
- p14 原生栈夹具未复跑：属既有基线（§1.3），本批验收以 `scripts/desktop` 自己的 E2E 为准。

### 10.2 初稿自检记录（写作时点快照，2026-11-08）

初稿曾执行：`git diff --check` 通过；本文件本地链接 93 个、0 缺失；代码围栏 20 个成对；
`git status --short` 仅含本文件与并行任务新增的 `scripts/desktop/`、`docs/plans/desktop-messaging-gaps.md`。
该记录对应 §1.3 写作时点，已被 §10.1 收口记录覆盖。

## 11. 参考与证据索引

- 设计：[跨平台启动器与可安装应用实施方案](cross-platform-launcher.md)、[任务拆分](cross-platform-launcher-tasks.md)、
  [launcher 模块文档](../modules/launcher.md)、[control-panel 模块文档](../modules/control-panel.md)、
  [infrastructure 模块文档](../modules/infrastructure.md)；
- 规范：[AGENTS.md](../../AGENTS.md)、[task-workflow §4–5](../spec/task-workflow.md)、
  [toolchain](../spec/toolchain.md)；
- 既有夹具/参考实现：[p14_native_single_host.py](../../tests/architecture/p14_native_single_host.py)、
  [bootstrap_delivery_e2e.py](../../tests/architecture/bootstrap_delivery_e2e.py)、
  [p07_adapter_e2e.py](../../tests/architecture/p07_adapter_e2e.py)、
  [p08_managed_host_e2e.py](../../tests/architecture/p08_managed_host_e2e.py)、
  [p12_host_real_chain_e2e.py](../../tests/architecture/p12_host_real_chain_e2e.py)、
  [identity_bootstrap_test.py](../../core/tests/platform/identity_bootstrap_test.py)、
  [scripts/local/start.py](../../scripts/local/start.py)、[scripts/local/napcat.py](../../scripts/local/napcat.py)、
  [scripts/deploy/target-initialize.sh](../../scripts/deploy/target-initialize.sh)、
  [scripts/deploy/target_host_credential.py](../../scripts/deploy/target_host_credential.py)；
- 契约：[api/openapi.yaml](../../api/openapi.yaml)、[api/asyncapi.yaml](../../api/asyncapi.yaml)、
  [proto/tests/contract_status.json](../../proto/tests/contract_status.json)；
- W1 代码：[launcher/core/src/paths.rs](../../launcher/core/src/paths.rs)、
  [launcher/core/src/state.rs](../../launcher/core/src/state.rs)、
  [launcher/backend/src/plan.rs](../../launcher/backend/src/plan.rs)、
  [launcher/cli/src/main.rs](../../launcher/cli/src/main.rs)；
- 本机资源（构建产物，不入库）：`build/full-locked/bin/`、`build/pg-16.4-install/bin/`、
  `build/openssl-3.5.0-install/bin/`、`build/full-locked/infrastructure/postgres/kiarabot-pg-initialize`、
  `build/lt-lead/debug/kiarabot-launcher`、`panel/dist/`。

## 4.8 真实 QQ 验证补记（2026-11-09）

- 用户在 NapCat WebUI 完成扫码登录：真实 QQ `self_id=3461773261`，昵称 `Mirai`，`qq_online=true`、
  `onebot_authenticated=true`。
- `provision.py provision --platform-account-id 3461773261` 经 Control API 创建真实 QQ 账号、插件安装/
  外部实例与固定 recipient 凭据交付（`BOOTSTRAP_DELIVERY_DELIVERED`），`chain.py up --source napcat`
  启动真实 adapter（readiness `READY`，platform/authorization/core 均 `HEALTHY`）与 external plugin。
- 用户从另一 QQ 账号/会话发送一条消息后：插件执行 reply，adapter 通过 OneBot 成功发出回复；
  证据：adapter outbox `acked`、action `1faa6e75-0ffd-555c-b2a3-b7fa668a735e` 为 terminal、
  `own_messages.message_id=270851872`（conversation 346679447）。
- 边界：仅本机 macOS arm64、单账号/单会话；换号、失效 Token、丢 ACK、断线重启与三平台验收仍未验证。
