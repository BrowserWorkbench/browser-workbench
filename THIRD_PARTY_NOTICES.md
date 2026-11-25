# 第三方软件声明

Browser Workbench 自有代码采用 MIT 许可证，Copyright (c) 2026 KingFalse。第三方组件分别适用其原始许可证及取得的授权，本项目的 [MIT 许可证](LICENSE) 不改变这些组件的许可。

本声明说明主要组件的来源、许可和分发方式。完整许可文本保留在源码／插件的 `legal/` 目录、原样 vendor 目录和依赖发行包中；镜像内 `legal/` 的副本位于 `/usr/share/doc/browser-workbench/third-party/`，Debian 软件包的版权文件位于 `/usr/share/doc/*/copyright`。

## 组件、来源与分发方式

| 组件 | 上游来源 | 许可证 | 本项目的分发方式 |
| --- | --- | --- | --- |
| CloakBrowser | [CloakHQ/CloakBrowser](https://github.com/CloakHQ/CloakBrowser) | [包装库 MIT](https://github.com/CloakHQ/CloakBrowser/blob/main/LICENSE)；浏览器适用[独立许可](https://github.com/CloakHQ/CloakBrowser/blob/main/BINARY-LICENSE.md) | 镜像仅含包装库；浏览器由用户运行时从官方下载安装，不随镜像或插件分发 |
| iv8 Community 0.1.4 | [HanZzzzz000/iv8](https://github.com/HanZzzzz000/iv8) | [Community Edition License](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/LICENSE)；开源集成及打包分发已获作者同意 | 默认镜像安装官方 wheel，保留其版权和许可证；授权依据及条件见本页下文 |
| curl_cffi 社区版 | [官方 PyPI 0.17.0](https://pypi.org/project/curl-cffi/0.17.0/) | Python binding 为 MIT；原生依赖各自许可 | 镜像安装官方 wheel，保留随包许可；原生组件分发资料单独核对 |
| requests-go | [官方 PyPI 1.0.10b1](https://pypi.org/project/requests-go/1.0.10b1/) | Python 包装层 MIT；Go 核心 GPL-3.0 | 镜像安装上游发布包及随包原生库，保留 MIT、GPL 和 Go BSD 条款 |
| JsRpc | [上游 v1.099 Release](https://github.com/jxhczhl/JsRpc/releases/tag/v1.099) | [GPL-3.0](https://github.com/jxhczhl/JsRpc/blob/v1.099/LICENSE) | 镜像使用官方 Linux 二进制；源码／插件保留原样 vendor 客户端、LICENSE 和 NOTICE |
| Chromium、Debian 软件包 | Debian 软件源 | 各软件包许可 | 通过 apt 安装，保留软件包版权文件及适用的对应源码交付资料 |
| FFmpeg / libx264 | Debian 软件源、[FFmpeg](https://ffmpeg.org/legal.html) | GPL／LGPL 等，以实际构建为准 | 镜像通过 apt 安装，录像使用 H.264；按实际版本和构建选项提供适用的源码资料 |
| noVNC | [上游 v1.7.0](https://github.com/novnc/noVNC/tree/v1.7.0) | [上游各项许可](https://github.com/novnc/noVNC/tree/v1.7.0/docs) | 镜像使用固定版本归档并保留许可文件 |
| mitmproxy | [官方项目](https://github.com/mitmproxy/mitmproxy) | [MIT](https://github.com/mitmproxy/mitmproxy/blob/main/LICENSE) | 安装官方 Python 发布包并保留许可 |
| Supervisor | [官方 PyPI 4.3.0](https://pypi.org/project/supervisor/4.3.0/) | BSD-derived | 镜像通过 uv 安装官方 wheel 并保留许可 |
| websockify | [官方 PyPI 0.13.0](https://pypi.org/project/websockify/0.13.0/) | LGPLv3；依赖各自许可 | 镜像通过 uv 安装官方 wheel 并保留许可 |
| Caddy | [官方项目](https://github.com/caddyserver/caddy) | Apache-2.0 | 从官方镜像复制二进制，许可正文保存在 `legal/Apache-2.0.txt` |
| uv | [官方项目](https://github.com/astral-sh/uv) | MIT / Apache-2.0 | 从官方镜像复制二进制，许可正文保存在 `legal/uv-MIT.txt` 和 `legal/Apache-2.0.txt` |
| Node.js | 官方 Node 基础镜像 | [上游各项许可](https://github.com/nodejs/node/blob/main/LICENSE) | 保留基础镜像中的许可信息 |
| Babel AST 依赖 | npm；版本由 `skills/js-analysis/scripts/ast/package-lock.json` 记录 | 各 npm 包许可 | 用户／CI 安装；源码不包含 node_modules |
| xbsReverseSkill 方法参考 | [固定提交 5688300](https://github.com/lwjjike/xbsReverseSkill/tree/5688300f0f94ceda20fdf7f7ba2dde6899ec6064) | MIT | 保留 `legal/xbsReverseSkill-LICENSE.txt`；参考方法后独立实现 |

## CloakBrowser 与 curl_cffi 的上游回复

- **CloakBrowser** 确认开源项目可集成其 MIT 包装库，由用户在运行时从官方渠道下载浏览器二进制。二进制适用独立许可，禁止自行将其随源码仓库、发布归档或 Docker 镜像分发。作为托管服务运行浏览器，或通过 API 向第三方提供浏览器访问，需要另获 OEM／SaaS 许可。[官方回复（Issue #599）](https://github.com/CloakHQ/CloakBrowser/issues/599#issuecomment-6181714140)
- **curl_cffi** 的维护者 lexiforest 确认可使用，并要求署名。Python 绑定沿用 MIT，官方 wheel 随附的原生组件继续适用各自的许可证。[上游回复（Issue #892）](https://github.com/lexiforest/curl_cffi/issues/892#issuecomment-6312317527)

## iv8 授权记录

iv8 作者 **HanZzzzz000** 于 **2026-10-21** 在 KingFalse 提交的 [Issue #39](https://github.com/HanZzzzz000/iv8/issues/39) 中[公开回复同意](https://github.com/HanZzzzz000/iv8/issues/39#issuecomment-6310786519)：开源项目可以使用、集成 iv8，将其作为依赖或随项目打包分发，无需额外申请授权。

使用和分发时须保留 iv8 原有版权声明及许可证文件，在 README 中注明上游来源，并遵守相关声明和法律法规，不用于非法用途。

Browser Workbench 默认镜像使用官方 iv8 Community 0.1.4 wheel；安装包中的 `iv8-0.1.4.dist-info/licenses/LICENSE` 保留原始条款和 `Copyright (c) 2025 iv8 Authors` 声明，中英文 README 均注明上游项目。该公开回复是本项目集成及镜像内置 iv8 的授权依据，不将 iv8 改为 MIT，也不替代其原始许可对其他用途的约定。

## 二进制分发与对应源码

源码和插件归档包含项目代码、构建说明、依赖配置、原样 JsRpc vendor 客户端及许可文本，不包含上述预编译二进制。镜像内的上游软件及其依赖保留各自许可；项目 MIT 许可不覆盖所有镜像内容。

分发镜像时，应按实际软件版本和适用条款提供版权声明、许可证、对应源码及必要构建资料。现有源码收集器覆盖 Debian 软件包；下列说明原生组件的来源与已知边界，不能用 Debian 源码包替代：

- **requests-go**：采用上游发布包和公开源码／构建入口，包未记录主模块的准确 VCS 修订。此前检查的 `chttp` 分支保留 Go Authors BSD 版权头，但缺少其引用的 LICENSE；Go 原始条款保存在 `legal/Go-BSD-3-Clause.txt`。
- **curl_cffi**：Python binding 的 MIT 文本保存在 `legal/curl_cffi-MIT.txt`。其原生构建报告包含 BoringSSL、zlib、brotli、zstd、c-ares、libidn2、nghttp2、ngtcp2、nghttp3，各自适用其原始许可，构建资料由上游公开提供。

## 参考来源与署名

初始抓包技能及配套代码由项目发起人提供；后续控制层、工作台和分析工具在本项目维护。

JavaScript 分析方法还参考了 [js-env-patcher 固定提交](https://github.com/zhizhuodemao/js-env-patcher/tree/7b92af9a480f5af0875a2e27134a3082e53f0be9) 和 [reverse-skill 固定提交](https://github.com/715494637/reverse-skill/tree/a3e116e3c0c57075a096db696240fed20b73cfa6)。所查提交根目录未提供 LICENSE；本项目仅参考方法并独立实现，不分发这些项目的引擎、案例或私有原生组件。引入具体上游文件时需另行核对其来源和许可。
