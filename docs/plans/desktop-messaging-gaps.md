# 桌面业务闭环能力缺口报告（W2-02）

> 状态：调研已完成，实现与验证记录见 §11；本文件是 W2-02 的缺口报告，不是验收通过声明。
> 分支：`feat/cross-platform-launcher`；代码基点：`8c0c6216`（2026-11-08）。
> 范围：QQ 账号 → Adapter 绑定/凭据交付 → Adapter 启动 → 插件安装/实例/启用 → 指定会话消息收发。
> 方法：逐项核对 `api/openapi.yaml`、`proto/tests/contract_status.json`、`proto/tests/target_spec.json` 与真实源码/真实链路夹具；
> 契约状态只引用 registry 的 target execution scope（reference scope 的历史行为不作为可用依据）。
> 禁止修改的目录没有改动；本文件与 `scripts/desktop/{messaging,adapter,plugin,host,napcat}.py`、
> `scripts/desktop/tests/*` 同属 W2-02 交付。

## 0. 结论总表

| # | 能力 | Control API | 契约状态（target scope） | 源码实现 | 结论 |
|---|------|-------------|--------------------------|----------|------|
| 1 | 创建平台 `qq` 账号 | `POST /api/v1/accounts` | `implemented`（`contract_status.json:6923`） | `control/api/src/target/owner_gateway/accounts.cpp:87`；`core/src/application/target/runtime_resources/account_adapter.cpp:23` | **可用**（前提：catalog 授权已离线登记） |
| 2 | Adapter 实例注册/绑定 | `PUT/DELETE /api/v1/adapter-bindings/{accountId}` | target 默认 `not_implemented`（未在 `contract_status.json:6896-6935` 翻转；`openapi.yaml:1492` 也标 `not_implemented`） | `control/api/src/target/owner_gateway/accounts.cpp:25`；Runtime `runtime_resources/account_adapter.cpp:240` | **需接线**（源实现存在但契约未声明、无 target 证据测试；首次绑定存在 Control/Runtime 语义矛盾 G2，且精确授权缺口 G1） |
| 3 | bootstrap recipient 登记 + 受控凭据交付 | 登记：无 API（Control 启动期离线 registry）；查询/重发：`GET /accounts/{id}/bootstrap-deliveries/{deliveryId}`、`POST /accounts/{id}/bootstrap/reissue` | 查询/重发 `implemented`（`:6930-6935`）；登记**无契约/无 API** | `control/api/src/target/owner_gateway/bootstrap.cpp:210`（registry）、`:343`（sink）、`control/api/src/target/secret_file_delivery.cpp:345-362`（文件名） | **需接线**：交付机制可用，登记=离线文件+受控重启 Control |
| 4 | Adapter 启动注入 + readiness | 无 Control API（启动器职责） | — | `adapters/nonebot/src/kiarabot_adapter_nonebot/bridge.py:321`、`__main__.py:33/90`；`tests/architecture/p07_adapter_e2e.py:419-436` | **可用**（本次实现 `adapter.py`）；Token 文件装载**未实现** |
| 5 | 插件安装/实例/启用 | `POST /installations`、`POST /installations/{id}/instances`、`PUT /installations/{id}/instances/{iid}/plugin-state`、`PUT /instances/{iid}/desired-state` | 创建=implemented（`:6923-6925`）；plugin-state/desired-state=target **not_implemented**（未翻转，`openapi.yaml:1873/1734`） | `owner_gateway/instances.cpp:66/112/138`；Host 命令 `runtime_resources/instances.cpp:317-380`、`host_command_snapshot.cpp:27-90` | **需接线**：创建可用；启用链路源实现存在但契约/授权/Host 包哈希对齐未闭环 |
| 6 | Host 启动与插件托管 | 无业务 REST；Host 维护链 `GET/POST /hosts/{hostId}/maintenance,resume,...` | Host 维护 target `implemented`；插件 apply 无独立 API | `core/src/runtime/platform/service_config.cpp:277-330`（host 配置）；`core/app/host_composition.cpp:150-215`；夹具 `tests/architecture/p08_managed_host_e2e.py:164-240` | **需接线**：Host 可启动（本次 `host.py`），但依赖 Runtime `hosts` allowlist、`host_endpoint`、安装期 host 身份材料 |
| 7 | ActionPolicy/白名单/测试会话试运行 | `GET/PUT /accounts/{accountId}/action-policy` | `implemented`（`:6915-6916`） | `owner_gateway/accounts.cpp:107-153`；Runtime `runtime_action_application` | **部分可用**：策略+白名单（`allowed_group_ids`）可用；**无试运行/dry-run API** |
| 8 | 真实 QQ（NapCat） | 无 Control API（启动器职责） | — | `scripts/local/napcat.py`（只读参考）；本机 `data/napcat-qq` 已有配置 | **可用（连接已有实例）**；需用户扫码，CI 不测 |

一句话结论：**创建类 API（账号/安装/实例）与 bootstrap 交付查询在 target 契约内可用；绑定、plugin-state/desired-state、
交付 registry 登记、插件启用/托管链均“源码已存在但 target 契约未声明”且被同一个硬缺口卡住——
新建资源的“精确子资源授权”没有在线登记路径（§9 G1）。** 因此 L2 业务闭环在现有 Control API 内无法端到端完成，
必须补一轮 C++/API 的最小接线（§9）。

## 1. 创建平台 `qq` 账号

- 契约：`api/openapi.yaml:1283-1345` `POST /api/v1/accounts`（`operationId: createAccount`，
  `x-owner-service: runtime`，`x-permission: account.manage`，幂等键必需）。OpenAPI 该处仍写
  `x-contract-status: not_implemented`（`:1287`），与 registry 的 target override
  `operations.createAccount: implemented`（`proto/tests/contract_status.json:6923`）**不一致**；
  按 `docs/plans/cross-platform-launcher.md:61-63` 的规则逐项核对源码，否则会误判。
- 源码：`control/api/src/target/owner_gateway/accounts.cpp:87-106` 校验 `catalog`（必须是
  `RESOURCE_CATALOG`）→ 以 `account.manage`+catalog 作用域委托 → 转发 Runtime；Runtime 侧
  `core/src/application/target/runtime_resources/account_adapter.cpp:23`，target 真实夹具
  `core/tests/platform/runtime_catalog_management_e2e.py:63-79` 证明 catalog 创建、返回服务端
  `account_id`、以及“catalog 授权≠子资源授权”。
- 请求/响应形状：`TargetRuntimeCreateAccountRequest`（`openapi.yaml` extended target schemas:
  `catalog`、`platform`、`platform_account_id`、`display_name`）→ `{"account": TargetAccountRecord}`；
  实际 JSON 例见 `control/api/tests/owner_gateway_test.cpp:732-739` 与
  `control/api/tests/architecture/auth_https_test.py:456-462`。
- 幂等：`Idempotency-Key` 必需（缺失 400，见 `auth_https_test.py:462`）；同 key 重放返回原响应
  （`owner_gateway_test.cpp:736-739`），“new request id 保留 caller key”：不要用 `X-Request-ID` 代替幂等键。
- 错误：400 `INVALID_ARGUMENT`（缺 catalog/格式）、401 `UNAUTHENTICATED`、403 `PERMISSION_DENIED`、
  429 `RATE_LIMITED`、503 `UPSTREAM_UNAVAILABLE`、504 `TIMEOUT`；稳定错误体必须含 `code`+`request_id`
  （`auth_https_test.py:433-438` 的 stable body 断言）。
- 结论：**可用**（Control 与 Runtime 都是 target 源码；本次 `messaging.py` 已按此实现）。前提是
  install 的离线 enrollment 已给 admin/control 在 accounts catalog 上的 `account.manage`，且 Runtime 配置
  `resource_catalogs` 含该 catalog UUID（`core/src/runtime/platform/service_config.cpp:862-890`）。
- 缺口：创建完成后**无法为新 account 建立精确授权**（见 §9 G1），这同时卡住 §2/§3/§5。

## 2. Adapter 实例注册/绑定

- 契约：`api/openapi.yaml:1488-1602` `PUT /api/v1/adapter-bindings/{accountId}`（bindAdapter）与
  `DELETE`（unbindAdapter）；body `TargetRuntimeBindAdapterRequest`
  = `{"bootstrap_recipient_id"?: string, "binding": {account_id, adapter_instance_id, version?}, "expected_version": string}`；
  响应 `{"binding": TargetAdapterBinding, "delivery"?: TargetBootstrapDelivery, "operation"?: TargetOperationRef}`。
- **契约状态矛盾**：registry target overrides（`contract_status.json:6896-6935`）**没有** `operations.bindAdapter/
  unbindAdapter`，即 target scope 视为 `not_implemented`；`proto/tests/target_spec.json` 中
  `RuntimeService.BindAdapter` 也是 `not_implemented`。但 target Control 源码确实处理该路由
  （`control/api/src/target/owner_gateway/accounts.cpp:25-86`），Runtime target 实现也完整
  （`core/src/application/target/runtime_resources/account_adapter.cpp:240-356`），且真实链路夹具
  `tests/architecture/bootstrap_delivery_e2e.py:338-350` 断言该 HTTP 路径成功。按仓库规则：
  **源码+真实夹具可作为“实现存在”的证据，但契约未声明前不能宣称正式可用**，结论标“需接线/待翻转”。
- 语义要点（源码核对）：
  - 允许“先绑定、后注册”的 external self-managed adapter：AdapterRecord 不存在时走
    `validate_bind_unregistered`（`account_adapter.cpp:283-291`），bootstrap 凭据即注册身份；
  - 首次绑定版本：请求必须带 `expected_version`（Control 校验 `accounts.cpp:32-35`），Runtime 对
    “已存在绑定”强制版本相等（`account_adapter.cpp:279-282`）→ 首次绑定前不得用陈旧版本重放；
  - 幂等：`Idempotency-Key` 同 key 重放恢复原 operation/delivery identity（`bootstrap_delivery_e2e.py:380-388`）；
  - 失败：400 `INVALID_ARGUMENT`（路径/body account 不一致、未知/错配 recipient）、403 `PERMISSION_DENIED`、
    409 `CONFLICT`（版本）、503/504 依赖不可用/超时。
- **首次绑定语义矛盾（新确认，P0）**：Control 目标 handler **强制要求** body 带 `expected_version`
  （`control/api/src/target/owner_gateway/accounts.cpp:32-35`：缺字段 → 400 `INVALID_ARGUMENT`），
  而 Runtime 对“全新绑定”在收到 `expected_version` 时必然 `runtime_conflict()`
  （`core/src/application/target/runtime_resources/account_adapter.cpp:279-282`：无既有 binding 时
  `!binding_value` 即冲突；OpenAPI description 却写 “writes reject missing expected_version except
  creation”）。所有通过的真实夹具都是先由 `kiarabot_postgres_runtime_bridge_seed` 预插入
  version=1 的 binding（`infrastructure/postgres/tests/runtime_bridge_seed.cpp:169`），再用
  `expected_version=1` 调 HTTP（`tests/architecture/bootstrap_delivery_e2e.py:338-350`）——**不预置
  binding 的产品路径首绑必失败**（带版本 409，不带版本 400），且 seed 被明令禁止当产品路径。
- 结论：**需接线**。四件事必须同时具备：
  1. admin 与 Control peer 在**该 account** 上的 `account.manage` 精确授权（§9 G1）；
  2. account UUID 已写入 Control bootstrap recipient registry（§3）且 Control 已受控重启；
  3. adapter instance UUID 由 supervisor 预生成并与 registry `peer_id`、`ADAPTER_INSTANCE_ID`、
     bootstrap 凭据文件名三者一致；
  4. 修复首次绑定语义（Control 允许 creation 省略 `expected_version`，或 Runtime 对“无既有 binding”
     时接受创建语义），并补 target 契约/证据测试（§9 G2）。

## 3. bootstrap recipient 登记与受控凭据交付

- 机制（源码核对）：
  - `PUT /adapter-bindings/{accountId}` 带 `bootstrap_recipient_id` 时，Runtime 在绑定同一 UoW 内签发
    credential digest + delivery intent（`account_adapter.cpp:307-330`），明文只回给 Control 一层；
  - Control 的固定 recipient sink 把明文写成绝对目录下的私有文件，随后把 no-secret report 转发 Runtime；
    report 失败时 Runtime intent 保持 PENDING，**REST 永不回显明文**
    （`control/api/src/target/owner_gateway/bootstrap.cpp:320-400`；`bootstrap_delivery_e2e.py:341-471` 覆盖
    first-issue/replay/reissue/ACK-loss/restart/泄漏扫描）；
  - 查询 `GET /accounts/{accountId}/bootstrap-deliveries/{deliveryId}` → `{"delivery": TargetBootstrapDelivery}`
    （`openapi.yaml:434-484`；target override `:6581-6587` implemented）；重发
    `POST /accounts/{accountId}/bootstrap/reissue`（`openapi.yaml:535-596`；`bootstrap.cpp:420-430`），
    body `{recipient_id, expected_credential_version}`；旧版本撤销、版本+1（`bootstrap_delivery_e2e.py:418-470`）。
  - 文件名与权限：exact recipient 用 `peer_id` 命名 `<adapter_instance_id>.bootstrap`，kind-level recipient
    用交付资源 id 命名 `<instance_id>.bootstrap`（`control/api/src/target/secret_file_delivery.cpp:345-362`）；
    文件 0600、单链接、目录 0700/属主 self（同文件 `:100-150`）。
  - registry 文件由 Control 启动时一次性加载：`core/src/runtime/platform/service_config.cpp:496`（配置键
    `control_api.secret_delivery_recipients`）、`control/api/src/target/https_endpoint.cpp:343-352`
    （registry 非法直接启动失败，不静默禁用）。schema 见 `bootstrap_delivery_e2e.py:164-189` 与
    `owner_gateway/bootstrap.cpp:210-330`（`schema:1` + `recipients[]`：`recipient_id/resource_kind/
    resource_id?/peer_id?/directory/owner:"uid:gid"`，最多 127 条）。
- 结论：**交付机制可用，登记是缺口**：没有“登记 recipient”的 Control API/CLI，只能写离线 registry 文件后
  `publish-configs + stop/start Control`（`docs/plans/cross-platform-launcher.md:311-324` 已明确首期接受
  受控重启与短暂重登录）。届时 admin 需重新登录（session 不跨 Control 重启）。
- 最小补齐（本任务内）：`messaging.py` 生成/追加 registry、调用 Control 重启钩子、然后记录
  “delivery.state=PENDING/DELIVERED/UNKNOWN” 并严格按稳定错误码处理；产生新 credential 的 reissue 只在
  明文确实丢失时使用。长期任务：Control 提供 recipient 登记/重载 API（下一轮 C++）。

## 4. Adapter 启动注入与 readiness

- 官方注入（真实夹具 `tests/architecture/p07_adapter_e2e.py:419-436`）：
  `BRIDGE_ENDPOINT`、`BRIDGE_CA_FILE`、`BRIDGE_BOOTSTRAP_CREDENTIAL_FILE`、`ADAPTER_INSTANCE_ID`、
  `ACCOUNT_ID`、`ONEBOT_SELF_ID`、`ONEBOT_WS_URL`、`ONEBOT_ACCESS_TOKEN`、`OUTBOX_PATH`、
  `HEALTH_PORT`（可选，默认 8081）；进程入口 `python -m kiarabot_adapter_nonebot`，
  `PYTHONPATH=adapters/nonebot/src:sdk/python/build/generated`（p07 用 repo venv；桌面统一用
  `adapters/nonebot/.venv/bin/python`）。
- 源码：`bridge.py:321-344` 严格读取上述前 5 个 Bridge 变量（未知/缺失即 `INVALID_ARGUMENT`，无兼容模式）；
  `__main__.py:33-113` 绑定 OneBot/账号、健康服务、outbox；readiness 语义
  `ready = authorized && platform_connected`（`__main__.py:90-100`），`GET /health/ready` 才是“可用”，
  HTTP 200 之外必须看 `components`。
- 结论：**可用**（`adapter.py` 已实现注入 + 真实 readiness 探测 + 停止清理 + 秘密不落 argv/日志）。
- 缺口：**OneBot Token 目前只能走环境变量**（`__main__.py:36` 读 `ONEBOT_ACCESS_TOKEN`；`bridge.py` 无
  token-file 装载），桌面计划 §7.4(8) 要求“Token 优先新增文件装载支持或复用容器 entrypoint”。
  本次 `adapter.py` 用受控进程环境注入（不写 argv/不写日志），并把 token 文件读取留给调用方；
  若要彻底消除环境变量可见性，需要 adapter 代码增加 `ONEBOT_ACCESS_TOKEN_FILE`（下一轮 Python 任务，不在本任务写范围）。

## 5. 插件安装/实例/启用

- 创建安装：`POST /api/v1/installations`（`openapi.yaml:1605-1658`，`plugin.manage`，target override
  implemented `:6924`），body `{catalog, plugin_type_id, manifest}`，响应 `{"installation": ...}`
  （实例见 `control/api/tests/architecture/auth_https_test.py:409-417`）。Runtime 存储的
  `installation.manifest` 是请求里的 protobuf 规范化 bytes（`runtime_resources/instances.cpp:44-90`）。
- 创建实例：`POST /api/v1/installations/{installationId}/instances`（`openapi.yaml:1677-1729`；target
  implemented `:6925`），managed 实例必须给 `host_id`，外部托管用 `externally_managed=true`
  （schema 描述 + `owner_gateway/instances.cpp:112-166`）；可带 `bootstrap_recipient_id`（kind-level
  INSTANCE recipient 预校验，`instances.cpp:100-110`）。
- 启用/停止：`PUT /installations/{installationId}/instances/{instanceId}/plugin-state`（`openapi.yaml:1869-1920`，
  body `{installation_id, instance_id, desired: DESIRED_RUNNING|DESIRED_STOPPED, expected_version}`）与
  `PUT /instances/{instanceId}/desired-state`；两者 target 契约 **not_implemented**（未在 overrides），
  但 target 源码存在（`owner_gateway/instances.cpp:138-250 / 331-400`）。Runtime 的
  `SetDesiredState` 只保存意图并在同一 UoW 里为 hosted instance 入队 HostCommand
  （`runtime_resources/instances.cpp:317-380`、`host_command_snapshot.cpp:27-90`），**不伪造进程已启动**。
- 白名单/启用旧路由：`/api/v1/plugins/{pluginId}/enable|disable`（`openapi.yaml:900-933`）属于历史
  reference 路由，target 无对应 handler（`control/api/src/target/owner_gateway/` 无 plugins 路由）。
  面板必须改用 instance/plugin-state。
- **Runtime→Host 命令缺部署映射（新确认，P0）**：`enqueue_host_command` 只写
  `host_id/instance/installation/package_sha256/payload_sha256/desired*`，**不写** `launch_profile`、
  `environment_names`、`arguments`（`core/src/application/target/runtime_resources/host_command_snapshot.cpp:27-90`，
  源码注释自述“until the P08 deployment mapping lands ... launch_profile is left empty”）；
  Host 在 `resolve_locked` 要求 `launch_profile` 非空且 package/profile 匹配
  （`core/src/application/target/host_service.cpp:243-268`），子进程环境只由命令的
  `environment_names` 生成（同文件 `:270-300`，凭据变量也只在该列表里出现时才注入）。
  因此即使授权/Host 配置全部就绪，target Runtime 下发的 apply 命令也会被 Host 拒绝（INVALID_ARGUMENT/
  CAPABILITY_NOT_SUPPORTED），插件进程不会启动；p08 夹具是靠 SQL 直接插入带
  `launch_profile/environment_names/arguments` 的 `host_commands` 才能跑通
  （`tests/architecture/p08_managed_host_e2e.py:326-350`）。
- 结论：**需接线**。创建可用；启用链路依赖 §9 G1 的 instance 精确授权、Host 身份/allowlist（§6）、
  “installation manifest 摘要 = Host package sha256”的部署对齐（`runtime_resources/instances.cpp:48-73`
  存 manifest bytes；`host_command_snapshot.cpp:44-73` 以 `sha256(installation.manifest)` 作为 Host
  package sha 下发）以及 §9 G5 的 Runtime→Host 部署映射。本任务 `plugin.py` 负责登记本地插件包、
  计算该 sha256、调 Control 创建/启用，并输出 Host 配置片段；被 G1/G5 挡住时按稳定错误码报告，不静默降级。
- 离线替代（trial-only，明确标注）：`plugin.py --trial-lock` 只做**本地**包登记/校验/launch profile 生成，
  不写 Runtime/Control；任何“已启用”结论必须来自 plugin-state 响应 + Host 进程观测，不得由本地文件推断。

## 6. Host 启动与插件托管

- 配置契约（`core/src/runtime/platform/service_config.cpp:277-330` 严格 key 集）：
  `schema_version`、`service:"plugin-host"`、`probe_listen`、`grpc_listen`、
  `tls{certificate_file,private_key_file,ca_file}`、`identity_endpoint`、`host{host_id, sqlite_path,
  runtime_endpoint, credential_directory, packages[], profiles[], environment{}}`；
  `packages[]={plugin_type_id, root, sha256, launch_profile, allowed_argument_names}`，
  `profiles[]={name, executable, fixed_arguments, allowed_environment_names, credential_environment}`。
  真实实例：`tests/architecture/p08_managed_host_e2e.py:164-240`（SDK 子进程 + credential 注入）、
  `tests/architecture/p12_host_real_chain_e2e.py:291-330`（Runtime `hosts` allowlist + host 配置）。
- 启动/readiness：`kiarabot-plugin-host --config <host.json>`，stdout 首行聚合启动字段
  （`core/src/runtime/platform/service_process.cpp:279-291`：`probe_port=`、`grpc_port=`、`bridge_port=`），
  probe 端口提供 `/health/live`、`/health/ready`；停止用 SIGTERM 等待退出。
- 插件进程托管：Host 按 package sha/launch profile 启动子进程，凭据文件
  `<credential_directory>/<instance_id>.bootstrap` 以 `KIARABOT_PLUGIN_BOOTSTRAP` 注入
  （`core/app/host_composition.cpp:150-215`、`p08_managed_host_e2e.py:177-218`）；Host 日志不得含明文
  （`p08_managed_host_e2e.py:396-401` 断言）。Host SQLite journal=`command_journal/
  managed_executions/execution_observations`（`p08_managed_host_e2e.py:389-470`）。
- 结论：**需接线**。Host 本体可启动（`host.py` 生成配置+启动+探测）；业务闭环还缺：
  1. Runtime config `hosts:[{host_id, certificate_sha256}]`（`service_config.cpp:892-896`）与 Host 叶证书；
  2. Control `control_api.host_endpoint`/`host_endpoints`（`service_config.cpp:458-508`）用于 Host 管理链；
  3. Identity enrollment 的 host peer（`host_id` 独立于 principal，`core/tests/platform/identity_bootstrap_test.py:141-186`）；
  4. 插件 instance 的 kind-level recipient（§3）；
  5. `installation.manifest` 摘要与 host package sha 的对齐由 deployment 侧保证（§5）。
- 本次实现：`host.py` 从 `desktop-stack` 安装状态读 CA/host 证书/endpoint，生成 `<data>/config/host.json`
  （private 0600），启动/停止 Host，probe readiness；不启动 Host 的第二 supervisor。

## 7. ActionPolicy / 白名单 / 测试会话试运行

- ActionPolicy：`GET/PUT /api/v1/accounts/{accountId}/action-policy`（`openapi.yaml:2321-2425`，target
  overrides `getActionPolicy/updateActionPolicy=implemented`，`contract_status.json:6915-6916`）；
  handler `owner_gateway/accounts.cpp:107-153`；body 形状（`owner_gateway_test.cpp:816-822`）：
  `{"policy":{"account_id","mute_enabled","kick_enabled","allowed_group_ids":[...],"mute_daily_budget",
  "kick_daily_budget","version"},"expected_version":string}`，`PUT` 需要幂等键。
- 白名单：没有独立“白名单”API；群白名单由 `policy.allowed_group_ids` 表达（策略执行在
  `core/src/application/action_router.cpp`，见 `contract_status.json` 的
  `evidence["semantic.action.deadline_max_300s"]` 等同文件项）。策略只管 Action 是否放行，不替代
  事件订阅/插件授权。
- 试运行：**未实现**。OpenAPI 无 dry-run/simulate/test-session 操作；`/api/v1/actions/*` 只查/取消已存在
  Action（`openapi.yaml:1199-1236`），没有任何“只验证不发送”的入口。计划 §7.4(9) 要求“用户指定测试会话
  并主动点击试运行，验证事件入站和一次回复；连接诊断本身不自动发消息”——这需要产品层新增一个受控
  trial 流程（可以用“真实入站事件 + 真实一次回复 + 明确确认”实现，但没有 API 可预演），或新增
  OpenAPI 操作（下一轮 C++/API 任务）。
- 结论：**部分可用**；白名单可用；试运行未实现，本次 `messaging.py` 不提供“假成功”，只提供
  “等待指定会话事件 → 观察 Action 终态”的真实观测。

## 8. 真实 QQ / NapCat

- 现状：`scripts/local/napcat.py` 提供 colima profile + docker 容器（`mlikiowa/napcat-docker`，锁定
  digest）、`127.0.0.1:6099` WebUI + `127.0.0.1:3001` OneBot WS、owner label 防接管、token/WebUI 密码
  0600 文件、`get_login_info/get_status` 只读诊断（`:100-128`）；本机 `data/napcat-qq` 已有该布局
  （`container/`、`onebot-token`、`webui-password`、`owner.json`、`vm.json`、`image-lock.json`）。
- 本任务：`scripts/desktop/napcat.py` 独立实现（不 import/不改 `scripts/local`），沿用：
  profile `kiarabot-<owner 前 8 位>`、容器标签 `io.kiarabot.napcat-owner`、仅回环发布
  `127.0.0.1:6099/3001`、宿主目录 0700、token/webui 密码 0600、`get_login_info/get_status` 只读、
  `stop` 保留数据；**不代替用户扫码登录**，WebUI 可用≠QQ 在线。
- 结论：**可用（连接已有实例/托管容器 setup 到待扫码）**。真实 QQ 闭环需人工扫码 + 指定测试会话；
  CI 不发送外部消息（计划 §10 L2 验收要求）。
- 风险：NapCat 分发/许可证限制（计划 §7.2）；容器网络 `127.0.0.1` 语义（计划 §7.4 末尾）；QQ 登录失效
  需用户重新认证。adapter 与容器同机回环可用，非同一网络命名空间时必须逐平台验证 host gateway。

## 9. 横向缺口（按阻塞顺序）

### G1（P0，硬阻塞）新建资源的“精确子资源授权”无在线登记路径
- 事实：Identity 的写权限接口 `SetAssignment/RevokeAssignment/ListAssignments` 在 target 源码与
  proto 均已实现（`core/src/runtime/platform/identity_rpc.cpp:1760-1838`；`proto/tests/target_spec.json`
  IdentityService.SetAssignment=implemented），但 **Control target 端没有 `/api/v1/assignments` 路由**
  （`grep -rn '/api/v1/assignments' control/api/src` 无命中；`control/api/src/target/owner_gateway/` 只有
  principals 只读），面板也没有对应调用。
- 且 domain 规则要求“改授权者必须在被管理资源上已有 `identity.assignment.manage`”
  （`core/include/kiarabot/core/domain/target/identity_policy.hpp:390-413`）。初始 bootstrap 的 admin
  只有自身 principal 作用域（`core/tests/platform/identity_bootstrap_test.py:120-130`），Control peer 同理
  （`:123-130`）。创建 account/installation/instance 后才得到服务端 UUID，**不可能在一次性 bootstrap
  enrollment 里预置**其精确授权。
- 后果（源码路径可推导，待真实栈复核）：`PUT /adapter-bindings/{account}` → Identity 委托
  `account.manage/account` 失败 → 403 `PERMISSION_DENIED`；`GET .../bootstrap-deliveries/...` 需要
  `resource.read/account` → 403；`PUT .../plugin-state` 需要 `plugin.manage/instance` → 403。即使用
  seed/测试夹具绕过的链路（bootstrap_delivery_e2e/p07/p08 都手工追加 enrollment 授权）**不能当产品路径**
  （计划 §5.1(6) 明确禁止）。
- 最小补齐（下一轮 C++/API，建议拆 2 条）：
  1. Control owner_gateway 增加 assignments 管理转发：`POST /api/v1/assignments`、
     `DELETE /api/v1/assignments/{assignmentId}`、`GET /api/v1/assignments?scope=...`，授权模型需与
     Identity 的 `identity.assignment.manage` 对齐；同时补 OpenAPI/registry/契约测试（target evidence）。
  2. 安装期授权设计：让 admin/control 能对“安装实例未来创建的同类资源”授权，二选一：
     (a) 新增受控离线 `kiarabot-identity-admin` 工具（非一次性、非 RPC，安装器专用，审计/幂等/权限边界明确）；
     (b) 扩展开机 enrollment 的“目录级”授权语义（catalog 子资源可被管理），但这是安全模型变更，
     需 human 决策，不允许静默放宽。**在补齐前，L2 的真实业务闭环无法完成。**

### G2（P0）首次 Adapter 绑定语义矛盾（Control 强制 expected_version vs Runtime 创建冲突）
- Control 目标 handler 拒绝缺失 `expected_version`（`control/api/src/target/owner_gateway/accounts.cpp:32-35`），
  Runtime 对无既有 binding 的 account 在收到版本时返回 `CONFLICT`
  （`core/src/application/target/runtime_resources/account_adapter.cpp:279-282`）。干净安装没有 binding，
  所以产品路径首绑不是 400 就是 409；真实夹具全都靠 seed 预插 binding
  （`infrastructure/postgres/tests/runtime_bridge_seed.cpp:169` + `bootstrap_delivery_e2e.py:338-350`）。
- 最小补齐：Control 对 creation 允许省略 `expected_version`（OpenAPI 已如此描述），Runtime 在
  “无既有 binding 且带版本”时按创建语义处理或明确返回可操作错误；补 target scope 契约翻转与真实
  e2e（不允许 seed），并同步 OpenAPI/registry 证据。

### G3（P0）Control↔Runtime owner 通道缺配置
- `control_api.runtime_endpoint` 已有（W2-01 config），但 Runtime 侧需要 `control_runtime_peers`
  （Control 叶证书 sha256 allowlist，`core/src/runtime/platform/service_config.cpp:905-910`）才能接受
  Control 的 owner mTLS 调用；缺省时 owner 调用失败（UNAUTHENTICATED/PERMISSION_DENIED）。
- 已向 W2-01 提出：安装生成 `control_runtime_peers`、Runtime `hosts` allowlist、`bridge_listen`
  （Adapter 正向桥；启动 stdout 有 `bridge_port`，`service_rpc.cpp:138-154`）。

### G4（P1）bootstrap recipient 登记只能离线 + 重启
- 无 API；registry 在 Control 启动时加载且非法直接失败（`https_endpoint.cpp:343-352`）。桌面流程必须
  接受“写 registry → publish-configs → stop/start Control → 重新登录”的受控序列（计划 §7.4(5) 已接受）。
- 最小补齐：Control 增加受控 registry reload/登记接口（与 G1 同批），或 W2-01 提供 overlay+受控重启原语
  （desktop-stack 已承诺 overlay 机制）。

### G5（P1）Runtime→Host 命令缺部署映射（launch_profile/environment_names/arguments）
- 见 §5：`host_command_snapshot.cpp:27-90` 不写这三项，Host `resolve_locked`
  （`host_service.cpp:243-268`）拒绝空 launch profile，子进程环境也拿不到部署变量与
  `KIARABOT_PLUGIN_BOOTSTRAP`。p08 用 SQL 注入命令字段才通过（`p08_managed_host_e2e.py:326-350`）。
- 最小补齐：Runtime 增加部署映射来源（installation/manifest 携带 launch profile 或 Control/Host
  部署配置登记 API），补齐 host command 的 `launch_profile/environment_names/arguments`；在此之前
  Host 侧能力就绪但 target 启用链不可用。本任务 `host.py` 已生成正确的 Host 配置供该映射对齐。

### G6（P1）Adapter OneBot Token 只支持环境变量
- `adapters/nonebot/src/kiarabot_adapter_nonebot/__main__.py:36` 只读 `ONEBOT_ACCESS_TOKEN`；
  桌面计划要求文件装载（计划 §7.4(8)）。本任务 `adapter.py` 通过受控环境注入规避泄露，但环境变量对同用户
  进程可见。最小补齐：adapter `__main__.py` 增加 `ONEBOT_ACCESS_TOKEN_FILE`（0600、非符号链接、0600 校验），
  复用 `bridge.py` 的安全文件读取实现；需同步 adapter 测试与模块文档。

### G7（P1）插件启用链的 package sha 部署对齐
- Runtime 下发的 HostCommand `package_sha256 = sha256(installation.manifest bytes)`，Host 只接受配置中
  `packages[].sha256` 完全一致的包（`host_command_snapshot.cpp:44-73` + `p08_managed_host_e2e.py:200-225`）。
  桌面侧必须用“发给 Runtime 的同一 protobuf manifest 的序列化 bytes”计算 sha256 并写进 Host 配置；
  否则 Host 拒绝 apply（稳定错误码，不会假成功）。本任务 `plugin.py`/`host.py` 按此实现并自检。
- `launch_profile` 目前 Core 侧为空（未映射 deployment 事实），Host 需要配置里有同名 profile；
  桌面 trial 固定单一 profile（python venv + `-m kiarabot_sdk`）。

### G8（P2）无试运行 API
- 见 §7；最小补齐：新增受控 trial（OpenAPI 新 operation 或仅 product flow：真实入站 + 单次回复 + 人工确认）。
- 本任务只做真实观测，不做假 dry-run。

### G9（P2）Host 不在 W2-01 五服务范围内
- W2-01 只启动 PG+identity/runtime/scheduler/model/control；Host 由本任务 `host.py` 启动，需要 W2-01
  暴露 Host 身份材料与 runtime allowlist（已协调）。长期 Host 应纳入统一 supervisor（L1）。

## 10. 对 W2-01（desktop-stack）的接线需求（已 send_message 协商）

1. `config/endpoints.json` 增加 `runtime_bridge`（Runtime `bridge_listen`）；`run/processes.json` 记录
   启动 stdout 的 `bridge_port`。
2. Runtime config：`bridge_listen`、`hosts:[{host_id, certificate_sha256}]`、`control_runtime_peers:[{
   certificate_sha256}]`。
3. Control config：`control_api.host_endpoint`（或 `host_endpoints`）、`control_api.secret_delivery_recipients`
   （通过 `<data>/config/deployment-overlay.json` + `publish-configs`）；registry 非空约束见 §3。
4. Identity enrollment：五类 catalog UUID + admin/control 两侧 catalog 作用域授权（accounts=
   account.manage/account.read/account.policy.read/account.policy.manage；installations=plugin.manage/
   plugin.read；instances=plugin.read；adapters=adapter.read；hosts=host.read；control catalog=
   identity.principal.read/log.read/audit.read/health.read）。
5. Host 身份材料：`secrets/tls/host.pem/.key`、`config/installation.json` 的 `host_id`、Runtime allowlist
   的 host 证书 sha256（本任务 host.py 读取）。
6. `python3 scripts/desktop/kiarabot.py status --json/smoke --data-dir <abs>` 作为联调入口。

## 11. 验证状态（本任务）

### 11.1 已实测（本次运行，2026-11-08）

- **fake OneBot 闭环（CI 可跑，无需 QQ/PG/C++）**：
  `python3 scripts/desktop/tests/e2e_fake_onebot.py` → exit 0，输出摘要：
  `outcome=ok, closed_loop=true, elapsed_seconds≈18.8`；链路为
  fake OneBot WS → 真实 adapter 子进程（adapter.py 启动，readiness `{"state":"READY",
  core/authorization/platform=HEALTHY}`）→ AdapterBridge fixture（bootstrap 凭据文件认证 + event ACK）
  → 真实 `plugins/local-reply` + 真实 SDK Runner（PluginBridge fixture，`action.result.v1`）→
  `action_query(NOT_FOUND)` → 一次 `submit_action` → adapter 执行 → fake 平台收到
  `send_group_msg` 文本 `收到：hello-desktop`；adapter 侧 ActionResult `SUCCEEDED` +
  `EXECUTION_KNOWN_SUCCEEDED`；`plugin_action_requests=["action_query","action"]`、单次平台调用。
  说明：两个 Runtime bridge 是 adapter/SDK 项目自带的协议夹具，除它们之外（adapter、插件、SDK、
  OneBot 协议、Action 编解码、凭据文件路径）都是真实实现。
- **单元测试**：`python3 -m unittest discover -s scripts/desktop/tests -p 'test_*.py'` →
  52 tests, OK（2 skipped：本机装有 docker CLI，跳过“无 docker”分支）。覆盖：
  messaging 的登录/catalog/幂等键只对可重试稳定码重放/稳定错误体/202 不算完成/registry 原子写与 0700；
  adapter 的 P07 环境变量/环境隔离/repr 不含 token/文件权限/readiness 200+READY 与 503 区分；
  plugin 的 canonical PluginManifest 序列化与真实 protobuf 序列化逐字节一致/local-reply 摘要/
  非法 manifest 拒绝/registry 幂等与 0600；host 的严格 plugin-host schema/profile 凭据变量/
  journal 计数/端口复用；napcat 的 0700/0600 布局、OneBot 配置、owner profile、docker env 隔离、
  describe 不泄密、无 docker 稳定码。
- **真实目标栈联调（W2-01 install 完成后实跑，2026-11-08）**：见 11.2，命中的失败点与源码预判一致。

### 11.2 真实目标栈联调结果（本次真实运行）

运行方式：`python3 scripts/desktop/kiarabot.py start`（identity/runtime/scheduler/model/control/gateway
全部 ready）→ 本文档实现的命令逐条执行（命令均为产品路径，未使用 seed/SQL）。

| 步骤 | 命令/操作 | 真实结果 |
|------|-----------|----------|
| Control 登录 + 健康 | `python3 scripts/desktop/messaging.py status` | login 200；`GET /api/v1/health` 200，state=DEGRADED（model DEGRADED，其余 HEALTHY） |
| 发现安装材料 | 同上 | CA/admin 密码/5 个 catalog UUID/host_id/runtime bridge=127.0.0.1:56013 全部读到 |
| 创建 QQ 账号 | `messaging.py create-account --platform-account-id 10001` | **200**，account_id=`8823b075-3acf-4d00-887d-1bdc8cb12452`（§1 可用） |
| 写固定 recipient + 受控重启 | `messaging.py register-recipient ... --apply-restart` | 写 registry 0600（kind-level instance + exact adapter 两条）；`publish-configs`+`stop`+`start` 全部 rc=0，control.json 指向该 registry（§3 机制可用） |
| 首次绑定（带 version+recipient） | `messaging.py bind-adapter --expected-version 1 --bootstrap-recipient-id ...` | **403 `PERMISSION_DENIED`**，request_id=`7e072ae4-750f-4bfc-976d-7a9b554e0d88`（**G1**：新 account 无精确授权；registry 已加载，失败在 Identity 委托） |
| 首次绑定（无 version，creation 语义） | `messaging.py bind-adapter` | **400 `INVALID_ARGUMENT`**，request_id=`d86c32c5-ad69-44b6-86df-c11c4edd262c`（**G2**：Control 强制 expected_version；带版本又会先撞 G1） |
| 创建插件安装 | `plugin.py --plugin-root plugins/local-reply install` | **200**，installation_id=`75ccd806-e5c9-4fb7-9b7e-7621e1fc9a6a`，canonical package sha256=`42280d53…`（§5 创建可用） |
| 创建插件实例 | `plugin.py instance --installation-id ...` | **403 `PERMISSION_DENIED`**，request_id=`2371ff86-dcaa-4ec2-8c1f-8b09991180a0`（**G1**：installation 精确 scope） |
| 列表安装 | `messaging.py list installations` | 200 但 items 为空（catalog 目录授权存在、子资源未授权 → 按契约过滤；管理员连自己刚创建的安装都看不到） |
| Host 启动（真实 Runtime） | `plugin.py package` → `host.py config` → `host.py start` | Host pid 97431 启动，真实 readiness `{"state":"HEALTHY"}`（HostBridge mTLS + Identity host 身份 + Runtime `hosts` allowlist 全通）；SQLite journal 建表 10 张；`host.py stop` 干净退出。插件 apply 仍受 G1/G5 阻塞。 |
| Adapter 真实启动 | 未执行 | 无 bootstrap 凭据（bind 403 使交付不可能），按“不伪造成功”原则记录为阻塞链 |
| 关闭 | `kiarabot.py stop` | 全部服务 + gateway + postgres 干净停止 |

结论：**创建类 API、bootstrap 交付查询/重发、Control 登录、recipient registry+受控重启、HostBridge
注册链路在真实目标栈上均可用；业务闭环卡在两个 P0：G1（新建资源无在线精确授权）与 G2（首绑语义
矛盾），启用链另有 G5（Runtime→Host 命令缺部署映射）。** 下一轮最小 C++/API 任务见 §9 G1/G2/G5；
每项都必须补 target 契约翻转 + 真实 e2e 证据（不得用 seed 预置）。

### 11.3 未验证/后续

- 已实现并可离线验证：`messaging.py`（Control HTTPS 客户端：登录/账号/绑定/delivery/reissue/安装/实例/
  启用/策略；严格 stable code 与幂等键）、`adapter.py`（p07 环境变量注入、秘密文件、readiness、停止）、
  `plugin.py`（包登记/manifest sha/install/instance/enable/离线 trial 校验）、`host.py`（Host 配置生成/
  启动/停止/readiness/SQLite journal 探测）、`napcat.py`（colima/docker 驱动与只读诊断）、
  `tests/e2e_fake_onebot.py`（本机 WS 假平台 → 真实 Adapter 进程 → 插件 Action → 假平台收到回复）。
- 真实目标栈联调：待 W2-01 `install/start` 可用后执行，并按“HTTP status + stable code + 日志行”记录
  第一个失败点；若命中 §9 G1，记录为已知阻塞而不是伪造通过。
- 未验证：真实 QQ 扫码、三平台、证书轮换/升级/备份、容器网络命名空间差异（见计划 L2/L3 范围）。

## 12. 文档影响与不修改声明

- 本文件只新增缺口报告；不改 `api/`、`proto/`、`docs/spec/*`、模块文档或测试。
- 契约矛盾（OpenAPI `x-contract-status` 与 registry target overrides 不一致）按计划 §2 的要求**只报告不修**；
  是否翻转 target 状态属于契约任务，需以真实 target 证据测试为前提。
- 任何新增 API（§9 G1/G4/G8）都需要先改 OpenAPI/proto 唯一来源再实现，不属于本任务写范围。
