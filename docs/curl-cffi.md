# curl_cffi 社区版集成

curl_cffi 是基于 curl-impersonate 的 Python HTTP 客户端。Browser Workbench 将其作为独立的请求复现与传输层指纹工具：普通浏览、CDP、抓包、iv8 和按需 JsRpc 保持原来的职责。

## 已接入能力

- 新建镜像从官方 PyPI 按 `pyproject.toml` 安装固定的 `curl_cffi[cli]==0.17.0`；传递依赖由 uv 按上游约束解析，沿用构建时生成的通用 requirements 哈希清单和依赖审计。镜像清单记录实际安装的 Python 包版本。
- `curl-cffi` 技能指导选择内置档案、复现请求，解释 JA3／JA3N／JA4、HTTP/2 SETTINGS／伪头顺序、HTTP/3 档案及代理影响。
- `browserctl http profiles SESSION` 列出实际版本、47 个内置 native 档案、别名映射和 H3 标记，离线运行，不读取商业缓存或调用更新服务。
- `browserctl http request SESSION --spec FILE` 在 session 已绑定的本机／SSH 容器执行单次请求。配置从控制端 stdin 传入，结果写到对应项目 `sessions/<ID>/http/<run-id>/`。
- 同一 helper 可通过 `python -m browser_workbench.http_probe` 在独立 Python 环境执行；基础控制端仍没有强制新增运行依赖。

环境信息卡显示 curl_cffi 是否安装及版本，并将 HTTP 结果路径统一列入持久化信息；查询状态不会发出 HTTP 业务请求。

详细字段及命令见 [请求说明](../skills/curl-cffi/references/requests.md)，指纹判断方法见 [指纹对照](../skills/curl-cffi/references/fingerprints.md)。旧镜像没有该模块时会明确报错；需构建新镜像后新建会话，或在确认保留项目数据后显式重建，不向正在使用的旧环境自动安装依赖。

## 三条请求路径

| 路径 | 用途 | 目标站点的 TLS 观测 |
| --- | --- | --- |
| direct | 验证客户端原生指纹、复现接口 | curl_cffi 发起的连接；忽略环境代理 |
| proxy | 用户指定的 HTTP(S)／SOCKS5 代理 | 是否保留客户端握手取决于代理是否解密 TLS |
| capture | 在已有 mitmweb 中查看内容 | mitmproxy 发起的上游连接，不能当作 curl_cffi 指纹验证 |

默认验证证书、单次请求、不重试、不跟随重定向。capture 使用会话 CA，HTTP/3 测试应选择直连或兼容代理。响应摘要区分请求到的协议和实际协商协议，并始终将 `fingerprint_verified` 留为 false：真实验证需要对应的服务端观测，不能仅凭设置参数宣布匹配。

完整响应头、最终 URL 与正文可能敏感，保存为私有目录与文件；stdout 不打印这些内容。HTTP 请求不会自动继承浏览器 Cookie，也不会修改浏览器代理、启动 JS 引擎或启用 JsRpc。

## 核对结论与边界

这里参考的上游为 [curl_cffi v0.17.0](https://github.com/lexiforest/curl_cffi/tree/v0.17.0)（源码提交 `ae03f3702678b76a2500746e1a5a7ccd1d7f6302`）；固定 tag 的 [构建配置](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/scripts/build.py)指定原生上游 [curl-impersonate v2.3.1](https://github.com/lexiforest/curl-impersonate/tree/v2.3.1)（提交 `98de20ee6b6ca6f755d59bc502f819079a3c94ac`）。这些来源说明不代替镜像原生组件的分发资料审查。

原生 tag 的 [CMake 配置](https://github.com/lexiforest/curl-impersonate/blob/v2.3.1/CMakeLists.txt)指定 curl 8.23.0 与 Brotli 1.2.1；实际 wheel 返回的版本以 `http profiles` 的 `libcurl` 字段与当次验收记录为准。

[官方 PyPI 0.17.0 元数据与文件列表](https://pypi.org/project/curl-cffi/0.17.0/)提供 Linux AMD64／ARM64 的 `cp310-abi3` manylinux wheel，可用于 CPython 3.12／3.13；包要求 Python ≥3.10、`cffi>=2.1.1`、`certifi>=2026.10.19`，CLI extra 另需 rich。现有 `certifi==2026.10.23` 满足其约束。实际解析版本仍由当次安装清单与 `uv pip check` 核对，不额外固定传递依赖。

0.17.0 新增 Chrome 151／152、Safari 27 和 Firefox 153–155 等九个内置档案，具体名称和平台见实际 `http profiles` 输出。版本与别名以固定 wheel 为准，在线 latest 文档不能直接作为支持列表。

历史核对记录：[curl_cffi v0.16.3](https://github.com/lexiforest/curl_cffi/tree/v0.16.3)（提交 `d7302948771801955bcef0d5288c137d7b74f49d`）使用 curl-impersonate 2.2.2，当时安装库报告 libcurl 8.21.0-IMPERSONATE；这些版本不代表当前镜像。

[上游 0.17.0 发布说明](https://github.com/lexiforest/curl_cffi/releases/tag/v0.17.0)还记录 WebSocket 重构、代理及 verify 修复；复杂持续连接沿用原生 `Session.ws_connect()`／`AsyncSession.ws_connect()` API，见 [固定版本 WebSocket 文档](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/docs/websockets.rst)。Workbench 的 `http request` 仍只接受 HTTP(S) 单次请求。

TLS 与 HTTP 指纹不是完整浏览器指纹；DOM、Canvas、WebGL、字体、JS 执行、出口 IP、TCP 栈、登录状态和业务逻辑需要分别分析。JA4 字符串不能直接作为输入，也不能反解出完整握手。Chrome 的扩展排列、GREASE、PSK 和 Session 复用都可能影响观测。HTTP/3 协议支持也不代表每个档案都具备准确 H3 预设。

本地测试使用自建 TLS／HTTP/2 服务，解析真实 ClientHello 和 H2 帧；验证预设差异、自定义 JA3／SETTINGS／窗口更新／伪头与普通头顺序、显式 CA、环境代理隔离、压缩正文限额、CONNECT 透明性和 HTTP/3 降级时的实际协议。原生 Python WebSocket 测试验证 WSS 证书、分片文本／二进制和关闭行为。容器测试另外比较 direct 与 capture 的上游握手并验证流量进入 mitmweb，覆盖 WSS 的直连、显式 CONNECT 与抓包。完整 QUIC/H3 指纹及真实网站行为不由这些测试证明。

## 分发

Python binding 的 MIT 文本保存在 [curl_cffi-MIT.txt](../legal/curl_cffi-MIT.txt)，wheel 自带许可也保留。原生构建报告包含 BoringSSL、zlib、brotli、zstd、c-ares、libidn2、nghttp2、ngtcp2、nghttp3；这些组件分别适用各自许可，不能统一视为 MIT。

curl_cffi 的原生部分分别适用其上游许可，保留上游来源和许可说明。现有源码收集器只覆盖 Debian，不将该归档冒称为 curl_cffi 原生组件的完整源码；上游构建资料见 [curl-impersonate v2.3.1](https://github.com/lexiforest/curl-impersonate/tree/v2.3.1)。交付流程见 [镜像对应源码](image-sources.md)，组件摘要见 [第三方说明](../THIRD_PARTY_NOTICES.md)。

本地构建与技能使用不依赖商业订阅或 API Key。
