# 来源、独立实现与发布状态

本项目的访问核心为独立实现。社区项目用于路线调研和比较，当前不是其他项目的 fork。若后续引入第三方代码，需要逐项核对许可证并保留要求的说明。

接口研究参考北航云盘公开网页、其部署提供的 API 文档，以及已安装官方客户端前端中的调用行为。研究接口行为与转载厂商文件是两件事：本仓库不包含厂商 JavaScript、`app.asar`、客户端安装包或 API 文档 ZIP，也不包含账户凭据和真实用户材料。

| 来源 | 用途 |
|---|---|
| [北航云盘](https://bhpan.buaa.edu.cn/) | 核对实际服务与 AnyShare 客户端入口。 |
| [部署提供的 RESTful API 文档包](https://bhpan.buaa.edu.cn/RESTfulAPI/RESTfulAPI.zip) | 调研接口和授权协议；引用来源，不重新分发文档包。 |
| [AnyShare Windows 客户端说明](https://docs.aishu.cn/help/anyshare-enterprise-60/windows-ke-hu-duan_77173) | 核对本地同步、自动下载及缓存行为。 |
| [AnyShare 云盘与本地操作系统一体化说明](https://docs.aishu.cn/help/anyshare-enterprise-60/6yun-pan-yuwindows-cao-zuo-xi-tong-yi-ti-hua_77122) | 核对官方桌面客户端同步路线。 |

## 许可证与名称

公开源码不自动等于开源授权。发布时以仓库根目录的 `LICENSE` 为本项目代码许可依据；项目自己的许可证不授予使用厂商软件或转载厂商文档的额外权利。公开可访问也不自动表示可重新分发。

本项目为非官方适配入口，与北京航空航天大学及爱数不存在隶属或背书关系。名称中的服务或产品名只用于说明兼容对象，不应搭配官方标识或暗示官方认证。

上述是发布资料整理的依据，不是对任何接口研究、商标或合同问题的法律定论。

参考：[GitHub 仓库许可证说明](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)、[GitHub 用户内容条款](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#d-user-generated-content)、[GitHub 冒充政策](https://docs.github.com/en/site-policy/acceptable-use-policies/github-impersonation)。

## 当前状态

首个版本为Windows Alpha 0.1.0a1，代码使用MIT。PERSONAL六文件修复已在WORK核对合并，两机均有111项测试通过、2条件跳过和虚构范围验收。独立Codex CLI实际读取/状态及同一文件双向摘要已有证据；WORK当前聊天已实际调用MCP，PERSONAL桌面热加载尚未验证。不称全盘、通用兼容或独立服务端最新版本验证。
