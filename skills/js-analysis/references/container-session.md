# 绑定容器浏览器与文件位置

## 三个位置

区分执行 Codex/MCP 的控制端、运行 Docker 的宿主机、Linux 浏览器容器。macOS 的 Darwin arm64 `.node` 文件不能加载到 Linux arm64 容器，架构相同也不代表 ABI 相容。容器里的 Node/Python 可用，不代表控制端 PATH 有这些程序。

`browserctl` 位于插件 `scripts/browserctl`，控制端要求 Python 3.12+。通过 `command -v python3 node uv` 检查控制端可执行文件；非交互 SSH 不一定加载 shell 的版本管理器，可使用已经验证的绝对路径。不要假设其他机器具有相同安装路径。

先读 `browserctl --help` 和所需子命令 help。`session list`、`session status SESSION`、`session ui SESSION` 用于确认记录与当前状态。`bind_session.py SESSION --output binding.json` 再查真实 Docker daemon ID、容器所属标签和实际端口；使用自定义状态目录时传 `--home STATE_DIR`。停止或没有单端口入口的会话会明确报错，不暗中启动或重建。

当前镜像链路：浏览器 `127.0.0.1:9222` → Caddy `:7070` 的 `/json/*`、`/devtools/*` → 宿主机预分配 `127.0.0.1:PORT`。noVNC、mitmweb 与 CDP 共用此端口，`ports.gateway` 是唯一映射。一个会话只运行一种浏览器，两种浏览器使用同一套连接流程，不固定宿主机 9222。本版本只使用单端口镜像。

`session ui` 的本地 CDP 地址只对运行 browserctl 的主机成立。SSH 目标需在 MCP 所在机器运行 `session tunnel SESSION`，保持隧道并使用它实际打印的 `cdp` 地址；不能把 另一台机器的 localhost 直接交给远程 Linux MCP。隧道占用端口时会另选端口。若通过 SSH 在容器宿主机 启动 MCP/helper，它使用该宿主机的映射地址，不必再转发到发起 SSH 的机器。

## 同一个页面

1. 复用已有 session/browser。新会话需分析早期脚本时先 `browser open SESSION about:blank --browser chromium|cloakbrowser`，等待 CDP discovery 就绪再注入、导航。
2. `cdp_probe.mjs targets` 获取当前 target 的 ID、类型、标题和 URL。显式选定 ID，不拿数组第一个页面当目标，不混淆扩展、iframe、Worker 或 iv8 自己的调试目标。
3. 已配置 MCP 时先检查真实可调用的工具和参数。js-reverse 的已有浏览器启动选项为 `--browserUrl`；jshook 的工具发现可能提供 `browser_attach` 的 `browserURL`/`wsEndpoint`。以安装版本的 schema 为准。配置文件里有名字不等于当前任务能调用工具，也不等于其启动路径有效。
4. 附着后读当前 `location.href`、标题及一个任务相关状态，与 noVNC/请求时间对照；记录 session、页面 ID 和证据对应关系。某些框架断开时会自动关闭自己拥有的浏览器，须使用外部连接/只断开模式。
5. 无 MCP 时用自带 helper 列 target、执行小探针、索引和提取 JS 源码。需要断点、Network 事件、`Page.addScriptToEvaluateOnNewDocument`、`Target.setAutoAttach` 时编写具体 CDP 驱动或使用可用工具，不声称 helper 已做这些动作。

`scripts`/`source` 会启用当前连接的 Debugger，协调其他调试器后使用。导航、reload、Worker 重启后重新列脚本；不要复用过期 scriptId。源码提取不会重新请求动态 URL，因此保留的是当前已加载脚本；原始响应字节、编码和 WASM 字节仍需抓包或 Network 响应证据。

## 文件和抓包交接

`browserctl export SESSION ./case/run.har --filter FILTER --format har` 的最终路径属于执行 browserctl 的机器。报告完整绝对路径与 SHA-256，传给别台机器的 iv8/MCP 前显式复制文件并核对哈希。每台机器的工作区相互独立。

`upload SESSION FILE --kind addons|overrides` 返回容器路径，但不自动执行。只在任务需要改流量时加载 addon，并保留 `/opt/workbench/capture_api.py`。需要直接读取容器文件时使用已验证 session 中的 container 和 target executor，不能猜容器名或改用当前默认 Docker context。

HAR/mitm 导出与 CDP 证据互补：HAR 保存请求语义，CDP 显示 JS 调用与执行状态；若绕过代理、命中缓存或 Service Worker，不能把“抓包没有记录”解释为“浏览器没有行为”。不要在普通 binding 或状态报告中写入 noVNC 密码、mitm token 或整份 Cookie；任务确实需要的样本保存在指定证据文件中。
