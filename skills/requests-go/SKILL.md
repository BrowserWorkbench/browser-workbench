---
name: requests-go
description: 使用 requests-go 的 Go/uTLS 后端复现 HTTP 请求、导入浏览器 TLS/HTTP2 快照和 ClientHello，交叉验证 curl_cffi 与 Go 网络栈的行为差异。适用于明确需要 Go/uTLS 或 requests-go 的协议实验；普通 HTTP 请求继续使用默认 curl_cffi。
---

# requests-go / Go/uTLS 指纹对照

使用本插件的 `../../scripts/browserctl`，先解析为绝对路径。此后端按请求选择，不改变浏览器、mitmproxy、iv8、JsRpc 或默认 curl_cffi 的配置。

发起请求前查阅并执行[任务历史流程](../browser-setup/references/task-history.md)。

## 运行与证据

1. 有工作台 session 时，执行 `browserctl http profiles SESSION --backend requests-go`，检查执行端版本、公开预设和上游发布包来源。沿 session 已绑定的本机或 SSH 目标执行；旧镜像缺少后端时说明需要重建。只做 HTTP 实验时不必额外启动浏览器或 JsRpc。
2. 将请求保存为项目私有 JSON 文件，执行 `browserctl http request SESSION --backend requests-go --spec FILE`。配置通过 stdin 发送，结果保存到执行端 `/data/http/<ID>/`，对应该项目 session 的数据目录。详细字段和例子见 [请求配置](references/requests.md)。
3. 默认单次请求、不自动重试、不跟随重定向、校验证书。`direct` 忽略环境代理；`proxy` 必须明确指定；`capture` 使用工作台代理和会话 CA。经过解密代理后，目标看到的是 mitmproxy 的握手，不能用它证明 Go/uTLS 原始指纹。
4. 对照服务端观测的 TLS 字段、JA3N、HTTP/2 SETTINGS 和实际协议。`fingerprint_verified: false` 表示只设置了参数，尚无独立观测证据。官方上游二进制未报告实际协议时返回空值；不要把 Python 重建的 HTTP/1.1 状态行当作协商结果。

## 指纹选择

- 内置预设描述 TLS/H2，不自动配齐真实浏览器请求头。按任务提供相符的 User-Agent、Client Hints 和其他头；`LATEST` 是包内别名，不等于网上最新浏览器。
- 使用 `tls_config` 覆盖受支持字段。完整的 peet.ws JSON 可放进 `fingerprint_snapshot`；它只转换指纹与头顺序，不自动发送其中的 Cookie、Authorization 或 User-Agent 值。
- ClientHello 十六进制放入 `tls_config.tls_extensions.client_hello_hex_stream`，保留一个基础预设或有效 JA3。原生库会处理握手动态字段，这不是逐字节重放，也不保证每个捕获扩展都受支持。
- HTTP/3、WebSocket 和 curl_cffi 专属字段继续使用 [curl-cffi](../curl-cffi/SKILL.md)。真实页面的 JS/DOM/Canvas/WebGL 仍使用浏览器和 [js-analysis](../js-analysis/SKILL.md)；页面函数导出走 [jsrpc](../jsrpc/SKILL.md)。

请求正文、响应、快照和握手数据放在用户项目的 session 或指定私有案例目录，不写入插件源码。第三方检测站只接收合成请求，不带业务凭据。收到 403 或挑战页面时分析已有证据，不自动扩大成身份轮换或批量重试。

当前固定上游已发布的公开测试版 `1.0.10b1`，直接使用包内原生库；不编译或修改 Go 核心，也不自动导入付费 `tls_config` 包。版本与上游能力限制见 [维护说明](../../docs/requests-go.md)。
