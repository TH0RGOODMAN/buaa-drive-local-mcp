# 实现来源与许可证

本项目的访问核心为独立实现，当前不是其他项目的 fork。社区项目用于路线调研和比较；后续如引入第三方代码，应逐项核对许可证并保留要求的说明。

## 接口研究来源

接口研究参考北航云盘公开网页、其部署提供的 API 文档，以及已安装官方客户端前端中的调用行为。仓库不包含厂商 JavaScript、`app.asar`、客户端安装包或 API 文档 ZIP，也不包含账户凭据和真实用户材料。

| 来源 | 用途 |
|---|---|
| [北航云盘](https://bhpan.buaa.edu.cn/) | 核对实际服务与 AnyShare 客户端入口。 |
| [部署提供的 RESTful API 文档包](https://bhpan.buaa.edu.cn/RESTfulAPI/RESTfulAPI.zip) | 调研接口和授权协议；引用来源，不重新分发文档包。 |
| [AnyShare Windows 客户端说明](https://docs.aishu.cn/help/anyshare-enterprise-60/windows-ke-hu-duan_77173) | 核对本地同步、自动下载及缓存行为。 |
| [AnyShare 云盘与本地操作系统一体化说明](https://docs.aishu.cn/help/anyshare-enterprise-60/6yun-pan-yuwindows-cao-zuo-xi-tong-yi-ti-hua_77122) | 核对官方桌面客户端同步路线。 |

研究接口行为不等于转载厂商文件。公开可访问的资料也不自动获得重新分发许可。

## 许可证与项目名称

项目代码采用 [MIT 许可证](../LICENSE)。本项目许可证不授予使用厂商软件或转载厂商文档的额外权利。

本项目为非官方适配入口，与北京航空航天大学及爱数不存在隶属或背书关系。服务和产品名称仅用于说明兼容对象，不表示官方认证；使用相关标识时应遵守权利方要求。

## 发布状态

首个 Windows Alpha 版本 0.1.0a1 已发布，下载入口为 [GitHub Releases](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1)。功能与兼容范围见 [README](../README.md) 和 [验证记录](COMPATIBILITY.md)。

当前结果覆盖配置范围内的小文本操作和已记录的虚构样例验证，不代表全盘访问、通用客户端兼容或独立服务端最新版本验证。

参考：[GitHub 仓库许可证说明](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)、[GitHub 用户内容条款](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#d-user-generated-content)、[GitHub 冒充政策](https://docs.github.com/en/site-policy/acceptable-use-policies/github-impersonation)。
