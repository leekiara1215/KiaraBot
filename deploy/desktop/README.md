# 桌面启动器发布资源（W1 样例）

> 状态：样例与目录约定，**不是可安装产物，也不代表发布承诺**。
> W1 只实现启动器核心（`launcher/`）与资源清单校验；Tauri 壳、安装器、签名、
> 三平台打包均在后续 L0/L1/L4/L5 任务中实现。
> 设计来源：[跨平台启动器实施方案](../../docs/plans/cross-platform-launcher.md)；
> 任务拆分：[跨平台启动器任务清单](../../docs/plans/cross-platform-launcher-tasks.md)。

## 文件

| 文件 | 用途 |
| --- | --- |
| `resource-manifest.example.json` | 发布资源清单 schema v1 示例。三个文件的内容与摘要自洽，可用于验证 `install --dry-run` 的 staging 校验路径。 |

## 资源清单字段（schema v1）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schema_version` | 整数 | 固定为 `1`；与 `launcher/core` 的 `MANIFEST_SCHEMA_VERSION` 一致。 |
| `release_version` | 字符串 | 该资源包对应的应用版本；必须与安装状态里的版本一致，混装应被拒绝。 |
| `platform.os` | 字符串 | `macos` / `linux` / `windows`。 |
| `platform.arch` | 字符串 | `aarch64` / `x86_64`。 |
| `files[].path` | 字符串 | 相对 staging 根的 `/` 分隔路径；禁止绝对路径、`..`、空段、反斜杠。 |
| `files[].size` | 整数 | 精确字节数；不匹配即拒绝。 |
| `files[].sha256` | 字符串 | 小写十六进制 SHA-256；不匹配即拒绝。 |
| `files[].executable` | 布尔 | 解包后是否保留可执行位（Unix）。 |

校验规则：staging 目录必须是真实目录，逐文件拒绝符号链接与逃逸路径；校验在解包/安装前完成，
不修改用户数据目录。

## 目录布局约定（建议，尚未落地）

```text
<resource-root>/
  bin/                     # 六个 C++ 服务、kiarabot-pg-initialize、kiarabot-identity-bootstrap、launcher
  libexec/                 # 私有辅助可执行文件
  lib/                     # 动态库（按平台收集）
  share/panel/             # panel/dist 静态文件
  share/example/           # 样例/说明文件
  runtime/python/          # 可重定位 Python 运行时与锁定 Adapter/SDK 依赖
  runtime/postgres/        # 私有 PostgreSQL server 与客户端工具
  licenses/                # 许可证与 SBOM
  manifest.json            # 本清单（与资源一起签名）
```

应用资源按版本只读存放；用户数据目录独立（见
[启动器模块文档](../../docs/modules/launcher.md)）。W1 未实现解包、签名校验与版本目录管理。

## 用启动器校验样例清单

```bash
# 构造与样例清单完全一致的 staging 目录
work="$(mktemp -d)"
mkdir -p "$work/bin" "$work/share/example" "$work/share/panel"
printf '#!/bin/sh\nexit 0\n' > "$work/bin/kiarabot-launcher-example"
printf 'KiaraBot desktop resource example\n' > "$work/share/example/NOTICE.txt"
printf '<!doctype html><title>example</title>\n' > "$work/share/panel/index.html"

# 需要先按 docs/spec/toolchain.md 准备 Rust stable 工具链
cd launcher && cargo run --bin kiarabot-launcher -- \
  install --dry-run --json \
  --manifest ../deploy/desktop/resource-manifest.example.json \
  --staging-dir "$work"
```
