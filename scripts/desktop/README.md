# 桌面试用版第一层（原生目标栈，macOS arm64）

本目录把**目标架构六服务栈**（Identity / Runtime / Scheduler / Model / Control / Host）
以本机原生方式装起来，作为「可使用桌面试用版」的第一层：安装引擎 + 服务编排 +
本机同源 HTTPS 网关 + CLI。参考实现见 `docs/plans/cross-platform-launcher.md`
§5（首次安装/启停/失败语义）、§6（同源与 TLS）、§8A、§10 L1。

本层**不启动 Host 进程**（L1 只起 PostgreSQL + 五个服务）；Host 的身份、证书、
`host_id` 与 Runtime 的 Host allowlist 已写入安装产物，供后续 Host/Adapter 任务使用。
也不使用 Docker、不修改系统目录、不写系统信任库。

## 快速开始

```bash
# 1. 安装（默认可重复执行；已完成时是 no-op）
python3 scripts/desktop/kiarabot.py install

# 2. 启动（PG -> Identity -> Runtime -> Scheduler/Model -> Control -> 网关）
python3 scripts/desktop/kiarabot.py start

# 3. 打开面板并登录（管理员密码在 data/desktop/secrets/admin-password）
#    https://localhost:8443  用户名 administrator
python3 scripts/desktop/kiarabot.py status

# 4. 停止（反序优雅停止，最后关 PG；不留本程序子进程）
python3 scripts/desktop/kiarabot.py stop

# 一键真实冒烟：install -> start -> 登录 -> 面板/健康/WS -> stop
python3 scripts/desktop/kiarabot.py smoke
```

通用选项：`--data-dir <绝对路径>`（默认 `<repo>/data/desktop`）、`--json`。
退出码与 Rust launcher（W1）一致：`0` 成功、`1` 失败、`2` 用法错误、
`3` 需人工处理（安装状态 blocked/unknown 等，不要盲重跑）。

## 命令

| 命令 | 说明 |
| --- | --- |
| `install` | 幂等、可恢复安装：资源校验、目录、秘密、PKI、私有 PG cluster、四库初始化、离线 Identity bootstrap、配置发布。`--retry-blocked` 是显式的人工重开路径（每一步都会重新核对真实资源状态，已完成的库/证书/集群不会重跑）。 |
| `start` | 按依赖顺序启动并用真实 probe（`/health/ready`）确认就绪；Control 另等 HTTPS listener，网关需要一次真实 TLS `GET /`。已运行的服务会被复用。 |
| `stop` | 反序停止网关、Control/Model/Scheduler/Runtime/Identity，最后 `pg_ctl -m fast` 关 PG；校验无残留 pid。 |
| `status` | 安装阶段、每进程 pid/就绪、PG、URL。安装 blocked 时退出码 3。 |
| `doctor` | 平台/资源/PG 版本/OpenSSL/面板/目录权限/磁盘/内存/CPU/端口占用/launcher 状态兼容性检查。 |
| `gateway` | 前台运行同源网关（调试用；`start` 已内置网关）。 |
| `smoke` | install→start→登录→面板→健康→WS 升级→stop→残留检查，逐项输出，可复跑。 |
| `publish-configs` | 用当前 `deployment-overlay.json` 重新发布配置（改 recipient registry / Host 端点后需要重启 Control 生效）。 |
| `trust-ca` | macOS：把本实例 CA 导入 login keychain（`security add-trusted-cert -r trustRoot`）。**先检测**：已信任则直接返回 `trusted` 且不重复导入（避免新的授权弹窗）；支持 `--timeout`（默认 6s，1–120s），超时/需人工授权时返回 `interactive_authorization_required`（退出码 3）而不是挂死；`--dry-run` 只报告计划。 |
| `untrust-ca` | macOS：只移除**本实例 CA** 的信任设置（`security remove-trusted-cert`，不影响其他证书）。默认 dry-run；`--yes` 才真正移除；同样 bounded。 |

## 目录与端口

数据目录默认 `<repo>/data/desktop`（已 gitignore），目录 `0700`、文件 `0600`：

```
data/desktop/
  install-state.json            # Rust launcher schema v1（见下）
  desktop-owner.json            # 目录归属标记（拒绝接管外来非空目录）
  config/
    endpoints.json              # 全部监听端口 + gateway_url/control_url
    installation.json           # 公开标识：install_id、5 个 catalog UUID、peer principal/credential、host_id
    enrollment.json             # 一次性离线 bootstrap 文档（公开标识 + PEM 证书）
    {identity,runtime,scheduler,model,control}.json   # 服务配置（strict schema v1）
    gateway.json                # 网关配置
    bootstrap-recipients.json   # Control 受控凭据交付 registry（保证非空即可启动）
    deployment-overlay.json     # 可选：secret_delivery_recipients / host_endpoint(s)
  secrets/
    admin-password              # administrator 登录密码
    pg-admin-password           # PG 集群管理员密码
    pg/<service>_{migration,runtime}   # 四库角色密码文件
    identity/{token,request,receipt}.hex、identity/delegation.{key,pem}
    model/root.key
    tls/{ca.pem,ca.key,<identity|runtime|scheduler|model|control|host|gateway>.{pem,key},pg-server.{pem,key}}
    credentials/                # 受控凭据交付目录（0700）
  postgres/{cluster,run}、logs/*.log、run/{processes.json,gateway.json}
```

默认端口（全部 127.0.0.1，安装时检测占用并在冲突时顺延，写入 `config/endpoints.json`）：

| 用途 | 端口 |
| --- | --- |
| PostgreSQL | 55432 |
| identity grpc / probe | 56001 / 56002 |
| runtime grpc / probe / bridge | 56011 / 56012 / 56013 |
| scheduler grpc / probe | 56021 / 56022 |
| model grpc / probe | 56031 / 56032 |
| control probe / HTTPS | 56041 / 18443 |
| 本机同源网关 HTTPS | 8443 |

`runtime_bridge`（56013）是 Runtime 的外部 Adapter Bridge 监听（`bridge_listen`），
用于 W2-02 的 Adapter 正向 Bridge；该端口在 `run/processes.json` 与
`status --json` 中以 `bridge_port` 暴露。网关 URL：`https://localhost:8443`。

## 安装状态机（与 Rust launcher 兼容）

`install-state.json` 直接复用 `launcher/core/src/state.rs` 的 schema v1：
`schema_version=1`、`install_id`（UUID）、`backend="native"`、`release_version`、
`phase`、`steps[{id,phase,status,started_at_ms,finished_at_ms,detail?,error_code?}]`、
`created_at_ms/updated_at_ms`。步骤顺序：

```
resources.verify -> dirs.create -> secrets.generate -> tls.generate
-> pg.cluster.init -> db.initialize.{identity,runtime,scheduler,model}
-> identity.bootstrap -> config.publish      （全部 succeeded => phase complete）
```

规则（对应计划 §5.2）：

- 每一步**先落盘 running**再执行；进程崩溃后重开会把 running 转成 `unknown`，
  退出码 3，**不盲重跑**；`--retry-blocked` 才重新打开，并逐项核对真实状态。
- 已完成的库（`kiarabot.schema_versions` 标记匹配）会跳过；半初始化库视为冲突、
  保留现场；角色只重设密码、绝不 DROP。
- 安装结束（成功或失败）都会停掉它自己启动的 PG，不留常驻进程。
- 可用 Rust launcher 只读验证：
  `build/lt-lead/debug/kiarabot-launcher status --data-dir <abs>`。

## 服务配置与身份授权

服务配置严格遵循 `core/src/runtime/platform/service_config.cpp` 的 v1 schema
（字段集合精确匹配、不允许未知键），要点：

- `tls` 引用实例 CA + 对应叶证书；`database` 只引用 runtime 角色密码**文件**；
  `identity_security`/`model_security` 只引用 0600 密钥文件。
- Runtime 额外写 `resource_catalogs`（accounts/installations/instances/adapters/hosts
  五个固定 UUID4）、`bridge_listen`、`hosts`（host_id + host 叶证书 SHA-256）、
  `control_runtime_peers`（Control 叶证书 SHA-256）、`scheduler_endpoint`。
- Control 的 `control_api.websocket_origins=["https://localhost:<网关端口>"]`、
  `websocket_allow_missing_origin=false`；浏览器 Origin 由网关照原样转发。
- Control 的 `control_api.secret_delivery_recipients` 指向
  `config/bootstrap-recipients.json`；Control 启动时要求 registry **非空**且
  目标目录为绝对路径/0700/本人所有，因此安装即写入一个 kind-level instance
  收件人（`<instance_id>.bootstrap` 文件名由 Control 派生）；Adapter 的
  exact account recipient 需要账号 UUID 之后追加并 `publish-configs` + 重启 Control。

离线 `kiarabot-identity-bootstrap`（官方 CLI，`--config/--enrollment/--password-file`）
一次性写入的精确授权（identity policy 的 catalog 授权**没有祖先语义**，全部是精确
permission/scope 对）：

- administrator：自身 principal 上的**显式 scoped Admin role**（bootstrap 的强制
  要求，作用域仅自身 principal，不是全局角色）+ `identity.principal.read`、
  `identity.assignment.read`；control catalog 上 `identity.principal.read`、
  `identity.assignment.read`、`log.read`、`audit.read`、`health.read`；
- 五个 catalog 上（admin 与 Control 两侧）：accounts=`account.read/manage/
  policy.read/policy.manage`，installations=`plugin.read/manage`，
  instances=`plugin.read`，adapters=`adapter.read`，hosts=`host.read`；
- Control peer：自身 principal 的 `identity.delegation.issue`（唯一签发委托能力）
  + 上述 catalog 与 control catalog 读权限；
- Runtime peer：`identity.authorization.check` + `identity.delegation.issue`
  （交换密封实例委托需要）；Scheduler/Model peer：`identity.authorization.check`；
  Host peer：`host.read`（资源级，供后续 Host/Bridge 路径）。

没有匿名/通配/全权后门：没有 `Principal` 之外的 implied 继承，也不使用
`*`、匿名 session 或测试 seed 二进制。**已知缺口**：新建 account/installation/
instance 之后的「精确子资源授权」目前没有在线路径——Control 未暴露
`/api/v1/assignments` 转发，Identity 的 `SetAssignment` 虽已 target 实现，但
domain 规则要求调用者在目标资源上先有 `identity.assignment.manage`（鸡生蛋）。
本层**不**用 SQL/测试夹具绕过；该缺口与最小 C++/API 补丁一起上报（见报告）。

## 同源网关（`gateway.py`）

Python 标准库 asyncio+ssl（无第三方依赖）：

- `/`、`/assets/*` 等静态文件来自 `panel/dist`；非文件路径 SPA fallback 到
  `index.html`；缺失的静态资源返回 404 JSON 而不是 HTML。
- `/api/*`、`/health/live|ready` 反向代理到 Control HTTPS；上游 TLS 用实例 CA
  校验证书与 hostname（`localhost`），不关闭校验、不 pin 失败即放行。
- `/ws/*` 升级：保留浏览器 `Origin`（= 注册的 `https://localhost:8443`）、
  `Host` 改写为上游地址，101 之后做字节级双向隧道（帧不被解析/改写）。
  Control 的 `/ws/control` 需要 `owner_service` 选择器，`/ws/health` 无选择器；
  两者都经同一升级路径。
- 不缓存权限、不写业务数据，日志只有方法/路径/路由（无 header、无 token）。

浏览器首次访问会遇到本机实例证书的信任提示：本层不导入系统信任库，也不提供
「全局忽略证书错误」；按计划 §6 这是 L1 明确未覆盖项（信任导入/WebView 适配属
后续任务）。

## 证书

- 实例 CA：`secrets/tls/ca.pem`/`ca.key`（0600），有效期 10 年；每个身份一张叶证书
  （identity/runtime/scheduler/model/control/host/gateway），
  `SAN=URI:spiffe://kiarabot/<service>,DNS:localhost,IP:127.0.0.1`，
  `EKU=clientAuth,serverAuth`（`service_config.cpp` 用 `PURPOSE_SSL_SERVER` 验叶证书）。
- 试用期叶证书 **30 天**；**轮换未实现**（属 L1/L5 的证书续期任务）。`doctor`
  检查 TLS 目录权限，`status`/脚本可随时看剩余天数（`pki.leaf_days_remaining`）。
- PG 使用独立的自签 server 证书（`pg-server.pem`，`DNS:localhost`），服务端
  `ssl=on`、`pg_hba` 只允许 `hostssl + scram-sha-256`，服务连接用
  `sslmode=verify-full + channel_binding=require`。

## PostgreSQL

私有 cluster `data/desktop/postgres/cluster`：`initdb --auth-local/--auth-host=scram-sha-256`，
四库 `kiarabot_{identity,runtime,scheduler,model}`，每库 owner=migration 角色，
runtime 角色 `LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
NOBYPASSRLS`、只有 CONNECT + 空库初始化器授予的 DML；逐库调用官方
`kiarabot-pg-initialize --initialize-empty`（identity 库也初始化，bootstrap 只做数据写入）。

## 测试

```bash
# 单元测试（无网络、无真实服务；含 Rust launcher 状态兼容、PKI SAN/有效期、配置生成、
# 端口分配、安装幂等/中断阻塞、网关路由）
.venv/bin/python -m pytest scripts/desktop/tests -q

# 真实栈集成测试（install/start/status/doctor/stop + smoke，标记 slow）
KIARABOT_DESKTOP_SLOW=1 .venv/bin/python -m pytest scripts/desktop/tests -q
```

## L0-03：实例 CA 信任导入 + PoC 自检端点

浏览器/WebView 首次访问 `https://localhost:8443` 需要信任本实例 CA。两条路径：

```bash
# 检测 + 按需导入（bounded；非交互环境不会挂死）
python3 scripts/desktop/kiarabot.py trust-ca --json
python3 scripts/desktop/kiarabot.py trust-ca --json --timeout 10   # 显式预算

# 清理（默认 dry-run；确认后加 --yes）
python3 scripts/desktop/kiarabot.py untrust-ca --json
python3 scripts/desktop/kiarabot.py untrust-ca --json --yes

# 系统信任验证（不做任何修改）
security verify-cert -c data/desktop/secrets/tls/gateway.pem
curl -sS -o /dev/null -w '%{http_code}\n' https://localhost:8443/   # 系统信任生效时 200
```

- `trust-ca` 先跑 `security verify-cert`：**已信任则返回 `trusted` 且不重复导入**；否则执行
  `security add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db <ca.pem>`，
  用独立进程组 + `--timeout` 硬边界，超时杀掉并返回 `interactive_authorization_required`
  （退出码 3，提示到交互式终端执行同一条命令），不会挂死；命令成功后再用
  `verify-cert` 复验，未通过则明确 `failed`。
- `untrust-ca` 只针对本实例 CA 文件执行 `remove-trusted-cert`（不带 `-d`，不改系统域），
  默认 dry-run，`--yes` 才执行，并在执行后复验。
- `verify-cert` 的原始输出（如 `CSSMERR_TP_NOT_TRUSTED` / `certificate verification
  successful.`）会记录在 JSON 的 `verify_before`/`verify_after` 字段里；不输出任何密钥。
- 退出码：`0` 成功/已是目标状态，`1` 失败，`2` 用法错误，`3` 需人工授权。

**PoC-only 端点 `/__l0_selftest`**（供 L0 Tauri/launcher 自检回传，不是产品默认面）：
- `POST https://localhost:8443/__l0_selftest`：仅回环、仅 `application/json`、body ≤64KiB；
  顶层/嵌套字段严格白名单（`outcome` 必填 passed|failed|blocked，另含
  `gateway_url/webview_loaded/login/me/list_read/websocket/errors/client/notes/duration_ms/
  finished_at`）；未知字段直接 400，凭证样式文本会被 `<redacted>` 替换；原子写
  `data/desktop/run/l0-selftest.json`（0600）。
- `GET` 返回最近一次已存结论（不存在 404）。
- 非回环来源 403；带 Origin 时必须是 `https://localhost:8443`。日志只记录方法/路径，不记录 body。

## 集成注意（给 Adapter/Host/面板 e2e）

- 本目录的 `kiarabot.py` 是 CLI 入口；**不要把 `scripts/desktop` 长期放进
  `PYTHONPATH`**：模块名 `kiarabot` 会 shadow 生成的协议包
  `kiarabot.v1`。e2e/联调请用 `importlib.util.spec_from_file_location` 按路径
  加载所需模块（例如 `adapter.py`/`host.py`），或只在 CLI 自己的进程里使用
  `python3 scripts/desktop/kiarabot.py ...`。
- 追加 Control 受控凭据收件人后必须 `publish-configs` + `stop`/`start`（Control
  只在启动时加载 registry）。
- `/ws/control` 直连需要 `owner_service` 选择器（`/ws/operations?owner_service=runtime`）；
  `/ws/health` 无选择器，两者都经网关同一条升级/透传路径。
- 停止栈之前不要删除/移动数据目录（运行中删除会让 PG/服务失去数据目录并留下
  孤儿进程；正常流程应先 `stop`）。

## 未覆盖风险 / 后续

1. 证书轮换（30 天叶证书到期后需重装或后续 L5 续期实现）。
2. 精确子资源授权在线路径缺失（见上；需要 Control 暴露 assignments 管理链或安装期
   授权设计）。
3. 浏览器/WebView 的实例 CA 信任导入未做（L0/L3 信任方案）。
4. Host 进程与 Adapter/插件闭环不在本层启动；Host 证书、`host_id`、Runtime allowlist
   已就绪，Host 的 package/profile 配置属后续任务。
5. 卸载/升级/备份没有实现（L5）；重装需显式删除 `data/desktop`（数据目录带归属标记，
   不会误删外来目录）。
6. 网关只是单机同源代理：不做请求缓存、不做权限判断，所有授权仍在 Control/Identity。

## W3 全链路集成（provision / chain / e2e_real_stack）

W3-02 在已安装的栈上把业务闭环跑起来：账号 → 插件安装/实例 → 精确离线授权 → 受控凭据交付 →
Adapter 绑定 → 真实 Adapter/插件进程 → fake OneBot（或 NapCat）消息闭环。

前置条件：`data/desktop` 已 install；W3-01 已提供 Control 首绑修复与
`kiarabot-identity-bootstrap --assignments FILE`（否则 `provision.py` 返回稳定码
`assignments_tool_missing` / `INVALID_ARGUMENT`，不会伪造成功）。

```bash
# 一键真栈验收：干净 stop -> start -> provision -> fake OneBot 闭环 -> stop
python3 scripts/desktop/tests/e2e_real_stack.py
# 从头重装后验收（会删除并重建 <repo>/data/desktop，显式选项，数据目录由归属标记保护）
python3 scripts/desktop/tests/e2e_real_stack.py --fresh
# 只验证 adapter 真栈入站段（plugin bootstrap 交付修复前也可复跑；见下“当前状态”）
python3 scripts/desktop/tests/e2e_real_stack.py --adapter-only
# 只做 NapCat 容器 setup 并打印 WebUI URL/密码文件/扫码步骤（不代替用户扫码）
python3 scripts/desktop/tests/e2e_real_stack.py --napcat-setup
```

当前状态（2026-11-08，W3 收口，全部实测）：

- `python3 scripts/desktop/tests/e2e_real_stack.py --fresh` 退出码 0（约 53s）：
  install → start → provision → fake OneBot 闭环 → stop；plugin bootstrap delivery
  `state=BOOTSTRAP_DELIVERY_DELIVERED`（credential v1，sink expected 0）。
- 幂等复跑（同数据目录，非 --fresh）退出码 0：account/installation/instance 复用、
  离线 assignment tool no-op（A/B 均 reused）、adapter binding/delivery 复用、
  plugin delivery metadata 复用且仍为 DELIVERED，不重复创建/授权。
- `--adapter-only` 保留为最小可复跑证据（只验证真实 adapter 入站被 Runtime ACK），exit 0。
- 若在旧数据目录（W3-03/04 修复前的实例，sink 无首份记录）上跑 full 模式，provision 返回稳定码
  `legacy_instance_without_delivery`：受控交付无法重放，需 `--fresh` 重装试用数据目录
  （守卫只允许 `<repo>/data/desktop*`，不会碰其它目录）。

### W3 真栈闭环验收结果（2026-11-08 实跑）

- `python3 scripts/desktop/tests/e2e_real_stack.py --fresh` 退出码 **0**（约 55s）：
  install → start → provision（create account/installation + 两个离线授权窗口 + create instance
  带 kind-level INSTANCE recipient + 受控凭据交付 + adapter bind）→ 真实 adapter 连真实 Runtime
  AdapterBridge（readiness READY）→ 真实 `plugins/local-reply` 通过真实 SDK Runtime 连真实
  PluginBridge 并注册 → fake OneBot 推一条群消息 → 插件 Action 经 Runtime 回到 adapter →
  fake OneBot 收到 `send_group_msg` 文本 `收到：hello-desktop-w3-1` → stop（无残留）。
- 幂等复跑（同数据目录、非 --fresh）退出码 0：account/installation/instance 复用、离线
  assignment tool 返回 no-op、adapter binding/凭据复用，不重复创建/授权。
- `--adapter-only` 保留为最小可复跑证据（修复前也能跑）：真实 adapter 入站事件被 Runtime ACK
  （adapter outbox acked≥1），exit 0。
- plugin bootstrap 交付链（W3-03/W3-04）已闭环：Control 在 create-with-recipient 的 report
  复用创建命令的 installation-scope 委托；Runtime 对 plugin report 的首次 authorize 任意失败时，
  用创建命令的方法策略（`CreateInstance`，PLUGIN_MANAGE + RESOURCE_INSTALLATION）复核同一
  delegated 权限/scope（adapter 分支、sink/CAS/明文擦除语义不变）。实测 delivery 落盘 0600 文件 +
  receipt，Runtime intent 为 `BOOTSTRAP_DELIVERY_DELIVERED`，GET delivery 复核一致。
- 真实 QQ：扫码后用 `chain.py napcat` 读 self_id，再以真实 `platform_account_id` provision；
  消息由用户在指定测试群触发，脚本只观测，不自动外发。
- NapCat：`e2e_real_stack.py --napcat-setup` 退出码 0，容器运行、WebUI
  http://127.0.0.1:6099/webui/ 可用，状态 `awaiting_user_login`（需用户扫码；脚本不代扫）。

## e2e 清理语义（PID 跟踪，不做名字全局清理）

- `e2e_real_stack.py` 每个阶段通过 `run_json` 用独立 process group 启动子进程并登记 Popen；
  任何失败/超时都会先杀**该阶段自己启动的 process group**，再进入统一的 finally 清理。
- finally 清理顺序：经 `kiarabot.py stop` 优雅停止本 data dir 的栈 → 只按**本安装自己记录的 PID**
  （`run/processes.json`、`run/trial-chain.json`、私有 PG `postmaster.pid`）SIGTERM→SIGKILL 并
  校验消失 → 断言：记录的 PID 全部不存在；本次 endpoints.json 实际使用端口 + 运行前空闲的
  fallback 端口（8445/18445）全部无监听。
- **绝不按进程名全局 pkill/pgrep/pgrep-kill**：并行运行的 C++ ctest、用户自己的栈（其它 data dir）
  不受影响；运行前已存在的监听端口（基线）不会判为本次泄漏。
- `--keep-running` 显式跳过清理；`--fail-stage provision|chain` 做失败注入（provision 中途 abort /
  chain 已起 adapter 后插件凭据失败），exit 0 表示“注入的失败被正确捕获且清理干净”。
- fork/组安全：仅当 PID 自己是 process-group leader（pgid==pid）时才 killpg，避免杀掉共享进程组的
  shell/测试 runner。
