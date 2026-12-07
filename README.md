# Browser Workbench

<img align="right" src="assets/icon.svg" width="144" height="144" alt="Browser Workbench 标志">

[English](README.en.md) · [快速开始](#快速开始) · [工作台能力](#工作台能力) · [数据目录](#数据保存在哪里) · [文档与发布](#文档与发布) · [联系我](#联系我)

Browser Workbench 是一个 **ChatGPT / Codex 桌面插件**，也是一个面向爬虫工程师的**开源浏览器工作台**。在本机 Docker 或自有 SSH 服务器上启动一台浏览器「云电脑」，就可以在对话中操作浏览器、查看网络流量、分析 JavaScript、复现请求和导出结果。

[![GitHub 发布与下载](https://img.shields.io/badge/GitHub-%E5%8F%91%E5%B8%83-24292f?style=flat-square&logo=github&logoColor=white)](https://github.com/BrowserWorkbench/browser-workbench/releases)
[![GHCR 镜像](https://img.shields.io/badge/GHCR-%E9%95%9C%E5%83%8F-0969da?style=flat-square&logo=github&logoColor=white)](https://github.com/orgs/BrowserWorkbench/packages/container/package/browser-workbench)
[![Docker Hub 镜像](https://img.shields.io/badge/Docker_Hub-%E9%95%9C%E5%83%8F-2496ed?style=flat-square&logo=docker&logoColor=white)](https://hub.docker.com/r/browserworkbench/browser-workbench/tags)
[![MIT 许可证](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF%E8%AF%81-MIT-287a45?style=flat-square&logo=opensourceinitiative&logoColor=white)](LICENSE)
[![支持 macOS 和 Linux](https://img.shields.io/badge/macOS%20%7C%20Linux-4493F8?style=flat-square)](docs/installation.md#先选择执行位置)
[![LINUX DO](https://img.shields.io/badge/Community-LINUX%20DO-ffb000?style=flat-square)](https://linux.do/)

## 快速开始

### 安装插件

#### 交给 ChatGPT 或 Codex 安装

把下面的提示词复制到能在你电脑上执行命令的桌面对话。

```text
请从 GitHub 仓库 BrowserWorkbench/browser-workbench 安装并启用 Browser Workbench。已安装就复用。
按插件的 browser-setup 流程直接完成首次准备，暂不创建工作台环境。

1. 使用我指定的运行目标，其次用已配置的默认目标。都没有时，问我选本机 Docker 还是 SSH 服务器。
2. 用插件自带的 browserctl 运行 doctor --client 和 --target NAME doctor，NAME 换成选定目标名。
   补齐缺项后复查。需要我登录或授权时，告诉我具体操作。
3. 优先复用目标主机上的兼容镜像。缺失时并行从 GHCR 和 Docker Hub 拉取，使用首个通过兼容检查的镜像。
   两边都失败就停在这一步，列出各自的错误，并提醒我检查目标主机的网络。
4. 在插件目录运行 python3 scripts/download_cloakbrowser.py --target NAME，复用目标上的缓存或完成下载，确认 cloakbrowser.status 为 ready。

完成后告诉我插件版本及启用状态、运行目标、依赖检查结果、镜像来源和架构，以及 CloakBrowser 版本和缓存路径。
```

#### 手动安装

在支持插件的 Codex 客户端终端执行以下命令。ChatGPT 桌面端可使用客户端提供的插件安装入口。

```bash
codex plugin marketplace add BrowserWorkbench/browser-workbench
codex plugin add browser-workbench@browser-workbench
```

也可以添加来源后重启客户端，从插件目录中选择 **Browser Workbench** 安装。[安装指南](docs/installation.md)

### 选择运行位置

控制端需要 Python 3.12+，从 GitHub 插件来源安装时需要 Git。Docker 装在实际运行容器的机器上，并使用 Linux 容器模式。

| 运行方式 | 准备什么 | 怎么访问 |
| --- | --- | --- |
| **本机 Docker** | 在本机安装并启动 Docker | 打开会话给出的本机入口 |
| **SSH 服务器** | 服务器安装 Docker 和 `python3`，控制端配置好 SSH 登录 | 在电脑上建立 SSH 转发，再打开实际返回的地址 |

工作台先复用目标上的兼容镜像。镜像缺失时，在完整的插件或源码目录执行下列命令，`NAME` 是已配置的目标名。目标主机会并行从 GHCR 和 Docker Hub 拉取，使用首个通过兼容性检查的镜像。

```bash
python3 scripts/browserctl --target NAME image pull
```

两个来源都失败时，检查运行 Docker 的主机网络。也可以在选定主机上[从源码构建镜像](docs/installation.md#手动从源码构建镜像)。[目标配置](docs/installation.md#本机或-ssh-服务器)

### 创建第一个环境

打开自己的项目目录并开启新对话，复制符合你运行位置的提示词。

**本机 Docker**

> 使用 Browser Workbench 检查本机依赖并准备镜像，在当前项目创建 Chromium 抓包环境，打开 example.com，显示工作台入口、服务状态和数据保存位置。

**SSH 服务器**

> 使用 Browser Workbench 检查 SSH 别名 my-server 对应的服务器并准备镜像，在服务器上创建 Chromium 抓包环境，提供 SSH 隧道命令、工作台入口和完整的环境信息。

把 `my-server` 换成自己的 SSH 别名。创建后，环境信息卡会列出运行主机、访问地址、服务状态和会话目录。[使用手册](docs/usage.md)

## 工作台能力

工作台把 **noVNC 桌面、mitmweb 抓包和 CDP 调试**集中在一个端口，默认绑定运行主机的回环地址。

| 任务 | 可以做什么 |
| --- | --- |
| **操作浏览器** | 通过 noVNC 使用 Chromium 或 CloakBrowser，也可以用 CDP 连接自动化工具。 |
| **查看和导出流量** | 查询、过滤及等待 HTTP、HTTPS、WebSocket 流量，导出 HAR 或 mitm 文件并校验。 |
| **分析与复现 JavaScript** | 使用 CDP、Hook 和 AST 工具分析页面行为，用 iv8 做函数复现、离线回放和环境差分。 |
| **复现 HTTP 请求** | 默认使用 curl_cffi，可选 requests-go／Go-uTLS，支持浏览器 TLS 指纹、快照和 ClientHello 对照。 |
| **导出页面函数** | 按需启动 JsRpc，绑定指定页面和函数，生成调用器与函数专用凭据。 |
| **录制桌面** | 按需录制，默认 5 FPS，输出带 faststart 的 H.264 MP4，录像只包含画面。 |
| **构建与迁移镜像** | 构建、保存和校验镜像，或经 SSH 传到另一台 Docker 主机并导入。 |

工作台镜像内置 CloakBrowser 的 Python 接入包。创建环境时，工作台检查运行主机的共享缓存，缺失时从官方渠道下载浏览器二进制。也支持提前下载。[下载与缓存说明](docs/installation.md#创建第一个环境)

## 数据保存在哪里

| 数据 | 默认位置 |
| --- | --- |
| 本机环境 | 当前项目的 `sessions/<ID>/` |
| SSH 环境 | 服务器登录用户的 `~/.BrowserWorkbench/sessions/<ID>/` |
| 指定远程项目的环境 | 服务器上该项目的 `sessions/<ID>/` |
| CloakBrowser 共享缓存 | 运行主机的 `~/.BrowserWorkbench/runtimes/cloakbrowser/` |

每个环境独立保存浏览器配置、代理证书、抓包和录像。容器停下后数据仍保留，会话可以恢复或重建。镜像归档用于迁移镜像，会话数据保存在上表对应目录。对外分享前，请核对抓包、浏览器配置和录像中的私人信息。[存储说明](docs/storage.md) · [隐私说明](PRIVACY.md)

## 文档与发布

| 你想了解 | 入口 |
| --- | --- |
| 安装、更新、SSH 配置 | [安装指南](docs/installation.md) |
| 会话管理、抓包、录像和导出 | [使用手册](docs/usage.md) |
| 页面函数导出 | [JsRpc](docs/jsrpc.md) |
| HTTP 请求和指纹对照 | [curl_cffi](docs/curl-cffi.md) · [requests-go](docs/requests-go.md) |
| Debian apt 与 uv 镜像源 | [镜像源配置](skills/browser-images/references/china-mirrors.md) |
| 开发、测试和发布 | [贡献指南](CONTRIBUTING.md) · [测试说明](docs/testing.md) · [发布指南](docs/releasing.md) |

插件安装包和源码见 [GitHub Releases](https://github.com/BrowserWorkbench/browser-workbench/releases)。镜像分发见 [GHCR](https://github.com/orgs/BrowserWorkbench/packages/container/package/browser-workbench) 和 [Docker Hub](https://hub.docker.com/r/browserworkbench/browser-workbench/tags)。可用版本和架构以发布标签为准。

## 许可与鸣谢

Browser Workbench 由 KingFalse 维护，自有代码采用 [MIT 许可证](LICENSE)。第三方组件各自适用其许可，条款、来源和分发方式见 [第三方软件声明](THIRD_PARTY_NOTICES.md) 与 [镜像来源说明](docs/image-sources.md)。[安全问题反馈](SECURITY.md)

感谢 [LINUX DO](https://linux.do/) 社区分享开源项目和开发经验。

- **CloakBrowser** 提供可选浏览器，二进制由运行主机从官方渠道下载。[项目](https://github.com/CloakHQ/CloakBrowser) · [上游回复](https://github.com/CloakHQ/CloakBrowser/issues/599#issuecomment-6181714140)
- **mitmproxy 与 mitmweb** 提供代理、捕获和流量检查界面。[项目](https://github.com/mitmproxy/mitmproxy)
- **iv8 Community** 提供离线 JavaScript 执行。感谢 HanZzzzz000 同意开源集成与镜像分发。[项目](https://github.com/HanZzzzz000/iv8) · [上游授权](https://github.com/HanZzzzz000/iv8/issues/39#issuecomment-6310786519)
- **JsRpc** 提供按需导出页面函数的能力。[项目](https://github.com/jxhczhl/JsRpc)
- **curl_cffi 社区版与 curl-impersonate** 提供默认 HTTP 客户端与浏览器传输层指纹支持。感谢维护者 lexiforest 确认可使用 curl_cffi。[上游回复](https://github.com/lexiforest/curl_cffi/issues/892#issuecomment-6312317527)
- **requests-go、requests Go 核心和 uTLS** 提供可选 Go 网络栈及 TLS 对照。[requests-go](https://github.com/wangluozhe/requests-go) · [requests Go 核心](https://github.com/wangluozhe/requests) · [uTLS](https://github.com/refraction-networking/utls)
- **Babel** 提供 AST 解析、遍历与代码生成。[项目](https://babeljs.io/)

JavaScript 分析工具参考了以下项目的方法，相关实现由 Browser Workbench 独立维护。[xbsReverseSkill](https://github.com/lwjjike/xbsReverseSkill/tree/5688300f0f94ceda20fdf7f7ba2dde6899ec6064) · [js-env-patcher](https://github.com/zhizhuodemao/js-env-patcher/tree/7b92af9a480f5af0875a2e27134a3082e53f0be9) · [reverse-skill](https://github.com/715494637/reverse-skill/tree/a3e116e3c0c57075a096db696240fed20b73cfa6)

## 联系我

微信扫码添加好友。[发送邮件](mailto:browserworkbench@gmail.com)

<p>
  <a href="assets/WechatQR.jpg"><img src="assets/WechatQR.jpg" width="260" alt="微信联系二维码"></a>
</p>
