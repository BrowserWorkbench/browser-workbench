# 调用协议与诊断

在用户明确请求导出后，流程为 `start → targets → attach → register → call → export/endpoint`。

`rpc endpoint` 返回的 URL 是 API 基址，外部调用使用 POST `URL/call`，JSON 请求体：

```json
{"client_id":"rpc-RETURNED-ID","name":"describe","params":{"value":42},"timeout":15}
```

Authorization 使用 `Bearer TOKEN`。endpoint 返回的 token 仅能调用对应 client/name，不可列举页面、注册函数、管理连接或调用其他函数。停止服务后 API 不可用；旧 client 脱离或失效后，凭据也不能将请求转给新 client。

调用结果包含 `ok`、`result` 或 `error`、`call_id`、实际 target/URL、耗时、传输方式及容器内结果路径。顶层 undefined 以 `result: null, value_type: "undefined"` 标记；null 为 JSON null。BigInt、非有限数值、函数、Symbol 和循环引用不能作为 JSON 结果，返回错误。上游协议要求字符串返回，本项目统一使用 JSON envelope，避免数字返回导致上游超时。

`--timeout` 为 1–25 秒，默认 15 秒。同一 client 的注册和调用串行处理，多个 client 独立。超时只表示停止等待，不能保证页面 JS 已终止；绑定会失效，须核对页面状态后重新连接。不会自动重试。

常见状态：

| 状态/错误 | 处理 |
| --- | --- |
| stopped | 仅在需要导出时执行 rpc start |
| TargetMissing / ContextMissing | 重新列举页面，选择正确 target/frame |
| BindingUnavailable | 页面或服务已变化；核对 URL 后重新 attach/register |
| ActionMissing | 检查注册结果；再次 register 会替换函数集合 |
| ActionError | 查看函数输入、初始化、this 与返回值序列化 |
| CdpTimeout / InvalidRpcResponse | 执行结果不确定，检查页面，避免重复副作用 |
| Unauthorized | 使用该 client/action 对应的 token；不要使用其他函数的凭据 |

首次检查 `rpc status SESSION` 和环境卡片。日志位于 `/data/rpc/logs/`；源码在 `/data/rpc/actions/`；调用结果在 `/data/rpc/results/`。网页管理入口使用 `rpc ui SESSION` 返回的 fragment 凭据，不把这个管理链接作为外部调用 token 分享。
