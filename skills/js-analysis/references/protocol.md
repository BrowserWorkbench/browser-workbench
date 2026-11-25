# 协议层分析与受控对抗验证

## 先区分应用与传输

固定实际方法、URL、重复 query、header、body 原始字节、重定向、Cookie jar、挑战更新与连接时间。比较业务结果和状态消费，不以 HTTP 200 判成功：响应可能是挑战页、空结果或语义错误。压缩/解压后的内容分别标识；HAR 是应用语义归档，不是 TLS/HTTP2 原始帧记录。

当前工作台两种浏览器都通过 `--disable-quic` 关闭 QUIC，mitmweb 配置 `http3=false`，HTTP/2 开启。因此此基线不覆盖 HTTP/3。需要 HTTP/3 对照时须明确改变实验配置，并记录与当前默认不同，不能声称已验证。

HTTPS 被 mitmproxy 终止时存在两条 TLS 连接：浏览器 → mitmproxy，mitmproxy → 服务器。服务器通常看到的是代理建立的 TLS，不是容器 Chromium 的原始 ClientHello。由此不能凭工作台 HAR 宣称复刻 Chrome 的 JA3/JA4、H2 SETTINGS 或帧顺序。

## 传输差异如何验证

应用数据及会话一致仍不同，才针对具体假设检查 ClientHello/扩展、ALPN、HTTP/1.1 与 H2、H2 设置/伪头序、连接复用、代理出口和服务器侧状态。获取合适的网络层证据或用户范围内的可控服务日志，说明抓取的是哪一跳。TLS 哈希相同不等于完整连接行为相同；不同也不自动解释拒绝原因。

若任务需要测试 `curl_cffi` 或其他 TLS impersonation 客户端，先确认已安装版本、实际支持的 profile 和接口，再选择与基线相容的配置；本 skill 不捆绑这些客户端，不硬编码所谓万能 JA3。每次只改变一个条件，保留同一组有效输入、cookie jar 和明确出口。直接连接与经代理连接要分开标记。

需要暂时改代理、header、路由或 addon 时记录操作和恢复办法；不要为了比较而清空用户全局 Cookie、关闭其他会话、随机轮换代理或覆盖抓包 API。证据不足时列出尚未区分的解释，避免将账户/地区/限流状态一概称为 TLS 问题。

## WebSocket / SSE / 二进制协议

将握手、认证/首包、消息、心跳、seq/ack、续期、重连、关闭码与错误分支组织成最小状态机。记录每个消息的方向、连接 ID、时间、opcode/类型和原始字节；不要把某条签名消息离开其连接状态后机械重放。

先分层：传输帧 → 压缩/加密/编码 envelope → protobuf/JSON/自定义二进制 payload → 业务 message family。protobuf 解码能读出字段不证明 schema/单位/语义正确；varint、zigzag、endianness、长度前缀、uint64 精度都需样本支持。

浏览器收到的 WebSocket message 可能已完成分片重组和解压；mitm 导出的消息也不必等于原始 wire frame。SSE 记录 id、event、data、重试和 Last-Event-ID，不按 TCP chunk 当完整事件。

在本地 fixture 或用户指定服务范围内验证：完整握手及状态建立 → 目标消息发送 → 对应响应/业务状态变化。明确哪些结论来自本地模拟，哪些有真实服务接受证据。
