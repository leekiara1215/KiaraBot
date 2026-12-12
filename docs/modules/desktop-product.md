# macOS 内测产品运维接口

本模块属于外层 Launcher 运维，不承载业务规则。实现文件为
`scripts/desktop/product.py`、`delegations.py` 及已有安装、Host、adapter辅助模块。
Core 的期望状态、Host进程事实、插件注册与配置ACK分别保留；受管插件仅由Plugin Host执行。
不使用Docker，不在桌面运维代码内写业务SQL，不向UI提供任意命令执行能力。

## 本地IPC

固定入口 `python product.py ACTION --data-dir PATH`。stdin接收不超过1MiB的JSON对象；
stdout始终只有一个 `{ok,code,data,message?}` JSON对象。秘密不得放argv。
状态0成功、1失败、3需处理；`ok:false`不能被UI当作已完成。
同一实例变更通过非阻塞flock互斥，冲突返回 `operation_in_progress`。

动作：status、install、start、stop、doctor、diagnostics、backup、restore、admin-password、
trust-ca；plugin-list/import/enable/disable/uninstall/config；model-config、model-status、model-catalog；
qq-detect/install/start/stop/status/connect/login-view/logout；qq-save-adapter、
qq-start-adapter、qq-stop-adapter；message-list。

* install可接收password（8–128字符，无换行），部署自有PostgreSQL、TLS、五服务和gateway。
  Bundle安装及doctor验证完整资源清单hash，失败定位资源路径并拒绝继续。
* status给出installed/running/gateway_url/services和当前本地登记。插件列表另外查询Runtime。
  start重新发布资源绝对路径，支持应用搬移或覆盖升级，保留数据目录与业务ID。
  `qq_accounts` 列出保存的 QQ、适配器配置和连接状态，`native_qq_account` 标识内置登录位置关联的账号。
  `qq/qq_connection` 为兼容默认账号视图。旧版单账号配置在读取时导入列表，下次保存时持久化，
  沿用原资源 UUID、适配器身份、历史和现有令牌。连接以自有进程和该 QQ 号码的真实 readiness 为准。
* 产品命令与插件授权续期进程复用本实例的 Control 管理员会话。同一时刻只允许一个进程
  登录或轮换令牌。访问和续期令牌保存在本机用户专用的 `run/` 目录，供并发调用复用，
  不进入备份、诊断或界面。访问令牌到期后优先续期，续期凭据失效时重新登录。
  登录或续期受限时，所有这些进程共同等待冷却结束。
* stop即使安装未完成也尽力停止可证明属于本实例的组件。正常关闭先提交插件Stopped、
  等待正式Runtime查询所返回持久Host成功停止回执，再停止Host/adapter/QQ和服务。
  本地用户启用意图仍保留，下次start在Host就绪后恢复Running。
  已处于 Stopped 的实例若仍有历史注册但缺少停止确认，会按当前版本重新提交停止并等待
  持久回执。切换与回滚仍等待确认，缺少有效回执时保持待处理。
* plugin-import输入 `{builtin:local-reply|ai-reply|reminder}` 或 `{path:目录或ZIP}`。
  根目录必须plugin.json，拒绝链接、设备、穿越、重复ZIP路径；上限64MiB/4096文件。
  副本存入私有内容寻址目录。内置实例提交有意义默认配置并等待ACK（local前缀、reminder上限、AI模型UUID）；
  未知插件无配置时保留默认行为，不制造配置字段。
  实例创建后必须确认正式bootstrap投递Delivered才启动Host；否则立即返回
  plugin_bootstrap_pending及非秘密delivery/instance/installation标识。重新导入同包复用
  确定性创建幂等key，不创建重复实例。
  版本更新暂停旧实例、登记新不可变包、建立新实例后恢复其他启用插件；已卸载同包重装
  使用新的安装幂等世代，未完成删除时拒绝重装并返回原operation。
* plugin-enable/disable/uninstall输入 `{id:installation_id}`。删除是正式异步生命周期操作；
  只有owner operation成功才标记卸载，Pending/Blocked返回可定位operation，不假装完成。
  清理期间Scheduler暂时登记Runtime证书与唯一目标instance/installation的ListTasks/CancelTask范围，
  有已连接账号时绑定真实account；完成或失败finally恢复原配置，绝不授权任意实例。
* plugin-config输入 `{id,values:{非空配置JSON对象}}`；空对象返回input_invalid。使用正式配置API提交；启用插件受控
  停止/恢复以重新协商注册快照，轮询真实Applied/Rejected事实。期望版本不能当作应用成功。插件拒绝新配置时通过相同公共API恢复上次Applied值，
  再受控重启并等待真实ACK；只有回滚Applied才报告恢复，Pending/拒绝不伪报成功。
* model-config输入 `{name,base_url,model,api_key}`。使用模型管理API配置OpenAI兼容
  chat/completions端点、秘密和启用状态，真实付费调用由用户最终验收。默认alias为default；名称作为模型元数据保留，实际model资源UUID通过插件配置传给AI实例。
  保存并启用成功后，自动准备AI回复插件、授予精确模型权限并配置 `auto_reply=true`，
  停止固定回复实例。AI 插件按消息内容判断是否自动回应，`/remind` 等其他命令仍交给相应插件；外部模型调用失败
  保留失败诊断，不重复调用模型或额外发送固定回复来掩盖失败。
  AI 回复实例经 SDK 使用实例级 `task.schedule/task.read` 进行按轮唤醒，普通来信在首条正式回复提交前可合并重写。
* model-status 输入可选 `{include_balance: boolean}`，使用本机登记的模型 UUID 通过
  Control 读取权威配置，兼容只登记 UUID 的旧版。返回 `configuration`（`alias`、
  `endpoint`、`model`、`secret_configured`）或 `null`，以及 `account_balance`
  金额列表（不可读时为空）。产品层只转发已授权的脱敏字段，查询余额复用 Model 服务中的密钥。
  读取配置遇到 Control 故障时沿用其稳定错误码，尚无已登记模型或控制端返回 NOT_FOUND 时返回空配置。
* model-switch 输入 `{model, expected_version}`，按 `model-status` 返回的版本更新当前共享模型的供应商模型 ID，
  保持资源 UUID、服务商、密钥、端点和启用状态。配置已被修改时要求重新读取。
  切换后新的模型调用读取更新后的配置，无需重启回复插件。人设及会话记忆由本机按账号和会话保存，与模型配置独立。
* 桌面受管插件的回调超时为 140 秒，容纳模型计算及随附回复插件的消息间隔。
* model-catalog 输入 `{base_url, api_key?}`，返回 `{model_ids}`。填写新密钥时由本机原生后端
  对该地址发起只读目录请求。省略密钥时只允许与当前保存端点匹配的请求，由 Model 服务使用原密钥。
  目录需使用 HTTPS 或本机回环 HTTP。缺少凭据返回 `model_catalog_key_required`，
  上游拒绝或不可用返回 `model_catalog_unavailable`。目录读取不修改保存状态。
* qq-save-adapter 输入 `{account_id,ws_url,token}` 保存外部 OneBot 配置。QQ 号是账号键，
  URL 不含内嵌凭据、查询或片段。新增须填令牌，编辑同一个外部账号可留空保留原值。
  更新配置先停止本账号适配器，保存后保持断开。令牌单独保存在账号私有文件。
* qq-start-adapter / qq-stop-adapter 输入 `{account_id}`，只启停对应适配器。首次连接经公共 API
  和离线授权工具创建账号、适配器与绑定。每账号有独立的 `product-qq-<账号SHA256>.json` 回执，
  旧 trial-chain 回执只迁移给同号码。首次连接为管理员及 Control 授予精确 ACCOUNT 的
  `message.read`，没有默认角色变更。全局启动恢复启用的适配器，关闭停止所有自有适配器。
* qq-connect 输入 `{native:true,account_id,automatic}` 接内置 QQ，重新核对在线号码。
  不同号码返回 `qq_login_mismatch`。自动接入保留同一号码的外部配置和主动断开状态，
  用户可手动重新接入。兼容空对象接内置 QQ，以及旧的外部保存并连接输入。
  qq-logout 只关闭内置 QQ 对应的 adapter，再重启私有 QQ 返回二维码。外部账号继续运行。
* message-list 输入可选 QQ 号码 `account_id`、方向、状态、conversation_id、limit（1–100，
  默认50）与 cursor。已存账号映射到其 Core UUID，经正式 Control GET messages API 读取
  最近七天。未知号码返回 `qq_account_not_found`，只有省略账号才用兼容默认值。未完成首连
  的账号返回空页，已连过的账号断开后仍可查阅。返回顶层 QQ 号码和连接状态。
* 连接在启动 adapter 前确保默认固定回复或已配置的 AI 回复就绪。切换回复插件先停原模式再启用新
  模式，失败时恢复旧模式。共享回复插件的 `self_user_ids` 覆盖已配置的机器人号码，
  避免多个机器人互相回送。入站记录仍照常保存。状态以 Runtime 注册和配置 Applied 为准。
* qq-login-view和admin-password仅显式本地请求返回秘密，禁止记录响应到日志/诊断。

## 授权与短期父委托

管理API使用本地管理员登录；精确资源授权由官方离线AssignmentsTool更新，运行期间停止
Identity/Control后执行并恢复服务。无通配scope。需要模型/任务父委托的插件另外通过正式RegisterPrincipal和RotateCredential
建立及激活INSTANCE绑定Identity主体，再用官方AssignmentsTool授其精确最小权限，
初始化授权水位；Runtime自己的启动bootstrap保持独立。配置后运行固定delegations worker，
每20秒通过官方instance-delegation-refresh实现刷新56秒以内的task/model实例父委托。
离线grant改变授权版本后，在恢复Host或启动adapter之前同步刷新，避免第一条消息使用旧proof。
凭据在内存/0600密封文件中，日志只含稳定失败类型。Runtime路径中的 `{instance_id}`
只能由已验证标准UUID替换；第三方插件实例使用同一可替换接口和独立文件。
通用Control GET资源状态尚未实现，状态确认使用Identity.IssueDelegation和Runtime.GetResourceState
正式gRPC，Control mTLS、exact resource.read，绝不旁路授权读库。

## 诊断、备份、恢复

Host通过显式白名单环境传入data/logs/plugin-events私有目录，SDK仅写稳定错误事实；
导出每实例最后一个固定operation/error_code以及格式受限trace_id，不导出事件ID或自由文本；
诊断只导出白名单状态与检查，不打包原始消息日志/令牌/模型秘密。备份必须先停止组件；
归档从创建时就是0600，包含凭据，因此必须保存在可信位置。排除运行PID、日志、短期委托、
不可变QQ组件与下载缓存。QQ只保留qq-data、work/config、两个秘密和端口配置；软链接不归档。
恢复只接受本安装ID及原数据目录备份，拒绝重复成员、路径穿越、设备、链接和额外顶层schema。
先完整解压，在通过路径/类型校验的新暂存树上设置当前有效UID/GID及700/600私有权限，
避免临时目录继承其他组导致恢复后的凭据投递校验失败；不会修复已有live不安全文件。
验证安装完成状态与必需文件，再生成救援备份，逐树rename保留旧数据，出错逆序回滚；QQ不可变组件留原位。

## 验证与范围

构建：由主代理统一 `cmake --build build/full-locked -j 4`。
Python回归：`adapters/nonebot/.venv/bin/python -m pytest -q scripts/desktop/tests/test_product.py scripts/desktop/tests/test_config.py scripts/desktop/tests/test_host.py`。
相关C++检查：p08_host_service、p05_runtime_resource_application、sealed_instance_delegation_source。
真实受管闭环使用隔离数据目录、真实PostgreSQL/五服务/Host/Python插件/adapter和本地FakeOneBot。
它证明内部协议链，不能替代真实QQ和外部收费模型验收。

文档影响：同步本文件、host/core-runtime/infrastructure模块；proto补GetResourceState精确scope
元数据及Host默认profile语义注释，不变更wire编号。未修改HTTP路由契约或SDK跨语言字段。

复跑完整产品链：
`adapters/nonebot/.venv/bin/python scripts/desktop/tests/product_e2e.py --data-dir /绝对/隔离数据目录`。
最终打包验收可加 `--resource-root /移出源码的应用.app/Contents/Resources/runtime`，驱动会从
该目录导入全部产品模块并验证来源；配合包内Python、最小PATH和空格路径证明独立运行。
Host、adapter、委托worker的Python使用 `-B -s`，不写已签名bundle字节码、不读用户site。

## 账号人设与记忆

beta.4 在首次配置账号绑定或升级后启动时，用原 Core ACCOUNT UUID 初始化
`reply-context/<UUID>/`。其中 `memory.sqlite3` 保存独立会话记忆，`personas/`
保存人设草稿及原始导入文件，`active.json` 是当前发布快照。目录和文件仅本机用户可读写。
该目录随现有停止后备份和原位恢复纳入归档。旧 QQ 配置与收发记录仍由原存储处理。

桌面白名单新增 `persona-list`、`persona-import`、`persona-save`、`persona-select`。
四者都接收明确的 QQ `account_id`，并返回 `active_id`、`active_revision` 和人设列表。
导入接收本机普通文件 `path`，最多 256 KiB。保存接收 `persona_id`、`revision` 与
`fields`，发布接收 `persona_id` 和 `revision`。应用后原子替换发布快照。保存草稿
或导入时原发布快照继续生效。冲突返回 `persona_revision_conflict`，未知文件版本返回
`persona_format_unsupported`，字段非法返回 `persona_invalid`。未完成首次接入的账号
返回 `persona_account_unavailable`。产品锁串行化写操作和首次初始化。

`reply_context.PersonaParsers` 的解码器接收文件字节，返回格式标识、规范化后的字段
和暂不支持的字段。JSON 解码器按内容及版本选择 KiaraBot JSON v1 或 Character Card
V2。扩展 YAML、PNG 等格式时可注册新的解码器，编辑和运行端继续使用统一字段。
`reply_context.ReplyContext` 运行于本机运维进程，通过私有 Unix 套接字提供
`prepare` 和 `commit`。这是桌面内测的同一系统用户信任域。SDK 封装 IPC，
AI 插件通过 SDK 使用上下文，依旧通过 Core 访问模型与发送网关。
