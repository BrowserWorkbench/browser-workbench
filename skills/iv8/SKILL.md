---
name: iv8
description: JavaScript 执行任务的优先尝试入口。使用 Python iv8 执行 JS 表达式、脚本和浏览器环境依赖代码，处理离线页面、资源注入、事件循环、环境差分与本地结果复现。适用于需要实际运行 JS 的任务；单纯编辑代码、构建前端或读取真实浏览器当前状态时不强制切换运行时。
---

# iv8 JavaScript 执行

执行前查阅并执行[任务历史流程](../browser-setup/references/task-history.md)，沿用当前 Workbench 任务记录。

需要先定位请求算法、动态 Cookie、JSVMP/WASM 行为或协议证据时，使用相邻 [js-analysis](../js-analysis/SKILL.md) 组织分析；可独立执行的 JS 仍按本 skill 优先尝试 iv8。

选择本 skill 后，遇到可独立执行的 JavaScript、提取函数计算、签名算法本地复现、DOM/BOM 补环境任务时，**优先用 iv8 做实际的最小尝试**，再依据结果决定后续运行时。用户明确指定 Node.js、浏览器或其他引擎时遵从该选择。已知需要 Node 内置模块、npm 应用运行时、真实浏览器现场或布局渲染的任务，直接使用对应工具并说明原因；不要为了“优先”而改写整个应用。

## 快速执行

先确定执行位置和文件位置。“控制端宿主机”和“工作台容器”是不同环境；不要把本机路径直接传给另一台机器。默认镜像已预装 iv8 0.1.4 和 `/opt/workbench/run_iv8.py`，已有会话时优先直接使用该容器，不需要 uv 再下载。

从会话信息读取实际容器名，在容器所属 Docker 主机执行：

```bash
docker exec CONTAINER /opt/venv/bin/python /opt/workbench/run_iv8.py --eval '({answer:6*7,dom:typeof document})'
```

SSH 目标通过已配置的 SSH 连接在服务器执行相同命令；尊重目标的端口、身份文件和 Docker context。脚本、snapshot 等输入须先传到目标容器的案例目录，`--output` 也是容器内路径。iv8 与浏览器 CDP 相互独立。再分发授权与适用条款见 [第三方说明](../../THIRD_PARTY_NOTICES.md)。

无会话且任务适合宿主机执行时，先通过 `command -v uv` 定位 uv，按下面方式准备隔离依赖；不要只为执行简单表达式创建浏览器会话。

把以下路径解析为本 skill 目录下的绝对路径：

```bash
uv run --no-project --python 3.13 --default-index https://pypi.org/simple --script SKILL_DIR/scripts/run_iv8.py --eval '({answer:6*7,dom:typeof document})'
```

helper 通过 PEP 723 声明固定的 `iv8==0.1.4`，由 uv 准备隔离依赖，避免依赖宿主机全局 pip。宿主机首次使用需要下载官方 wheel；容器中直接使用 Python 不会下载。`--timeout` 默认 20 秒，限制 JS 工作进程的墙钟时间，不包括 uv 下载依赖的时间。

```bash
# 顺序加载文件，最后提取可 JSON 序列化的结果
uv run --no-project --python 3.13 --default-index https://pypi.org/simple --script SKILL_DIR/scripts/run_iv8.py --script ./library.js --script ./case.js --result 'window.result' --output ./iv8-result.json

# 异步任务必须显式推进；不要把 Promise 对象当作已完成结果
uv run --no-project --python 3.13 --default-index https://pypi.org/simple --script SKILL_DIR/scripts/run_iv8.py --eval 'window.result=null;setTimeout(()=>window.result=42,50)' --advance-ms 60 --result 'window.result'
```

helper 每次创建独立 `JSContext`。执行顺序：environment/config → page.load(snapshot) → 按顺序执行 `--script` → `--eval` → `--advance-ms` → `--drain` → `--result`。需要首次页面脚本执行前安装 hook 时，编写 Python 驱动程序，在 `page.load` 前执行 hook；不要误用 helper 的后置脚本顺序。

stdout 为结果 JSON，iv8 的原生日志转到 stderr；可使用 `--output` 保存结果。非零退出代表失败，124 代表执行超时。普通模式不启动 DevTools，不桥接真实网络，也不暴露 Python 文件或网络函数。

## 按依赖选择工作方式

- **纯计算 / 函数调用**：先直接 `ctx.eval(source, name=..., to_py=True)`。给脚本稳定的文件名或 URL；保留输入和结果类型。
- **依赖浏览器环境**：先使用内置 DOM/BOM；根据真实样本覆盖 `environment`，不要把默认 Chrome/Windows 指纹当成当前控制端或目标浏览器的实际值。`environment` 与 `config` 是两个参数；支持的路径以 `JSContext.get_defaults()` 为准。
- **依赖 HTML / 外联脚本 / 加载事件**：使用 `page.load({baseURL, html, resources, headers})`。只需 DOM 结构时才用 `innerHTML`，它不执行脚本或导航生命周期。读取 [运行与资源参考](references/runtime.md)。
- **依赖 Promise / 定时器 / fetch 回调**：根据任务使用 `drain()` 或 `advance(ms)`，然后读取 JS 中明确保存的完成标志和结果。不要假设 Python `sleep()` 会推进 iv8 的事件循环。
- **依赖实时服务响应**：社区版只匹配离线响应。先复用已捕获的资源；确实需要实时交互时，再在用户任务范围内由 Python HTTP 客户端请求，并通过 `add_resource()` 注入。读取参考中的网络桥接说明。
- **需要现场证据**：使用相邻的 [browser-capture](../browser-capture/SKILL.md) 和已配置浏览器 MCP 获取样本，再回到 iv8 复现。iv8 自身的调试器与工作台浏览器 CDP 是两个不同目标。

## 验证与回退

运行成功只表示代码执行完成。对复现任务，应比较真实样本的输出、字段类型、cookie/请求参数和关键中间值；记录首次分叉位置。`netLog` 是模拟请求日志，不证明真正发送了网络请求，更不证明请求获服务端接受。

遇到异常先区分：wheel/平台问题、输入或资源缺失、未推进事件循环、环境配置错误、iv8 API 语义差异。补充有证据支持的最小条件后复测；已确认缺少必要能力或继续修改不能缩小分叉时，说明已尝试的命令和失败原因，转用 Node.js 或工作台真实浏览器。不要凭空堆叠补丁，也不要宣称模拟环境与 Chromium 完全一致。

结果应包含运行位置、Python/iv8 版本、可复现命令、实际结果和仍缺少的条件。对需要真实服务验证的任务，分别说明“本地计算成功”和“服务端验证成功”。

调试、平台边界及上游资料见 [运行与资源参考](references/runtime.md)。

仅当用户明确需要把页面中的某个 JavaScript 函数导出为外部 RPC/HTTP 调用时，使用相邻 [jsrpc](../jsrpc/SKILL.md)。普通浏览、抓包、CDP 分析与 iv8 执行保持本技能原有流程，不启动或注入 JsRpc。
