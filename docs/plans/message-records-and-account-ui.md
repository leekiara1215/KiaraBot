# 消息记录与账号状态补全（2026-11-29）

用户要求显示实际登录/连接的 QQ 号码、登录和适配器状态、退出登录并重新扫码；同时补齐
收到与发出消息的记录界面。当前无回复的已确认原因是 QQ 已登录但尚未配置账号/适配器绑定。
隐藏 Dock 图标已在宿主生成逻辑及当前安装中生效（LSUIElement=true，运行策略 Accessory）。

## 分层与修改范围

- Runtime/PG/proto：由 Runtime 定义消息历史查询端口，PostgreSQL 适配器读取已持久的统一
  EventEnvelope/ActionEnvelope，RPC 精确 ACCOUNT + message.read 授权；不新增平台原始对象。
- Control/API：新增 GET /api/v1/accounts/{account_id}/messages，转发正式 Runtime RPC；
  游标、过滤与页大小由 owner 校验。默认角色不扩大权限；现有 WS 仍只传元数据。
- 桌面产品：固定 message-list/qq-logout 动作；消息数据只经 Control API；已连接账号由
  本机管理员的显式精确资源授权读取。登录状态与适配器当前 readiness 分开。
- 桌面 UI：QQ 号码/昵称、当前登录、当前连接、退出按钮；消息方向、会话、正文、真实发送
  状态、分页与刷新。文本转义，不自动加载消息内远程资源，不将 accepted/unknown 当成送达。

允许修改以上模块及直接相关测试/文档。数据库 schema 不必迁移，控制台和普通诊断不记录
消息正文；没有数据时显示空结果，从接入后 Core 实际接收/执行的记录开始。

## 输入输出与验收

历史接口支持方向、状态、会话、limit<=100、绑定账号与过滤条件的 cursor，返回最近七天
记录。持久层“至少保留七天”的恢复约定不改。退出结束私有 QQ 连接并回到扫码，保留本机
数据，不更改系统 QQ；当前登录账号必须可见，适配器断开或未就绪不得显示已连接。

验收包括精确授权拒绝/跨账号隔离、稳定分页与过滤、接收/发送终态和未知状态、XSS 文本、
未接入空状态、账号切换的本地状态隔离、退出后不自动重连旧适配器；真实用户收发由用户执行。
相关 C++ 构建/CTest、Python pytest、协议/API校验、Rust/UI测试和实际桌面验证由集成者完成。

用户后续明确要求扫码成功后自动接入：桌面观察到online+self_id后自动连接一次，失败显示
重试；退出期间暂停自动接入，必须观察到新扫码状态才重新允许。Product在adapter启动前
确保默认固定回复插件已注册且配置Applied；模型配置完成后切换为AI普通文本回复，先停止
固定回复避免重复。模式切换失败恢复原处理器；AI供应商失败不重复收费调用或伪装成功。
新增插件auto_reply/self_user_id配置同步bundled-plugins文档并补单元与本地供应商闭环验证。

## 文档影响

同步 proto/runtime、OpenAPI、core-runtime/infrastructure/control-api、desktop-product/
desktop-qq/desktop-shell 和架构增量。本机历史消息的新只读契约独立于既有 WS，
不改 AsyncAPI 的正文禁止约定、不改消息发送协议或原有字段编号、不改受保护文档清单。
校验包括 descriptor/target API 检查、依赖边界、文档链接、各模块测试与 git diff --check。
