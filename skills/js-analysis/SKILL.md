---
name: js-analysis
description: 分析网站 JavaScript 的算法与加密链、签名参数、动态 Cookie、动态 Hook 与反调试分叉、补环境、混淆与 JSVMP 定点追踪与批量回归、WASM 字节与内存取证、跨 iframe/Worker 分析、反爬分档和 HTTP/TLS/WebSocket 协议。绑定 Browser Workbench 容器中的真实浏览器取证，优先用 iv8 做独立 JS 复现。适用于请求生成定位、算法还原、执行差分与协议验证；普通前端开发或单纯执行表达式不必走完整流程。
---

# JS 分析与协议复现

从目标请求或输出倒查生成链，用真实输入和中间值验证恢复结果。按当前缺少的证据选择下一步，不按厂商名套固定算法。三个上游项目的取舍及固定版本见 [来源](references/sources.md)；本 skill 自带流程和小工具，不要求安装它们的其他 skills 或原生插件。

## 工作入口

分析前查阅并执行[任务历史流程](../browser-setup/references/task-history.md)，与容器取证及 iv8 验证共用同一条任务记录。

1. 明确要解释或复现的请求、字段、Cookie、消息或函数，以及成功判据。已有 URL、会话和抓包足够时先开展工作；有多个候选页面时先列出 target 并核对 URL。
2. 按 [容器会话与工具](references/container-session.md) 固定会话 ID、运行主机、容器、CDP 地址和确切页面 target。复用工作台浏览器；远程 MCP 必须连接它所在机器可达的隧道地址。只有用户要求干净状态或没有可复用会话时才新建。
3. 保存一次实际运行的请求/响应、脚本、初始化状态及关键时间关系。先观察未经 hook 的基线；“正常基线”须有实际成功行为支持。记录脚本 URL、SHA-256 和所属采样轮次，不能拼接不同轮的动态挑战。
4. 用 [分档决策](references/triage.md) 判断当前卡在定位、算法、状态、环境、VM/WASM 或协议的哪一层，只读对应专题。需要实际独立执行 JS 时，先用相邻 [iv8](../iv8/SKILL.md) 做最小尝试；实时浏览器观察仍走当前会话 CDP，明确需要 Node API 的应用使用 Node。
5. 沿“最终写入点 → 构造函数 → 输入与初始化 → 脚本来源”形成证据链，再恢复目标所需的最小闭包。未观察到的分支、opcode、输入域与环境行为明确标为未验证。
6. 按 [验证与交付](references/validation.md) 对照输入、序列化原文、中间状态和最终输出；需要服务端认可的任务再验证实际业务结果。失败时定位第一个分叉，不能用重复重试代替诊断。

## 按需专题

| 当前问题 | 参考与工作出口 |
| --- | --- |
| 不清楚反爬类型、下一步投入多深 | [分档决策](references/triage.md)：观察依据、当前档位、最小下一步、升级条件 |
| 签名、加密、编码、多阶段算法 | [算法与加密还原](references/algorithms.md)：写入点、字节级原文、关键参数、中间值和多样本验证 |
| 动态 Cookie、两跳挑战、SDK 不工作 | [Cookie 与运行环境](references/cookies-runtime.md)：状态来源、初始化、时序、环境差分和实际消费证据 |
| 请求 writer、动态 Hook、观察后分叉/反调试 | [Hook 与诊断工具](references/hooks-and-diagnostics.md)：导航前注入、调用证据、撤销、基线比较与源码候选位置 |
| 控制流混淆、虚拟机、opcode | [JSVMP 与 AST](references/jsvmp-ast.md)：目标路径轨迹、状态迁移、最小恢复、逐步等价检查 |
| WebAssembly、Worker、Webpack | [WASM 与跨线程](references/wasm-workers.md)：桥接关系、二进制输入输出、内存边界和对应执行上下文 |
| HTTP/TLS 差异、长连接、二进制消息 | [协议分析](references/protocol.md)：代理两端、会话状态机、消息封装和受控验证 |

## 自带工具

需要验证动态 Cookie 的同轮资源、写入、实际发送与业务响应，或提取 Webpack 模块依赖和初始化包并接入 iv8 回归时，读 [Cookie 与 Webpack 工具](references/cookie-webpack-tools.md)。前者保留发送与业务成功的区别；后者遇到未知闭包/runtime/helper 会明确阻止或报告范围。

需要 iframe、递归 Worker、指定 Shared/Service Worker 内部取证，或 WASM 字节导出、反汇编、导出调用/内存快照时，读 [跨上下文与 WASM 工具](references/contexts-and-wasm-tools.md)。新采集器沿现有容器页面绑定 target；共享/服务 Worker 需精确选择并保留关联依据。

需要自定义函数取证、VM 局部状态日志点、handler 观察表或多样本 iv8 回归时，读 [定点追踪与批量回归](references/targeted-tracing-and-batches.md)。日志点显式启用 Debugger 并限定脚本 hash/位置，保留其他客户端的断点。

需要自动采集环境、运行 AST 流水线、生成请求字段依赖记录或打包 iv8 回放时，读 [四项配套工具](references/automation-tools.md)。其中 AST 使用独立的固定 Babel 依赖；其余新增工具使用 Python/Node 标准库及现有 iv8 helper。

将 `SKILL_DIR` 解析为本文件所在的绝对目录。脚本都在控制端执行；路径不自动跨越 SSH 或容器边界。

```bash
# Python 3.12+，复用 browserctl 的状态目录及主机/容器归属检查
python3 SKILL_DIR/scripts/bind_session.py SESSION --output ./case/binding.json

# Node 22+ 内置 WebSocket；镜像中的 Node 26 可运行，无需 npm 安装
node SKILL_DIR/scripts/cdp_probe.mjs targets --endpoint http://127.0.0.1:ACTUAL_PORT
node SKILL_DIR/scripts/cdp_probe.mjs eval --endpoint http://127.0.0.1:ACTUAL_PORT --target TARGET_ID --file ./case/probe.js --output ./case/probe-result.json
node SKILL_DIR/scripts/cdp_probe.mjs scripts --endpoint http://127.0.0.1:ACTUAL_PORT --target TARGET_ID --output ./case/scripts.json
node SKILL_DIR/scripts/cdp_probe.mjs source --endpoint http://127.0.0.1:ACTUAL_PORT --target TARGET_ID --script-id SCRIPT_ID --out ./case/original.js

python3 SKILL_DIR/scripts/compare_checkpoints.py ./case/browser.json ./case/local.json --output ./case/comparison.json
```

`cdp_probe` 只连接已有 target，不启动或关闭浏览器；`eval` 会执行提供的表达式，只用于明确且有界的探针。其超时仅停止等待，不能终止已经在浏览器运行的无限循环。未知计算用 iv8 的进程超时。限时网络/异常采集、首次导航前 Hook 和撤销使用 [collect_hooks](references/hooks-and-diagnostics.md)；定点日志点使用显式 points 配置；其他断点控制交给已协调的 MCP/CDP 客户端，跨上下文取证使用 `collect_contexts`，按报告中的缺口判断实际覆盖。

[轨迹模板](assets/trace_helpers.js) 提供显式、有限容量的记录器。根据 [JSVMP 参考](references/jsvmp-ast.md) 在已定位的状态迁移处插入少量记录；它不会自动去虚拟化或全局替换浏览器 API。

## 证据边界

保留现有 profile、CA、抓包插件和用户正在使用的页面。页面跳转、hook、暂停或代码替换应服务于当前任务，记录影响并在完成后撤销自己添加的修改；断开调试连接不会撤销页面里注入的代码。多个调试客户端先协调控制权，避免同时更改断点和目标状态。

模拟 XHR 的 200、iv8 的离线 netLog、AST 变得可读、TLS 指纹相似，都不是服务端成功证据。不要把上游占位实现直接当成真实网络后端，也不要要求禁用用户已有 skills、安装私有原生模块或强制迁移运行时。具体对象与输入的分析范围遵从用户任务。

仅当用户明确需要把页面中的某个 JavaScript 函数导出为外部 RPC/HTTP 调用时，使用相邻 [jsrpc](../jsrpc/SKILL.md)。普通浏览、抓包、CDP 分析与 iv8 执行保持本技能原有流程，不启动或注入 JsRpc。

HTTP 客户端请求复现及 TLS／HTTP 指纹差异使用相邻 [curl-cffi](../curl-cffi/SKILL.md)。直连验证客户端指纹，显式 capture 路径用于 mitmproxy 内容调试；不自动改变已有浏览器代理，也不因此启动 JsRpc。
