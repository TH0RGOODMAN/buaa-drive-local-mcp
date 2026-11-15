# 北航云盘 MCP / CLI

[![Windows CI](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml)
[![Alpha](https://img.shields.io/badge/release-v0.1.0--alpha.1-orange)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1)
[![MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**让支持 MCP 的 AI 客户端在北航云盘同步目录中查找、读取和更新文本。**

`buaa-drive-local-mcp` 提供 Windows 本地 MCP 服务和命令行工具，复用已登录的官方北航云盘客户端完成同步。适用于已配置目录中的 Markdown / TXT 文件，例如查找项目笔记、读取材料摘要或更新文档。

[下载 Alpha](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1) · [部署指南](docs/DEPLOYMENT.md) · [兼容性](docs/COMPATIBILITY.md) · [安全说明](docs/SECURITY.md) · [更新日志](CHANGELOG.md)

## 功能

以下七项操作均可通过 MCP 或 CLI 调用，支持范围内的日常操作无需控制鼠标。

| MCP 工具 | CLI 命令 | 用途 |
|---|---|---|
| `list_directory` | `list` | 列出配置目录中的文件和子目录 |
| `search_files` | `find` | 按文件名查找已映射内容 |
| `read_text` | `read` | 读取小文本，必要时通过官方客户端获取占位文件 |
| `create_directory` | `mkdir` | 在允许写入的目录中新建子目录 |
| `write_text` | `write` | 新建文本，或校验原文件摘要后更新并保留旧版备份 |
| `sync_status` | `status` | 查询单文件的客户端状态，比对本地与缓存内容 |
| `refresh_file` | `refresh` | 请求官方客户端刷新单个小文件，遇到未同步修改或版本冲突时停止 |

访问范围由本地配置限定，根目录默认只读，写入需逐根开启。文本默认上限为 **128 KiB**；更新已有文件需要完整的 `expected_sha256`，摘要不匹配时拒绝覆盖。

## 环境要求

- **Windows + Python 3.12**。当前验证范围见[兼容性文档](docs/COMPATIBILITY.md)。
- **官方北航云盘客户端已登录并保持运行**，已配置本地同步目录及对应缓存目录。
- **独立的工具状态目录**，不参与同步，与同步根、缓存根分离，并与本地同步根位于同一卷。

首次登录、验证码和存储解锁由使用者在本地完成。

## 快速开始

### 1. 安装

获取源码后，在项目目录中创建独立 Python 环境：

```powershell
git clone https://github.com/TH0RGOODMAN/buaa-drive-local-mcp.git
cd buaa-drive-local-mcp
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
```

也可从 [Releases](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1) 下载 wheel，使用虚拟环境中的 Python 安装：

```powershell
.\.venv\Scripts\python.exe -m pip install 'E:\ExampleData\Downloads\buaa_drive_local_mcp-0.1.0a1-py3-none-any.whl'
```

示例路径需替换为实际路径。没有 `py` 启动器时，直接使用已安装的 Python 3.12 可执行文件。当前安装包通过 GitHub Releases 分发。

### 2. 配置测试目录

先准备符合环境要求的工具状态目录，再运行向导：

```powershell
.\.venv\Scripts\buaa-drive-setup.exe --storage-root 'E:\ExampleData\ToolState'
```

向导会询问已有本地同步根、对应缓存目录及缓存相对路径。它只在指定映射中新建随机名称的虚构测试子目录，不读取原有文档。

默认 `synthetic_marker` 模式只允许访问该测试目录，**不能证明存储已加密，也不能开启真实资料访问**。接入真实目录前，须配置本机保护检查命令，并核验同步、缓存和状态目录的保护范围，详见[部署与验收](docs/DEPLOYMENT.md)和[安全说明](docs/SECURITY.md)。

### 3. 检查与使用

配置成功后，在工具状态目录中执行生成的启动器：

```powershell
cd E:\ExampleData\ToolState
pwsh -NoProfile -File .\Start-CLI.ps1 doctor
pwsh -NoProfile -File .\Start-CLI.ps1 list
pwsh -NoProfile -File .\Run-Acceptance.ps1
```

`Run-Acceptance.ps1` 使用虚构文件检查读写、冲突拒绝、备份、客户端同步状态及 MCP 协议，并将回执保存在状态目录。生成的配置和启动器包含本机路径与保护参数，应保留在部署环境内。

没有 `pwsh` 时，可使用本机执行策略允许的 Windows PowerShell，或按生成启动器的环境配置直接调用 Python 模块。

## 连接 MCP 客户端

服务使用 **stdio** 传输。将客户端启动命令指向向导生成的 `Start-MCP.ps1`。采用 `mcpServers` JSON 格式的客户端可参考：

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

将示例路径替换为本机生成的启动器路径；其他客户端按其配置格式填写相同命令和参数。客户端支持超时设置时，建议启动超时 **30 秒**、工具调用超时 **60 秒**。

保存并重新加载连接后，可以试用：“列出 workspace 中的文件，并读取验收文件。”实际工具调用通过后，再开始使用。部署验收通过与 AI 客户端已加载服务是两个独立检查步骤。

## 使用范围

- 文件查找覆盖已配置的同步目录。当前未提供全盘远端搜索、删除、分享或认证自动化。
- 写入成功表示本地回读通过；云盘同步由官方客户端处理。`Latest` 和本地/缓存摘要一致是客户端观测结果，不能独立证明服务端内容为最新版本。
- CLI / MCP 访问前均执行保护检查；配置缺失、检查失败或状态未知时拒绝资料读写。目录约束适用于可信本地工作区，不能替代操作系统沙箱。
- 文件内容通过 MCP 返回给 AI 客户端。使用云端模型时，内容可能进入模型请求，应只提供当前任务获准处理的材料。

## 开发与验证

在**源码项目目录**中安装开发依赖并运行测试：

```powershell
.\.venv\Scripts\python.exe -m pip install '.[dev]'
.\.venv\Scripts\python.exe -m pytest -q
```

测试使用虚构样例，临时目录应符合本机保护要求并位于同步范围之外。Windows 自动测试、安装和包构建已通过；官方客户端现场验证及单文件同步结果见[验证记录](docs/COMPATIBILITY.md)。

问题反馈请提供版本、错误代码和脱敏的最小复现，见 [Issues](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/issues)。

## 许可证

代码采用 [MIT 许可证](LICENSE)。本项目为独立实现的非官方工具，与北京航空航天大学及爱数不存在隶属或背书关系；仓库不包含厂商客户端文件、账号凭据或个人材料。接口研究来源见[实现来源](docs/PROVENANCE.md)。
