# 跨执行上下文与 WASM 工具

脚本在控制端运行，使用 `bind_session.py` 确认的真实 CDP 地址；容器宿主机使用本机映射，其他机器使用 SSH 隧道。Node 22+，无需新增 npm 包或更换镜像。

## 页面、iframe 与 Worker 采集

```bash
node SKILL_DIR/scripts/collect_contexts.mjs targets --endpoint http://127.0.0.1:PORT --output ./case/targets.json
node SKILL_DIR/scripts/collect_contexts.mjs collect --endpoint http://127.0.0.1:PORT --target PAGE_ID --config ./case/contexts.json --seconds 15 --out ./case/contexts
```

配置示例：

```json
{
  "surfaces": ["fetch", "worker", "crypto", "errors"],
  "pauseNewTargets": true,
  "wasm": true,
  "maxEvents": 4000
}
```

默认不导航。确需采集重新加载后的早期行为时增加 `--navigate https://目标地址/`。这会改变当前页面，并不能把已有 Worker 的首次执行补录回来。`pauseNewTargets:true` 在本客户端新附加的相关 Worker/iframe 启动等待期间安装 Hook，随后仅对该启动等待发送 `Runtime.runIfWaitingForDebugger`。它会改变调度时机，需要与未观测基线比较；默认 false。

采集范围：选定页面及其默认世界、同进程 iframe、CDP 报告的相关跨进程 iframe 和递归 Dedicated Worker。扩展隔离世界与其他标签页不自动注入。每条 Hook 记录保存 target/session/context/uniqueContext/frame 标识；编号不能跨 target 或重新导航混用。Worker 的 `fetch`、crypto、自定义全局函数和发消息调用可用；`worker` surface 同时观察全局 message/connect，以及收到的 MessagePort 消息，不主动 start 端口。已经连接的 Shared Worker 端口不会补发 connect 事件，因此可能只看到其 send 边界；需要由页面新建端口连接后才能观察对应 receive。

Shared/Service Worker 用精确 target ID 显式选入：

```json
{
  "surfaces": ["fetch", "worker"],
  "extraTargets": [
    {"targetId": "EXACT_SERVICE_WORKER_ID", "evidence": "本轮 workerVersionUpdated 的 controlledClients 包含根页面 ID，脚本 URL 为所选注册项"}
  ]
}
```

`targets` 给出候选，不能仅凭 origin 相同证明归属。根页面采集中保存 `ServiceWorker.workerVersionUpdated` 的 controlledClients；共享 Worker 的关联则结合页面创建 URL/name、实际消息与 target。采集器保留提供的 evidence，不替你证明这句话。显式附加的既有 Worker 不暂停、不重启、不重新注册；新版本 Service Worker 的 target ID 改变后重新核对并选入。

`functions` 兼容 `collect_hooks` 的 `{id,path:[...]}`，只包裹注入时已存在的自有数据属性；初始化后才定义的函数会列入 skipped。跨上下文命令不安装 points；在选定上下文里需要局部状态日志点时另行协调既有定点工具。

产物 `capture.json`：

- `targets`：父子关系或显式关联依据，以及是否因本次 auto-attach 等待启动。
- `contexts`：执行上下文生命周期、注入结果；`events`：API 调用、消息、网络、异常。
- `wasm`：每个 target/script 的模块字节及元数据引用，同哈希字节只保存一份。
- `gaps/errors/lossDetected/cleanup`：递归不支持、来不及注入、容量超限、断连、撤销冲突等。

`status:observed`/退出 0 表示本次选定范围采集、撤销未发现已知缺口；不是所有上下文、消息或业务路径都覆盖。缺口或失败为 unproven/2。Hook 的参数 preview 有深度/长度限制。消息值与时间相似只支持候选关联；跨 realm 没有自动可靠的全局消息 ID。

## 清理与调试共存

命令启用当前 CDP session 的 Debugger 来发现已有/意外暂停及 WASM 元数据，不写断点、不设置 skipAllPauses 或全局断点开关。发现暂停会停止，不发 Debugger.resume。清理自己的注入脚本、API 包裹、消息监听器和 auto-attach；其他客户端断点保留。调试器可能影响优化、时序或异常观测，不应把“无 hook 配置”当成完全无调试基线。

正常结束或 SIGINT/SIGTERM 会清理。进程被强杀后，先结束旧进程，再执行：

```bash
node SKILL_DIR/scripts/collect_contexts.mjs cleanup --lease ./case/contexts/lease.json --output ./case/cleanup.json
```

连接断开会结束该连接的自动附加，但注入对象不随连接自动消失。lease 保存确切目标与注入标识；恢复清理会核对 runId，只处理仍可连接的 realm。旧 session 的脚本标识失效、target 已销毁、暂停无法评估等均报告未确认，不伪报撤销成功。Hook 另有到期自撤销；冻结/BFCache realm 不保证立刻执行定时器。已离开且未清理的 BFCache realm 应保留为验证限制。

## WASM 字节、元数据与反汇编

`wasm:true` 在跨上下文采集中监听已编译模块，使用 `Debugger.getScriptSource.bytecode` 保存原始字节；因此覆盖浏览器确实报告的 Streaming、ArrayBuffer、内联、缓存编译路径，不依赖改写 Promise 或冻结的 exports。模块 metadata URL 不等于下载 URL，来源链还需 HAR/Network/加载脚本支持。失败编译、未报告的模块和采集前已销毁的上下文不在覆盖内。

也可对一个确切页面/Worker target 导出：

```bash
node SKILL_DIR/scripts/wasm_tools.mjs capture --endpoint http://127.0.0.1:PORT --target TARGET_ID --disassemble true --out ./case/wasm
node SKILL_DIR/scripts/wasm_tools.mjs inspect --file ./case/wasm/wasm/SHA256.wasm --output ./case/module-info.json
```

`capture` 可加 `--script-id` 限定当前活跃 script。记录 SHA-256、字节数、导入的 module/name/kind、导出的 name/kind。元数据解析在可终止 Node worker 中编译模块，**不实例化、不调用 import、不执行 start 函数**。宿主 Node 不支持的模块特性会保留原始字节并报告 metadataError。

`--disassemble true` 使用浏览器原生 WASM 反汇编，保存指令文本与 bytecodeOffsets，最多 20,000 行/约 2 MiB，记录 complete；不支持或截断为未完成，不当成高级语言反编译。二进制每份最多 8 MiB，默认最多 16 个 script、累计 32 MiB；CDP 响应仍可能在控制端检查前占用传输内存，不是浏览器资源隔离机制。

## 指定导出调用与有限内存快照

已经明确实例所在属性和函数时，创建调用配置：

```json
{
  "instancePath": ["App", "wasmInstance"],
  "export": "sign",
  "args": [128, 12, {"type": "i64", "value": "9007199254740993"}],
  "memory": [{"export": "memory", "offset": 128, "length": 64}]
}
```

```bash
node SKILL_DIR/scripts/wasm_tools.mjs call --endpoint http://127.0.0.1:PORT --target TARGET_ID --context UNIQUE_CONTEXT_ID --config ./case/call.json --out ./case/call
```

`--context` 使用当前 `collect_contexts` 产物中的 uniqueId；导航后重新枚举。只有恰好一个默认 realm 时才允许省略。属性路径只访问自有数据属性，遇到 getter 失败，不猜测实例。闭包内实例先通过有界探针或已定位的 JS wrapper 取证，不自动遍历整个堆。

这是**主动调用一次真实导出函数**，会改变实例和页面状态，可能触发 import 的业务副作用。它记录这次调用的输入、返回或 trap、调用前后内存；不是自动拦截历史业务调用。业务自然调用使用已定位的 JS wrapper 的函数 Hook/日志点补上因果链。exports 保持原始对象，不用代理伪装透明替换。

数字参数支持普通 Number、`{type:"i64",value:"十进制"}` 和 `{type:"number",value:"NaN|Infinity|-Infinity|-0"}`。多值返回、i64、trap 均保留；externref/funcref 只报告类型，不宣称能无损序列化。每窗口最多 4096 字节、合计 16 KiB，不写内存；导入内存可用 `memory:[{path:["App","memory"],offset:0,length:32}]`。grow 后重取 buffer。共享内存默认拒绝，只有显式 `allowShared:true` 才读取并标 `coherent:false`，原子一致性需要外部同步依据。

`report.json.observation` 包含 input/checkpoints，可将真正对应同输入、同初始状态的执行结果交给既有差分/批量工具。输出 0 表示调用返回且快照成功；trap、超时、上下文变化或快照失败为 2 并保留证据。CDP 的执行超时不是未知代码的可靠资源沙箱；未知或可能无限循环的模块先在可销毁的离线进程验证。

## 依据与回归

协议依据：[Target 附加与启动等待](https://chromedevtools.github.io/devtools-protocol/tot/Target/)、[Debugger WASM bytecode/反汇编](https://chromedevtools.github.io/devtools-protocol/tot/Debugger/)。能力以当前容器内 Chromium/CloakBrowser 的实际返回与回归结果为准。

原生模块回归样本在插件 `tests/fixtures/context_wasm/module.mjs`，包含 imported bump、内存写入、grow、i64 与 trap。`tests/test_context_wasm.mjs` 验证字节元数据、边界和 transferable 语义；双浏览器实测同时比较未 Hook 的业务输出、递归 target 归属、WASM 字节哈希及撤销结果。反汇编成功不等于算法恢复，样本通过不代表任意模块或跨线程路径均已验证。
