# 部署与验收

本项目通过官方 Windows 客户端访问已配置的本地同步目录（`synced`）或直连云缓存目录（`cache_only`）。首次部署按以下步骤安装、创建虚构测试目录并完成验收。

## 环境准备

- **Windows 10/11 + 常驻安装的 Python 3.11 / 3.12 / 3.13**（切勿使用随桌面应用升级自动卸载的 MSIX 临时缓存 Python）；官方北航云盘客户端已登录并保持运行。
- 一条已存在的本地同步映射及其在客户端当前活动缓存（注意核对客户端重新初始化后是否切换到带编号的新缓存目录）中的准确目录和相对路径。
- 一个不参与云盘同步、不与同步/缓存/中转目录重叠、且**与目标目录位于同一磁盘卷**的工具状态目录（满足 `ReplaceFileW` 原子替换与备份要求）。

## 安装与向导初始化

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\buaa-drive-setup.exe --storage-root 'E:\ExampleData\ToolState'
```

向导会在状态目录生成 `config.json`、`guard.json`、`.cmd` 启动器（`Start-CLI.cmd`、`Start-MCP.cmd`、`Run-Acceptance.cmd`）、`.ps1` 启动器及配置回执。

默认 `synthetic_marker` 模式仅允许虚构资料测试，不能证明磁盘加密。接入真实工作目录前，须配置可信的 `command` 保护核验命令（详见 [访问边界与保护](SECURITY.md)）。

## 运行本机自检与全链路验收

无需安装 `pwsh` 或修改 Windows PowerShell 执行策略，直接运行：

```cmd
cd /d E:\ExampleData\ToolState
.\Start-CLI.cmd health
.\Start-CLI.cmd roots --check-client
.\Run-Acceptance.cmd
```

## 连接 MCP 客户端

推荐直接指向虚拟环境中的 `buaa-drive-mcp.exe` 并传入 `--state-dir`（零壳层启动开销、零执行策略阻碍）：

```json
{
  "mcpServers": {
    "buaa-drive-local": {
      "command": "E:\\Path\\To\\buaa-drive-local-mcp\\.venv\\Scripts\\buaa-drive-mcp.exe",
      "args": ["--state-dir", "E:\\ExampleData\\ToolState"]
    }
  }
}
```

若使用 `cc-switch` 等多模型配置切换工具管理 `~/.codex/config.toml`，请同时在切换器的 MCP 数据库与 `config.toml` 中登记该服务，防止切换模型时覆盖丢失 MCP 条目。建议设置启动超时 30 秒、工具调用超时 60 秒；仅需只读访问时可在 `args` 中追加 `"--read-only"`。
