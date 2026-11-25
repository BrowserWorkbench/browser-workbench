# 动态 Hook 与反调试诊断

用于已有目标请求的 writer 定位、参数/调用栈取证，以及“正常运行成功，观察后行为变了”的诊断。沿用 container-session.md 的 session → 实际宿主机 CDP → 确切 page target；控制脚本不启动浏览器。容器宿主机本地使用其映射地址，其他控制机器先建立 SSH 隧道。独立目标 JS 回放仍优先 iv8。

## 限时采集

`collect_hooks.mjs` 使用 Node 22+ 标准库，不依赖外部 MCP。先列 targets 并确认 URL。输出目录必须不存在。

```bash
# 无 Hook 基线：采集当前 target 的网络事件及异常，可显式导航
node SKILL_DIR/scripts/collect_hooks.mjs collect --endpoint CDP_URL --target TARGET_ID --seconds 15 --navigate PAGE_URL --probe ./checkpoints.js --out ./baseline

# 指定 API，导航前安装，采集结束自动撤销
node SKILL_DIR/scripts/collect_hooks.mjs collect --endpoint CDP_URL --target TARGET_ID --seconds 15 --config ./hooks.json --navigate PAGE_URL --probe ./checkpoints.js --out ./hooked
```

`--navigate` 会让所选页面跳转，按任务选择 URL；省略则立即在当前页面安装，不能补采已经执行的初始化。无 `--config` 的默认 surfaces 为空：只启用 Runtime/Page/Network 事件，不替换页面 API。`--seconds` 范围 1–300，Ctrl-C/SIGTERM 提前结束并清理。`--probe` 可省略；诊断两轮行为时需要它。

示例 `hooks.json`：

```json
{"surfaces":["fetch","xhr","cookie","crypto"],"settlePromises":false,"maxEvents":2000,"maxString":1024,"maxBytes":256}
```

| surface | 记录边界 |
| --- | --- |
| fetch | fetch 调用参数、返回对象；不读取或消费 Request/Response 流 |
| xhr | open、setRequestHeader、send；用同 realm 的 receiver ID 关联同一 XHR |
| cookie | Document.prototype.cookie setter；HttpOnly 和服务端 Set-Cookie 由网络事件/HAR 提供 |
| crypto | getRandomValues；subtle.digest/encrypt/decrypt/sign/verify/importKey/deriveBits/deriveKey |
| websocket | WebSocket.send 参数；不等价于完整协议解帧 |
| worker | Worker/MessagePort.postMessage 发送边界；不进入 Worker 内部 |
| errors | 主页面 error/unhandledrejection 事件，记录错误与来源，不取消默认处理；清理时移除监听 |

按已定位边界选少量 surface。同步 call/return/throw 用 `(runId, realm, callId)` 关联；对象 ID 只在同一 realm 有意义。call 保存有限栈，字节值保存有长度和截断标记的十六进制，普通对象只查看有限层数的数据描述符，不调用 getter/toJSON；循环、深层对象、CryptoKey、Request/Response 等可能只留引用或不透明标记。Proxy 的反射 trap 仍可能执行，采样不是绝对无副作用的。

`settlePromises:true` 增加 resolve/reject 记录，可拿到 WebCrypto 输出字节；返回给业务的仍是原 Promise，但附加 then 会改变拒绝被观察的状态与微任务负担，因此基线默认关闭。异步完成时已清理则不再记录。任何 Hook 都会改变函数身份/toString、栈和耗时；不伪装 native，不保证对自检透明。

此前测试版本的 CloakBrowser 未通过 CDP 上报测试中的 Runtime.exceptionThrown，Chromium 有上报；异常列表为空不能证明没有出错。需要补充时选择 `errors` surface，采集主页面错误事件。它会增加事件监听，与跨域脚本错误脱敏、已被业务捕获的异常、其他监听器阻止传播等边界有关；不等价于观察所有 throw。`settlePromises:true` 可能使相应拒绝不再触发 unhandledrejection，需要保留两项配置作对照。

输出 `capture.json` 包括 Hook 事件、CDP 网络/异常、安装成功/缺失列表、计数、检查点、清理结果及采样绑定。数据含实际参数和可能的凭据，按案例证据保存。最多记录 maxEvents 条主机事件及每文档 maxEvents 条 Hook 事件；字符串/字节、栈、单条事件也有限制。检查 `lossDetected`、oversized/overflow 和安装的 skipped 列表。`ok:true` 表示采集及清理流程成功，不能证明所有目标行为已被观察。

若浏览器新文档未继承 CDP binding（当前 CloakBrowser 实测如此），先在页内有限缓冲早期记录，再为新执行上下文重绑并回传。事件保留页面采样 at 和主机收到的 elapsedMs；两者不能混作同一个时钟。若文档在回传前销毁，navigationGaps 会让 lossDetected 为 true；这类快速多跳必须分阶段补采，不能假称无丢失。

Hook 仅覆盖主 frame 的 main world。附着 page 的网络事件可含 frameId 对应的子 frame，请按目标过滤；OOPIF/Service Worker/Worker 内部另走对应 CDP target。CDP 消息提供相关时序，不等价于 mitmproxy 原始抓包；证据链仍用本轮 HAR 交叉核对。

## 撤销与中断恢复

正常结束撤掉导航前注入脚本、恢复当前存活 realm 中自己仍持有的函数、移除 CDP binding，然后断开连接。若别的工具后来替换了同一方法，保留其修改并报告 conflicts，退出 2，不能把它算清理成功。一次只让一个本采集器持有同一 realm。

输出目录先保存 `lease.json`，异常断开或进程被杀时可执行：

```bash
node SKILL_DIR/scripts/collect_hooks.mjs cleanup --lease ./hooked/lease.json --output ./recovery.json
```

lease 绑定原 endpoint/target/随机标识；端口迁移或 target 已关闭时需先核对原会话。恢复若无法确认旧 CDP 注入标识是否移除，会明确报 unconfirmed，不假称成功。页面内另有到期恢复计时器（采集时长加 30 秒），减少控制进程被杀后的遗留；冻结页面、暂停执行、时钟篡改或 BFCache 中的旧 realm 不能靠定时器保证立即清理，恢复导航后仍要检查。断开 CDP 本身不是撤销操作。

## 两轮行为诊断

`checkpoints.js` 是在采集末尾求值的一段有界表达式，读取案例实际观察到的数据，例如：

```js
({
  input: {seed: window.caseEvidence.seed, upstreamToken: window.caseEvidence.upstreamToken},
  checkpoints: [
    {name:"serialized-preimage", value:window.caseEvidence.preimage},
    {name:"request-writer", value:window.caseEvidence.sentToken}
  ],
  outcome: {
    accepted: window.caseEvidence.response.accepted === true,
    evidence: "本轮 /consume 响应 accepted 字段；同时核对 HAR 中对应请求"
  }
})
```

这些变量是**案例自行保存的观察值**，工具不会自动创建。不要硬编码 accepted=true，或省略影响分支的状态/时间/随机数再声称同输入。两轮使用相同探针，确保初始化状态可比；同 profile 连续导航不自动成为干净重复实验。探针可执行 JS，超时只停止 CDP 等待，不能终止页面无限循环。

```bash
python3 SKILL_DIR/scripts/diagnose_runtime.py ./baseline/capture.json ./hooked/capture.json --output ./diagnosis.json
```

返回 matched-observation/0、observed-divergence/1、unproven/2。检查点按命名顺序比较，给出第一个差异、网络结果差异、异常和下一步。基线必须有实际成功结果；输入、探针不同或有丢失/清理失败均降为 unproven。工具验证记录格式与可比性，不独立认证探针的业务结论。HTTP 403、挑战跳转、指纹值不同都不能单独证明反调试或真实风控原因。

处理顺序：

1. 找第一处分叉的 writer 或分支位置，区分缺少上游状态与调试引入的变化；先仅打开一个 surface 重采。
2. 若只是 debugger 暂停/控制台干扰，业务检查点和成功结果不变，将其记为调试阻碍。结合其他调试客户端提供的暂停位置与时长验证；普通 API 采集不启用 Debugger；显式 points 配置才设置条件为 false 的日志点，只清除本次日志点，不自动恢复其他暂停。
3. 若进入 fallback/challenge/降级路径，保存条件表达式、实际消费输入、正常路径和退化路径。只有观察到环境/调试信号被条件消费，才讨论对应风控分支；少一个 Cookie/响应种子就回到上游采集。
4. 必要的补丁只改已证实阻碍观察的位置，保留原文/哈希与撤销方案，并重新对照业务结果。生命周期监听可能生产必需状态，不全局屏蔽；不用大量重试代替定位。

## 源码候选位置扫描

已有脚本用 cdp_probe source 导出并保留 SHA-256；复用 AST 工具的固定 Babel 依赖：

```bash
node SKILL_DIR/scripts/ast/scan_antidebug.cjs --input ./original.js --output ./antidebug-candidates.json
```

扫描 debugger、动态代码构造、toString、时钟与窗口/环境读取，报告行列、附近分支及来源哈希，不执行或修改目标 JS。输入上限 8 MiB，独立子进程 20 秒超时，最多 2000 个候选。普通业务也使用这些 API；别名、动态生成与跨函数数据流未解析，结果只能帮助选择下一处观察位置。

实现按 CDP 官方 [Page 注入/移除接口](https://chromedevtools.github.io/devtools-protocol/tot/Page/#method-addScriptToEvaluateOnNewDocument) 与 [Runtime binding 接口](https://chromedevtools.github.io/devtools-protocol/tot/Runtime/#method-addBinding) 编写；实际兼容性以对应浏览器版本的实际验证为准。

自定义函数与 VM 局部变量采样使用 [定点追踪与批量回归](targeted-tracing-and-batches.md) 中的 functions/points 配置；默认配置不启用它们。

需要 Cookie 的实际发送头与响应正文时，`collect --network-evidence true` 增加有界 CDP 正文证据；后续专用校验见 [Cookie 与 Webpack 工具](cookie-webpack-tools.md)。默认不下载正文。
