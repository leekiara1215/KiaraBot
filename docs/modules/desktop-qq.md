# macOS 内测版 QQ 组件管理

## 目标、边界与契约

`scripts/desktop/native_qq.py` 属于外层运维，不进入 Core。输入为当前安装的
`Layout`，输出为 JSON 状态。只管理 `<data-dir>/native-qq` 的 QQ 副本、NapCat、配置、
下载缓存与进程；绝不修改系统 QQ、登录现有账号、发送消息或调用 Docker。
`NativeQQ(layout)` 提供 `detect/install/start/stop/status/login_view/logout`。

`status` 返回 `outcome`、`state`、`webui_url`、`onebot_ws_url`、凭据文件路径、
`login.online/self_id/phase`、在线时的可选昵称 `nickname` 和发行来源。`state` 为 `not_installed/stopped/starting/
awaiting_login/online/failed`。登录二维码和 WebUI 密码仅通过显式本机
`login_view()` 返回，不写诊断日志；真实登录及收发由内测用户完成。

公共业务接口继续使用现有 NoneBot OneBot V11 → AdapterBridge；不改 proto、OpenAPI、
AsyncAPI、Core 或 SDK。组件的进程状态不冒充 Runtime 的健康状态。

## 供应与信任

2026-11-29 复核：NapNeko/NapCatQQ 当前只剩 Ending README，官方 release 列表为空，
Mac Installer 和官网已不可访问。内测版固定使用明确标注的**社区历史归档**，不称其为
官方新发行，也不使用移动 latest。

- 原官方源提交：`9335843246e3b7a17944861f3ac8731a259732c2`（v4.18.42）。
- 归档：<https://github.com/XingYunStar/NapCatQQ/releases/tag/v4.18.42>。
- 原官方历史源码仍可读取：<https://github.com/NapNeko/NapCatQQ/tree/9335843246e3b7a17944861f3ac8731a259732c2>。
- Shell ZIP SHA-256 和精确字节数在 `deploy/desktop/qq-resources.json` 固定。
- 归档包内 25 个 native 文件的 Git blob 均已逐一与原官方固定提交树比较一致。
  GitHub 资产摘要只证明下载一致性；原发行完整 ZIP 的官方签名/原官方摘要无法取得，
  因此不能宣称整个归档包具有官方签名。源码提交亦未签名。
- QQ 从腾讯官网配置发布的固定 HTTPS CDN URL 获取；请求下载签名使用腾讯官网相同接口，
  完成后验证固定 SHA-256，并在复制前检查 Tencent 代码签名。
- NapCat 的 Limited Redistribution License 原文从上述官方固定 Git 对象获取并随安装保存；
  KiaraBot 不包含或修改其实现。限制包括非商业使用，详见安装目录许可证。

优先检测兼容的本机 QQ；App Store 版或不同构建不修改、不复用。所需版本不存在则联网
下载并安装到私有目录。归档下载、QQ 下载、解包、签名、版本与启动失败分别返回稳定错误码。
不会关闭 TLS 校验、运行下载的安装脚本、请求 sudo 或自动选择未知镜像。

## 私有环境与恢复

下载使用临时文件，验证后原子更名；缓存命中也重新校验。ZIP 拒绝绝对路径、`..`、反斜杠、
链接和设备节点，并限制条目数与解压大小。QQ DMG 只读挂载，复制后总是卸载。QQ 副本先在
独立暂存目录完整复制、验签，再原子发布；中断后的 NapCat 按固定归档逐文件比对，一致则
继续安装，不需要删除账号数据。已验证下载缓存可复用；未完成的下载重新获取。

QQ 包内任何文件均不修改，包括 `package.json` 和腾讯签名。KiaraBot 的
`native_qq_host.c` 在发行构建时编译并随包提供；用户无需编译器。安装时生成私有
`host/QQ.app`，其中仅自有 Info.plist、host 可执行文件，以及严格验证目标的 Resources/
Frameworks 链接。host 加载私有腾讯 QQNT.framework 的导出 C 入口
`ElectronInitializeICUandStartNode`，由其初始化 ICU/V8，再运行自有 bootstrap 并加载
固定 NapCat。不会启动 QQ 的应用自动更新入口，也不调用未初始化的 `node::Start`。
该方式不修改系统安全设置、不关闭系统校验，不修改或重新签名腾讯组件。

自有宿主的 Info.plist 固定设置 `LSUIElement=true`，以 macOS 后台代理运行，不在 Dock
或应用切换器显示额外 QQ 占位图标；KiaraBot 主窗口和扫码入口保留。已有安装应用该设置时，
先校验组件完整性、停止自有 QQ 进程，再更新宿主 plist 和组件记录中对应的 SHA-256；
保留登录数据，重启后检查登录状态。此设置只属于 KiaraBot 生成的宿主，不修改腾讯 QQ.app。

NAPCAT_QQ_DATA_DIR、NAPCAT_WORKDIR、QQ 版本配置和包路径均明确指向私有目录。QQ
自动热更新启动入口不执行；NapCat 不发起自动更新，每次启动重新核验入口及 native 文件；
发现外部更新暂存记录拒绝启动。安装/启停通过实例文件锁串行化。停止只针对本模块持久记录、
启动时间及可执行路径均相符的进程组；不按名称/端口杀进程。

OneBot 与 WebUI 仅监听 127.0.0.1，使用不同随机凭据（0600）。启动日志可能包含上游登录
二维码，因此原始日志是私有文件，不加入一般诊断包。产品状态只返回脱敏错误分类及日志路径。
已持有登录数据的重启可能触发 QQ 正常自动重连，不包含自动发送测试消息。

备份只保留 `qq-data/`、`work/config/`、`onebot-token`、`webui-password`、`ports.json`。
QQ.app、napcat、host、cache 是可重新供应的组件，不进入账号备份；components.json、
process.json、instance.lock、process.log、work/cache、work/logs 也不进入账号备份。
每次启动移除上次生成的二维码，避免将过期二维码显示为当前登录挑战。

`logout` 先停止自有 QQ 进程，再以空 autoLoginAccount 启动并回到新二维码；不删除账号数据。
固定 NapCat 版本没有 QQ 账号注销 HTTP 接口（WebUI 的 auth/logout 仅注销 WebUI 凭据）。
因此此操作只结束本机连接并切换扫码，不承诺撤销平台令牌或其他设备会话。
若重启后意外自动登录，立即停止进程并返回 `qq_logout_incomplete`，不能假装已退出。
桌面产品层先禁用并停止旧 adapter，登录和业务连接状态分别显示；确认新登录号码后，
由桌面按用户选择的默认接入策略重新连接，退出操作期间禁止旧状态触发自动重连。

## 内置 QQ 多开分析

桌面现有操作以 QQ 为单位：从账号列表连接、断开、查历史。已保存的内置账号可从自己的
行点击「扫码切换」，页面显示预期号码，扫码号码不符时不会自动完成绑定。新账号仍可
从内置登录入口扫码。一个内置登录位置可与其他账号的多个外部 OneBot 并行工作。

外部 OneBot 并行接入可以直接复用现有独立进程和账号绑定。内置多开需要先做双实例验证。
当前 `NativeQQ` 的 QQ 数据目录、NapCat work、运行记录、端口、WebUI/OneBot 凭据和
宿主路径都固定在 `native-qq/`，并设置了 `NAPCAT_DISABLE_MULTI_PROCESS=1`、
`NAPCAT_DISABLE_PIPE=1`。这些是当前工程配置，无法单凭配置判断固定的 QQNT 和 NapCat
能否稳定维持两个独立登录。两个二维码同时出现也不能证明两个账号都已进入收发链路。

后续工作可以在 Launcher 内分三步推进：

1. 给每个实例分配持久 ID。用户可在收到真实 QQ 号码前创建待扫码实例。独立保存
   qq-data、work/config/cache、端口、凭据、锁、PID、日志与宿主路径。只读供应资源可复用，
   先测试宿主身份、QQNT 单实例互斥和系统级 IPC 是否冲突。
2. 把现有单个内置关联迁移到第一个实例，将账号操作的目标从单独的内置登录位置扩展为
   实例 ID。扫码后核对期望 QQ 号并拒绝重复关联。按实例刷新二维码、停止、退出和恢复，
   并让备份按实例归档私有数据。账号、历史查询、Core 和公共 API 可以沿用现有路径。
3. 先在隔离环境验证两个宿主分别出码、停 A 后 B 保持在线、重启恢复和端口清理，再由
   持有账号的用户分别扫码并实际收发。验收要核对两个端点的 self ID、连接状态及历史隔离。

## 错误与验收

错误前缀 `qq_`：`platform_unsupported`、`source_invalid`、`download_failed`、
`download_integrity`、`archive_unsafe`、`signature_invalid`、`version_unsupported`、
`components_missing`、`components_changed`、`port_busy`、`process_not_owned`、
`start_failed`、`start_timeout`、`webui_unavailable`、`state_invalid`、`instance_locked`、
`install_failed`、`process_stuck`、`logout_incomplete`。
等待用户扫码返回 `awaiting_login`，不是安装失败；QQ 平台登录成功不意味着消息业务链已经验收。

文档影响：本模块行为文档与下载资源清单需同步；根 README、launcher/infrastructure、架构和
CI 的整体验收由主任务统一同步。业务契约无需修改，因为没有新增业务协议。

校验：`python -m pytest scripts/desktop/tests/test_native_qq.py -q`；
`python -m py_compile scripts/desktop/native_qq.py`；JSON 解析、文档链接检查。
host 构建：`clang -std=c11 -Wall -Wextra -Wpedantic -Werror -O2
scripts/desktop/native_qq_host.c -o build/beta-package/runtime/native/kiarabot-qq-host`（由发行构建执行）；
格式：`clang-format --dry-run --Werror scripts/desktop/native_qq_host.c`。
真实验收：隔离数据目录 install → start → WebUI 可访问/二维码可用 → stop → PID/端口无残留。
真实 QQ 登录、发消息和模型调用必须由用户后续验收，不将待扫码状态记为真实 QQ 通过。

2026-11-29 实测记录：macOS 27.2.1 arm64；腾讯 QQ 7.0.3-54395、NapCat v4.18.42。
隔离目录 `data/native-qq-final-acceptance` 完成真实 DMG 安装、深度验签，使用经 ad-hoc
签名的自有 host，连续两次返回 `awaiting_login / waiting_qrcode`，WebUI 认证接口可用，
`login_view` 返回有效 PNG 数据和独立密码；两次 stop 均回到 stopped，所属 PID 和端口释放。
该目录、下载审查缓存 `build/native-qq-review` 均为本地忽略产物，不提交或随 DMG 分发。
运行期间未扫描、登录账号或发送消息。失败恢复用例覆盖 QQ 下载失败后的第二次安装和
QQ 复制中断不发布半成品；更改过的组件保留并返回 `qq_components_changed`。
