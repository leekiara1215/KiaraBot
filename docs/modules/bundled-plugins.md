# 随附插件

## 边界与任务范围

`plugins/local-reply`、`plugins/ai-reply`、`plugins/reminder` 是可替换的进程外插件，
由产品安装入口导入并交给 Plugin Host 管理。它们只使用 Python SDK；账号绑定、事件分发、
权限、模型凭据和任务调度分别留在所属服务，插件不访问 OneBot、数据库或模型供应商 HTTP。
本轮允许修改 Local/AI/Reminder 插件、其测试与本文；产品部署修复由启动器模块负责。

契约唯一来源仍是 `proto/`，本轮不改变协议。SDK 行为见
[Plugin SDK](plugin-sdk.md)，模型与任务所有权分别见[Model](model.md)、
[Scheduler](scheduler.md)。本文补充随附插件的用户命令与实际验收，避免把模拟平台测试
误称为真实 QQ 或外部付费模型验收。

## 命令与行为

- 固定回复：收到文本后回复已配置的 `prefix` 和原文，用于先验证消息闭环。
  仅处理普通非空文本；忽略前导空白后以 `/` 开头的所有命令，把 `/ai`、`/remind` 等留给
  对应插件，避免固定验收回复与命令回复重复。
  可选 `self_user_id`（默认空字符串）为当前平台机器人用户标识，消息 sender 与其一致时
  在 Action 查询/提交前忽略，避免 Runtime 账号 UUID 与平台 QQ 号不同而回复自己。
  `prefix` 为最多 256 UTF-8 字节的字符串；`self_user_id` 为最多 128 字符且无空白的字符串。
  配置先整体验证再应用，省略字段保持旧值，非法字段返回 `INVALID_ARGUMENT` 并保留全部旧配置。
- AI 回复：`/ai <问题>` 通过模型网关请求非流式回答；配置键 `model` 指定 Model 资源 UUID，产品保存模型时自动下发；插件独立使用时需显式设置。
  `auto_reply` 默认为 `false`，设置 `true` 后会判断普通消息是否值得回复。常见简短附和或
  纯符号直接略过，其他普通文本由同一次模型调用决定是否回应，群聊中可以对旁人的对话保持安静。
  显式 `/ai` 请求始终进入回答流程。以 `/` 开头的其他命令（包括 `/remind`）均跳过，
  空 `/ai`、非 message_received、非私聊/群聊均不调用模型或存储。
  可选 `self_user_id` 与固定回复同义；包括 `/ai` 在内的自身消息在存储/计费前忽略。
  `auto_reply` 只接受真正的布尔值，字符串 `"true"`/`"false"` 和数字 0/1 均拒绝；模型、模式和
  自身标识原子应用，缺省字段保持当前值。无效配置返回 `INVALID_ARGUMENT` 并完整保留旧快照。
  桌面模式管理负责只启动一个普通消息回复插件；AI 插件不越界启停固定回复插件。
  两个随附回复插件均支持 `self_user_ids`，即逗号分隔的机器人 QQ 号码。桌面配置此列表
  防止机器人间互相回复。入站消息仍保存供记录查询。
  平台 self id 不在统一事件 SourceRef 中，桌面连接时须为两个插件下发实际 QQ 号，不能只传
  Runtime ACCOUNT UUID；插件保留 sender==source.account_id 的兼容防护，但它不能代替平台标识。
  未配置沿用示例占位值 `default`（不可用于生产调用），空值或超过 128 字符会拒绝并保留旧配置。处理前在插件命名
  空间记录事件；调用结果未知时保留未完成记录，不自动重复调用供应商。模型配置保存本身
  不调用供应商；真实使用需配置对应模型和授权。
- 提醒：`/remind <秒数> <正文>` 创建一次性任务；`/remind status <task_id>` 查询状态；
  `/remind cancel <task_id>` 申请取消尚未交接的任务。到期事件由 Scheduler 交给 Runtime，
  插件再通过 SDK Action 回复。终态 COMPLETED 仅表示 Runtime 已接收触发事件，不能单独
  证明 QQ 消息已送达。当前秒数上限默认 86400，可由插件配置 `max_seconds` 调整。

AI、固定回复和提醒插件在提交发送 Action 前，按每条消息的非空白字符数等待，
每字符 0.08 秒，每条最少 1 秒、最多 6 秒。同一次回复只有首条再加均匀随机的 0–30 秒。
AI 回复用段落空行划分 QQ 消息，代码围栏内的空行保留。明确连续的「第一条」「第二条」等
发送编号也可划分消息。纯分条开场白和与其配套的发送编号在计入上限前去除；
普通清单和条文编号保留原文。
没有段落空行的长文本也可以分条，每次最多发三条。发送计划随模型结果保存，各条拥有稳定的幂等键。
后续条目在上一条确认发送成功后开始计时，重试时复用已受理或已确认的发送记录。
已超过发送期限的回复不再提交。自行启动带回复间隔的插件时，应预留模型调用、等待和提交的回调时间。

AI 自动回复按轮收集来信。私聊按适配器、账号和会话分组，群聊额外按发言人隔离。
收信回调持久保存来信和下一次唤醒，Scheduler 到期后由插件工作任务读取当前轮次，
在连续 2.5 秒有实质内容的来信暂停后组织正式回复。尚未向 Runtime 提交首条正式消息时，
新增来信使旧草稿失效，首条随机值跨改稿复用。持续来信的私聊在第 16 秒后可简短接话，
每轮最多两次，至少隔 22 秒。接话使用首条发送延迟，并计入本轮已发内容。
简短附和可作为当前轮次的上下文，单独出现时不会开启一轮，也不延长等待。
持续来信会延后正式回复，单轮保留最多 48 条、约 10 KiB 的近期来信。
轮次、待执行定时器和发送意图经 SDK 存储持久化；已提交的 Action 先查询原幂等键。
无法确认是否提交的发送继续使用同一正文及幂等键。

提醒插件的任务状态枚举从 `common_pb2.ScheduledTaskState` 读取；插件帧仍使用
`plugins_pb2.TaskResponse`。任务与 Action 幂等键使用字母、数字和连字符，遵循 SDK 的
公开参数校验；同一个事件生成同一个任务标识、幂等键和到期时间。时间由消息事件的
`occurred_at` 加指定秒数确定，重试不向后延长提醒；过期请求由 Scheduler 拒绝。

## 验证

提醒单测使用真实生成协议与 SDK 参数验证，测试替身只替代事件处理上下文：

```sh
PYTHONPATH="$PWD/sdk/python/src:$PWD/sdk/python/build/generated:$PWD/plugins/reminder" \
  sdk/python/.venv/bin/python -m pytest -q plugins/reminder/tests/test_reminder.py
```

2026-11-29：8 项通过，包括创建、幂等键稳定与 SDK 格式校验、参数拒绝、查询/取消、
到期 Action、配置与无关事件，以及真实无消息目标的 TimerTrigger 和非法 payload 拒绝。真实 Core/SDK/Host 与本地模拟供应商/OneBot 的集成验收
结果随本次交付记录；真实 QQ 扫码收发和外部供应商收费调用由用户验收。

2026-11-29 普通文本 AI 回复增量：AI 32 项、Local 32 项、Reminder 8 项，共 72 项通过。
AI 覆盖默认命令模式、私聊/群聊普通文本、显式命令、跳过提醒/其他命令、自身消息、布尔类型、
原子配置拒绝、禁用自动回复、重复事件复用及未知调用结果不重试；Local 新增平台 self id 与
Runtime UUID 不同、配置原子拒绝、部分更新保留前缀、清除 self id 及跳过斜杠命令的测试。运行命令：

```sh
PYTHONPATH="$PWD/sdk/python/src:$PWD/sdk/python/build/generated:$PWD/plugins/ai-reply" \
  sdk/python/.venv/bin/python -m pytest -q -c sdk/python/pyproject.toml \
  plugins/ai-reply/tests plugins/local-reply/tests plugins/reminder/tests
```

本增量仅改变随附插件配置和选择消息的行为；`proto/`、SDK、OpenAPI 与消息分发责任未改变，
无需变更其契约文档。边界检查 `python3 scripts/quality/check-boundaries.py` 通过。
上述插件测试使用协议消息和 SDK context 替身，不等于真实 QQ、付费模型或产品模式切换验收。

此前完整 SDK 与随附插件组合验证：222 项通过、23 项跳过。跳过项是测试中原有的 reference
闭环/Model 延后项；它们不计作已验证。
本轮真实生产链路另用隔离实例执行，不能用上述跳过项替代结果。

可重复执行的本机生产链路入口：

```sh
adapters/nonebot/.venv/bin/python scripts/desktop/tests/product_model_tasks_e2e.py \
  --data-dir "$PWD/build/beta-features-test" --port-base 57100 \
  --report "$PWD/build/beta-features-test-report.json"
```

脚本拒绝接管未由该测试创建的非空实例；模拟层只替代供应商 HTTP 与 OneBot 网络。
Model 配置、插件导入/配置、账号绑定和运行使用产品入口，Core/SDK/Host/数据库均真实运行。
验证显示名称与 Model UUID 的正确绑定、真实模型请求与回复、重复平台事件不重复请求，以及提醒创建/到期回复/
状态查询。退出清理自有服务；失败记录稳定错误并返回非零。该脚本不读取个人 QQ 或模型凭据。

提醒任务 payload 是插件私有的版本化回复模板，只保存统一协议的 source、subject、
conversation 和文本。Scheduler/Core 不解释该业务 payload；TimerTrigger 不携带原始
消息目标，插件从模板恢复并由 Core 重新检查 Action 权限。owner 字段是实例 UUID，
不与插件类型名比较；配置 fence 有实例时额外核对，其他情况依赖 Core 的已认证 owner 路由。

同包验证可指定 `--resource-root <App>/Contents/Resources/runtime`，使用该包的 Python
运行此脚本；驱动在导入前选定资源根并断言所有产品模块来源，避免误用开发源码。

## 桌面账号上下文

AI 回复使用配置中的本机 `desktop_context` 接口。处理一条尚未调用模型的合格文本
消息时，SDK 以入站事件中的账号和会话读取最少上下文。进程首次使用或账号发布新版
人设时解析发布快照，其余回复复用内存中的人设文本。模型收到一段人设（字段合计最多
2100 字）、同一会话和人设版本最多两轮近期对话（每条最多 280 字）、最多三条命中的
长期记忆（单条最多 180 字）和当前来信。人设随每次独立请求传入，供应商对该内容的
缓存计费能力各异。配置模型、保存人设、固定回复、忽略的命令和已处理事件都无需
重新读取模型上下文。已回复的对话和模型判断无需回复的来信按事件幂等写入本地记忆，
沉默来信只作为用户消息进入后续上下文。默认通过本地规则保存
私聊中的「请以后叫我小林」和「记住：……」等明确要求，无额外模型调用。
记忆按 QQ 账号与会话类型、来源隔离。换人设后仍可召回同会话长期事实，并从该人设
版本开始累积短期对话。套接字不可用时，插件在调用模型前返回 `UPSTREAM_UNAVAILABLE`。
