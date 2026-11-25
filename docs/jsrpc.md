# 按需导出页面 JavaScript 函数

JsRpc 是独立的可选能力：**只有用户需要将某些页面 JS 调用导出给外部程序时启用**。正常的浏览器启动、抓包、CDP 调试、算法分析、iv8 执行和环境恢复都不启动 JsRpc、不自动绑定或注入页面。

默认镜像包含 JsRpc Linux 二进制、原样保留的上游客户端和工作台的调用适配层。版本和分发说明见[上游来源与许可](#上游来源与许可)。

## 导出已有页面中的函数

先按现有流程打开浏览器、登录或完成页面初始化，再选择具体页面：

```bash
browserctl rpc start SESSION
browserctl rpc targets SESSION
browserctl rpc attach SESSION --target TARGET_ID
```

使用返回的 client ID。下面的 `actions.js` 是对象表达式，不是 Node 模块：

```javascript
({
  describe(params) {
    return {title: document.title, url: location.href, input: params};
  },
  async compute(params) {
    // 用用户实际需要导出的函数替换此例，并保留所需 this。
    return await window.mySdk.compute.call(window.mySdk, params);
  }
})
```

文件只包含明确需要导出的函数；注册会执行这个对象表达式，因此应检查初始化代码及副作用。所有自有属性必须是函数。再次注册会替换该 client 的函数集合。

```bash
browserctl rpc register SESSION --client CLIENT_ID --file ./actions.js
browserctl rpc call SESSION --client CLIENT_ID --action describe --params-file ./params.json
browserctl rpc export SESSION --client CLIENT_ID --action describe ./caller.py
browserctl rpc endpoint SESSION --client CLIENT_ID --action describe
```

`params.json` 可以是任意 JSON 值；每个导出函数接收一个参数。异步函数会等待 Promise。结果使用 `ok` 区分成功与失败，不能仅根据 HTTP 200 判断。

## 在其他程序中调用

endpoint 返回 API 基址和该 **client/action 专用** token。它不能注册其他函数、管理页面或调用其他 action。生成的 Python 文件不包含 token：

```bash
export BROWSER_WORKBENCH_RPC_URL='http://127.0.0.1:实际端口/jsrpc/api'
export BROWSER_WORKBENCH_RPC_TOKEN='使用 endpoint 返回的 token'
python3 caller.py < params.json
```

也可以向 `RPC_URL/call` 发送 JSON POST：

```json
{"client_id":"rpc-返回的ID","name":"describe","params":{"value":42},"timeout":15}
```

使用 `Authorization: Bearer TOKEN` 和 `Content-Type: application/json`。请求须明确指定 client/action，不提供模糊匹配、随机页面选择或外部任意脚本执行 API。

本机 URL 指运行 Docker 的主机。SSH 模式继续使用 `session tunnel SESSION`，按它实际打印的本地端口调整 URL；CLI 管理通过原来的 SSH/Docker 连接执行，不额外占用宿主机端口。Caddy 仍只发布一个端口，导出 API 位于 `/jsrpc/api/`。

## 查看与停止

```bash
browserctl rpc status SESSION
browserctl rpc clients SESSION
browserctl rpc ui SESSION
browserctl session info SESSION --format markdown
browserctl rpc detach SESSION --client CLIENT_ID
browserctl rpc stop SESSION
```

导航页增加“页面函数导出”入口；启用后，环境卡片提供带凭据的 JsRpc 状态页链接。管理入口的 token 与函数调用 token 分开；分享调用器时使用 endpoint 的函数专用凭据。

detach 不关闭浏览器、不停止抓包、不更改其他 CDP 客户端的断点，只撤销本插件的绑定和命名空间。已经执行的函数副作用不能自动撤销。

## 页面状态、超时与持久化

默认采用容器内 CDP 桥接：原生 JsRpc 负责 RPC 消息，桥接只在明确的 execution-context unique ID 中调用已注册函数。页面不持有管理凭据，也不创建对 RPC 服务的 WebSocket；无需为此关闭 CSP 或改变原有浏览器启动参数。

- 每个 client 的注册与调用串行处理，不自动重试。
- 超时范围为 1–25 秒，默认 15 秒。超时表示停止等待，页面代码可能仍在运行；绑定会失效，应核对页面状态后重新连接。
- 页面刷新、跳转、浏览器或服务重启后必须重新 attach/register，旧调用不会自动转移到其他页面。
- `--frame FRAME_ID` 可以选择指定 target 内存在默认执行上下文的 frame；跨进程 frame 需要选中实际拥有它的 target，无法绑定时明确报错。
- 配置、绑定记录、注册源码、调用结果与日志保存在容器的 `/data/rpc/`，对应运行主机会话数据目录下的 `rpc/`。这些文件可能包含页面信息和敏感计算结果，沿用会话的私有目录规则。[会话数据位置](storage.md)
- 重建环境保留磁盘数据，RPC 服务仍保持关闭；磁盘绑定记录不代表在线连接。

原生服务绑定容器回环地址 12080，桥接绑定 12081，均不直接发布到宿主机；网关有会话鉴权。容器回环仍是本地信任边界，这不是公开多租户服务。

## 上游来源与许可

镜像固定使用上游 JsRpc `v1.099`。构建时按目标架构通过 HTTPS 下载 `linux_amd64` 或 `linux_arm64`，并原样安装到 `/opt/jsrpc/jsrpc`。在 macOS 上运行 Linux 容器时也使用对应的 Linux 资产。[上游 Release](https://github.com/jxhczhl/JsRpc/releases/tag/v1.099) · [镜像安装器](../runtime/jsrpc/install.py)

插件和镜像保留 `v1.099` 中原样的客户端 `resouces/JsEnv_Dev.js`，来源提交为 `6cb5e1143b029d633fa41ea10adbf39d688ac9b9`。JsRpc 二进制及上游客户端适用 GPL-3.0，并保留原有版权和来源声明。工作台独立维护的适配代码适用本项目 MIT 许可证。[上游源码提交](https://github.com/jxhczhl/JsRpc/tree/6cb5e1143b029d633fa41ea10adbf39d688ac9b9) · [上游客户端](https://github.com/jxhczhl/JsRpc/blob/v1.099/resouces/JsEnv_Dev.js) · [GPL-3.0](../runtime/jsrpc/vendor/LICENSE) · [来源声明](../runtime/jsrpc/vendor/NOTICE) · [第三方说明](../THIRD_PARTY_NOTICES.md) · [镜像对应源码](image-sources.md)

## 上游兼容性

以下限制来自对固定版本源码的核对，以及上游 ARM64 二进制在隔离 Chromium 环境中的实测。

- 原生 `response_data` 是字符串。实测直接返回数字 `resolve(42)` 会超时，错误也可能返回 HTTP 200，原生业务状态可能是数字或字符串。工作台将函数结果封装成 JSON，并通过 `ok` 表示调用是否成功。[上游服务代码](https://github.com/jxhczhl/JsRpc/blob/v1.099/core/api.go) · [调用调度](https://github.com/jxhczhl/JsRpc/blob/v1.099/core/engine.go)
- 原生 `/execjs` 的裸表达式和 `/page/html` 在实测中有成功但无返回值的情况。工作台通过 CDP 读取页面状态，外部程序通过具名函数接收结果。[上游路由](https://github.com/jxhczhl/JsRpc/blob/v1.099/core/routers.go)
- 上游控制台依赖根路径接口。工作台提供独立的 `/jsrpc/` 状态页，并通过精确的 client 和 action 绑定调用。[上游控制台](https://github.com/jxhczhl/JsRpc/blob/v1.099/core/api.go) · [工作台测试说明](testing.md)
