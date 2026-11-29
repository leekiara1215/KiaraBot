# KiaraBot 0.1.0-beta.1 内测验收记录

日期：2026-11-29。平台：Apple Silicon；最低 macOS 27.2；实际验证 macOS 27.2.1。
最终同包闭环已通过；真实 QQ 登录收发与外部收费模型不计作已验收。

## 交付物与源码

- 安装包：`build/beta-package/KiaraBot-0.1.0-beta.1-macos-arm64.dmg`，216,547,906 字节。
- SHA-256：`e8045112d4ece12701e31c51b88e77e30a4d80c1aa7738582dee859fa834c95e`。
- 校验文件：同目录的 `.dmg.sha256`。
- 包内源码版本：`ed5f43ce1ffdf92473ffb858be0f2f02dc29a0ae`，打包时工作树干净。
- 分支：`codex/macos-beta-installer`；基于最新拉取的启动器分支 `2c0647ee`。
- 审阅入口：[Draft PR #1](https://github.com/leekiara1215/KiaraBot/pull/1)，目标分支为
  `feat/cross-platform-launcher`。创建后远端 CI 各项显示 SKIPPED，不计作远端验收通过。
- ad-hoc 签名，未做 Developer ID 公证。没有公开发布 GitHub Release，也不合并主分支。

DMG 包含应用、Applications 链接、使用说明和 QQ 组件说明。运行不需要 Docker、Homebrew、
系统 Python、Node 或编译器；内置 PostgreSQL 16.4、Python 3.11.18、OpenSSL 3.5.0 与六服务。
QQ/NapCat 由内置组件管理器检测、按固定来源下载到私有环境，不修改系统 QQ。

## 架构分析与实现范围

原项目已有契约、Core 端口、六服务、数据库基础设施、适配器、SDK 和业务面板，桌面入口
主要是开发工具与 PoC。本版补齐安装资源、中文桌面运维界面、受管 QQ、插件与模型配置、
诊断及备份恢复，并修复跨进程实链暴露的配置 ACK、身份授权初始化、Host 启停确认、
短期委托、模型资源标识和能力协商接线。

层次和替换边界见[交付计划的架构分析](macos-beta-delivery.md#实现分析与架构决策)及
[整体架构](../architecture.md)。桌面通过固定 JSON 动作调用外层运维；业务面板只走
Control API；服务间走 protobuf；Core 经端口使用基础设施；插件只通过 SDK 使用能力。
模块实现可在协议相容前提下替换。插件安装、配置与版本更新使用受控重启，本版没有插件
市场或任意二进制无停机热替换。

## 安装包验收

应用复制到源码树之外、名称带空格的 `/private/tmp/KiaraBot Final Acceptance ed5f43ce/`。
使用应用内 Python，清空继承环境，`PATH=/usr/bin:/bin`，全新独立数据目录；驱动断言
产品模块从包内加载。模拟层仅替代 OneBot 网络和模型供应商 HTTP，Core、SDK、Host、
Scheduler、Model、数据库、身份和管理 API 均为实际服务。

| 最终包检查 | 实际结果 |
| --- | --- |
| 安装、真实服务、受管固定回复 | 通过，OneBot 测试端观察到实际 Action 回复 |
| 配置应用、拒绝与回滚 | Applied/Rejected 状态及回滚后的实际回复通过 |
| 重启、重复停止、备份恢复 | 通过，恢复后消息回复、凭据文件 UID/GID 与交付状态查询通过 |
| 插件卸载后同包重装 | 正式异步删除成功，新实例实际回复通过 |
| AI 与模型网关 | 真实本地 HTTP 供应商调用、回复通过；重复同一事件，供应商调用保持 1 次 |
| 提醒 | 真实 Scheduler 创建、Timer 到期回复、COMPLETED 查询通过；遵守限流等待窗口 |
| QQ 原生组件 | 固定缓存重验后实际安装，两轮新 PNG 二维码、待扫码、停止、PID/端口释放通过 |
| 桌面窗口 | 真实 WKWebView 页面、本地 IPC、状态读取及非法动作拒绝通过 |
| 运行后完整性 | 5,543 项资源清单核验通过，应用 deep/strict 签名复核通过 |

产品维护链 9 项、AI/提醒链 7 项断言全部通过，各自正常清理自有服务。提醒链记录过一次
稳定 `UPSTREAM_UNAVAILABLE`，重试后 Timer 回复和完成状态查询均成功；保留该诊断事实。
最终 QQ 验收不登录或发送消息，测试二维码已清理。对应脱敏文件：`build/beta-packaged-product.log`、
`build/beta-packaged-model-reminder.json`、`build/beta-packaged-qq.json`、
`build/beta-packaged-shell.json`。

资源审计覆盖 103 个 Mach-O，重定位 45 项动态库依赖，无非系统绝对动态库依赖残留；
最高最低系统要求为 27.2。最终 DMG 已通过 `hdiutil verify`、只读挂载和卸载，挂载内
应用通过 `codesign --verify --deep --strict`。

## 实际执行的构建与检查

| 检查 | 结果与范围 |
| --- | --- |
| `cmake --build --preset full-locked --parallel 6` | 全服务构建通过；后续 Runtime、Scheduler、Control 增量重建通过 |
| `ctest --preset full-locked --output-on-failure` | 216/216 通过；最后增量另跑对应配置、Scheduler、Control 和凭据交付回归 |
| `adapters/nonebot/.venv/bin/python -m pytest -q scripts/desktop/tests` | 最终 262 通过，6 跳过；跳过项不计作通过 |
| SDK 与三个随附插件的 pytest 组合 | 222 通过，23 跳过；原 reference/延后项保留跳过 |
| 桌面 `cargo test/clippy/fmt`、release 构建 | 11 项测试通过，clippy `-D warnings`、格式和构建通过 |
| `node --test launcher/desktop/tests/ui.test.cjs` | 7 项通过 |
| 面板测试、lint、live 构建 | 89 项通过、2 项旧 reference 集成跳过；锁定 Node 22.14.0 的 lint/build 通过 |
| 协议描述符、兼容性、target HTTP/WS schema | 全部通过，未改已有字段编号 |
| OpenAPI / AsyncAPI 校验 | 通过；保留 OpenAPI 的 12 条既有 warning 及 AsyncAPI 未使用组件提示 |
| 模块依赖、架构、锁定依赖元数据 | 通过 |
| 相关 C++ clang-tidy | 锁定 22.1.8 analyzer 通过，包括最后的凭据交付修复 |
| 相关 C/C++ 格式与 diff | 锁定 clang-format 16.0.6 校验变更文件/范围通过，`git diff --check` 通过 |

统一 `scripts/check-toolchain.sh` 尝试曾因默认环境缺少工具、Node 为浮动版本而中断；
随后使用已有锁定工具逐项完成上述检查，不能宣称统一脚本整体通过。
全仓格式检查仍会报告未涉及文件中的既有格式问题；本次未顺手重排这些文件。
`secret_file_delivery.cpp` 的新增锁处理范围通过格式检查，文件其他既有格式问题保留。
编译器既有 warning 没有伪记成零告警。

关键回归包括：配置拒绝后实际回滚回复、旧 fence 不确认配置、新执行未应用配置不取事件、
无隐式授权的身份注册、停止结果未知不重复启动、模型事件防重复调用、恶意 ZIP/链接拒绝、
备份恢复失败回滚、诊断秘密过滤。真实 macOS 临时目录测试还覆盖新建凭据锁的组继承，
以及恢复时仅规范化新解压暂存树的归属；已有不安全文件不会被静默修复。

## 复跑入口

先完成锁定依赖、协议生成、C++、live panel 与桌面 release 构建，再运行：

```sh
adapters/nonebot/.venv/bin/python scripts/package/macos_beta.py
```

移出源码树的包以包内 Python 运行 `scripts/desktop/tests/product_e2e.py` 或
`scripts/desktop/tests/product_model_tasks_e2e.py`，指定 `--resource-root` 和全新的
`--data-dir`。后者另指定不冲突的 `--port-base` 和 `--report`。不得指向个人部署。
最终 QQ 驱动位于本地证据的 `build/native-qq-review/verify-packaged-qq.py`；仅验证扫码前
准备与停止，复用缓存前仍逐个验证固定大小与 SHA-256。

## 文档影响与边界

已更新 `README.md`、`docs/architecture.md`、`docs/macos-beta-user-guide.md`、
`docs/spec/toolchain.md`、`docs/spec/ci-gates.md`，以及 `docs/modules/` 下的
`launcher.md`、`infrastructure.md`、`desktop-shell.md`、`desktop-product.md`、
`desktop-packaging.md`、`desktop-qq.md`、`bundled-plugins.md`、`host.md`、
`identity.md`、`core-runtime.md`、`scheduler.md`、`control-api.md`、`plugin-sdk.md`。
交付范围与接续记录为 `docs/plans/macos-beta-delivery.md`，验收事实以本文为准。

唯一契约来源同步到 `proto/kiarabot/v1/{host,plugins,runtime}.proto`、
`proto/tests/contract_status.json` 与 `api/openapi.yaml`。Model 领域规则、适配器 wire
格式、数据库 schema、WebSocket 契约未改变，不改写其无关模块说明或 `api/asyncapi.yaml`。
未新增或移除受保护文档。文档/契约校验实际执行了协议检查、target API 检查、OpenAPI、
AsyncAPI、边界与架构检查，以及 `python3 build/check-beta-links.py` 的本地链接核对。
具体入口包括 `proto/tests/check_contracts.sh`、`scripts/quality/check-target-api.sh`、
`scripts/quality/check-openapi.sh`、`scripts/quality/check-asyncapi.sh`、
`scripts/quality/check-boundaries.py` 与 `scripts/quality/check-architecture.py`。

## 仍由使用者完成的验收

- 真实 QQ 扫码登录、私聊/群聊收发和平台风控；本次没有登录或发送真实 QQ 消息。
- 真实外部模型供应商的权限、计费、额度与网络可达性；本地供应商实链不代表收费调用已验收。
- 另一台干净 Mac、其他系统版本与其他平台没有验证。本包仅面向 macOS 27.2+ Apple Silicon。
- 首次打开未公证应用、信任本实例证书可能需要系统界面的本机授权；不关闭系统安全保护。

默认同群回复限额为每 60 秒 3 条，验收脚本遵守该窗口。NapCat 使用已明确标注的固定社区
历史归档，来源与许可证边界见 [QQ 模块说明](../modules/desktop-qq.md)；不能宣称整个归档
具有原官方发行签名。备份包含秘密，只支持同一安装实例和原数据目录的恢复，不是跨用户或
旧开发库迁移工具。使用步骤见[内测使用说明](../macos-beta-user-guide.md)。
