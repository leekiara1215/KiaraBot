# macOS beta.3 多 QQ 管理验收

发行源码 `85948ca1`，安装包 `build/beta-package/KiaraBot-0.1.0-beta.3-macos-arm64.dmg`，SHA-256
`ea1d56444a1f3d375b4ff42e8c0f2780f39291d1b069165b59a2da617f0e84fb`。
Apple Silicon macOS 27.2+，ad-hoc 签名。现有测试用 QQ 会话继续运行在已安装的 beta.2。

本次改变桌面产品动作、账号配置持久化、适配器健康检查与随附回复插件配置。账号切换和消息查询
继续通过既有 ACCOUNT 作用域，Core、数据库 schema、proto、OpenAPI、AsyncAPI 和 SDK 公共
能力未改。账号管理、消息分组、插件配置、适配器 readiness 及内置多开边界分别见
[产品](../modules/desktop-product.md)、[桌面](../modules/desktop-shell.md)、
[插件](../modules/bundled-plugins.md)、[适配器](../modules/nonebot-adapter.md)、
[内置 QQ](../modules/desktop-qq.md)；同步了[架构](../architecture.md)和[使用说明](../macos-beta-user-guide.md)。

| 检查 | 命令或验收入口 |
| --- | --- |
| 桌面运维 | `adapters/nonebot/.venv/bin/python -m pytest -q scripts/desktop/tests`，275 通过，6 项原有场景跳过 |
| 适配器 | 进入 `adapters/nonebot` 执行 `.venv/bin/python -m pytest -q`，110 通过 |
| 随附插件 | SDK 的 pytest 配置下运行 AI、固定回复和提醒测试，72 通过 |
| 桌面界面 | `node --test launcher/desktop/tests/ui.test.cjs`，25 通过 |
| Rust | 桌面 manifest 执行 Cargo fmt --check、严格 clippy、Cargo test --locked、release build，11 个测试通过 |
| CTest 相关回归 | Adapter 真链路、Control owner、历史应用/RPC、PG 消息查询，5/5 通过。未修改 C++ 及协议，无需重编核心服务 |
| 双账号生产链路 | `scripts/desktop/tests/product_multi_qq_e2e.py` 在新隔离目录使用两个本机 OneBot 替身及真实 Core、TLS、PG、Host 和 adapter。源码版与从 DMG 复制到含空格路径的安装版均通过六项检查，安装版只使用包内 Python 和系统 PATH |
| 单账号维护回归 | `scripts/desktop/tests/product_e2e.py`，11 项通过，包括重启、备份恢复、凭据查询、卸载重装与历史查询 |
| 文档与边界 | `python3 build/check-beta-links.py`、`python3 scripts/quality/check-boundaries.py`、`git diff --check`，145 个本地链接、依赖边界与空白检查通过 |
| 安装盘与 WebView | `hdiutil verify`、`shasum -a 256 -c`、脱离源码目录后的 `codesign --verify --deep --strict` 和桌面 `--shell-self-test` 通过 |

验证覆盖旧账号/令牌保留、第二账号独立令牌、独立启停、私聊和群聊、跨账号记录隔离、离线查询、
防止机器人之间互相回送、切换账号清除旧游标、扫码号码与所选账号不符时暂停。
真实的两个内置 QQ 会话仍需验证。外部双 OneBot 测试使用两个独立的本机替身和实际平台服务栈。
