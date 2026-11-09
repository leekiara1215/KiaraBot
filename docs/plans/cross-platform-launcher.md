# 跨平台启动器与可安装应用实施方案

> 状态：部分实施：W1 启动器核心 + W2/W3 macOS arm64 本机原生试用版（2026-11-08）+ L0 桌面壳/同源/信任 PoC（2026-11-09，`feat/cross-platform-launcher`）；不替代现有架构、模块文档或公共契约。L0-06 签名/公证、L1/L2-09/L3/L4/L5 等仍待完成；真实 QQ 单账号/单会话已于 2026-11-09 验证，三平台与 L2-09 矩阵未验证，设计目标仍非验收结论。
> 调研日期：2026-11-08；代码基点：`5366d094`。
> 方案分支：`docs/cross-platform-launcher-plan`；实施分支：`feat/cross-platform-launcher`。
> W1/W2/W3 任务与实施记录见 [cross-platform-launcher-tasks.md](cross-platform-launcher-tasks.md)（含 §14）；本机试用版方案与证据见 [desktop-trial-wave2.md](desktop-trial-wave2.md)；模块实现边界与数据目录/状态机/CLI 契约见 [launcher 模块文档](../modules/launcher.md)。真实 QQ 已由用户扫码完成单账号/单会话验证（2026-11-09）；§12“本次交付边界”记录的是提案提交当时的状态，落地与未实现清单以任务拆分文档和模块文档为准。

## 1. 推荐决策

最终产品采用 **Tauri 2 桌面启动器 + 当前 React Web 面板 + 本机独立服务 + 私有 PostgreSQL**。
安装包包含 KiaraBot 自有服务及可分发运行时，用户不用安装编译器、Git、Node、uv 或配置 Python。
保留六服务边界；“一个应用”指统一安装、配置、启停和维护，不要求合并为一个业务进程。

实施分两条连续的交付阶段：

1. **过渡版：桌面启动器 + Compose 后端。** 最快复用现有部署，先解决初始化、诊断、QQ 接入和
   一键启停。Windows/macOS 仍需要容器引擎及其虚拟化环境；不能把它宣传为免环境安装。
2. **正式桌面版：同一启动器 + Native 后端。** 内置本平台 C++ 服务、私有 PG、Python 运行时及
   静态面板，不依赖 Docker。先打通 macOS/Linux，再完成 Windows 平台层；最终三个平台都要
   通过原生安装验收，不能以 Windows 容器版代替 Windows 原生版完成。

NapCat 是独立的可选渠道组件。**首次运行中，在基础环境和控制面启动后，进入 QQ 接入向导；
登录确认后创建账号、绑定 Adapter、交付凭据，最后启用插件并做消息验收。** 开发排期也应在
初始化/控制面闭环后立即做 NapCat 集成，不要等全部安装包制作完毕才第一次联调真实 QQ。

首次安装允许一次系统授权、设置管理员密码、安装/选择 NapCat 和扫码/设备验证。
完成后正常使用是“双击应用 → 自动启动 → 打开管理界面”，不要求每次执行命令或重新扫码。
登录失效时仍需用户重新认证，不能承诺绕过 QQ 的设备验证。

## 2. 当前工程距离安装应用的差距

以下是当前文件中可确认的事实，未在本次重新运行整套服务或真实 QQ。

- [架构设计](../architecture.md) 已明确 Identity、Runtime、Scheduler、Model、Plugin Host、Control
  六进程，以及 PG 四个私有逻辑库。桌面化应包装这条目标轨道。
- [README](../../README.md) 的 `scripts/local/start.py` 是 reference 单机演示，依赖源码目录、
  本地构建和 venv；它不是目标栈安装入口。`scripts/local/napcat.py connect` 最终也进入该轨道。
- [目标 Compose](../../deploy/compose.target.yml) 可复用服务拆分，但
  `compose.infra.yml` 不创建业务角色/逻辑库，`target-initialize.sh` 只调用空库初始化器；
  TLS、密码、服务 JSON、bootstrap enrollment 仍需部署流程准备。仅执行 `up -d` 不构成首次安装。
- `deploy/docker/suite.Dockerfile` 固定 `x64-linux`，多个 Compose 服务固定 `linux/amd64`。
  Apple Silicon 仿真路径不等于原生 arm64 镜像发布。镜像里的 Host 也不能仅靠 C++ 可执行文件
  就运行 Python 插件，还需携带解释器、SDK、插件包与 launch profile。
- `core/src/runtime/platform/host_process.cpp` 使用 `posix_spawn`、进程组信号、`waitpid`；
  已有 macOS `libproc` 与 Linux `/proc` 分支，尚不是 Windows 实现。
- `service_process.cpp` 的探针 socket/信号使用 POSIX；`service_config.cpp` 的 Host 绝对路径
  判断要求 `/` 开头。密钥读取、PG 密码文件、sealed 委托和 Control bootstrap sink 存在
  `0600/geteuid/O_NOFOLLOW/openat/flock/fsync` 等文件语义，必须提供 Windows 等价实现。
- `adapters/nonebot/.../bridge.py` 校验 POSIX 权限位；Windows 不能只调用 `chmod(0600)`
  或简单跳过检查，应使用 DACL 校验。Python 环境、grpcio 等本机扩展也要逐平台打包。
- [面板文档](../modules/control-panel.md) 记录了手填 catalog/scope、部分只读页面、目标频道
  消费不完整等限制。现有 React/Vite 可以保留，但“一键接入”需要补齐产品流程。
- 当前 panel nginx 模板向浏览器提供 HTTP，而 Control 的 WS Origin 配置要求 HTTPS origin，
  且目标 Control 没有通用 CORS。这是桌面封装前必须解决的同源/TLS 闭环，不能直接加载
  `tauri://localhost` 页面后跨域访问现有 API。
- `tests/architecture/p14_native_single_host.py` 是可参考的原生目标栈验收夹具，使用临时 PG、
  证书及测试种子；其中测试 SQL/临时凭据/自动清理不能复制为正式安装器。
- [基础设施文档](../modules/infrastructure.md) 明确只支持空库初始化，尚无正式已有库升级路径。
  因而“应用自动更新并保留数据”需要独立建设，不能直接替换二进制后重建 schema。

实现状态判断同时参考源码、`proto/tests/contract_status.json` 的 target scope 和对应测试。
部分 OpenAPI 原始 `x-contract-status`/历史文档仍有旧描述；实施时逐项核对，不能仅凭一个标签
宣称接口完全可用或不存在。本次不修订这些基线。

## 3. 产品边界与技术选择

### 3.1 启动器负责什么

启动器属于新增的外层运维/桌面模块，建议目录 `launcher/`，职责是：

- 检测系统、架构、端口、磁盘、目录权限和已安装运行时；校验/获取版本匹配的资源。
- 创建安装实例、目录、证书、私有集群、配置及初始身份材料，持久记录安装阶段。
- 按依赖图启动/停止自有进程或容器；显示状态、日志摘要、修复入口、备份与升级进度。
- 打开业务面板；引导连接/安装 NapCat；只管理用户明确交由本应用托管的渠道实例。

运行管理和业务管理分开：启动器可调用明确的离线初始化工具；正常账号、权限、插件、模型、
任务等操作继续通过 Control API 到所属 owner，不直接写业务库。Plugin Host 继续独占受管
插件进程生命周期；启动器只管理 Host 服务，不能同时成为插件的第二个 supervisor。

### 3.2 为什么选择 Tauri

Tauri 可复用 Web 前端并嵌入平台 sidecar，可输出多种桌面安装格式；需要增加 Rust 构建工具链，
它只出现在开发/CI。Windows 使用 WebView2，macOS/Linux 使用各自 WebView，必须测试渲染和
WebSocket 差异。依据：[sidecar 文档](https://v2.tauri.app/develop/sidecar/)、
[WebView 说明](https://v2.tauri.app/reference/webview-versions/)、
[分发文档](https://v2.tauri.app/distribute/)。

Electron 是可行备选：如果首轮 Tauri 的本机 HTTPS 信任或跨 WebView 兼容验证未通过，可重新
评估它以获得统一 Chromium 环境；它也不能自动解决 C++、私有 PG、进程管理和 NapCat 安装。
只做 Python/Bash/PowerShell 启动脚本可保留为开发入口，但不足以承担安装、托盘、升级和恢复。

### 3.3 两种运行后端

启动器内部定义统一生命周期能力：检查、准备、初始化、启动、状态、停止、备份、升级。
分别实现 ComposeBackend 与 NativeBackend；它们共用安装阶段、诊断和 UI，不改变 Core 契约。

- ComposeBackend 明确选择并保存 Docker context、项目名、卷及资源 label。检查 Compose ≥2.24；
  使用发布镜像，不在用户机器上 `docker build`。没有引擎时提供安装向导和继续按钮。
- Windows/macOS 的容器路径可能涉及虚拟化、系统授权或重启；Linux 可连接既有 Docker Engine。
  Docker Desktop 的环境和订阅条件以[官方说明](https://docs.docker.com/desktop/setup/install/linux/)
  为准，不作为随 KiaraBot 无条件捆绑的组件。
- NativeBackend 使用安装包内的绝对资源路径，管理私有 PG 与六个服务；不依赖用户 PATH，
  不修改系统 Python/PG、不连接默认系统数据库、不把用户的 QQ 主进程认作自有服务。

过渡版保留为服务器/高级用户选项。正式桌面默认 NativeBackend；切换后端不得静默搬迁或重建
既有数据，导出/恢复要作为显式流程另验。

## 4. 安装包内容、目录与发布平台

### 4.1 发布范围

建议首个正式支持集合（产品目标，尚未验收）：

- Windows 11 x64：签名 NSIS `.exe`，后续按需求增加 MSI；Windows arm64 暂列后续。
- macOS 13+：arm64、x86_64 各一个签名/公证 `.app` + `.dmg`；先分架构包，避免首期
  universal 包中所有 Python/C++/PG 动态库都要同时合并。最低系统版本由完整依赖构建结果定案。
- Linux：先支持 Ubuntu 22.04/24.04 x86_64，提供 `.deb` + AppImage；随后增加 arm64
  和 Fedora/RPM。支持 Linux 不等于任意发行版、musl、任意桌面或所有 CPU 都已兼容。
- 无图形界面的 Linux 提供同一 supervisor 的 CLI 模式，启动业务 Web 入口；远程访问用
  HTTPS 反代/隧道，不能把本机匿名安装接口直接发布到公网。

Windows WebView2 的在线/离线部署由安装器明确处理；Linux 声明 WebKitGTK 运行依赖，AppImage
也须做干净机器测试。参见 [Tauri 前置条件](https://v2.tauri.app/start/prerequisites/)与
[Windows 安装器](https://v2.tauri.app/distribute/windows-installer/)。

### 4.2 随包资源

- 六个 C++ 服务 + `kiarabot-pg-initialize` + `kiarabot-identity-bootstrap`。
- 私有 PostgreSQL server、`initdb/pg_ctl/pg_dump/pg_restore`、必要共享库及受支持的证书工具。
- 可重定位 Python 运行时、锁定 Adapter/SDK 依赖和构建时生成的协议模块。
- 经过验收的内置插件包、固定 launch profile；用户插件单独管理，不混入系统解释器。
- `panel/dist`、本机网关、启动器、版本清单、完整许可证/SBOM。

Python 在 CI 以锁构建离线依赖目录/可重定位环境，不直接复制开发者 `.venv`。
构建阶段运行 protoc 和 npm；用户机器不执行生成、`npm install`、`uv sync` 或 CMake。
PG 客户端库不等于 PG server，不能遗漏后者。优先沿用仓库锁验证功能；正式发布前统一做安全
版本审查与必要升级，并重新验证 schema descriptor、驱动和依赖，不能把 PG16.4 等开发基点
自动视作长期生产版本。

私有集群生命周期优先使用 PG 官方工具，命令语义参照
[PostgreSQL 16 pg_ctl](https://www.postgresql.org/docs/16/app-pg-ctl.html)。

提供两种交付：完整离线包（不含 NapCat/QQ）和签名在线引导包。下载先进入 staging，验证签名、
大小、SHA-256、OS/arch/版本再解包；包内文件禁止越界、符号链接逃逸和覆盖数据目录。
在线包必须支持中断续传、失败清理及磁盘不足诊断；离线安装成功不代表无需网络登录 QQ。

### 4.3 安装资源与用户数据隔离

应用资源只读、按版本存放；用户数据独立，升级和普通卸载默认保留。

- Windows：`%LOCALAPPDATA%/KiaraBot/`。
- macOS：`~/Library/Application Support/KiaraBot/`，日志可放 `~/Library/Logs/KiaraBot/`。
- Linux：配置遵循 XDG_CONFIG_HOME，数据遵循 XDG_DATA_HOME，日志/安装阶段遵循 XDG_STATE_HOME。

逻辑目录包含 `config/`、`tls/`、`secrets/`、`postgres/`、`host/`、`adapters/<id>/`、
`packages/`、`backups/`、`logs/`、`install-state.json`、`release-state.json`。
安装状态只保存阶段、资源 ID、版本和文件引用，不保存口令/token。密钥和密码使用 OS 安全存储
或严格私有文件，运行服务只取得自己需要的材料。CA 私钥与业务进程凭据分离。

对目录加实例锁：同一数据目录只允许一个 supervisor，二次双击激活现有窗口。
锁定/认领要核对实例 UUID、进程启动标识、资源所有权；不能按进程名或端口杀进程。

## 5. 首次安装与日常启动流程

```mermaid
flowchart TD
  A[打开启动器] --> B[检查系统与发布资源]
  B --> C{已有安装是否完整}
  C -->|首次| D[设置管理员与数据位置]
  D --> E[生成证书/私有集群/角色/四库 schema]
  E --> F[离线 Identity bootstrap 与初始精确授权]
  C -->|已有| G[验证版本/schema/证书与目录]
  F --> H[启动 Identity 与 Runtime/Scheduler/Model]
  G --> H
  H --> I[启动 Control 和 Web 面板]
  I --> J{选择接入 QQ}
  J -->|稍后| K[进入管理面板]
  J -->|接入| L[选择或引导安装 NapCat / 完成 QQ 登录]
  L --> M[创建账号/授权/固定 recipient/绑定及凭据交付]
  M --> N[启动 Adapter 并验证平台与 Bridge]
  N --> O[配置并启用 Host/插件 / 指定会话试运行]
```

### 5.1 显式安装任务

首次向导中的“创建本机实例”触发独立安装任务，**不把初始化塞进 daemon 的每次启动**：

1. 固定安装 ID、目录、端口和后端，持久写 PREPARING；校验本次资源包。
2. 生成随机独立密码、Model 根密钥、委托签名密钥、服务 CA/证书和 PG TLS 材料。
3. 创建且仅创建本实例拥有的 PG cluster；启用 SCRAM、TLS、主机名校验和所需 channel binding。
   创建四个逻辑库及独立 migration/runtime role；运行账户不授予 DDL/superuser/cross-db 权限。
4. 对每库调用既有 `kiarabot-pg-initialize --initialize-empty ...`，逐库校验 manifest。
   四库不是一笔事务，必须分别记录结果；不能因第四库失败而清空前三库。
5. 调用既有离线 Identity bootstrap 安装首个管理员与平台 peer，配置 catalog、服务调用所需
   精确 assignment、Host 身份/证书及 initial enrollment。不能依靠 `admin` 名称隐式拥有所有权限。
6. 原子发布服务配置、证书引用与安装完成标记；启动基础平台，显示可登录管理面板。

“首次授权”与“后续新资源授权”都要有完整正规路径：先验 catalog 创建权限，再经 Control
创建账号/安装/实例，取得服务端 ID 后为管理员、Control、Host/插件建立所需精确资源授权。
`/assignments` 已有契约，但必须先验证对应 Control 转发/Identity 权限链是否完整；若缺失，作为
正式接口实现任务补齐。不能把测试夹具的 `INSERT accounts/assignments` 当成生产捷径。

### 5.2 幂等与失败恢复

安装任务持久保存每步 intent/结果，重开先查询真实 schema、原始 CLI 结果和资源所有权。
空库初始化器对重复执行会拒绝，因此“再次点安装”不能盲重跑所有命令；匹配且已完成的库可继续，
未知/半初始化/提交 UNKNOWN 则阻塞并给出诊断和恢复路径。修复默认保留数据库、密钥及日志。
普通启动只校验，不自动改 schema、不重置管理员、不轮换安装 ID。

### 5.3 服务启动/停止和故障语义

- 顺序：私有 PG → Identity → Runtime → Scheduler/Model → Control/本机网关 → 可用管理面板。
  Host 在包/profile/凭据就绪后启动，Adapter 在 QQ 和绑定材料就绪后启动。避免为等待外部 QQ
  登录而阻塞整个安装完成；Compose 需要分阶段启动，不能一开始就强制解析必填 Adapter ID。
- 探测真实 readiness，而非固定 sleep。区分“环境已就绪”“控制面可用”“QQ 在线”“Adapter
  已授权”“插件可执行”。Model/Scheduler 故障照既有 API 语义显示降级，Identity 无法验证则关闭
  业务授权；启动器本地故障码不改写 Core 稳定错误码。
- 建议本机启动等待预算 120s（不包含下载/系统授权/QQ 登录）；显示当前步骤和可重试原因。
  持续崩溃最多 3 次/5 分钟后停止自动重启。配置/权限/schema 错误不自动重试；传输故障退避。
- 停机先关闭新业务准入、停止新插件调用/定时派发，按 Host 维护流程排空插件，再停 Adapter，
  保留 outbox/action journal，之后停止依赖方、Runtime、Identity，最后正常关闭 PG。
  Control 在排空期间保持可用，最后才关闭 UI/API 连接。
- Host 每执行 grace ≤10s 的现有约束保留；整栈另设有界等待。无法证明结束的执行保留 UNKNOWN，
  不能因启动器关闭窗口就标记已停止，不能盲重发 QQ Action/模型调用。
- 关闭窗口默认收至托盘，菜单“退出并停止”执行完整停机；首次说明并可改设置。登录自启作为
  用户设置；首期无需系统级常驻服务。重启机器/崩溃后按 journal 和归属恢复，不重复拉起插件。

## 6. Web 界面、同源与 TLS

保留当前业务页面。新增小型启动器本地界面显示环境检查/修复；业务视图加载同源的本机站点：

```text
Tauri 业务窗口或浏览器
  → https://localhost:<固定安装端口>
      /             → panel/dist
      /api/*        → 既有 Control HTTPS（验证内部 CA/SAN）
      /ws/*         → 既有 Control WSS（保留浏览器 Origin）
```

本机网关属于启动器外层，只托管静态文件和代理，不缓存权限、不写业务数据。
Compose 版为 nginx 增加浏览器侧 TLS；Native 版可复用固定版本网关资源或启动器内置代理，
首轮技术验证决定实现，公开 URL/认证语义保持一致。构建面板必须显式 `VITE_API_MODE=live`。

首选可落地的信任方案是安装实例专用的本地 HTTPS 证书与一次性的本机信任配置：只信任本实例
的本地用途材料，网关叶证书覆盖 localhost/127.0.0.1；用户同意后按目标系统/实际 WebView
导入需要的信任，记录归属并提供卸载清理。macOS/Windows 可能出现系统授权提示，Linux 不同
WebView/浏览器信任库要逐一验证；这一步必须在最早的桌面 PoC 通过。

如果不希望修改系统信任，应另做限定到本实例证书的 WebView 信任适配 PoC；不能假定 Tauri
开箱即有统一证书 pinning。该路径通过前，不承诺“任意浏览器无证书提示”，也不使用全局忽略
证书错误、`verify_none` 或关闭 WSS 校验作为交付办法。

- 在 Control 中登记精确 `https://localhost:<port>` Origin，保持 bearer/WS 首帧认证和在线授权。
  动态端口先完成配置再启动 Control；冲突只改自有监听，不终止其他应用。
- setup 页通过受限 native IPC 管理安装；远程业务页和 NapCat WebUI 不获得启动器 shell、
  任意文件访问或任意进程执行能力。浏览器模式的安装操作需独立本机会话与 Origin/CSRF 防护，
  默认不暴露通用安装 HTTP API。
- 密码/token 不放 URL、localStorage、日志或诊断包。保持现有面板内存会话；首期不做自动登录。
- 目标流不可用时用既有 REST 权威快照恢复；不要用仍未接线的 `/ws/control` 作为一键可用证明。

## 7. NapCat 放在哪一步、如何接入

### 7.1 架构位置

```mermaid
flowchart LR
  Q[QQ / NapCat 独立组件] <-->|OneBot V11 正向 WS| A[NoneBot Adapter]
  A <-->|AdapterBridge TLS / Fence / proof| R[Runtime]
  R <-->|PluginBridge| P[SDK 插件]
  H[Plugin Host] -->|管理插件进程| P
  UI[Web 业务面板] --> C[Control API]
  C --> R
  L[启动器] -.环境与启停.-> Q
  L -.启停.-> A
```

正向 WS 是 **NapCat 开 WS server，Adapter 作为客户端主动连接**；事件与 Action 都走该连接。
保留当前 OneBot V11 正向方式，不为桌面化改成反向 WS。NapCat 不进入 Core、SDK 或 Host
插件进程；面板不直接调用 OneBot 执行业务动作。

### 7.2 两种接入模式

**连接已有实例（首期必做）**：用户提供地址/Token，启动器经受限渠道检查进行带认证的
`get_login_info/get_status` 只读诊断；已有 NapCat 的安装、版本和进程仍归用户，退出 KiaraBot
不停止它。远程实例使用受保护隧道或 `wss`，不直接把带 Token 的明文 WS 暴露公网。

**引导安装并选择托管（随后完成）**：跳转官方组件安装入口，由用户完成第三方安装及必要授权；
启动器检测并登记所选组件位置/版本/摘要，只对用户明确交由本实例启动的资源做启停。
QQ 账号密码和登录验证交给 QQ/NapCat，不由 KiaraBot 保存或代填。

当前仓库第三方声明要求 NapCat 不进入 KiaraBot 源码、安装包或默认镜像，故默认方案采用独立安装。
上游当前许可证包含用途和分发限制；自动下载、捆绑、修改或商业分发需按所选版本及授权条件
另行确认，不能认为“改成首次下载”便天然解决分发问题。依据：
[仓库第三方声明](../../THIRD_PARTY_NOTICES.md)、
[上游许可证](https://github.com/NapNeko/NapCatQQ/blob/main/LICENSE)。

### 7.3 平台策略

- Windows：对接官方 Shell/Windows 安装方式；检测明确安装路径，避免修改用户现有 QQ 设置。
- macOS：官方文档当前有 macOS 12+、Intel/Apple Silicon 安装路径；安装涉及 QQ 入口授权修改。
  KiaraBot 应引导用户显式完成，不能静默改 `/Applications/QQ.app`。独立验收每个架构及 QQ 版本。
- Linux：优先引导独立 Shell 安装，服务器可选用户独立部署的容器；按所选方式处理 QQ/显示依赖。
- 容器 NapCat 可用作可选兼容路径，正式免 Docker 模式应验证原生 NapCat 或连接已有实例。

上述平台信息来自 [NapCat 官方安装说明](https://napneko.github.io/guide/boot/Shell)，属于上游能力，
不表示本仓库已经通过三个平台的真实 QQ 测试。发布清单固定 QQ/NapCat/OneBot 能力组合，
不以 `latest` 自动覆盖所有用户的已工作实例。

### 7.4 QQ 接入向导的准确顺序

1. 基础平台及 Control 就绪，用户以初始管理员登录；可以选择“稍后接入 QQ”。
2. 选择已有 NapCat 或引导安装，配置独立 WebUI 密码与 OneBot Token，打开独立无 native 权限
   的 WebUI/系统浏览器完成扫码/设备验证。WebUI 可访问不等于 QQ 在线。
3. 通过带认证 OneBot 查询取得真实 QQ self_id，并核对用户选择的账号。
4. 经 Control 创建平台为 qq 的 Account，拿到内部 UUID；按正规权限管理链建立该账号所需
   精确授权。平台 QQ 数字 ID、Account UUID、Adapter instance UUID 分别保存，不能混用。
5. 安装 supervisor 预先生成 Adapter UUID，建立固定 `bootstrap_recipient_id` 登记，绑定刚取得
   的 Account UUID、固定 recipient 目录和运行身份。当前 registry 是离线材料，先原子更新并
   受控重启 Control 后验证，再执行绑定；首期接受短暂重登录，不假设它支持热更新。
6. 调用既有 `PUT /api/v1/adapter-bindings/{accountId}`，携带 `expected_version`、幂等键与
   `bootstrap_recipient_id`。Runtime 负责签发，Control 的受控 sink 写入固定私有文件并回报
   delivery；UI 只看交付状态。不要省略 recipient 后试图从 REST 获取明文 bootstrap。
7. 本地 supervisor 根据受控 registry 确定的路径启动 Adapter，不让网页请求指定凭据文件路径。
   delivery 的 PENDING/UNKNOWN 查询原身份恢复；明文确实丢失时走授权 reissue，不新建账号补救。
8. 注入既有配置：`BRIDGE_ENDPOINT/CA_FILE/SERVER_NAME`、
   `BRIDGE_BOOTSTRAP_CREDENTIAL_FILE`、`ADAPTER_INSTANCE_ID`、`ACCOUNT_ID`、
   `ONEBOT_SELF_ID`、`ONEBOT_WS_URL/ACCESS_TOKEN`、`OUTBOX_PATH`。Token 优先新增文件装载
   支持或复用容器 entrypoint，不传 argv、不混同 WebUI 密码/Bridge bootstrap。
9. 等待平台在线 + Bridge 注册/授权有效，查看 Adapter readiness；配置插件安装/实例、精确
   授权、白名单及 ActionPolicy 后才启用收发。用户指定测试会话并主动点击试运行，验证事件入站
   和一次回复；连接诊断本身不自动向好友或群发送消息。

**不能忽略容器网络**：Adapter 容器中的 `127.0.0.1` 是自身，不能用默认地址连接宿主 NapCat。
同网络容器可用 `ws://napcat:3001`；宿主实例需逐平台验证 host gateway 和回环绑定可达性，
必要时用限定网络的转发通道。不得为了连通把 OneBot/WebUI 无限制发布到公网。
Native Adapter 与 Native NapCat 同机则优先回环地址。容器健康探针可在容器内执行；当前 Adapter
只绑定自身 loopback，不能假定发布健康端口后从宿主就一定可达。

### 7.5 断线和版本更新

NapCat 未登录只影响 QQ 渠道，面板仍可配置、备份和查看诊断。分别显示 NapCat 进程、WebUI、
QQ 在线、OneBot 认证、Bridge 授权；避免一个“运行中”掩盖配置错误。
QQ 断线和进程重启保留 Adapter outbox/action journal；已发出但结果未知的 Action 保持 UNKNOWN。
NapCat 更新独立于 KiaraBot 更新，先做兼容验证；已有外部实例只提示不强制升级。

## 8. 后续需要修改的具体位置

本节是未来任务边界，列出的目录本次都不修改；新文件名是建议命名，不代表已经存在。

### A. 启动器与安装编排

- 建议新增 `launcher/`：Tauri 壳、安装状态机、supervisor、Compose/Native 后端、本机网关、
  受限 IPC、托盘/单实例、诊断。运行时本地接口优先 CLI/native IPC，不新增 Core RPC。
- 建议新增 `deploy/desktop/`：发布资源描述、安装模板、平台资源布局；新增
  `tests/launcher/`：真实安装/恢复/故障验收，不复用临时夹具清库行为。
- 复用 `scripts/deploy/target_host_credential.py` 的文件边界要求、既有离线 CLI 和备份语义；
  `scripts/local/start.py/napcat.py` 保持开发用途，不作为产品内部调用链。

### B. C++ 平台层（Windows 原生的主要工程量）

- `core/include/kiarabot/core/runtime/platform/host_process.hpp`、
  `core/src/runtime/platform/host_process.cpp`、`core/app/host_composition.cpp`：保留 ProcessSupervisor
  语义，按平台选择 POSIX/Windows 外层实现。Windows 使用 CreateProcessW、受控句柄和 Job
  Object，记录 PID+创建时间，验证退出事实；明确父进程崩溃时插件关闭/认领策略，不伪造 Exited。
- `core/src/runtime/platform/service_process.cpp`：拆分探针/socket、停止通知与信号适配；
  Windows 有受保护的本机停止通道或等价事件，不能把强杀等同优雅 drain。
- `service_config.cpp`、`sealed_instance_delegation_source.cpp`、
  `core/app/identity_bootstrap_main.cpp`、
  `infrastructure/postgres/migrate/initialize_main.cpp`、
  `infrastructure/postgres/src/database.cpp`、`infrastructure/identity_crypto/src/key_files.cpp`：
  提取外层安全文件/路径能力，处理 Windows UTF-16、盘符、空格、长路径、DACL、reparse point、
  句柄独占、原子替换和持久化，不只是替换 `unistd.h`。
- `control/api/src/target/secret_file_delivery.cpp`、`owner_gateway/bootstrap.cpp`：
  Windows 实现固定 recipient、同 owner、抗链接替换、原子交付和恢复证据；维持既有不泄密语义。
- 只调整运行时/基础设施适配及组合根，不让 Win32、Rust、NapCat 或数据库类型进入纯业务内层。

### C. 构建与资源打包

- `CMakePresets.json`、根 `CMakeLists.txt`、`cmake/`：新增 release/platform 预设、Ninja/MSVC
  配置、平台源选择、生产组件 `install()` 和运行库收集；保留 reference 构建但不放入产品包。
- `dependencies/architecture/`：补齐 Windows/macOS Intel/Linux arm64 运行时归档锁及来源，
  明确 PG server/OpenSSL CLI/Python native extensions/时区和 CA 资源；不添加开发机绝对路径。
- `deploy/docker/{suite,adapter,panel}.Dockerfile` 与 `compose.*.yml`：过渡版固定镜像 digest、
  去除不必要 amd64 硬编码并测试 arm64；为 Host 加 Python/SDK 资源；补浏览器侧 HTTPS、
  init 阶段以及按需启动 Adapter。Windows bind mount 的 0600/UID 不等价问题应通过受控
  Linux volume 初始化材料解决，不能降低服务检查。
- `.github/workflows/`：新增 desktop 构建/安装验收流程；各 OS/arch 原生 runner 分别构建，
  动态库扫描及签名先于整包签名，产物带 release manifest/SBOM/来源和测试证据。

安装包签名流程参照 Tauri 的 [macOS 签名/公证](https://v2.tauri.app/distribute/sign/macos/)
和 [Windows 签名](https://v2.tauri.app/distribute/sign/windows/)说明，签名身份由发布者提供。

### D. Python Adapter 与 Web 面板

- `adapters/nonebot/.../bridge.py`：加入 Windows 安全文件实现；`__main__.py` 增加适用于原生
  安装的 Token 文件装载/停止适配；保持 TLS、Fence、outbox、UNKNOWN 和平台 ID 校验。
- `adapters/nonebot/pyproject.toml`、`uv.lock`、`sdk/python/`：验证逐平台 Python wheel 和
  受管插件路径/停止能力；仅为运行分发所需调整，不借此改 SDK 业务接口。
- `panel/src/App.tsx`、`main.tsx`、`src/views/p12-live.tsx`、`src/api/`、`src/stream/`：
  补账号创建/绑定、recipient 交付状态、精确授权/目录选择、插件启用和真实健康诊断流程；
  移除安装用户手填 scope JSON 的需要。优先消费安装生成的非秘密选择信息与既有 API，
  若确需新增发现接口，再按 OpenAPI/权限边界单独设计。
- `control/api/`：补向导必需但尚未接线的 owner 管理接口；只做类型化代理。
  如增加公开配置/接口或平台行为，先改契约/模块说明再实现，不能临时增加匿名管理员入口。

## 9. 证书、更新、备份与卸载

### 9.1 证书续期是长期可用的前置项

现有架构工作负载证书有效 24h、12h 触发续期。启动器必须拥有受控的签发/轮换流程，并在睡眠、
离线数天后启动时先检查。不能通过签十年叶证书、改系统时间或跳过证书时间校验解决。
CA 私钥不交给业务服务；签发限定本实例和批准 SAN，根材料按 OS 私有权限/安全存储保护。

轮换不只是换 PEM：Identity 平台 peer、Runtime/Host/Control 的证书指纹 allowlist、PG TLS 与
各服务内存通道都要协调。规划保留旧材料的短过渡、更新正规身份登记和白名单、依赖顺序重启、
新身份验收、旧身份移除；若当前配置/登记不支持安全热轮换，首期用计划内短停机和离线受控
工具，补齐工具契约后实施，不能直接 SQL 改凭据。轮换不能撤销用户主动禁用的身份。
本机网关证书与内部服务证书用途分离；CA 轮换独立于日常叶证书续签。

### 9.2 更新与回滚

- release manifest 同时记录应用/六服务/协议 descriptor/schema/Python/插件/渠道兼容范围，
  supervisor 拒绝混装版本；更新包签名校验和 OS 签名都必须覆盖。
- 首个版本可只交付“检查更新 + 下载 + 引导安装”，不必同时做无感自动更新。
- schema 不变：下载 staging → 校验 → 排空 → 协调备份 → 切换版本 → 健康检查；不兼容即停止。
- schema 改变：先建设显式、版本化迁移 CLI 和升级测试，再允许该升级。当前只有空库初始化，
  不能把“清空重装”作为升级；尚无迁移的版本只能拒绝并说明原因。
- schema 已升级时不能仅退旧二进制。要么有经过验收的回退迁移，要么停止全部写入/副作用并
  恢复完整协调备份。恢复可能丢失备份后的业务事实，必须明确提示恢复点和重新核验步骤。
- 备份覆盖四库、Host/Adapter journals、配置及解密所需密钥；有敏感材料的备份加密保存。
  不对运行中的 PG 目录随意复制；使用匹配 PG 工具和协调停机/快照流程。

### 9.3 卸载和诊断

普通卸载移除应用和自己创建的启动项、信任材料/资源；默认保留业务数据并说明位置。
“彻底删除数据”作为独立显式操作，核对实例 marker；不删除外部 NapCat/QQ、系统 PG、
其他 Docker 卷/context 或其他应用证书。诊断包只含版本、脱敏阶段和错误，不含 Token、
CA 私钥、Model root key、Provider secret、bootstrap、QQ 登录材料和消息正文。

## 10. 实施顺序与可验收任务

每项实现开始前再冻结允许文件、版本及构建命令；以下任务顺序即可用作后续开发拆分。

### L0：产品 PoC 与兼容基线

- 范围：新 `launcher/`、`deploy/desktop/`、`tests/launcher/`，只做隔离样机。
- 输入：基点六服务产物、Web 面板、当前依赖锁；输出：三平台启动器空机安装样机、TLS/WS
  信任方案和平台清单。错误要区分 WebView/证书/权限/缺产物，不显示“已连接”占位结果。
- 验收：Tauri 同源页面登录、REST 和 WSS 真链路成功；Windows 平台源/安全文件差距清单确认；
  macOS 代码签名与 Python/PG 资源装载样机通过。失败则先调整壳/信任方案，不推进大规模 UI。

### L1：可恢复初始化与三平台容器启动器

- 范围：launcher 安装状态机/Compose 后端、deploy 模板与离线工具；不改业务规则。
- 输入：目录、管理员设置、版本清单、引擎 context；输出：证书/四库/初始授权、可登录平台。
  错误按库/阶段展示，UNKNOWN 阻塞查询恢复，不能以重新初始化补救。
- 验收：干净目录首次安装、逐步断电恢复、二次双击、目录含中文/空格、端口占用、权限拒绝、
  无引擎/引擎停机、镜像下载失败和 UID/volume 权限均有可操作诊断；已有数据不变。

### L2：NapCat 与开箱业务流程

- 范围：launcher 渠道向导、panel、Adapter，必要 Control/API 接线；不改 Core 平台对象边界。
- 输入：已有/独立安装 NapCat、真实 QQ self_id、用户指定测试会话；输出：账号/授权、固定
  recipient、已交付凭据、就绪 Adapter、插件闭环。交付状态与消息执行结果分别展示。
- 验收：先 fake OneBot 全自动，再三平台真实 QQ 验证；支持跳过 QQ、换号、失效 Token、
  sink report/ACK 丢失、Adapter/NapCat 断线重启；不泄露秘密、不重复执行未知 Action。
  真实 QQ 测试需专用测试账号/会话，CI 不默认发送外部消息。

### L3：macOS/Linux 原生后端

- 范围：CMake install、运行资源锁、NativeBackend、PG/Python/网关打包及对应平台层。
- 输入：可校验本平台资源；输出：不依赖 Docker/开发环境的可运行安装包。
- 验收：卸载/隐藏开发机 PATH 后仍可完整安装、重启、QQ 接入和插件回复；睡眠恢复及超过
  24h 后启动可恢复证书；验证 arm64/x86_64 动态库与 macOS 所有嵌套可执行文件签名。

### L4：Windows 原生闭环

- 范围：§8 B 中的外层平台实现、Python 文件安全/停止、MSVC 构建与 Windows 安装包。
- 输入：明确 Windows 平台契约；输出：语义等价的六服务 + PG + Adapter/插件。
- 验收：CreateProcess/Job 生命周期、PID 复用、崩溃恢复、不确定停止、DACL/reparse point、
  原子秘密交付、正常退出和升级时文件占用；无 WSL/Docker 的干净 Windows 11 运行全链路。
  不能以条件编译跳过授权、fence 或 UNKNOWN 测试来完成此任务。

### L5：正式发布和维护

- 范围：release CI、签名、公证、SBOM、备份/恢复/升级 CLI 与发布文档。
- 输入：前述版本验收证据；输出：可验证安装包、支持矩阵和故障恢复说明。
- 验收：签名包在线/离线安装，证书轮换，保数据卸载重装，升级中断恢复和协调备份恢复；
  至少一台无开发环境干净机器/VM 验证每个受支持 OS/arch，记录准确 OS/QQ/NapCat 版本。

工期仅作初步排期区间，非已验证承诺：L0 3–5、L1 8–12、L2 5–10、L3 10–18、
L4 12–22、L5 5–10 人日，总计约 43–77 人日。前提是复用现有六服务、不扩建插件市场/HA，
且已具备测试设备、签名身份和测试账号；迁移建设、上游兼容故障和授权等待会扩大范围。
建议先完成 L0–L2 作为可试用版本，再以 L3–L5 达到三平台原生安装目标。

## 11. 构建、测试与最终验收

以下是**后续实施验证入口**，不是本次已经运行的检查：

```bash
# 当前目标栈基线（固定环境准备见 toolchain.md）
cmake --preset full-locked -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
cmake --build --preset full-locked --parallel 4
ctest --preset full-locked --no-tests=error --output-on-failure
python3 scripts/quality/check-dependency-lock.py
python3 scripts/quality/check-architecture.py --inner
python3 scripts/quality/check-architecture.py --links build/full-locked/architecture-targets.json
python3 scripts/quality/check-architecture.py --database build/full-locked/compile_commands.json

# Python / Web 回归（先按锁准备各项目环境）
adapters/nonebot/.venv/bin/python -m pytest -q adapters/nonebot/tests
sdk/python/.venv/bin/python -m pytest -q sdk/python/tests
npm ci --prefix panel
npm --prefix panel run check:contracts
npm --prefix panel run lint
npm --prefix panel test -- --run
npm --prefix panel run build

# 发生公开契约变更时再运行对应生成、兼容及 lint
./proto/tests/check_contracts.sh
./scripts/quality/check-openapi.sh
./scripts/quality/check-asyncapi.sh
```

新增 release/platform 预设与 launcher 测试入口在 L0 明确定义并同步工具链文档，本文不把尚不存在
的命令写成可直接执行。平台特有测试可选择对应实现，但共享语义测试不能整组跳过。
可参考 `p14_native_single_host`、`p12_bootstrap_delivery_e2e`、`p07_adapter_e2e`、
`p08_managed_host_e2e`、`p12_host_real_chain_e2e`；测试名以当前 CTest 注册为准。

发布验收必须同时满足：

- 无 Git/CMake/Node/uv/系统 Python/系统 PG 的机器可安装；原生版也无 Docker/WSL 要求。
- 一次向导后正常双击即用，QQ 未登录可进入面板；环境未就绪有具体步骤和修复信息。
- 真正采用目标六服务、TLS/身份/权限、私有四库和 SDK 插件；不落入 reference 栈。
- 进程、账号、凭据、QQ self_id 三类身份正确；UNKNOWN/丢 ACK/断线不变成重复外部调用。
- 应用版本切换、证书到期、磁盘不足、强制终止、停电恢复、卸载重装不悄悄清库/降级鉴权。
- 用户看到的“可用”来自实际 readiness 与指定会话消息闭环，不来自静态页面、容器 running
  或 WebUI HTTP 200。启动耗时/内存/包大小需要实测后再设置公开承诺。

## 12. 文档影响与本次交付边界

本次实际新增：`docs/plans/cross-platform-launcher.md`；其余文件不变。

本次无需修改的文档：`README.md`、`docs/architecture.md`、`docs/modules/*.md`、
`docs/spec/*`、`api/*`、`proto/*`、`THIRD_PARTY_NOTICES.md`。原因是只提出待实施方案，
尚未改变任何对外行为、依赖或组件分发方式；不应把计划提前写成已支持的平台和可用命令。

实施时必须同步：

- 新启动器模块说明、README 安装/使用/数据目录和系统要求。
- 架构中的外层运维责任/桌面拓扑；基础设施的初始化、证书轮换、升级与备份行为。
- Host/Adapter/Control/Panel 直接受影响的模块文档。
- toolchain/ci-gates 的 Rust/构建矩阵/安装测试/签名与实际门禁；第三方声明与 SBOM。
- 如改变公共接口或状态，先更新 `proto/` 或 OpenAPI/AsyncAPI 唯一来源、实现状态与兼容检查，
  再更新模块说明、实现和测试。启动器本机安装状态不伪装成新的业务 API 状态。

本次实际文档检查：`git diff HEAD --check` 通过；内联 Python 标准库检查确认 6 个本地 Markdown
链接、14 个关键源码路径存在，12 个主章节与 4 个代码围栏完整；变更清单确认仅含本文。
不运行 C++/Python/前端构建、真实 QQ 或安装包测试，因为
没有对应实现变更；本文描述的支持范围与工期都是设计目标，不是平台验收结论。

调研使用 codebase-memory 做结构定位；索引存在旧路径/排除目录，已对引用的运行时、部署、
面板和 Adapter 关键点直接读取当前源码核验。本文没有以索引缺失推导某能力不存在。
