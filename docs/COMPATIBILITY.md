# 兼容性与验证范围

当前版本为 Windows Alpha `0.3.0a1`。它依赖已登录并运行的官方桌面客户端，以及明确配置的本地同步目录（`synced`）或直连客户端云缓存目录（`cache_only`）。以下记录区分自动测试、客户端现场验证和 AI 客户端接入。

## 环境与接口

| 项目 | 当前范围 |
|---|---|
| 操作系统 | Windows 10/11。现有文件覆盖使用 `ReplaceFileW` 保留 `:docId` 同步标识；macOS 和 Linux 未验证。 |
| Python | 包支持 Python ≥ 3.11（3.11 / 3.12 / 3.13）；双机已验证常驻 Python 3.12 与 Python 3.13。 |
| 启动方式 | 原生支持 `buaa-drive-mcp.exe --state-dir <目录>` 与 `.cmd` 包装器，零 PowerShell 执行策略依赖；保留 `.ps1` 启动器兼容。 |
| MCP SDK | 依赖 `mcp>=2.0,<3`（`MCPServer`），提供 16 项带完整 `ToolAnnotations` 的工具、`buaa-drive://{root}/{+path}` 资源模板、引导提示词、标准 `is_error` 错误标志及 `--read-only` 只读裁剪模式。 |
| 官方客户端 | 已验证北航云盘 Windows 客户端路线（含 7.0.6.3.1520）。其他 AnyShare 版本及学校部署未验证。 |
| 目录模式 | 支持 `synced`（本地同步目录 + 对应缓存目录）与 `cache_only`（未建立 `localsyncpath` 的授权云缓存目录）。 |
| 文件类型 | 文本默认 `.md` / `.txt`（可在 `allowed_extensions` 中启用白名单纯文本，默认上限 128 KiB）；显式配置 `allow_binary: true` 与 `transfer_roots` 后，可通过 `stage_in_file` / `export_file` 流式中转白名单非可执行归档与文档（`.zip`、`.pdf`、`.docx`、`.xlsx`、`.pptx`、`.png` 等，默认上限 50 MiB）。 |

## 验证结果

| 验证层次 | 结果与边界 |
|---|---|
| 本地自动测试与构建 | 覆盖路径边界、重解析点拒绝、ADS 保留原子替换、`edit_text` 局部修订与 CRLF 保持、`cache_only` 云缓存根、流式二进制中转与同步黑名单拦截、`--state-dir` 与 `--read-only` 模式、MCP v2 协议及隔离 wheel 安装审计。 |
| GitHub Actions | Windows 自动测试矩阵覆盖 Python 3.11 / 3.12 / 3.13，并验证 wheel 构建与隔离环境安装。 |
| 官方客户端现场验证 | 虚构目录与云缓存目录的文件读取、局部编辑、摘要冲突拒绝、越界拒绝、旧版备份、客户端 `Latest` 状态及本地/缓存摘要一致通过。 |

## 使用边界

- 所有工具输出只返回目录别名与相对路径，绝不向模型暴露本机绝对路径、`gns://` 内部标识或缓存物理路径。
- 若某本地同步目录在客户端设置了扩展名排除黑名单（如排除 `.zip`/`.docx`/`.pdf`），应在对应根配置 `sync_excluded_extensions`，使工具提前返回 `sync_filter_excluded` 并引导改用支持二进制的 `cache_only` 根。
- `Latest` 是官方客户端本地状态，本地与缓存大小及摘要一致不代替独立登录远端服务器的版本核验（`cloud_version_verified: false`）。
- 首次登录、验证码和存储解锁由用户在本地完成；本项目不接收密码，也不提取客户端令牌。
