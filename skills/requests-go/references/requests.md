# 请求配置

```bash
browserctl http profiles SESSION --backend requests-go
browserctl http request SESSION --backend requests-go --spec /absolute/private/request.json
```

也可在 JSON 内设置 `"backend": "requests-go"`，省略命令行选项。两处都提供时必须一致；全部省略仍使用 curl_cffi。

```json
{
  "backend": "requests-go",
  "url": "https://example.com/api",
  "method": "POST",
  "impersonate": "chrome",
  "http_version": "v2",
  "route": "direct",
  "headers": {"Content-Type": "application/json"},
  "json": {"example": 42},
  "timeout": 30,
  "max_body_bytes": 8388608
}
```

`impersonate` 接受 `profiles` 返回的公开预设名称，或 `chrome`、`firefox`、`edge`、`safari`、`safari_ios` 别名。只有自定义 JA3 或快照足够完整时才设为 `null`。后端默认不伪造浏览器请求头；未提供 User-Agent 时使用工作台自己的标识。

| 字段 | 行为 |
| --- | --- |
| `http_version` | `v1` / `v1.1` 强制 HTTP/1.1；`v2` / `v2tls` 允许协商 H2，结果以真实协商为准 |
| `route` | `direct`、`proxy`、`capture`；仅 `proxy` 接受 `proxy` 地址 |
| `verify` | 默认开启；可给执行端 CA 文件绝对路径。抓包路径默认使用会话 CA |
| `headers` | 对象或保序键值对列表；此后端不支持同名请求头重复项，会明确拒绝 |
| 请求体 | `json`、UTF-8 `data`、`data_base64` 三选一 |
| `timeout` | 1–120 的整数秒；独立原生进程另有总执行期限 |
| `max_body_bytes` | 1–64 MiB；超出时截断并标记，解压后的正文写入 `body.bin` |
| 重定向 | 默认关闭；显式开启后默认最多 5 跳，上限 20。跨源去掉显式认证、Cookie 和 Host；不自动建立响应 Cookie 会话 |

Go/uTLS 请求在独立进程执行，在 Go 初始化之前选定唯一 CA 包并屏蔽环境代理。连续请求切换 CA 不会复用前一次的 Go 证书缓存。HTTP 与 HTTPS 都调用 Go 流式接口，不会因为缺少 TLS 配置而静默切回 Python requests。

## 自定义 TLS/H2

```json
{
  "backend": "requests-go",
  "url": "https://example.com/",
  "impersonate": "chrome",
  "tls_config": {
    "random_ja3": false,
    "pseudo_header_order": [":method", ":path", ":authority", ":scheme"],
    "http2_settings": {
      "settings": {"HEADER_TABLE_SIZE": 65536, "INITIAL_WINDOW_SIZE": 131072},
      "settings_order": ["HEADER_TABLE_SIZE", "INITIAL_WINDOW_SIZE"],
      "connection_flow": 12517377
    }
  }
}
```

`tls_config` 支持 `ja3`、`random_ja3`、`headers_order`、`un_changed_header_key`、`pseudo_header_order`、`tls_extensions`、`http2_settings`。传输位置、证书、超时和 session ID 不能藏进该对象。

扩展字段沿用 requests-go 的公开命名：签名算法、证书压缩、支持版本、KeyShare、GREASE、record size、委托凭据及 `client_hello_hex_stream`。ClientHello 必须是完整的偶数长度十六进制字符串，最大 64 KiB；使用原始握手时保留基础预设或有效 JA3。

快照：把 `tls.peet.ws/api/all` 的完整 JSON 放在 `fingerprint_snapshot` 对象内。转换需要 TLS 扩展、HTTP/2 帧和顶层 user_agent 等字段，不能只给 JA4 哈希。应用顺序是快照 → 显式预设 → `tls_config`；快照本身不提供业务请求头值。

## 结果与独立环境

摘要不回显请求头、正文、完整 URL 查询参数或原生错误消息。详细响应头、最终 URL 和实际使用的指纹配置仅写入私有 `response.json`；失败写入 `error.json`，未完成的正文保留为 `body.partial`。

Go 响应头来自 map，保留同名头的多个值，但不保留不同头之间的线上顺序；摘要明确标记 `response_header_order_preserved: false`。私有错误文件可能含原生错误详情和完整 URL，不应直接复制到公共报告。

独立 Linux Python 环境可以在插件源码目录使用：

```bash
uv venv --python 3.13
uv pip install --python .venv/bin/python '.[http-go]'
uv pip check --python .venv/bin/python
.venv/bin/python -m browser_workbench.http_probe profiles --backend requests-go
.venv/bin/python -m browser_workbench.http_probe request --spec /absolute/private/request.json --output /absolute/private/new-result
```

独立环境和容器均使用上游随包提供的原生库，能力由实际平台和版本决定。当前版本未返回真实 HTTP 协议，`actual_http_version` 为 `null`、`protocol_reported` 为 `false`。不要从合成状态行推断协议；需要确认时使用服务端独立观测。
