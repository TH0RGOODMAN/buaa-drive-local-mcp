# 依赖与发布内容

本项目代码使用根目录 [MIT 许可证](../LICENSE)。直接运行依赖为 `mcp>=2.0,<3`，其官方 Python SDK 使用 MIT 许可证。安装由 Python 包管理器分别获取依赖，源码归档和本项目 wheel 不捆绑第三方运行环境。

常见传递依赖许可元数据：AnyIO / Pydantic 为 MIT，HTTPX / Starlette 为 BSD-3-Clause，cryptography 为 Apache-2.0 或 BSD-3-Clause，pywin32 包标注 PSF 并包含多份组件许可。具体安装版本及各组件许可应以对应发行包为准；本项目 MIT 许可证不能重新授权第三方依赖。

若后续发布包含全部依赖的离线包或单文件可执行程序，须另行保存完整依赖清单及对应许可证声明。当前仓库不发布厂商软件、厂商脚本、凭据、个人配置、缓存或备份。
