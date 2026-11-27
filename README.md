# 北航云盘本地 MCP / CLI (`buaa-drive-local-mcp`)

[![Windows CI](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/TH0RGOODMAN/buaa-drive-local-mcp?include_prereleases&label=release)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![MCP SDK](https://img.shields.io/badge/MCP%20SDK-v2-6e56cf)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

简体中文 · **[English Documentation](README.en.md)**

**让支持 MCP 的 AI 客户端（Codex、Claude Code、Cursor、Antigravity 等）在明确授权的北航云盘（AnyShare）同步目录与云端直连缓存目录中，零鼠标完成检索、实体化读取、局部修订、二进制归档中转与同步核验。**

`buaa-drive-local-mcp` 是面向 Windows 桌面端的本地 MCP 服务与 CLI 工具。它直接复用已登录运行的官方北航云盘客户端（本机 `127.0.0.1:10081` 缓存/同步接口与 NTFS `:docId` 替代数据流），在不读取账号凭据、不接管系统鼠标键盘的前提下，解决云盘 AI 自动化中最常见的四大痛点：

1. **云端占位文件（0 字节）误读或误覆盖**：未实体化的云端文件在本地表现为 0 字节，本工具自动通过客户端接口按需实体化（Hydration），并在目标未实体化时严格拦截覆盖。
2. **普通 `os.replace` 抹除同步身份**：AnyShare 桌面端依赖 NTFS `:docId` 替代数据流（ADS）追踪云端对象，本工具通过 Win32 `ReplaceFileW` 原地合并替换流，强制 `expected_sha256` 乐观锁并保留旧版备份。
3. **未映射云端目录与二进制附件（`.zip`/`.pdf`/`.docx`）盲区**：同时支持配对本地同步根（`synced`）与直连云缓存根（`cache_only`），并通过受控本地中转根（`transfer_roots` + `stage_in_file` / `export_file`）流式传输压缩包与 Office/PDF 文档，不占用大模型上下文窗口；对被客户端后缀黑名单过滤的同步目录自动提前拦截并提示可用二进制根。
4. **Windows PowerShell 执行策略阻断**：原生支持 `buaa-drive-mcp.exe --state-dir <状态目录>` 直连启动及 `.cmd` 包装器，无需安装 `pwsh` 或放宽系统 `ExecutionPolicy`。

[Releases 下载](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases) · [部署与验收](docs/DEPLOYMENT.md) · [兼容性与验证记录](docs/COMPATIBILITY.md) · [安全与访问边界](docs/SECURITY.md) · [更新日志](CHANGELOG.md)

---

## 架构与数据流

```text
AI Host (Codex / Claude / Cursor / Antigravity)
   │  stdio (MCP SDK v2: 16 Tools + Resource Template + Guided Prompt + --read-only 模式)
   ▼
buaa-drive-local (--state-dir / BUAA_DRIVE_GUARD 每次调用前强制核验保护策略)
   ├── synced 同步目录树 / cache_only 直连云缓存根
   │     └── 逐级 lstat 拦截重解析点 + ReplaceFileW 保留 :docId ADS 与旧版备份
   ├── transfer_roots 本地中转根
   │     └── 256 KiB 分块流式 SHA-256 核验，零上下文膨胀转入/导出 .zip/.pdf/.docx
   └── 127.0.0.1:10081 (禁用代理与重定向)
         └── 官方北航云盘客户端 (GetInfoByPath 元数据核验 / RequestDownloadFile 定向实体化)
```

---

## 16 项 MCP 工具与 CLI 命令一览

| MCP 工具 | CLI 命令 | 属性 | 说明 |
|---|---|---|---|
| `health_check` | `health` / `doctor` | 只读 | 单次自检保护门禁、各根目录与中转根可用性、暂存区及 `127.0.0.1:10081` 连通性 |
| `list_roots` | `roots` | 只读 | 查询授权目录别名、模式（`synced`/`cache_only`）、读写/二进制权限、同步过滤黑名单与中转根 |
| `list_directory` | `list` | 只读 | 分页列出单层目录快照（支持按 `name`/`size`/`mtime` 排序及详情模式） |
| `directory_tree` | `tree` | 只读 | 一次调用返回受深度与条目预算约束的递归目录树（支持 `exclude_patterns`） |
| `search_files` | `find` | 只读 | 支持文件名子串/通配符（`*.md`）、扩展名过滤及本地小文本受控正文检索（`content_query`） |
| `get_file_info` | `info` | 只读 | 查询任意文件或目录（含 `.zip`/`.pdf`/`.docx`）大小、时间、`:docId`、客户端状态与流式 SHA-256 |
| `read_text` | `read` | 只读 | 读取受控文本（自动实体化 0 字节占位）；支持行区间/`head_lines`/`tail_lines` 且保留整文件 `sha256` |
| `read_multiple_files` | `read-many` | 只读 | 单轮批量读取最多 10 份受控文本，单文件异常相互隔离 |
| `create_directory` | `mkdir` | 写入 | 在可写目录内创建子目录（可选 `parents=true` 多级创建与 `exist_ok=true`） |
| `write_text` | `write` | 覆写保护 | 新建 UTF-8 文本，或校验完整 `expected_sha256` 后通过 `ReplaceFileW` 原子替换并保留备份 |
| `edit_text` | `edit` | 覆写保护 | 基于 `expected_sha256` 的局部精确替换（自动保持 CRLF/LF，支持 `dry_run` 预览 unified diff） |
| `stage_in_file` | `stage-in` | 覆写保护 | 从授权 `transfer_root` 流式发布二进制（`.zip`/`.pdf`/`.docx` 等）或文本文件至目标云盘根 |
| `export_file` | `export` | 本地导出 | 按需实体化云盘文件并流式导出至可写 `transfer_root`，全程双端 SHA-256 校验 |
| `sync_status` | `status` | 只读 | 查询单文件客户端状态（如 `Latest`），核对 `:docId` 与本地/缓存 SHA-256 一致性 |
| `wait_for_sync` | `wait` | 只读 | 在 `1..60` 秒窗口内等待文件追平为 `Latest` 且哈希一致，自动容忍客户端更新 ADS 的瞬态竞争 |
| `refresh_file` | `refresh` | 缓存刷新 | 请求官方客户端刷新单个文件缓存；发现本地未同步修改或冲突时立即拒绝以保护本地内容 |

此外服务端还提供：
- **MCP 资源模板**：`buaa-drive://{root}/{+path}`（受同一保护门禁与扩展名约束的只读文本资源）。
- **只读启动模式（`--read-only`）**：传入 `--read-only`（或 `BUAA_DRIVE_READ_ONLY=1`）时，自动从 `tools/list` 移除全部写入/刷新工具并在运行层双重拦截。

---

## 快速开始

### 1. 安装

需要 **Windows 10/11 + 常驻安装的 Python 3.11 / 3.12 / 3.13**（避免使用随宿主更新自动清理的临时沙盒 Python），并保持官方北航云盘客户端已登录运行：

```powershell
git clone https://github.com/TH0RGOODMAN/buaa-drive-local-mcp.git
cd buaa-drive-local-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
```

### 2. 初始化沙盒测试目录

准备一个不参与云盘同步、且与同步目录位于**同一磁盘卷**的工具状态目录，运行配置向导：

```powershell
.\.venv\Scripts\buaa-drive-setup.exe --storage-root 'E:\ExampleData\ToolState'
```

向导仅在指定映射下新建随机命名的虚构测试子目录（`AI-Access-Test-*`），同时生成零执行策略依赖的 `.cmd` 与 `.ps1` 启动器。

> [!IMPORTANT]
> 向导默认生成的 `synthetic_marker` 模式仅用于核验新建虚构测试目录身份，**不能证明磁盘加密，也无法开启真实个人资料访问**。接入真实目录前须配置可信的 `command` 保护核验命令，详见 [部署与验收](docs/DEPLOYMENT.md) 与 [安全说明](docs/SECURITY.md)。

### 3. 本机自检与全链路验收

```cmd
cd /d E:\ExampleData\ToolState
.\Start-CLI.cmd health
.\Run-Acceptance.cmd
```

### 4. 配置 MCP 客户端（推荐原生可执行直连，零 PowerShell 依赖）

**JSON 格式客户端（Claude Desktop / Cursor / Antigravity 等）：**

```json
{
  "mcpServers": {
    "buaa-drive-local": {
      "command": "E:\\Path\\To\\buaa-drive-local-mcp\\.venv\\Scripts\\buaa-drive-mcp.exe",
      "args": [
        "--state-dir",
        "E:\\ExampleData\\ToolState"
      ]
    }
  }
}
```

**Codex (`~/.codex/config.toml`)：**

```toml
[mcp_servers.buaa-drive-local]
command = 'E:\Path\To\buaa-drive-local-mcp\.venv\Scripts\buaa-drive-mcp.exe'
args = ["--state-dir", 'E:\ExampleData\ToolState']
startup_timeout_sec = 30
tool_timeout_sec = 60
```

若仅允许模型只读浏览，可在 `args` 末尾追加 `"--read-only"`。

---

## 安全与真值边界

- **诚实性约定**：本地写入/中转成功代表本地落盘、`:docId` 保留及流式 SHA-256 回读核验通过；`sync_status` / `wait_for_sync` 的 `Latest` 来自本机官方客户端状态与缓存比对，返回体显式保留 `"cloud_version_verified": false`，不冒充独立远端服务端重登证明。
- **零路径泄露与重解析点拦截**：所有工具输出仅包含目录别名与相对路径，绝不回显宿主机盘符路径、`gns://` 对象标识或原始客户端响应；每次打开前逐级 `lstat()` 拦截符号链接、目录联接（Junction）与重解析点，并通过 `fstat()` 快照防止并发抽换。

---

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pip install ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m build
```

## 许可证与声明

本项目按 [MIT 许可证](LICENSE) 开源发布。本项目为独立实现的非官方本地适配工具，与北京航空航天大学（BUAA）及爱数（AISHU / AnyShare）无隶属或背书关系；仓库不包含任何厂商程序、账号凭据或个人文档。接口调研来源见 [docs/PROVENANCE.md](docs/PROVENANCE.md)。
