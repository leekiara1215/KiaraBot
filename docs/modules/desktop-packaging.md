# macOS 原生内测打包

## 责任与输入输出

`scripts/package/macos_beta.py` 是外层打包工具，输入已通过验证的当前源码构建、
固定 PG/OpenSSL 安装树、live 面板和 Tauri release 二进制，输出 `.app`、`.dmg`、
SHA-256 与动态库审计清单。它不启动 Docker、不初始化用户数据、不执行数据库业务写入。
只删除自己管理的 `build/beta-package` staging 子目录。

Python 3.11.18 来自 `deploy/desktop/python-runtime.lock.json` 固定的官方
python-build-standalone 归档；解包前核对大小和 SHA-256，拒绝路径穿越和越界链接。
第三方 Python 包由适配器 `uv.lock` 导出生产依赖，要求 wheel 与 hash；SDK 的
grpcio/protobuf 版本必须与此环境一致。uv、Rust、CMake、Node 仅为构建工具，不需要
用户安装。QQ 组件由独立供应模块在私有数据环境中准备，见 `desktop-qq.md`。
打包工具自身使用 Python 3.11+。自有 `native_qq_host.c` 在打包阶段用系统 Clang 严格
编译为 `runtime/native/kiarabot-qq-host`，终端用户不需要 C 编译器。许可证目录保留
PG/OpenSSL、锁定 vcpkg、Rust crate 和 Python 依赖声明与发行随附许可证。

## 可替换边界

运行资源根为 `Contents/Resources/runtime`，保留服务、SDK、适配器和静态面板独立目录。
`scripts/desktop/layout.py` 只解析资源位置与数据所有权；`release.json` 的稳定
`product_id=dev.kiarabot.beta` 允许应用搬移/覆盖安装后继续使用原实例，但不自动认领
其他仓库的开发数据。业务配置中的绝对路径由运行编排在停机时重新发布。

C++ 组合根继续装配六个服务，插件由 Host 启停。更换协议相容实现时替换对应资源、
重新构建签名并执行相同验收，不把基础设施代码塞进启动器或业务内层。

## 重定位、完整性与签名

逐个扫描 Mach-O，将随包 PG/OpenSSL 的非系统绝对依赖改为 `@loader_path` 相对路径；
未随包的动态库会阻止打包。保存每个二进制的实际依赖和 minimum macOS。
已编译服务移除调试/局部符号，随后逐文件 ad-hoc 签名。外层 `.app` 与最终 DMG
也使用 ad-hoc 签名。打包会校验磁盘映像、只读挂载并校验包内应用的严格签名。

`resource-manifest.json` 记录普通文件大小/hash及明确的包内链接；`resources.verify`
拒绝文件篡改、重复或穿越路径、意外链接与缺失资源。资源清单被外层应用签名覆盖。
运行 Python 禁止向签名资源写 pycache，不加载用户 site-packages。

本版本未经过 Developer ID 公证，不能声称 Gatekeeper 无提示放行。当前库的最低
系统要求为 macOS 27.2，不能沿用早期 PoC 文档中的 macOS 13 规划值。

## Finder 安装窗口

`scripts/package/dmg_layout.py` 使用 hash 锁定的 dmgbuild、ds-store 和 mac-alias
创建访达布局。这些工具由 uv 安装到临时构建环境。窗口显示 KiaraBot、指向
`/Applications` 的原生拖放入口。说明文件收在应用的 `Contents/Resources/使用说明`。背景采用
`scripts/package/assets/install-background.png` 与同名 `@2x` 图，由内置 imagegen
生成极光底图后合成标题、拖动提示和箭头。
打包完成后只读挂载临时 DMG，校验原生入口的目标、说明文件、背景引用、图标视图和各图标
位置。任一验证失败会退出并保留上一份成品。

## 构建与验收

```sh
# 先完成 C++/Python 协议生成、live panel 与 desktop cargo release 构建。
python3 scripts/package/macos_beta.py --runtime-only
python3 scripts/package/macos_beta.py --reuse-runtime
```

完整重新打包不使用 `--reuse-runtime`。最终清单必须来自最终源码版本，不能沿用迭代
期间的 staging。备份/安装运行数据、下载缓存、测试账号与秘密不得混入资源树。
系统 Python 低于 3.11 时，上述命令使用 `adapters/nonebot/.venv/bin/python`。
运行资源记录源码 commit 与工作树是否干净；DMG 阶段要求 staging 与当前干净工作树的提交和版本一致，
并重新验证资源清单。最低系统声明小于任一二进制实际要求时打包失败。

至少验证：移出源码树后的包、最小 PATH 和全新数据目录，安装、真实服务/登录/WS、
受管插件消息链、配置应用、停止/重启、备份恢复、损坏资源拒绝、DMG 挂载与签名。
本机隔离验收不等同于另一台干净机器、真实 QQ 或付费模型验收，报告分别列出。

beta.4 复用原安装 ID 和数据目录；升级前先用旧版停止并创建备份，再替换应用。
启动时补建已接入 QQ 的人设及记忆目录。退出应用或停止服务会关闭本机上下文套接字。
