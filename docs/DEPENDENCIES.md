# 依赖与发布内容

本项目代码使用根目录MIT许可证。直接运行依赖为`mcp==1.30.0`，其Python SDK使用MIT许可证。安装由Python包管理器分别获取依赖，源码ZIP和本项目wheel不捆绑第三方运行环境。

当前测试环境的部分传递依赖许可元数据：AnyIO/Pydantic为MIT，HTTPX/Starlette为BSD-3-Clause，cryptography为Apache-2.0或BSD-3-Clause，pywin32包标注PSF并包含多份组件许可。具体安装版本及各组件许可应以对应发行包为准；本项目MIT不能重新授权它们。

若以后发布带全部依赖的离线包或可执行程序，应另外保存完整依赖清单及相应许可证，不能沿用本次“只含自己源码”的核验结果。当前不发布厂商软件、厂商JS、凭据、个人配置、缓存或备份。
