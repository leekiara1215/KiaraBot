# macOS 内测桌面界面

## 本轮任务与边界

目标是把 `launcher/desktop` 的网关 PoC 扩展为离线可加载的原生启动器，面向 macOS
Apple Silicon（本次产物最低 macOS 27.2，由随包二进制最低系统版本决定；旧系统未验收）。允许修改本目录、必要的 `panel` 表现层和本文；不修改六服务内部实现。
安装资源由打包层提供，运维操作委托 `scripts/desktop/product.py`，业务仍通过 Control
API。产品路径不调用 Docker。

文档影响：本文定义本地 IPC、窗口和错误语义；主协调者同步 `README.md`、启动器、架构
与发布说明。消息记录的业务查询契约由 `api/openapi.yaml` 定义；本文仅描述桌面展示与
本地 IPC，不复制 HTTP schema，也不允许桌面直接读取消息数据库或从普通日志还原聊天。

## 本地 IPC

本地 `main` 窗口从打包资源加载，不连接远程脚本。只有该窗口可以调用：

- `product_action(action, payload)`：固定动作白名单；JSON 请求通过内置 Python stdin
  传递，秘密不进入 argv。输出为 `{ok, code, data, message?}`，由产品 CLI 定义业务行为。
- `shell_info()`：版本、资源位置、数据目录和当前操作标识。
- `choose_file(kind)`：固定用途的系统文件选择器，只返回用户选择的路径。
- `open_destination(destination)`：打开本实例面板、QQ WebUI、固定数据/日志目录或白名单中的服务商账单页。
- `report_shell_test(payload)`：仅在显式 `--shell-self-test` 启动时可用，写入指定验证报告。

动作执行通过后台线程，串行化安装与生命周期修改；输入最多 64 KiB，stdout 最多 4 MiB。
下载最多 30 分钟，普通动作最多 10 分钟；超时报告结果未知，不自动重放写操作。
本地窗口禁止导航到 HTTP(S)。业务面板与 QQ 页面在系统默认浏览器打开，无法调用启动器
IPC。TLS 校验不关闭；面板通过显式信任步骤使用本实例 CA。

## 数据与生命周期

默认数据位于 `~/Library/Application Support/KiaraBot Beta`。应用资源从
`Contents/Resources/runtime` 发现，内置解释器为 `python/bin/python3`；开发验证可用
`--resource-root`、`--python` 和 `--data-dir` 明确覆盖，不把开发路径写入安装配置。
相同数据目录只允许一个桌面窗口持有文件锁。关闭窗口和退出应用先等待当前操作结束，
再委托产品后端停止自有进程；停止失败显示可定位错误，不宣称已经干净退出。

## 界面与验收

中文桌面导航包括总览、QQ 接入、消息记录、插件、模型、诊断与备份。界面只展示后端返回的真实状态，
无法取得状态显示未知。安装设置管理员密码；QQ 扫码与真实模型调用由用户完成。
错误显示稳定码与修复建议；密码/令牌表单使用密码字段，提交后清空，不写浏览器存储。

### QQ 账号、连接与切换

QQ 页使用 `status.qq_accounts` 展示 QQ 账号和真实连接状态，每行提供「消息记录」和「切换适配器」。
QQ 账号列表顶部提供「切换回复模型」。打开后展示当前模型并自动读取已保存服务商的模型目录，读取失败时可填写模型 ID。
本机 QQ 账号共用这一模型；更换服务商可进入「模型服务」。
默认内置类型只在切换窗口显示，外部适配器在账号行保留标识。外部 OneBot 表单锁定行对应的 QQ，保存后从该行连接。使用内置
NapCat 时校验本机登录号码，必要时从该账号启动扫码。已有 OneBot 可以独立保存、连接和断开，分别使用 `qq-save-adapter`、
`qq-start-adapter`、`qq-stop-adapter`。本机登录卡片显示 QQ 号码、昵称和该账号适配器状态。
总览显示已连接账号数。状态刷新保留正在输入的 OneBot 表单。

用户扫码后，桌面检测到 `online=true` 且具有真实数字 QQ 号码，会自动调用 `qq-connect`。
默认固定回复插件由产品后端准备；配置 AI 后切换为 AI 回复。桌面分别展示
`status.reply_mode.mode/label/ready/code`，就绪状态依据后端实际观察，不以期望运行代替。
同一在线账号只自动尝试一次；无号码、服务未运行或另有操作时不发起。失败显示稳定码和
“重试接入”，等待显式重试，不每轮重新执行。二维码弹窗期间继续轮询，检测到登录后关闭
二维码并接入，无需用户先关闭弹窗或再次点击连接。

“退出并切换 QQ”调用固定白名单 `qq-logout` 动作。产品后端先断开适配器并暂停旧绑定自动
接入，再退出本机私有 QQ 会话、重启到扫码；保留账号文件，不撤销其他设备的登录。
成功后桌面刷新状态并调用 `qq-login-view` 自动展示新二维码。任一步失败显示后端稳定码，
不会把失败当成已退出，也不会继续展示旧二维码或自动重试写操作。
点击退出时立即暂停自动接入；退出成功后必须先观察到未登录或不同账号，才允许新登录
触发自动接入，旧在线快照不能接回刚退出的账号。退出失败保持暂停，用户可重试退出或
明确点击重新接入。停止本机组件或手动断开账号会暂停对应账号自动接入。
同一号码已有外部配置时，扫码不会自动覆盖，用户可以明确选择改用内置 NapCat。

### 消息记录

固定白名单 `message-list` 输入为 `{account_id, direction, status, conversation_id, limit, cursor}`，
账号从账号行或消息页下拉框选取，切换后清除原记录、筛选及游标，并忽略旧请求返回。
产品后端委托正式 Control API 查询所选账号的消息。默认每页
50 条、最新在前；可按收到/发送、状态、精确会话编号筛选，使用服务返回的不透明游标加载
较早记录。查询范围为最近 7 天，从适配器连接后接收或提交的消息开始，不补拉 QQ 旧历史。

状态显示严格区分 `received` 已收到、`accepted` 等待发送、`dispatched` 发送中、
`succeeded` 发送成功、`failed` 发送失败、`expired` 已过期、`cancelled` 已取消和
`unknown` 结果未知；其他状态显示未知，不推断成功。消息卡片包含方向、时间、账号、会话、
发送者、正文、媒体类型、错误码和可展开的记录/事件/动作/平台消息标识。
按「会话类型 + 会话号」分组展示已加载的消息，相同的私聊号码与群号仍各自分组。
会话类型按契约 `PRIVATE/GROUP/CHANNEL` 显示私聊/群聊/频道；行内 `account_id` 是 Core
资源标识，仅放定位信息，QQ 号码使用产品查询响应的顶层账号。`truncated=true` 明确
显示内容已截断，避免误认为完整消息。
消息分段类型接受契约大写枚举并兼容旧小写值；TEXT 只呈现为正文，不重复列入媒体。
所有平台文本均转义；媒体 URL 不自动加载，不生成可执行 HTML 或可点击远程内容。

最新页每 5 秒刷新，用户编辑筛选项、查看定位详情、打开对话框、切到后台或查看较早分页
时暂停。刷新只更新结果区域，保留筛选输入；手动刷新或应用筛选回到最新页。读取失败显示
错误提示并保留上次已取得的记录，账号和适配器连接状态仍来自独立状态检查。首次读取失败
不展示“暂无记录”。工作台登录受限时，页面提示稍后重试，并在冷却结束后恢复自动读取。
本地产品调用按顺序发出，
避免后台读取与账号操作竞争原生串行执行槽。

应用图标唯一设计源为 `launcher/desktop/icons/icon.svg`。在 macOS 执行
`launcher/desktop/icons/generate.sh` 使用系统 AppKit 渲染 PNG 与 ICNS，无额外图形依赖；
打包器将 ICNS 放入应用 Resources 并设置 `CFBundleIconFile`。

验证命令：

```sh
cargo fmt --manifest-path launcher/desktop/Cargo.toml --check
cargo clippy --manifest-path launcher/desktop/Cargo.toml --all-targets --locked -- -D warnings
cargo test --manifest-path launcher/desktop/Cargo.toml --locked
cargo build --manifest-path launcher/desktop/Cargo.toml --release --locked
node --test launcher/desktop/tests/ui.test.cjs
```

`--shell-self-test --record-file <绝对路径>` 从真实 WebView 调用本地 IPC，校验页面、版本、
状态读取与非法动作拒绝，写入脱敏报告。历史 `--self-test` 保留网关登录/REST/WSS 验证。
本次实际验证（2026-11-29）：Rust 单元测试 11 项通过，clippy 严格检查、格式检查和
release 构建通过；界面测试 7 项通过，包括秘密清空、失败状态、注入文本转义、诊断检查
和停服失败禁止备份。真实 WKWebView 的 `build/shell-selftest-final.json` 检查本地页面、
IPC、产品状态与非法动作拒绝均通过。原生首装及 QQ 页截图分别保存于
`build/beta-shell-preview.png`、`build/beta-qq-preview.png`（构建证据，不提交）。

本轮账号切换与消息记录补齐后，桌面测试扩为 23 项并全部通过，覆盖登录/绑定/连接区分、
退出后展示新二维码、退出失败不继续、消息文本注入防护、媒体不加载、发送状态映射、
游标分页/去重/筛选重置、读取失败保留记录以及自动刷新避开编辑、详情与旧页；新增覆盖
自动接入单次尝试和手动重试、二维码打开时自动接入、退出防止旧快照重新接入、回复模式
就绪状态、契约会话类型及消息截断，以及已就绪账号不因后续插件变更重复接入。
Rust 11 项测试、fmt、严格 clippy 和 release 构建通过；本文相对链接、代码围栏和
新增动作白名单对应检查通过。真实 QQ 登录、退出和收发仍须在更新后的安装版验收。

面板相关校验：TypeScript 检查通过；89 项测试通过、2 项旧参考栈集成测试因缺少对应
构建服务而跳过；live 构建通过。真实 QQ 用户扫码/收发与付费模型调用仍由用户验收。
最终安装包另由发布流程做同包验证，开发资源测试不替代安装包验证。

### 人设

侧栏「人设」按已完成接入的 QQ 展示人设文件及使用状态。选择本机 JSON 文件后以草稿
形式导入，可编辑角色名、角色设定、说话风格、场景和示例对话，并预览文本。
「保存草稿」持久化修改，「应用到此账号」发布当前草稿。发布后下一条 AI 回复使用新快照。

### 模型服务

「模型服务」在服务商选择区上方显示「已绑定的模型」列表，通过 `model-status` 读取当前
桌面实例保存的模型，显示服务商、模型 ID、接口地址、API Key 保存状态和账户余额。首次
读取时，尚未编辑的表单会回填保存的配置。没有保存配置
时默认打开 OpenAI 预设。OpenAI、DeepSeek、Google Gemini 和阿里云百炼（北京）
预设提供服务商的兼容接口地址。下方模型下拉框通过 `model-catalog` 自动读取当前服务商
返回的模型 ID。切换服务商、填写密钥或更改通用配置地址会重新核对可用模型。已绑定的端点
可复用已保存密钥，新的端点在填写 API Key 后加载。更改通用配置地址会清空表单里的密钥。
加载失败时仍可手动输入模型 ID。
旧请求的结果不会覆盖切换后的下拉框。通用配置适用于其他 OpenAI Chat Completions 兼容服务、
代理和自定义接入地址。

预设与通用配置均通过 `model-config` 保存当前桌面实例的模型配置。切换服务商或提交表单时
清空密钥。保存失败显示现有错误码，保留当前配置字段以便修正。保存成功后由产品后端按现有流程
启用 AI 回复。保存动作结束后重新读取配置，回复模式切换失败时也会核对已保存的设置。

模型列表随页面打开、保存操作结束或点击工作台顶部原有的刷新入口更新。DeepSeek 官方接口显示账户余额与币种。
OpenAI、Gemini 和百炼提供官方账单入口，在系统默认浏览器中打开。通用服务地址显示暂不支持
查询。服务不可用、查询失败、密钥缺失与尚未保存配置分别显示；余额读取独立于模型推理调用。

预设参数参见 [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)、
[DeepSeek API](https://api-docs.deepseek.com/)、[Gemini OpenAI 兼容接口](https://aistudio.google.com/docs/openai)、
[百炼 Base URL](https://help.aliyun.com/zh/model-studio/base-url)。
