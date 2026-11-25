# iv8 运行与资源参考

基于上游 `950c9b937a510bb4c33909723ad3596807a44546`（0.1.4 文档），2026-09-10 阅读并验证。公开仓库包含 README、Python demos 和调用案例；未提供 V8/C++ 核心源码。以下结论区分公开接口、示例做法与实际测试，不把宣传中的覆盖数量当作完整兼容保证。

## 平台与依赖

- 上游说明：Windows x64、Linux x64/aarch64 支持 Python 3.9–3.14；macOS 14+ arm64/x86_64 从 0.1.4 起在 PyPI 提供 Python 3.11–3.14 wheel。
- helper 使用 Python 3.11–3.14，并固定 iv8 0.1.4；推荐命令使用 uv 管理的 Python 3.13。更换版本后重新验证需要的 API。
- 默认镜像预装 Python 3.13、iv8 0.1.4 和 `/opt/workbench/run_iv8.py`；容器执行直接用 `/opt/venv/bin/python`，不需 uv 下载。先把输入复制到选定容器的案例目录。宿主机执行另用 uv 准备隔离依赖。
- 无匹配 wheel 时，核对 Python、操作系统版本、架构和官方 PyPI 返回结果；公开仓库不提供完整源码构建路径。不要把普通 Node.js 当成 iv8 已安装。
- 插件 ZIP 包含自行编写的 skill/helper，以及固定直接依赖版本的 `pyproject.toml`；默认镜像构建时从上游安装固定 wheel。再分发授权状态以项目发布检查为准。

## 基本 Python 驱动

对需要自定义执行顺序、Python 回调或交互式调试的任务，创建任务自己的 Python 文件，通过 `uv run --no-project --python 3.13 --with iv8==0.1.4 --default-index https://pypi.org/simple case.py` 执行。

```python
import json
import iv8

with iv8.JSContext(
    environment={"location": {"href": "https://example.test/"}},
    config={"timezone": "Asia/Shanghai"},
    time_mode="logical",
) as ctx:
    # 使用 JSON 编码嵌入数据，不拼接未经转义的 HTML/字符串。
    ctx.eval("window.input = " + json.dumps({"values": [2, 3, 4]}))
    value = ctx.eval("input.values.reduce((a,b)=>a+b,0)", name="sum.js", to_py=True)
    assert value == 9
```

`to_py=True` 用于递归转换嵌套值。显式返回 JSON 兼容的对象；DOM 节点、函数、循环引用、未完成 Promise 不能当成普通 JSON 结果。helper 对无法序列化的值直接报告错误；需要时返回节点字段、字符串或字节数组。

## 离线页面与网络

helper 的 `--snapshot snapshot.json` 接受下列结构：

```json
{
  "baseURL": "https://example.test/",
  "html": "<html><head><script src='/app.js'></script></head><body><p id='value'></p></body></html>",
  "resources": {
    "https://example.test/app.js": {
      "body": "window.loaded = true;",
      "status": 200,
      "headers": [["content-type", "application/javascript"]]
    }
  }
}
```

资源以完整 URL 为 key；`add_resource(url, body, status=200, headers=None)` 写入同一个资源 bundle。使用原始 URL，包括查询参数。`page.load` 可接收主文档 `headers`，与资源响应头分开。

从工作台 HAR/响应导出准备 snapshot 时，选择本次运行真正依赖的 HTML、脚本和响应，处理 HAR `content.encoding`，保留状态码与重复响应头（例如多个 Set-Cookie）。相同 URL 在不同请求时刻、方法或请求体下可能返回不同内容，单个 URL→响应映射不能代表整个有状态协议。为具体步骤选择样本，或在 Python 驱动中按步骤注入；不要只用 URL 相同证明等价。

`window.__iv8__.netLog.entries` 记录 JS 发起的模拟请求。未注入响应时出现的 status/body 不代表远端真实结果。社区版不自带真实 HTTP/TLS 网络栈，`fetch()` 不会自动经过工作台 mitmproxy。

实时请求由 Python HTTP 客户端执行。保持请求方法、URL、body、headers、cookie 与原样本一致，取回响应后 `ctx.add_resource(...)` 并推进事件循环。HTTP 客户端的代理、TLS、cookie 持久化与 iv8 JS 环境需要显式衔接；不要假设注入响应就等同于已同步完整浏览器 cookie jar。优先使用任务已有的 HTTP 客户端。

上游 XHR 桥接示例先 hook `open`/`setRequestHeader`/`send`，在原始 `send` 处理前调用 Python 并注入响应。该示例仅覆盖其实现的 XHR 路径，不应标成自动覆盖 fetch、WebSocket、导航和所有子资源。`ctx.expose(callable, "name")` 的调用入口为 `__iv8__.data.name`；只暴露任务所需的最小函数。Python 回调会重新获取 GIL，同步网络调用会阻塞当前 JS 执行。

## 时间、环境和差分

- `logical` 是默认时间模式；`advance(ms)` 推进虚拟时间并执行相应任务，`drain()` 处理已经到期的工作，`drainMicrotasks()` 只处理微任务。
- `system` 面向需要真实耗时的代码；逻辑时间下很快结束的计时循环不证明真实时序一致。
- helper 的 `--time-mode` 覆盖 `config.time.mode`；默认不额外推进事件循环。
- 查看 `iv8.JSContext.get_defaults()` 获取当前版本支持的路径；`environment` 是浏览器可观察值，`config` 是运行时行为。上游示例称 config 仅支持标量配置，数组字段（如 languages）放在 environment。
- 默认环境为 Chrome/Windows 风格，与宿主机系统无直接对应关系。JS 可观察 UA、Client Hints、时区、语言、screen/WebGL 字段应按同一个真实样本协调设置。
- 部分浏览器 API 是接口桩。布局、动画、Worker 并行、真实网络等社区版/Pro 差异需核对当前文档，不能以 `typeof API` 存在代替行为验证。
- 上游站点案例含固定数据、特定版本脚本和局部 MessageChannel 等补丁；先用原始目标代码复现分叉，不自动套用这些补丁，也不运行示例中的真实站点请求来测试 skill。

## 调试与生命周期

`mode="debug"` 开启 API 监控。需要交互调试时才调用 `.with_devtools(port=9229, watch_apis=[...])`；首次需要调试器的 eval 可能等待前端连接。`eval(..., devtools=False)` 可跳过调试等待。文档示例中的注释和实际参数偶有不一致，以调用参数和实测行为为准。

iv8 禁用标准 `debugger;`，调试使用 `vdebugger;`。`enable_console=False` 时可用 `vconsole` 向其 DevTools 输出。`wrapNative(fn, name)` 只处理相应函数的可观察表示，不是完整浏览器一致性的证明。

iv8 的 inspector 与工作台浏览器 9222 CDP 独立；不要覆盖现有端口映射，也不要直接套用 browser_attach 并假设完整 Chrome browser/page target 协议均受支持。交互模式需保留 iv8 Context 和 Python 进程，先检查监听地址和协议发现结果，再决定如何连接或转发。

`__iv8__` 是特殊工具对象，上游设计使 `typeof window.__iv8__` 可返回 `"undefined"`；不要用这个 typeof 判断 iv8 是否可用，直接验证小型 eval 或工具调用。

用 `with iv8.JSContext() as ctx` 关闭资源。每个 Context 有独立 Isolate；并行工作由每个线程创建自己的 Context，不把“支持多线程”理解为任意线程共享同一个 Context。helper 使用独立进程控制超时；这不是操作系统安全沙箱或内存额度限制。

## 上游定位

按固定提交链接查阅所需部分，不依赖开发机 clone 的绝对路径：

- [README 与 API](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/README.md)：构造参数、网络边界、平台、社区版限制。
- [完整配置示例](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/demos/full_configuration.py)：environment/config 分离。
- [页面加载示例](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/demos/dom_pageload.py)：资源与生命周期。
- [事件循环示例](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/demos/event_loop.py)：逻辑时间与任务推进。
- [XHR 桥接示例](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/demos/xhr_real_network.py)：Python 真实网络和资源注入。
- [调试示例](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/demos/devtools.py)：等待连接、watch_apis、vdebugger。
- [LICENSE](https://github.com/HanZzzzz000/iv8/blob/950c9b937a510bb4c33909723ad3596807a44546/LICENSE)：社区版分发与使用条款。
