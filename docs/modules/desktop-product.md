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
qq-detect/install/start/stop/status/connect/login-view。

* install可接收password（8–128字符，无换行），部署自有PostgreSQL、TLS、五服务和gateway。
  Bundle安装及doctor验证完整资源清单hash，失败定位资源路径并拒绝继续。
* status给出installed/running/gateway_url/services和当前本地登记。插件列表另外查询Runtime。
  start重新发布资源绝对路径，支持应用搬移或覆盖升级，保留数据目录与业务ID。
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
* qq-connect可空对象连接内置QQ已登录实例，或输入 `{account_id,ws_url,token}` 接现有OneBot。
  URL禁止内嵌秘密与查询字符串；account_id数字。首次连接用官方公共API和离线授权CLI完成
  账号、适配器与绑定。真实QQ登录/发消息由用户验收。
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
