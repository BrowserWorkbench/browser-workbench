# 指纹对照与社区版边界

核对基线为 curl_cffi 0.17.0，源码提交 `ae03f3702678b76a2500746e1a5a7ccd1d7f6302`；固定 tag 的 [构建配置](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/scripts/build.py)指定 curl-impersonate 2.3.1。以实际 `http profiles` 输出为准；在线 latest 文档可能已经列出比锁定版本更新的浏览器。

## 哪一层的指纹

| 对象 | curl_cffi 能做什么 |
| --- | --- |
| TLS ClientHello | 浏览器预设、自定义 cipher/extension/group 顺序及 extra_fp 参数 |
| HTTP/2 | SETTINGS、WINDOW_UPDATE、PRIORITY、伪头顺序及普通请求头行为 |
| HTTP/3 / QUIC | 库具备支持；只有部分预设有专门的 H3 档案，也可按上游 API 使用 Perk 等参数 |
| JA3 / JA3N / JA4 | 用来观测和比较；哈希不是可逆的完整配置，库不接受 `ja4=` 字符串参数 |
| 浏览器 JS、DOM、Canvas、WebGL、字体与页面执行 | 不由 HTTP 客户端提供；使用真实浏览器 |
| 出口 IP、TCP/IP 栈、登录状态、请求时序与业务规则 | 不是选择一个 TLS 档案就能保证一致 |

## 内置档案与别名

该基线含 47 个 native 档案。示例映射为 `chrome → chrome152`、`firefox → firefox155`、`safari → safari270`、`edge → edge101`。`chrome152` 目标平台是 Windows 10，macOS 版本另有 `chrome152_macos`；它们可在 Linux 容器发出，但不会改变宿主机的 TCP 栈或页面环境。不要仅凭 `edge` 别名推断它是新的 Edge。

原生档案由已安装库列出，不使用商业服务返回的版本列表。`h3_fingerprints: false` 表示没有专门的 H3 预设，不能把“支持 HTTP/3 协议”写成“该浏览器的 HTTP/3 指纹已经匹配”。`v3` 允许降级，`v3only` 要求 H3；结果中的实际协议才是协商结果。

未收录的浏览器版本只能做有证据支持的近似，不能因版本接近就宣布指纹相同。

上游另提供主要浏览器的免费档案更新和商业更新。本集成默认不下载这些数据；用户明确要求免费更新时，应使用单独的私有缓存，确认免费范围并记录来源和更新时间。该 helper 的内置档案集合仍由锁定 wheel 决定，加载额外档案需明确使用上游 API，不能把商业缓存隐式混入。

默认保留预设请求头。覆盖 User-Agent、`sec-ch-ua`、`sec-ch-ua-platform`、Accept-Encoding 或设置 `default_headers: false` 时，自己负责整组头部的一致性与顺序。单改 User-Agent 不会改变 TLS 指纹。

## JA3、JA3N 与 JA4

`ja3` 参数接受五段原始数字串：TLS legacy version、cipher IDs、extension IDs、supported groups、EC point formats，以逗号分段、段内用短横线连接。不能填 JA3 MD5 或 JA4 哈希。ClientHello 中的 `771` 不代表最终一定使用 TLS 1.2；还需看 supported_versions 与协商结果。

Chrome 110+ 会打乱扩展顺序，GREASE 值也会变化。普通 JA3 哈希不同不必然表示预设失败；JA3N 对扩展排序，仍应查看具体字段、ALPN、签名算法、证书压缩、PSK、连接复用等。JA4 是另一种派生观测值；仅有 JA4 无法还原完整握手。这里不采用上游对 JA4 价值的主观评价，也不承诺某个档案自动通过站点检测。

## 自定义配置

- `akamai` 使用 `SETTINGS|WINDOW_UPDATE|PRIORITY|PSEUDO_HEADER_ORDER`，最后一段的 `m,s,a,p` 分别表示 method、scheme、authority、path。它是 HTTP/2 参数，不是某个网站的验证码或业务签名。
- `extra_fp` 支持的字段来自当前库的 `ExtraFingerprints`：例如 TLS 签名算法、GREASE、扩展排列、证书压缩、record size limit，以及 H2 stream weight、普通 header 顺序等。未支持的字段直接报告，不编造参数。
- `perk` 属于 QUIC/H3 自定义参数；使用原始完整配置并显式选择 H3，不把观测哈希当配置。
- 只给自定义字段时，helper 默认不叠加浏览器预设；同时明确给出 `impersonate` 则表示有意覆盖该预设，输出会标记 `custom_fingerprint: true`，不能再称为未经修改的浏览器预设。

对照时保持目标主机名、ALPN、HTTP 版本和代理路线一致；用 IP 代替域名会影响 SNI 及部分 JA4 字段。每次只改变与当前证据相关的字段，保存版本、原始配置、实际协议和服务端观测。新建连接与已有 Session 的 TLS 票据、PSK、H2 连接复用可能不同；helper 的一次性请求适合建立基线，持续 Session／AsyncSession 直接用上游 API，并保留一致档案和 Cookie 域作用域。

## 代理观测位置

直连或未经 TLS 拦截的 CONNECT/SOCKS 隧道，目标通常看到客户端的 ClientHello。MITM 解密后重新建立的上游连接由代理生成；HAR 只记录应用层内容，不能据 HAR 反推出原始 TLS/H2 帧指纹。Workbench 的 capture 路径用于内容调试，默认验证其 CA，不能用来证明原生指纹一致。

来源：[固定版本指纹源码](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/curl_cffi/requests/impersonate.py)、[档案与缓存逻辑](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/curl_cffi/fingerprints.py)、[自定义参数](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/docs/impersonate/customize.rst)、[JA4 参数边界](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/docs/impersonate/ja4.rst)、[代理及参数应用顺序](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/curl_cffi/requests/utils.py)。
