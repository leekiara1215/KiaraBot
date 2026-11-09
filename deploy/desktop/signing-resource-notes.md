# macOS 签名、嵌套可执行与资源装载样机（L0-06）

> 状态：**部分完成 / 发布验收阻塞于外部签名身份**（2026-11-09，分支 `feat/cross-platform-launcher`，
> 代码基点 `c522d7a7` 之后的 W4 工作区）。
> 本文是 L0-06 的样机记录与后续输入，不是发布验收通过声明。
> 关联：[平台矩阵](platform-matrix.md)、[桌面试用方案](../../docs/plans/desktop-trial-wave2.md)、
> [模板工程](../../launcher/desktop/)、[任务拆分](../../docs/plans/cross-platform-launcher-tasks.md) L0-06、L3-03、L3-05、L3-07、L5-06、L5-08。

## 1. 样机范围与结论

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 桌面壳构建（PoC 二进制） | 通过 | `build/tauri-target/debug/kiarabot-desktop`（Tauri 2.12.5 / wry 0.57.1 / tao 0.37.2，macOS 26.6.2 arm64） |
| 代码签名工具链（ad-hoc） | 通过 | `codesign --force --deep -s -` exit 0；`codesign --verify --deep --strict` 通过 |
| Developer ID 签名 / 公证 | **未完成（外部阻塞）** | 无 Apple Developer ID 身份与公证凭据；`spctl -a -vv` → `rejected`（未签名/未公证） |
| 嵌套可执行清单 | PoC 单二进制、仅依赖系统框架 | `otool -L` 仅 WebKit/AppKit 等系统框架（见 §3）；`.app` 打包后需重新列出并逐个签名（L5-03） |
| 随包 Python 运行时 | **未完成；当前开发 venv 不可重定位** | `adapters/nonebot/.venv/bin/python` 是指向 `~/.local/share/uv/python/...` 的绝对符号链接；正式包必须在 CI 用锁构建可重定位环境（L3-03） |
| 随包 PostgreSQL/OpenSSL | 样机通过（不依赖开发 PATH） | `env -i PATH=/usr/bin:/bin` 下 `postgres --version` / `psql --version` / `openssl version` 正常（见 §4） |
| 六服务二进制不依赖开发 PATH | 样机通过 | `env -i PATH=/usr/bin:/bin` 下 6 个服务与 `kiarabot-identity-bootstrap --help` 均 exit 0；`otool -L` 仅系统库（见 §4） |

## 2. Ad-hoc 签名样机（可复跑）

```bash
BIN=build/tauri-target/debug/kiarabot-desktop
codesign --force --deep -s - "$BIN"
codesign --verify --deep --strict --verbose=2 "$BIN"
codesign -dv "$BIN"          # flags=0x2(adhoc)、Signature=adhoc、TeamIdentifier=not set
spctl -a -vv "$BIN"          # 预期 rejected：无 Developer ID/公证
```

实际结果（2026-11-09）：

- `codesign --force --deep -s -`：exit 0（replacing existing signature）。
- `codesign --verify --deep --strict`：`valid on disk` / `satisfies its Designated Requirement`，exit 0。
- `spctl -a -vv`：`rejected`（符合预期：ad-hoc 未公证）。
- 说明：ad-hoc 只证明“嵌套/资源封装与签名工具链可用”，**不构成 Gatekeeper/公证验收**；发布前必须由发布者提供
  Developer ID Application 身份、钥匙串/公证凭据，并在 L5 接入 CI。

## 3. 嵌套可执行/动态库现状

PoC 阶段 `bundle.active=false`，只产出单文件 Mach-O（arm64）；`otool -L` 依赖全部为系统框架/库：

```text
/System/Library/Frameworks/WebKit.framework/.../WebKit
/System/Library/Frameworks/AppKit.framework/.../AppKit
/System/Library/Frameworks/Foundation.framework/.../Foundation
/usr/lib/libSystem.B.dylib、/usr/lib/libiconv.2.dylib
```

正式 `.app`（L3/L5）需要：

1. 打包 `KiaraBot Desktop.app`（Tauri bundle），列出 `Contents/MacOS/*` 与所有 sidecar/嵌套可执行；
2. 对每个可执行与随包动态库逐个签名（再对 bundle 整体签名），并保留 `codesign --verify --deep --strict` 证据；
3. 公证（notarytool）与 `spctl` 通过，才能作为发布验收；本机无签名身份，上述 2/3 未执行。

## 4. 资源装载样机（不依赖开发 PATH）

命令（在仓库根执行）：

```bash
# 六服务 + identity-bootstrap（--help 只验证装载与动态库解析）
for b in kiarabot-identity kiarabot-runtime kiarabot-scheduler kiarabot-model \
         kiarabot-control kiarabot-plugin-host kiarabot-identity-bootstrap; do
  env -i PATH=/usr/bin:/bin HOME=/tmp TMPDIR=/tmp "build/full-locked/bin/$b" --help
done

# PG / OpenSSL
env -i PATH=/usr/bin:/bin HOME=/tmp build/pg-16.4-install/bin/postgres --version
env -i PATH=/usr/bin:/bin HOME=/tmp build/pg-16.4-install/bin/psql --version
env -i PATH=/usr/bin:/bin HOME=/tmp build/openssl-3.5.0-install/bin/openssl version

# Adapter Python 环境（当前是开发 venv，不是可分发运行时）
env -i PATH=/usr/bin:/bin HOME=/tmp adapters/nonebot/.venv/bin/python -c "import nonebot, websockets"

# 动态依赖
otool -L build/full-locked/bin/kiarabot-identity
```

实际结果（2026-11-09）：

- 七个可执行（六服务 + identity-bootstrap）`--help` 全部 exit 0，输出为各自的 usage 文本；`otool -L` 仅
  `/usr/lib/libSystem`、`libc++`、`libresolv`、`CoreFoundation` 等系统库，**不依赖 vcpkg/构建目录动态库**。
- PostgreSQL 16.4（`postgres --version`/`psql --version`）与 OpenSSL 3.5.0 在最小环境下正常运行。
- Adapter venv 的 `python -c "import nonebot, websockets"` 在最小环境下通过；但该 venv 的 `bin/python` 是
  **指向 uv 管理的绝对路径符号链接**（见 §1），只能作为开发环境，不能作为随包运行时；正式包按 L3-03 在 CI
  构建可重定位 Python 运行时与锁定 site-packages。
- 该样机未覆盖：签名后二进制在“无开发环境、无源码目录”的干净机器上的运行；资源目录替换/隐藏源码后的
  绝对路径与 rpath 复验；这些属于 L3（macOS 原生包）与 L5（干净机器验收）。

## 5. 后续输入与任务归属

| 缺口 | 后续任务 |
| --- | --- |
| Developer ID 签名/公证/发布门禁 | L5-08（Release CI 签名/SBOM/干净机器验收）；外部前置：发布者签名身份 |
| Tauri `.app` 打包与嵌套签名清单 | L3-07（macOS/Linux 原生安装验收） |
| 可重定位 Python 运行时/锁定 wheels | L3-03 |
| 私有 PostgreSQL/OpenSSL 资源布局与装载 | L3-02、L3-05 |
| 干净机器（无开发环境）安装验收 | L5-08 |
| 卸载/信任材料清理 | L5-06 |
