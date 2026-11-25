---
name: jsrpc
description: 仅在用户需要把页面中的 JavaScript 函数导出为 RPC/HTTP 调用、生成外部调用器或维护已导出的接口时使用。按需启动 JsRpc，精确绑定已有浏览器页面，注册具名函数并返回调用结果。普通浏览、抓包、CDP 调试、算法分析和 iv8 执行不触发此流程。
---

# 按需导出页面函数

使用本插件 `../../scripts/browserctl`，解析为绝对路径。用户要求“导出这个 JS 调用”“把页面函数提供给 Python 调用”“建立 RPC 接口”等时进入本流程。单纯执行 JS、分析参数或抓包沿用既有技能，不启动 JsRpc、不注入页面。

JsRpc 和桥接服务均默认关闭。它们只用于用户明确选择导出的函数，不替代 browser-capture、js-analysis、CDP 或 iv8 的正常链路。

## 导出流程

导出前查阅并执行[任务历史流程](../browser-setup/references/task-history.md)。

1. 复用已有 session。核对其运行目标与浏览器页面；需要定位函数时借助相邻 [js-analysis](../js-analysis/SKILL.md)，不把不明闭包当成可调用的全局函数。没有浏览器环境时再按用户选择使用 [browser-capture](../browser-capture/SKILL.md) 创建。
2. `rpc start SESSION` 显式启用服务，`rpc targets SESSION` 列出页面，按 URL 和 target ID 选择准确目标。
3. `rpc attach SESSION --target TARGET_ID` 返回 client ID。需要 frame 时使用 `--frame FRAME_ID`，不能跨 frame 猜测执行上下文；详情见 [页面绑定](references/page-binding.md)。
4. 将仅含所需导出函数的 **JS 对象表达式** 保存到用户项目的案例目录。通过 `rpc register SESSION --client CLIENT_ID --file FILE` 注册。文件必须求值为对象，所有自有属性均为函数；函数可接收一个 JSON 参数并返回值或 Promise。不要直接执行上游任意脚本 API。
5. 以已知输入运行 `rpc call SESSION --client CLIENT_ID --action NAME --params-file FILE`，检查顶层 `ok`、结果和错误；不能仅凭 HTTP 200 判定成功。超时不保证页面执行已取消；不要自动重试有副作用的函数。读 [协议与诊断](references/protocol-and-troubleshooting.md)。
6. 用户需要外部调用时，使用 `rpc export SESSION --client CLIENT_ID --action NAME OUTPUT.py` 生成调用器，再用 `rpc endpoint SESSION --client CLIENT_ID --action NAME` 获取接口与该函数专用 token。调用器从环境变量读取 URL/token，不把凭据写进源文件。SSH 用户使用已有 `session tunnel`，将 URL 端口改为隧道实际打印的端口。
7. 用 `session info SESSION --format markdown` 显示环境卡，或 `rpc ui SESSION` 获取导出状态页入口。提供调用器路径、绑定页面、函数名称、结果验证范围和连接状态。保留用户明确要求持续使用的连接；结束导出时 `rpc detach SESSION --client CLIENT_ID`，不再需要服务时 `rpc stop SESSION`。

函数对象示例见 [action-example.js](assets/action-example.js)。保留目标函数需要的 `this`，例如在 wrapper 中使用 `window.sdk.sign.call(window.sdk, params)`；不能假设函数已存在或初始化完成。一个 client 再次 register 会替换它的导出函数集合。

## 运行边界

- 默认通过容器内 CDP 桥接到明确的 execution context；网页不持有管理 token，也不创建对 RPC 的 WebSocket。不会自动修改 CSP、代理、断点或浏览器启动选项。
- HTTP 只允许注册后的具名函数调用；原生 `/execjs`、随机客户端选择和模糊匹配不暴露给外部。
- client ID 是一次页面绑定，刷新、跳转、浏览器/服务重启后必须重新核对并 attach/register。磁盘记录不代表活连接。
- 注册代码自身可能修改页面；只注册用户需要的函数。detach 删除本插件的命名空间与连接，不能撤销函数执行产生的业务副作用。
- 结果及 action 文件在项目 `sessions/<ID>/rpc/`，容器对应 `/data/rpc/`。路径与所属机器需要明确；本版不自动同步远端产物。
- 函数输出正确不等于已还原算法、可脱离浏览器运行或服务端认可。需要离线复现时再按既有分析流程使用 iv8。
