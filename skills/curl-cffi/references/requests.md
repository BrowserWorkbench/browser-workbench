# 请求配置与运行位置

## 已有工作台 session

```bash
python3 /path/to/plugin/scripts/browserctl http profiles SESSION
python3 /path/to/plugin/scripts/browserctl http request SESSION --spec /project/sessions/SESSION/http-request.json
```

`--spec` 是控制端文件；命令复用 session 的 Docker context、SSH 配置和容器归属。结果位于运行端 `/data/http/<run-id>/`，映射到该项目 `sessions/<ID>/http/<run-id>/`。可通过该目标的 Docker/SSH 命令读取或显式下载，不能把远端路径直接当本机文件。

配置示例（先把目标改成用户要访问的地址）：

```json
{
  "url": "https://example.com/",
  "method": "GET",
  "impersonate": "chrome",
  "http_version": "v2",
  "route": "direct",
  "timeout": 30,
  "allow_redirects": false,
  "max_body_bytes": 8388608
}
```

支持字段：

| 字段 | 行为 |
| --- | --- |
| `url`, `method` | 只接受 HTTP(S) URL，URL 中不嵌入账号密码；默认 GET |
| `headers` | JSON 对象或有序的 `[名称, 值]` 列表；认证头只放私有配置 |
| `json` / `data` / `data_base64` | 三选一；JSON、文本或 Base64 二进制请求体 |
| `impersonate` | 内置档案或别名；显式 null 不使用预设 |
| `ja3`, `akamai`, `extra_fp`, `perk` | 见 [指纹对照](fingerprints.md) |
| `default_headers` | 默认 true，保留预设请求头 |
| `http_version` | `v1`、`v1.1`、`v2`、`v2tls`、`v3`、`v3only`；默认 v2 |
| `route` | direct 默认直连；capture 使用会话 mitmproxy；proxy 使用给定代理 |
| `proxy` | 仅 route=proxy 时使用 HTTP(S)、socks5 或 socks5h URL；不继承环境代理 |
| `verify` | 默认校验证书；可填执行端 CA bundle 路径；仅明确诊断时使用 false，并说明这一请求未验证证书 |
| `timeout` | 单次请求超时，0.1–120 秒，默认 30 秒；无自动重试 |
| `allow_redirects`, `max_redirects` | 默认不跟随；显式开启时上限默认 5、最多 20；涉及认证资料时核对跳转目标 |
| `max_body_bytes` | 最多保存的解压后正文大小，默认 8 MiB、上限 64 MiB，超出标记截断 |

capture 使用容器回环代理与 `/data/ca/ca-bundle.crt`。不修改代理配置或关闭其上游证书验证；不支持用该路径验证 H3。自定义 CA 路径属于请求执行端，不是控制端的同名路径。

stdout 只输出状态摘要、解析后的档案、实际协议、正文哈希和结果目录，不输出原始认证头、查询串或正文。`response.json` 含原始响应头与最终 URL，`body.bin` 含正文；它们仍可能敏感。目录为 0700、文件为 0600；已有输出目录不会覆盖。HTTP 4xx/5xx、传输失败和配置错误返回非零退出状态；`ok: true` 仅表示收到并保存了响应，还需看 `http_success` 和业务内容。

## 独立使用

控制端无需为浏览器 CLI 全局安装依赖。单独做 HTTP 调试可使用插件目录的锁定依赖：

```bash
uv run --project /path/to/plugin --extra http python -m browser_workbench.http_probe profiles
uv run --project /path/to/plugin --extra http python -m browser_workbench.http_probe request \
  --spec /project/private-request.json --output /project/sessions/http-case
```

也可使用自有隔离环境安装插件及 http extra。不要把宿主机虚拟环境复制进镜像。更复杂的持续 Session、AsyncSession、WebSocket、CookieJar 或自定义低层 CURLOPT 使用原生 Python API；不要自动导出全部浏览器 Cookie。Cookie 应保留 domain、path、secure、过期时间等范围，HAR 重放仅选任务需要的请求，避免批量重复有副作用的操作。

curl_cffi 0.17.0 重构了 WebSocket；同步连接使用 `Session.ws_connect()`，异步连接使用 `AsyncSession.ws_connect()`，并用上下文管理器关闭连接。代理和 CA 可由 Session 继承或在连接时覆盖；同步 WebSocket 不支持在不同线程并发收发，需同时收发时使用异步客户端。详细参数以 [固定版本 WebSocket 文档](https://github.com/lexiforest/curl_cffi/blob/v0.17.0/docs/websockets.rst)为准；`browserctl http request` 的 URL 范围仍为 HTTP(S)。

上游 `curl-cffi` CLI 随 http extra 安装，可做手工调试；它的默认重定向、输出与缓存行为不同于本 helper，详细用法参考 [固定版本 CLI 文档](https://github.com/lexiforest/curl_cffi/tree/v0.17.0/docs/cli)。本集成不自动运行 `curl-cffi update` 或配置商业密钥；额外免费档案更新需用户明确选择并使用单独缓存。
