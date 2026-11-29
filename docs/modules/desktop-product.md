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
trust-ca；plugin-list/import/enable/disable/uninstall/config；model-config；
qq-detect/install/start/stop/status/connect/login-view/logout；message-list。

* install可接收password（8–128字符，无换行），部署自有PostgreSQL、TLS、五服务和gateway。
  Bundle安装及doctor验证完整资源清单hash，失败定位资源路径并拒绝继续。
* status给出installed/running/gateway_url/services和当前本地登记。插件列表另外查询Runtime。
  start重新发布资源绝对路径，支持应用搬移或覆盖升级，保留数据目录与业务ID。
  `qq` 是保存的绑定；`qq_connection.connected` 只有本实例拥有的 adapter 进程运行且
  readiness.ready=true 才成立，不把保存的号码或 QQ 登录状态当作业务连接成功。
* stop即使安装未完成也尽力停止可证明属于本实例的组件。正常关闭先提交插件Stopped、
  等待正式Runtime查询所返回持久Host成功停止回执，再停止Host/adapter/QQ和服务。
  本地用户启用意图仍保留，下次start在Host就绪后恢复Running。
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
  停止固定回复实例。普通文本交给AI，`/remind`等其他命令仍交给相应插件；外部模型调用失败
  保留失败诊断，不重复调用模型或额外发送固定回复来掩盖失败。
* qq-connect可空对象连接内置QQ已登录实例，或输入 `{account_id,ws_url,token}` 接现有OneBot。
  URL禁止内嵌秘密与查询字符串；account_id数字。首次连接用官方公共API和离线授权CLI完成
  账号、适配器与绑定。真实QQ登录/发消息由用户验收。
  每个 QQ 使用独立的 `product-qq-<账号SHA256>.json` 配置回执；旧 trial-chain 回执只迁移给
  platform_account_id 相同的账号，防止切换后复用旧账号/适配器资源。
  显式连接时为管理员及 Control 添加当前 ACCOUNT 的 `message.read`，不改默认角色。
* qq-logout先持久保存绑定 enabled=false，再停止本实例 adapter，最后重启私有 QQ 回到扫码。
  停止失败返回原错误，禁用意图仍保留，start 不会重新启动旧 adapter；绑定事实与历史保留。
  旧账号未退出时连接不同号码返回 `account_switch_requires_logout`。桌面观察到新登录号码后
  按用户授权自动调用qq-connect；失败只尝试一次并显示重试，退出中的旧在线快照不触发重连。
* message-list输入方向、状态、conversation_id、limit（1–100，默认50）与cursor，
  只查询当前保存绑定的资源，通过正式 Control GET messages API获取最近七天记录；
  不采信调用者传入的 account_id、不读业务库、不在读取时自动授予权限。
  无绑定返回空页及 qq_not_connected；保留绑定但断开时仍可查询历史。响应补充绑定的
  QQ号码和当前connected，行内account_id仍是正式Core资源UUID。正文仅留在专用本机视图，
  不进入诊断导出；完整字段和错误语义以OpenAPI为准。
* qq-connect在启动adapter前确保一个默认回复模式：无已配置模型时自动导入并启用固定回复，
  已配置模型时使用AI自动回复。两者通过正式插件生命周期切换，先停止原处理器再启用替代者；
  替代者失败时停止它并恢复原模式，不同时启用两种普通消息回复。当前QQ号作为self_user_id
  配置防止自身消息回环，切换账号时更新。启动已有绑定也校准模式。
  status.reply_mode返回mode/label/ready及可选错误码；ready依据Runtime注册状态与配置Applied，
  不表示真实QQ对端已收到或外部AI供应商已验证。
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
