# 北航云盘本地 MCP / CLI (`buaa-drive-local-mcp`)

[![Windows CI](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/TH0RGOODMAN/buaa-drive-local-mcp?include_prereleases&label=release)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![MCP SDK](https://img.shields.io/badge/MCP%20SDK-v2-6e56cf)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

简体中文 · **[English Documentation](README.en.md)**

**让支持 MCP 的 AI 客户端在明确授权的北航云盘（AnyShare）本地同步目录中安全查找、实体化读取与原子更新文本文件。**

`buaa-drive-local-mcp` 是面向 Windows 桌面端的本地 MCP 服务与 CLI 工具。它直接复用已登录运行的官方北航云盘客户端（本机 `127.0.0.1:10081` 缓存/同步接口与 NTFS `:docId` 替代数据流），在不读取账号凭据、不接管鼠标键盘的前提下完成占位文件按需下载、本地/缓存一致性核验以及带 SHA-256 乐观锁与自动备份的原子文本更新。

[Releases 下载](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases) · [部署与验收](docs/DEPLOYMENT.md) · [兼容性与验证记录](docs/COMPATIBILITY.md) · [安全与访问边界](docs/SECURITY.md) · [更新日志](CHANGELOG.md)

---

## 为什么需要这个项目？

北航云盘 Windows 客户端采用虚拟盘/占位文件与本地加密缓存协同的同步架构，直接把普通文件系统工具指向云盘目录会遇到三类典型问题：

1. **云端占位文件（0 字节）误读或误覆盖**：未实体化的云端文件在本地表现为 0 字节，普通文件读写工具会将其误判为空文件甚至直接截断覆盖。
2. **普通 `os.replace` 丢失同步身份**：AnyShare 桌面端依赖文件上的 NTFS `:docId` 替代数据流（ADS）追踪云端对象身份，普通跨文件替换会抹除 ADS 导致同步断裂或冲突副本。
3. **缺少范围约束与写前核验**：将整个云盘直接暴露给大模型容易越界访问无关私人材料，或在后台同步期间无锁覆盖新版本。

### 架构与数据流

```text
AI Host (Claude / Cursor / Codex / Antigravity)
   │  stdio (MCP SDK v2, ToolAnnotations + is_error 语义)
   ▼
buaa-drive-local (Policy Gate: BUAA_DRIVE_GUARD 每次调用前强制校验)
   ├── 本地受控目录树 ──► 逐级 lstat 拒绝符号链接/联接点 + ReplaceFileW 保留 :docId ADS 与旧版备份
   └── 127.0.0.1:10081 ─► 官方北航云盘桌面客户端 (GetInfoByPath 元数据校验 / RequestDownloadFile 定向实体化)
```

---

## 工具与命令一览

共提供 **8 个 stdio MCP 工具**及对应的 `buaa-drive` 命令行入口：

| MCP 工具 | CLI 命令 | 属性 | 说明 |
|---|---|---|---|
| `list_roots` | `roots` | 只读 | 查询当前授权的目录别名、读写权限、允许后缀与体积上限（不暴露本机绝对路径） |
| `list_directory` | `list` | 只读 | 分页列出授权目录内的普通文件与子目录快照 |
| `search_files` | `find` | 只读 | 在限定深度与条目预算内按文件名检索，不读取文件正文 |
| `read_text` | `read` | 只读 | 读取受控小文本；遇到 0 字节云端占位文件时自动请求客户端实体化并校验尺寸与编码 |
| `create_directory` | `mkdir` | 写入 | 在显式开启 `writable` 的根目录内创建单个新子目录 |
| `write_text` | `write` | 覆写保护 | 新建 UTF-8 文本，或校验完整 `expected_sha256` 后通过 `ReplaceFileW` 原子替换并保留旧版备份 |
| `sync_status` | `status` | 只读 | 查询单文件客户端同步状态（如 `Latest`），核对 `:docId` 与本地/缓存 SHA-256 是否一致 |
| `refresh_file` | `refresh` | 缓存刷新 | 请求官方客户端刷新单个小文件缓存；检测到本地未同步修改或版本差异时立即拒绝以保护本地内容 |
| — | `doctor` | 本地自检 | 命令行专用：核验本机保护门禁、配置目录映射及可选 `127.0.0.1:10081` 端口连通性 |

- **默认只读与乐观并发控制**：每个根目录默认 `writable: false`；更新已有文件必须传入完整的 64 位十六进制 `expected_sha256`，摘要不匹配或占位文件未实体化时拒绝覆盖。
- **受控文本类型与大小上限**：默认限定 `.md` / `.txt`（单文件默认上限 **128 KiB**）；部署者可在 `config.json` 的 `allowed_extensions` 中按需开启白名单纯文本格式（`.json`、`.yaml`、`.toml`、`.csv`、`.tex` 等），始终强制 UTF-8 / UTF-16 解码与二进制控制字符拦截。

---

## 环境要求

- **Windows 10/11 + Python 3.11 / 3.12 / 3.13**（建议使用系统常驻安装的 Python 环境）。
- **官方北航云盘 Windows 客户端已登录并保持运行**，已建立本地同步目录及对应缓存目录。
- **独立的本机工具状态目录**：不参与云盘同步、不与同步/缓存目录重叠，且与本地同步根位于**同一磁盘卷**（供原子替换暂存与旧版备份使用）。

首次登录、验证码与本机存储解锁均由使用者在本地完成；本工具不读取登录凭据或会话 Cookie。

---

## 快速开始

### 1. 安装

```powershell
git clone https://github.com/TH0RGOODMAN/buaa-drive-local-mcp.git
cd buaa-drive-local-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
```

也可直接从 [Releases](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases) 下载 `.whl` 安装到独立虚拟环境中。

### 2. 初始化沙盒测试目录

准备好符合同卷非同步要求的工具状态目录后，运行配置向导：

```powershell
.\.venv\Scripts\buaa-drive-setup.exe --storage-root 'E:\ExampleData\ToolState'
```

向导会交互式核对已有本地同步根、对应缓存目录及相对路径，并在同步根下仅新建随机命名的虚构测试子目录（`AI-Access-Test-*`），不触碰原有个人文档。

> [!IMPORTANT]
> 向导默认生成的 `synthetic_marker` 模式仅用于核验新建虚构测试目录的身份，**不能证明磁盘已加密，也无法开启真实个人资料访问**。接入真实工作目录前，须在本地配置可信的 `command` 保护核验命令，详见 [部署与验收](docs/DEPLOYMENT.md) 与 [安全说明](docs/SECURITY.md)。

### 3. 本机自检与全链路验收

进入状态目录运行生成的启动脚本：

```powershell
cd E:\ExampleData\ToolState
pwsh -NoProfile -File .\Start-CLI.ps1 doctor --check-client
pwsh -NoProfile -File .\Start-CLI.ps1 roots --check-client
pwsh -NoProfile -File .\Run-Acceptance.ps1
```

常用 CLI 操作示例：

```powershell
pwsh -NoProfile -File .\Start-CLI.ps1 list
pwsh -NoProfile -File .\Start-CLI.ps1 read 'notes/summary.md'
pwsh -NoProfile -File .\Start-CLI.ps1 write 'notes/summary.md' --input-file '.\draft.md' --expected-sha256 '<64位原文件SHA256>'
pwsh -NoProfile -File .\Start-CLI.ps1 status 'notes/summary.md'
```

### 4. 配置 MCP 客户端

在支持 stdio 的 MCP 客户端（Claude Desktop、Cursor、Codex CLI、Antigravity 等）中指向生成的 `Start-MCP.ps1`：

```json
{
  "mcpServers": {
    "buaa-drive-local": {
      "command": "pwsh",
      "args": [
        "-NoProfile",
        "-File",
        "E:\\ExampleData\\ToolState\\Start-MCP.ps1"
      ]
    }
  }
}
```

若本机未安装 PowerShell 7（`pwsh`），可将 `"command"` 改为 `"powershell.exe"`。建议将启动超时设为 **30 秒**、工具调用超时设为 **60 秒**（预留云端小文件首次实体化下载时间）。

---

## 安全与真值边界

- **本地诚实性约定**：写入返回成功代表本地落盘、ADS 保留及回读摘要核验通过；`sync_status` 中的 `Latest` 与缓存摘要一致属于桌面客户端本地观测结果，返回体显式标注 `"cloud_version_verified": false`，不冒充远端服务端独立证明。
- **零路径泄露与重解析点拦截**：所有工具输出只返回相对路径与目录别名，不向模型回显宿主机绝对路径、`gns://` 内部标识或原始客户端报错；路径解析前逐级 `lstat()` 拦截符号链接、目录联接（Junction）与重解析点。
- **云端模型数据边界**：通过 MCP 读取的文件正文会发送至当前会话所连接的模型服务，请仅将任务获准处理的目录纳入配置。

---

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pip install ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m build
```

全部自动化测试均基于临时虚构样例运行，无需登录云盘账号或触碰真实同步目录。详细兼容矩阵与双机往返实测记录见 [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md)。

## 许可证与声明

本项目按 [MIT 许可证](LICENSE) 开源发布。本项目为独立实现的非官方本地适配工具，与北京航空航天大学（BUAA）及爱数（AISHU / AnyShare）无隶属或背书关系；仓库不包含任何厂商客户端程序、账号凭据或个人文档。接口调研来源见 [docs/PROVENANCE.md](docs/PROVENANCE.md)。
