# KiaraBot 平台支持矩阵与 WebView/依赖差距清单（L0-05）

> **文档定位**：本文件是 L0-05（三平台平台矩阵、WebView/依赖差距清单与支持级别冻结）的冻结记录，
> 回答“首期支持哪些 OS × 架构、用什么 WebView/运行时、对应哪个启动后端、还差什么、每条差距归属
> 哪个任务”。它是 [`launcher/core/src/platform.rs`](../../launcher/core/src/platform.rs) 与
> [实施方案](../../docs/plans/cross-platform-launcher.md) §4.1 的**说明性矩阵**，不新增平台能力、
> 不替代任务拆分，也不构成任何安装包/桌面/三平台验收结论。
>
> **冻结/回填信息**：冻结日期 **2026-11-09**（W4，`feat/cross-platform-launcher`，代码基点
> `c522d7a7`）；L0 收尾回填 **2026-11-09**（W4-05：L0-04 壳自检、L0-03 信任工具、L0-06 签名/资源
> 样机结论）。负责：W4-03（L0-05 文档任务）与 W4-05（回填）。支持级别（Supported/Planned）未变；
> macOS WKWebView 结论已按真实自检回填（§5），Windows/Linux 仍未验证。
>
> **唯一矩阵来源**：[`launcher/core/src/platform.rs`](../../launcher/core/src/platform.rs) 的
> `Platform::support_level`。本文表 1 必须与该函数逐项一致（§3 给出一致性核对）；
> 本文不改变 `launcher/core`、`scripts/desktop`、Tauri 工程或任何业务代码。
>
> **设计/任务依据**：[实施方案](../../docs/plans/cross-platform-launcher.md) §3.2（Tauri 选型与
> Electron 备选）、§3.3（两种后端）、§4.1（发布范围）、§6（WebView/TLS 信任）、§10（L0/L3/L4）；
> [任务拆分](../../docs/plans/cross-platform-launcher-tasks.md) L0-05/L3-*/L4-*/L5-*；
> W2/W3 本机试用事实见 [桌面原生试用版方案](../../docs/plans/desktop-trial-wave2.md) 与任务拆分 §14。

## 1. 口径与状态词

### 1.1 支持级别（与 `platform.rs` 定义一致）

| 级别 | 定义（`platform.rs` / [launcher 模块文档 §4](../../docs/modules/launcher.md)） | 不表示 |
| --- | --- | --- |
| `Supported` | 启动器核心与当前 wave 的**目标范围**覆盖该 OS × 架构；代码路径/数据目录规则在该目标范围内 | 不表示已有安装包、已通过真实桌面验收、WebView/签名/依赖已就绪 |
| `Planned` | 产品矩阵已批准，但平台层/原生打包**未实现或未验证** | 不得描述为可用、可安装或已支持 |
| `Unsupported` | 不在当前产品矩阵内 | 不得把相邻目标（如“Linux x86_64 Supported”）外推到发行版/ABI/版本 |

> `platform.rs` 的 `Unsupported` 枚举是为“矩阵外目标”预留的；当前 `support_level` 对全部
> `(Os, Arch)` 组合只返回 `Supported` 或 `Planned`。**发行版、桌面环境、libc/ABI、OS 版本、WebView
> 版本不在 `platform.rs` 建模范围内**，由本文件与发布范围（设计 §4.1）额外约束，不得据 `Supported`
> 推断“任意发行版/任意机器都受支持”。

### 1.2 验证状态词（本文所有“证据/验证入口”必须带标记）

| 标记 | 含义 |
| --- | --- |
| 已验证 | 本机/本仓库真实运行过，有命令、退出码或测试记录（注明证据位置） |
| 待验证 | 实现可能已存在，但没有端到端/目标平台证据；不得当作通过 |
| 待实现 | 任务尚未交付对应脚本/命令/产物；不得写成可执行入口 |
| 外部阻塞 | 需要外部条件（runner、签名身份、干净机器/VM、真实 QQ）才能验证 |

## 2. 表 1：平台支持矩阵（冻结）

| OS | 架构 | WebView / 运行时 | 启动后端 | 支持级别 | 证据 / 理由 |
| --- | --- | --- | --- | --- | --- |
| macOS | `aarch64` | WKWebView（系统 WebKit；Tauri 2/wry，壳工程见 [`launcher/desktop/Cargo.toml`](../../launcher/desktop/Cargo.toml)）；本机系统 macOS 26.6.2、Safari/WebKit 26.6.2（Safari build 21624.5.1.11.3） | NativeBackend（正式桌面默认，规划 L3-04）；ComposeBackend（过渡选项，需容器引擎） | **Supported** | `platform.rs` 矩阵；W2/W3 本机原生试用栈已真实运行（任务拆分 §14.3）；W4-01 Tauri 2 壳 WKWebView 自检 **outcome=passed**（2026-11-09，见 [tests/launcher/README.md](../../tests/launcher/README.md)）；安装包/签名/公证仍未实现，**Supported 不等于发布可用** |
| macOS | `x86_64` | 同上（WKWebView/系统 WebKit） | NativeBackend / ComposeBackend | **Supported** | `platform.rs` 矩阵；**无 x86_64 构建机/运行记录**（任务拆分 §10.1 硬阻塞），安装包、签名、依赖归档均未实现；不得宣称已运行 |
| Linux | `x86_64` | WebKitGTK（Tauri 2 Linux WebView，运行依赖需在发布包声明） | ComposeBackend（现有目标部署轨道，参考 [`deploy/compose.target.yml`](../compose.target.yml)）；NativeBackend（规划） | **Supported** | `platform.rs` 矩阵（仅启动器核心目标）；Linux 未在 CI/本机编译验证 launcher；真实 Compose 安装/启停未验收（L1）；发布范围仅 Ubuntu 22.04/24.04 x86_64（设计 §4.1） |
| Linux | `aarch64` | WebKitGTK | NativeBackend（规划） | **Planned** | `platform.rs`；镜像/原生归档/运行资源未准备（L3-02/L3-03），无 arm64 验收 |
| Windows | `x86_64`（Windows 11） | WebView2（Chromium 内核；在线/离线部署由安装器处理） | NativeBackend（规划 L3-04/L4-*）；ComposeBackend（需 Docker Desktop/WSL2 虚拟化，**不能代替原生验收**） | **Planned** | `platform.rs`；Windows 平台层未实现（L4-01…L4-07）；无 Windows runner；WebView2 在线/离线部署未做 |
| Windows | `aarch64` | WebView2 | NativeBackend（后续） | **Planned** | `platform.rs`；设计 §4.1“Windows arm64 暂列后续”，无专门实现任务与资源，需重新立项/冻结 |
| 其他目标（非上述组合） | — | — | — | **Unsupported / 矩阵外** | 含：非 Ubuntu 发行版、musl/Alpine、非 glibc ABI、Windows 10 及更早、macOS 12 及更早、32 位、其他 CPU 架构。`platform.rs` 只按 OS × 架构判断、**不建模 OS 版本/发行版**（运行时无法区分 macOS 12/13 或 Windows 10/11），版本边界由设计 §4.1 发布范围约束；`Unsupported` 枚举为矩阵外目标预留，当前 match 不产生该值，本行是产品边界而非代码返回值 |

**矩阵约束（必须与表 1 一起引用）**：

1. **macOS 最低版本**：产品目标为 macOS 13+（设计 §4.1），**最终最低版本待完整依赖构建结果定案**
   （C++/Python/PG/OpenSSL/WebKit 依赖链决定）；本机仅在 macOS 26.6.2 arm64 验证过试用栈，
   不能据此宣称 13/14/15 可用。macOS 13 以下不在支持范围。
2. **非 Ubuntu 发行版不暗示支持**：Linux `x86_64 = Supported` 只表示启动器核心目标范围；首期发布
   范围为 Ubuntu 22.04/24.04 x86_64（设计 §4.1）。Fedora/RPM、musl/Alpine、任意桌面环境、任意
   glibc 版本均**未验证**，不得因“Linux 支持”被暗示可用。
3. **Windows 容器版不能当 Windows 原生验收**：Windows 上通过 Docker Desktop/WSL2 运行 Compose
   只是过渡/容器路径，不等于 Windows 原生安装；设计 §1 明确“不能以 Windows 容器版代替 Windows
   原生版完成验收”。Windows 原生验收以 L4-07（干净 Windows 11 全链路）为准。
4. **macOS/Linux 的 `Supported` 不等于桌面验收**：表中 `Supported` 只覆盖启动器核心/目标范围；
   三平台桌面壳（Tauri）产品化、WebView 信任的跨平台验证、安装包、签名/公证、依赖打包均未完成/
   未验收（macOS arm64 的 L0 壳/信任 PoC 结论见 §5，仍不等于产品桌面验收）。
5. **`Planned` 不得写成“即将可用”**：`Planned` 仅表示产品已批准；Windows、Linux arm64、
   Windows arm64 当前均无可用安装产物。容器/CLI/源码存在不构成可用证据。

## 3. 与 `launcher/core/src/platform.rs` 一致性核对

`Platform::support_level` 的矩阵为：`(Macos, Aarch64 | X86_64) => Supported`；
`(Linux, X86_64) => Supported`；`(Linux, Aarch64) => Planned`；
`(Windows, Aarch64 | X86_64) => Planned`（见
[`platform.rs`](../../launcher/core/src/platform.rs)）。逐项核对：

| OS × 架构 | `platform.rs` `support_level` | 本文表 1 | 一致 |
| --- | --- | --- | --- |
| macOS `aarch64` | Supported | Supported | 是 |
| macOS `x86_64` | Supported | Supported | 是 |
| Linux `x86_64` | Supported | Supported | 是 |
| Linux `aarch64` | Planned | Planned | 是 |
| Windows `x86_64` | Planned | Planned | 是 |
| Windows `aarch64` | Planned | Planned | 是 |

本地复跑证据（2026-11-09，用于本次冻结）：

```bash
cd launcher
# RUSTUP_HOME/CARGO_HOME/CARGO_TARGET_DIR 使用本机构建目录（见 docs/spec/toolchain.md）
cargo test -p kiarabot-launcher-core --offline platform
# 结果：5 passed; 0 failed（platform::tests::matrix_matches_approved_targets 等）
```

> 已知测试覆盖边界：`platform.rs` 单测只显式断言 3 个代表目标（macOS arm64、Linux x86_64、
> Windows x64），其余组合由 `match` 分支直接给出、无单独断言；本文件记录该事实，**未改代码**。
> 若后续要扩大平台矩阵，必须同时改 `platform.rs`、`platform.rs` 测试、本文件与
> [launcher 模块文档 §4](../../docs/modules/launcher.md)，再回填任务拆分状态。

## 4. 表 2：差距清单（每项映射真实任务 ID）

> 任务 ID 来自[任务拆分](../../docs/plans/cross-platform-launcher-tasks.md)。验证入口标“真实”的
> 命令/测试当前存在，且仓库有历史通过记录（**本任务未逐一复跑**，除非行内注明“本次实测”）；
> 标“待实现/待 runner/待回填”的不得当作已运行。`L3-xx`/`L4-xx`/`L5-xx` 是差距归属的主任务，
> 括号内为直接相关的前置任务。

| # | 类别 | 差距 | 影响 | 对应任务 | 验证入口（真实/待实现） |
| --- | --- | --- | --- | --- | --- |
| G-01 | Windows 进程 | 进程生命周期：`CreateProcessW`、受控句柄、Job Object、PID+创建时间与退出事实 | Windows 无法安全拉起/回收 Host 与受管进程，无法做 Windows 原生安装 | **L4-01**（L3-04） | 待实现（需 Windows runner 的单测/集成；当前 [`host_process.cpp`](../../core/src/runtime/platform/host_process.cpp) 为 `posix_spawn`/`kill`/`waitpid`/`libproc`/`/proc` 实现） |
| G-02 | Windows 进程 | 探针/socket/停止通知：受保护的本机停止通道；强杀 ≠ 优雅 drain | Windows 启停语义不成立，UNKNOWN/停止事实无法表达 | **L4-02** | 待实现（Windows 单测/集成；当前 [`service_process.cpp`](../../core/src/runtime/platform/service_process.cpp) 为 POSIX socket/信号实现） |
| G-03 | Windows 安全文件 | UTF-16/盘符/长路径、DACL、reparse point、句柄独占、原子替换；`0600`/`0700` 与 `O_NOFOLLOW`/`flock`/`geteuid` 的 Windows 等价语义 | 密钥/密码/PG/证书/交付文件无法安全读写；Windows 安装无法启动 | **L4-03**（L4-01） | 真实回归仅限 POSIX：`p03_service_database`、`p04_identity_application`（CTest）；Windows 待 runner/待实现 |
| G-04 | Windows 安全文件 | Control 固定 recipient 凭据交付的 Windows 等价语义（固定目录、同 owner、抗链接替换、原子交付） | 业务闭环（Adapter/插件凭据）在 Windows 无法安全交付 | **L4-04**（L4-03） | `p12_secret_delivery`、`p12_bootstrap_delivery_e2e`（真实，仅 POSIX）；Windows 待实现 |
| G-05 | Windows 安全文件 | Adapter 侧 Windows 安全文件（DACL 校验）、Token 文件装载与停止适配 | Adapter 无法在 Windows 安全运行；`BRIDGE_BOOTSTRAP_CREDENTIAL_FILE` 语义不完整 | **L4-05**（L4-03） | `adapters/nonebot` pytest（真实，仅 POSIX）；Windows 待 runner（[bridge.py](../../adapters/nonebot/src/kiarabot_adapter_nonebot/bridge.py) 当前校验 POSIX `st_mode`） |
| G-06 | Windows 构建 | MSVC 构建、Windows 平台源选择与运行库收集 | 无 Windows 二进制/资源可打包 | **L4-06**（L3-01） | 待实现（MSVC 构建；现有 CI 仅 `ubuntu-24.04`，见 [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)） |
| G-07 | Windows 打包 | NSIS 安装包、WebView2 在线/离线部署、干净 Windows 11 全链路验收 | Windows 用户无法安装；容器版不能替代原生验收 | **L4-07**（L5-08） | 待实现（干净 Win11 VM/runner；`tests/launcher/` 待创建；WebView2 部署由安装器处理） |
| G-08 | Linux 运行时 | WebKitGTK 运行依赖与桌面兼容性（版本/发行版差异） | Linux 桌面壳无法在目标机器启动 | **L3-07**（L0-03、L3-02） | 待实现（干净 Ubuntu VM + WebKitGTK 依赖测试；[toolchain](../../docs/spec/toolchain.md) 无 desktop 运行时锁） |
| G-09 | Linux 打包 | `.deb`/AppImage 打包与干净机器测试（含 AppImage 运行时/桌面依赖） | 无 Linux 安装产物，不能声明 Linux 可用 | **L3-07**（L5-08） | 待实现（AppImage/.deb 干净机器验收） |
| G-10 | Linux 信任 | XDG/各 WebView/浏览器信任库逐一验证（WebKitGTK 不共享统一信任库） | 浏览器/壳访问本机 HTTPS 时出现证书提示，无法交付同源体验 | **L0-03**（L3-07） | 待实现（Linux 信任导入/清理清单；设计 §6 要求逐一验证） |
| G-11 | macOS 签名 | Developer ID 签名、公证、嵌套可执行/动态库全部签名（含 Python/PG 资源） | `.app`/`.dmg` 无法在干净机器分发；Gatekeeper 拒绝 | **L0-06 / L3-07 / L5-08**（L5-01） | **部分已验证（本机，2026-11-09）**：ad-hoc `codesign --force --deep -s -` exit 0；`codesign --verify --deep --strict` valid；`Signature=adhoc`、`TeamIdentifier=not set`；`spctl -a -vv` → **rejected**（无 Developer ID/公证，**外部阻塞未解除**）；本机 `security find-identity` 为 0。详见 [signing-resource-notes.md](signing-resource-notes.md)；发布 `.app`/嵌套签名/公证仍待 L3-07/L5-08 |
| G-12 | macOS 资源 | 可重定位 Python 运行时、私有 PG server/工具、OpenSSL/时区/CA 等随包资源装载；不依赖开发机 PATH | 无法在无开发环境机器安装/运行；本机 trial 依赖本机构建产物 | **L3-02 / L3-03 / L3-05**（L3-01） | **部分样机通过（本机，2026-11-09）**：`env -i PATH=/usr/bin:/bin` 下六个服务 + identity-bootstrap `--help` exit 0，PG 16.4/OpenSSL 3.5.0 版本命令正常，`otool -L` 仅系统库；Adapter venv import 通过但 `bin/python` 是指向 uv 绝对路径的符号链接、**不可分发**。可重定位运行时/随包布局/干净机器仍待 L3-02/L3-03/L3-05；详见 [signing-resource-notes.md](signing-resource-notes.md) |
| G-13 | macOS 版本 | macOS 13+ 最低版本与 arm64/x86_64 分架构包、x86_64 构建/运行验证 | 无法确定真实支持下限；x86_64 无证据 | **L3-02 / L3-07**（L5-08） | 待实现/外部阻塞：无 x86_64 runner（任务拆分 §10.1）；最低版本待完整依赖构建定案 |
| G-14 | 容器/虚拟化 | Apple Silicon 上 Compose 需 `linux/amd64` 镜像/仿真或交叉构建（[`suite.Dockerfile`](../docker/suite.Dockerfile) 固定 `x64-linux`，compose 服务固定 `linux/amd64`）；容器不是最终桌面形态 | Compose 过渡版在 macOS arm64 验证成本高、性能/语义不等价；不能作为桌面原生验收 | **L3-02**（L1-03、L1-06） | `docker compose version` 真实（本机 5.6.1，context `colima`）；真实 Compose 安装/启停待实现（L1-09/L1-10） |
| G-15 | 容器/volume | 容器 volume 权限/UID 语义：bind mount 的 `0600`/`0700` 与 Windows DACL 不等价；不得降低服务检查 | 密钥/凭据/PG 材料在容器路径可能过宽或不可读；跨平台判定失真 | **L1-06 / L1-10**（L4-03、L5-08） | 待实现（Compose 故障/权限矩阵；设计 §8C 要求受控 Linux volume 初始化材料） |
| G-16 | WebView2 | WebView2 在线/离线部署（Evergreen Bootstrapper vs Fixed Version）由安装器明确处理 | 用户机器缺失 WebView2 时安装失败或静默降级 | **L4-07**（L0-06、L5-08） | 待实现（Windows 安装器验收；设计 §4.1 要求安装器明确处理） |
| G-17 | macOS 壳/信任 | Tauri 2 壳（`launcher/desktop/`）与 WKWebView 同源登录/证书错误结论 | 桌面壳可用性与信任方案未定，影响是否回退 Electron | **L0-01 / L0-04 / L3-06**（L0-03、L0-06） | **已验证（本机，2026-11-09，W4-01）**：Tauri 2 壳加载 External(`https://localhost:8443`)，自检 `outcome=passed`、`webview_loaded=true`、login/me/list_read 200（items=4）、`/ws/health` `SESSION_READY`、elapsed≈593ms、TLS 未降级；[run-l0-selftest.sh](../../tests/launcher/run-l0-selftest.sh) rc=0，结果 `data/desktop/run/l0-selftest.json` 0600。限制：仅 macOS arm64、单窗口、`/ws/control` 聚合频道未实现（1011，未触发回退）、无安装包/公证。证据 [tests/launcher/README.md](../../tests/launcher/README.md) |
| G-18 | 信任工具 | 实例 CA 一次性系统信任导入/清理（macOS login keychain 等）的可回滚、可超时/可取消工具 | 用户手动导入无法作为产品方案；卸载清理无保证 | **L0-03**（L0-06、L5-06） | **已验证（本机，2026-11-09，W4-02）**：`trust-ca` 先 `security verify-cert` 检测，已信任则不重复导入；用户一次性授权后 verify-cert 成功、系统 curl 200；未信任路径 bounded timeout → `interactive_authorization_required`（exit 3）；`untrust-ca` 默认 dry-run、`--yes` 才移除（本次**真实移除未执行**）；`/__l0_selftest` PoC 端点已交付。证据 [scripts/desktop/README.md](../../scripts/desktop/README.md)；卸载清理真实验收仍归 L5-06 |

**差距归属原则**：`L3-*` 负责 macOS/Linux 原生后端与资源打包；`L4-*` 负责 Windows 平台层与安装包；
`L5-*` 负责发布/签名/CI/SBOM/升级备份卸载。表中未把任何差距标为“已修复”；W2/W3 的 trial 只覆盖
macOS arm64 本机子集（任务拆分 §14.5），不改变本表结论。

### 4.1 外部阻塞（与差距表配套）

| 前置条件 | 阻塞差距 | 当前现状 | 解除条件 |
| --- | --- | --- | --- |
| Windows 11 x64 构建机/runner | G-01…G-07、G-16 | 现有 CI 全部 `ubuntu-24.04`；无 Windows runner | 接入 Windows runner 或自建构建机 |
| macOS x86_64 构建机/runner | G-13 | 开发机为 macOS arm64；无 x86_64 构建记录 | 增加 x86_64 runner/自建机 |
| Apple Developer ID / 公证凭据 | G-11、G-13 | 本机 `security find-identity` 为 0；未配置 | 发布者提供证书与 notarytool 凭据（不进仓库） |
| Windows 代码签名证书 | G-07、G-16 | 未配置 | 提供 EV/OV 签名身份 |
| 干净机器/VM（每 OS/arch） | G-07、G-09、G-12、G-13 | 未准备 | 干净机器/VM 清单与访问方式 |
| 三平台 GUI/WebView 会话 | G-08、G-10、G-17、G-18 | 仅 macOS 本机；Windows/Linux 无 WebView 矩阵 | 三平台 GUI 会话/VM，可执行系统授权提示 |

## 5. 表 3：WebView / TLS 信任现状

> 信任方案的设计要求见实施方案 §6：首选“安装实例专用本地 HTTPS 证书 + 一次性本机信任配置”，
> 备选“限定实例证书的 WebView 信任适配 PoC”；两者都不通过时才按 §3.2 重新评估 Electron。
> 任何情况下不得使用 `verify_none`、全局忽略证书错误或关闭 WSS 校验作为交付办法。

| 平台/环境 | WebView / 运行时 | 首选信任方案 | 备选 PoC | 当前结论（冻结/回填 2026-11-09） | 证据 / 后续 |
| --- | --- | --- | --- | --- | --- |
| macOS `aarch64` | WKWebView（系统 WebKit，Tauri 2.12.5/wry 0.57.1/tao 0.37.2） | 实例 CA 一次性导入 login keychain + 卸载清理；叶证书覆盖 `localhost`/`127.0.0.1` | 限定实例证书的 WKWebView 信任适配（不假定 Tauri 自带 pinning） | **已验证（本机，2026-11-09）**：壳加载 External(`https://localhost:8443`)，`outcome=passed`、`webview_loaded=true`、login/me/list_read 200（items=4）、`/ws/health` `SESSION_READY`、elapsed≈593ms，TLS 未降级；限制：仅 macOS arm64、单窗口、`/ws/control` 聚合频道未实现（1011，未触发回退）、无安装包/公证 | [tests/launcher/README.md](../../tests/launcher/README.md)、`data/desktop/run/l0-selftest.json`（0600）、[run-l0-selftest.sh](../../tests/launcher/run-l0-selftest.sh)；L0-03/L0-04 |
| macOS（备选 PoC） | WKWebView | — | 限定实例证书的 WebView pinning 适配 | **未实现/未验证**：首选“系统一次性信任”路径已通过，备选 pinning PoC 未触发也未实现（L0-03 要求保留为备选） | L0-03；结论回填本表 |
| Windows `x86_64` | WebView2（Chromium） | 系统证书存储一次性导入 + 安装器/卸载清理；或 WebView2 证书错误定制 | 不假定 Tauri/WebView2 自带 pinning；必要时评估 Electron | **未验证**（无 Windows runner；平台层 Planned） | L4-07、L0-03；外部阻塞（Windows runner/签名） |
| Linux `x86_64` | WebKitGTK | 系统 CA store/各 WebView/浏览器信任库逐一验证；AppImage 干净机器测试 | 限定证书适配（逐发行版/WebView 验证） | **未验证**（无 Linux GUI 验收；L3-07 未开始） | L0-03/L3-07；不可假设 Linux 统一信任库 |
| 浏览器（非壳）访问 | 系统浏览器 | 用户显式信任实例 CA 或使用 `--cacert`（诊断）；不承诺“任意浏览器无证书提示” | — | 设计 §6 已注明：信任方案通过前不承诺无提示 | 设计 §6；L0-03 |

**macOS 已验证事实（本机，2026-11-09）**：

- **L0-04 壳自检通过**：工程 `launcher/desktop/`（独立 Tauri 2 工程；Tauri 2.12.5 / tauri-build 2.7.4 /
  wry 0.57.1 / tao 0.37.2 / Rust 1.99.1，`Cargo.lock` 已生成）。`tests/launcher/run-l0-selftest.sh`
  rc=0；自检 JSON `data/desktop/run/l0-selftest.json`（0600）：`outcome=passed`、`webview_loaded=true`、
  login/me/list_read 200（`list_read.items=4`）、`websocket={channel:health,status:ready,session_ready:true}`、
  `elapsed_ms=593`、`errors=[]`。TLS 未降级（WebView 真实校验证书），窗口加载
  External(`https://localhost:8443`)；仅 1 个 IPC 命令 `report_selftest`，capability `remote.urls`
  限定 `https://localhost:8443` 与 `https://127.0.0.1:8443`。
- **L0-04 已知限制**：单窗口；托盘/多窗口/受控 native IPC 骨架/安装向导未做；`/ws/control` 聚合频道
  未实现（按 asyncapi 返回 1011；自检用 `/ws/health`，回退分支未触发）；`.app`/公证未做。
- **L0-03 信任工具**：`python3 scripts/desktop/kiarabot.py trust-ca --json` 先 `security verify-cert`
  检测，已信任时不重复导入；用户一次性授权后 `security verify-cert -c data/desktop/secrets/tls/gateway.pem`
  成功、系统 curl 200；未信任路径 bounded timeout → `interactive_authorization_required`（exit 3）。
  `untrust-ca` 默认 dry-run，`--yes` 才移除；**本次真实移除未执行**（卸载清理归 L5-06）。
  `/__l0_selftest` 是 loopback-only、字段白名单、0600 原子写的 **PoC 端点**，不是产品面。
- **L0-06 签名/资源样机（部分）**：ad-hoc `codesign --force --deep -s -` 与
  `codesign --verify --deep --strict` 通过（`Signature=adhoc`、`TeamIdentifier=not set`）；
  `spctl -a -vv` → **rejected**（无 Developer ID/公证，**外部阻塞未解除**）。
  `env -i PATH=/usr/bin:/bin` 下六个服务 + identity-bootstrap `--help` exit 0、PG 16.4/OpenSSL 3.5.0
  正常、`otool -L` 仅系统库；Adapter venv import 通过，但 `bin/python` 是指向 uv 绝对路径的符号链接、
  **不可分发**（L3-03 输入）。详见 [signing-resource-notes.md](signing-resource-notes.md)。
- 本机 `security find-identity -v -p codesigning` → `0 valid identities found`（2026-11-09），因此
  发布签名/公证仍为外部阻塞（G-11）。
- **L0-02 实现路径偏离**：设计建议 `launcher/desktop/gateway/`†，本次实际复用
  [`scripts/desktop/gateway.py`](../../scripts/desktop/gateway.py)（W2 同源网关：静态/SPA、
  `/api/*` 反代、`/ws/*` Origin 透传）；公开 URL、同源/认证语义与设计 §6 一致，
  `launcher/desktop` 仅作为 WebView 客户端。该偏离不改变本文件支持级别，属路径选择记录。
- Tauri 依赖来源：仓库默认 crates.io；本机构建期使用本地镜像配置（本机构建环境），**交付/提交前
  必须确认该本地配置不入库**（W4 提交检查项；见平台矩阵报告，不在本文断言其状态）。

**Electron 回退决策门（按设计 §3.2）**：

- **触发条件**：① 首轮 Tauri 的 macOS 本机 HTTPS 信任方案（系统一次性信任或限定证书 pinning
  备选）验证未通过；或 ② Tauri 跨 WebView 的渲染/WebSocket 兼容验证未通过且短期无法修复。
- **触发后动作**：重新评估 Electron（统一 Chromium 环境），记录迁移影响面与决策依据；决策记录
  属 L0-06，不得静默切换。
- **不得误读**：Electron 只解决 WebView/Chromium 统一性，**不会自动解决** C++ 六服务、私有 PG、
  进程管理、依赖打包与 NapCat 安装；也不改变本文件表 1 的支持级别。
- **当前状态**：macOS 首选路径（系统一次性信任 + WKWebView 自检）已通过，**本机 macOS 不触发**；
  Windows WebView2 / Linux WebKitGTK 的 Tauri 兼容尚未验证，若后续平台 PoC 失败再按上述条件评估。

## 6. 冻结边界、变更规则与回填登记

### 6.1 不得暗示“已支持/已验收”（强制）

本文件与所有引用它的文档/交付说明，不得作出以下暗示：

1. Windows 任意架构已可用；Windows 容器版的任何成功运行 ≠ Windows 原生验收通过。
2. Linux 任意发行版/桌面/ABI 已支持；`Linux x86_64 = Supported` 不等于 Ubuntu 之外也可用。
3. macOS 13 以下、macOS x86_64 已运行验证；本机只有 macOS 26.6.2 arm64 试用证据。
4. 三平台已有安装包/签名/公证/SBOM/自动更新；当前均未实现。
5. Tauri 壳/WebView 信任已在**三平台**通过；当前仅 macOS arm64 WKWebView PoC 通过（2026-11-09），
   Windows WebView2 / Linux WebKitGTK 与三平台安装包仍未验证，不得外推。
6. Compose 真实安装/启停/故障矩阵已验收；当前只有 W1 只读检查 + dry-run 计划。
7. `Planned` 平台“即将可用”；`Planned` 只表示产品已批准、实现/验证未完成。
8. 桌面壳 PoC 已是可发布产品：`launcher/desktop/` 是 L0 PoC（`bundle.active=false`、单窗口、
   无签名/公证/安装器），不是安装包，也不是产品桌面启动器。

### 6.2 变更规则

- 支持级别（表 1）变更必须**同时**更新：`launcher/core/src/platform.rs` 的 `support_level` 与测试、
  本文件、[launcher 模块文档 §4](../../docs/modules/launcher.md)；若涉及任务状态，由规划员回填
  [任务拆分](../../docs/plans/cross-platform-launcher-tasks.md)。
- 表 2/表 3 的结论回填必须附**可复现证据**（命令/退出码/JSON/测试记录）；未验证项只能回填为
  “待验证/外部阻塞”，不得改成“已验证”。
- 本文件是 L0-05 的冻结记录，冻结日期与代码基点（§文档头）随下次修订更新并在回填登记表登记；
  不得只改本文件而不改语义来源。
- 禁止通过放宽 TLS（`verify_none`/忽略证书/关闭 WSS）、跳过授权/fence/UNKNOWN、或降低服务
  文件权限检查来“解决”矩阵中的差距。

### 6.3 回填登记（W4-05 回填后）

| 事项 | 回填来源 | 状态 |
| --- | --- | --- |
| macOS WKWebView 同源登录/REST/WSS/证书结论（表 3 第 1 行） | W4-01 自检 JSON + [tests/launcher/README.md](../../tests/launcher/README.md) | **已回填（2026-11-09；本机 macOS arm64 已验证）** |
| macOS trust-ca/untrust-ca 真实结论（G-18） | W4-02 真实运行 + [scripts/desktop/README.md](../../scripts/desktop/README.md) | **已回填（2026-11-09；已验证；`untrust-ca` 真实移除未执行）** |
| macOS 签名/嵌套可执行/资源装载样机（G-11/G-12） | W4-04 L0-06 + [signing-resource-notes.md](signing-resource-notes.md) | **部分回填（2026-11-09；ad-hoc 签名/资源样机通过；Developer ID/公证外部阻塞）** |
| Windows 平台层/安装包验收（G-01…G-07/G-16） | L4-07 真实证据 | 待实现/外部阻塞（未变） |
| Linux 原生/WebKitGTK/打包验收（G-08…G-10） | L3-07 真实证据 | 待实现（未变） |
| 发布签名/CI/SBOM/干净机器（G-11/G-13） | L5-08 真实证据 | 待实现/外部阻塞（未变） |

## 7. 证据与参考索引

- 矩阵来源：[`launcher/core/src/platform.rs`](../../launcher/core/src/platform.rs)、
  [launcher 模块文档 §4](../../docs/modules/launcher.md)；
- 设计：[实施方案](../../docs/plans/cross-platform-launcher.md) §3.2/§3.3/§4.1/§6/§10；
  [任务拆分](../../docs/plans/cross-platform-launcher-tasks.md) L0-05、L3-*/L4-*/L5-*、§10.1；
- 本机 macOS 试用证据（历史记录，非本次复跑）：[桌面原生试用版方案](../../docs/plans/desktop-trial-wave2.md)、
  任务拆分 §14.3/§14.7、[`tests/architecture/p14_native_single_host.py`](../../tests/architecture/p14_native_single_host.py)、
  [`scripts/desktop/README.md`](../../scripts/desktop/README.md)；
- L0 桌面壳/信任/签名证据（2026-11-09）：
  [`tests/launcher/README.md`](../../tests/launcher/README.md)、
  [`run-l0-selftest.sh`](../../tests/launcher/run-l0-selftest.sh)、
  [`launcher/desktop/Cargo.toml`](../../launcher/desktop/Cargo.toml)、
  [`signing-resource-notes.md`](signing-resource-notes.md)、
  [`scripts/desktop/kiarabot.py`](../../scripts/desktop/kiarabot.py)（trust-ca/untrust-ca）、
  [`scripts/desktop/gateway.py`](../../scripts/desktop/gateway.py)（同源网关 + `/__l0_selftest`）；
- 容器路径现状：[`deploy/docker/suite.Dockerfile`](../docker/suite.Dockerfile)（`x64-linux`）、
  [`deploy/compose.core.yml`](../compose.core.yml)（`platform: linux/amd64`）、
  [`deploy/compose.target.yml`](../compose.target.yml)；
- POSIX 进程/文件语义（Windows 差距的技术依据）：
  [`host_process.cpp`](../../core/src/runtime/platform/host_process.cpp)、
  [`service_process.cpp`](../../core/src/runtime/platform/service_process.cpp)、
  [`service_config.cpp`](../../core/src/runtime/platform/service_config.cpp)、
  [`bridge.py`](../../adapters/nonebot/src/kiarabot_adapter_nonebot/bridge.py)、
  [`secret_file_delivery.cpp`](../../control/api/src/target/secret_file_delivery.cpp)；
- 构建/信任前置：[`docs/spec/toolchain.md`](../../docs/spec/toolchain.md)、
  [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)、
  [`.github/workflows/release.yml`](../../.github/workflows/release.yml)；
- 面板同源基础：[`panel/src/main.tsx`](../../panel/src/main.tsx)（REST `/api/v1`、WS `/ws/control`）。
