# 定点函数、VM 日志点与批量回归

用于已有 writer、签名函数或 VM dispatcher 位置的案例。函数调用和 VM 状态在当前容器页面取证，独立恢复代码用 iv8 多样本对照。先读 container-session.md 核对宿主机、映射 CDP 地址及确切 target；这些命令在能访问该地址的控制机器执行，不新开浏览器。

## 已加载函数

在 SDK 初始化完成后，给 collect_hooks 配置已确认的属性路径。路径从 globalThis 开始，只读取 own data descriptor，不执行沿途 getter。

```json
{"functions":[{"id":"sign","path":["SDK","sign"]}],"surfaces":["fetch"],"settlePromises":false}
```

```bash
node SKILL_DIR/scripts/collect_hooks.mjs collect --endpoint CDP_URL --target TARGET_ID --config ./functions.json --seconds 20 --out ./function-run
```

在采集窗口触发任务所需的调用。记录名称为 `function:sign`，call/return/throw 用同 realm 的 callId 配对，可与已有 API writer 的顺序和栈交叉核对。方法 Proxy 保留调用的 this、返回对象/Promise、参数顺序及属性元数据；构造调用直接交给原函数，不记录构造过程。函数身份/toString 仍会改变，已有原函数引用、闭包内直接递归和未经过该属性的调用不会被包装器捕获。

路径不存在、为 accessor 或不可替换时列入安装 skipped。初始化后才定义的函数无法在首次导航注入时立即包装；这类首次调用用下面的 entry/return 日志点，或等 SDK 就绪再开始方法采集。返回值/参数沿用 hooks-and-diagnostics.md 的有限快照，局部变量用日志点显式选择。

## 精确日志点

从同一页面的已加载脚本取 **CDP 返回的 hash** 和可执行位置。line/column 均从 0 开始，不把格式化后的行号用于原脚本。

```bash
node SKILL_DIR/scripts/cdp_probe.mjs scripts --endpoint CDP_URL --target TARGET_ID --output ./scripts.json
node SKILL_DIR/scripts/cdp_probe.mjs source --endpoint CDP_URL --target TARGET_ID --script-id SCRIPT_ID --out ./original.js
node SKILL_DIR/scripts/cdp_probe.mjs locations --endpoint CDP_URL --target TARGET_ID --script-id SCRIPT_ID --line 0 --end-line 200 --output ./locations.json
```

locations 最多查询 500 行范围。复制实际位置和 script.hash，避免断点自动滑到下一条可执行语句。下面的局部变量名仅为 schema 示例，需要替换成已经识别的本案例变量：

```json
{
  "points":[
    {"id":"vm-before","scriptHash":"替换为 scripts 返回的 64 位十六进制 hash","line":12,"column":4,"phase":"before","capture":"JSON.stringify({vm:'target-vm',invocation:callId,step,pc,opcode,sp,stack:stack.slice(0,8)})"},
    {"id":"vm-after","scriptHash":"同一个真实脚本 hash","line":27,"column":4,"phase":"after","capture":"JSON.stringify({vm:'target-vm',invocation:callId,step,pc,opcode,sp,stack:stack.slice(0,8),nextPc,reads,writes,branch})"}
  ],
  "maxEvents":2000
}
```

```bash
node SKILL_DIR/scripts/collect_hooks.mjs collect --endpoint CDP_URL --target TARGET_ID --config ./points.json --navigate PAGE_URL --seconds 15 --out ./vm-run
```

points 才会启用 Debugger；使用 hash 匹配的条件断点作为日志点，表达式始终返回 false。脚本重载但内容 hash 相同仍可匹配；动态脚本变更后重新定位，不退回到宽泛 URL 匹配。函数 entry/return/state、VM before/after，以及 sink 均可用作 phase；return 点读取已计算的返回变量，不能为了观察再次执行原返回表达式。

capture 是**返回 JSON 字符串**的有界表达式，在该位置的词法作用域执行。它可以读取 this、arguments 及闭包变量，但 TDZ、全局名被局部变量遮蔽、getter/Proxy、分配或函数调用仍会影响运行。只选择已读取的标量、有限数组切片和明确的读写记录；BigInt、undefined、非有限数、-0、二进制等用双方约定的带类型表示。单次 JSON 文本上限 16384 字符；超过事件上限后不再调用 capture producer。它不是任意代码的硬 CPU 沙箱。

查看 capture.json 的 pointTracking：实际脚本/位置、unresolved、shifted、unobserved 和 captureErrors。位置偏移或表达式失败会使采集退出 2。`ok:true` 仍只表示采集流程完成；没有命中某点不代表该分支不存在。页面缺少跨导航 binding 时沿用有限缓冲与重绑，快速文档销毁的缺口仍以 lossDetected 报告。

只删除本次 lease 保存的 breakpoint ID，不发送 resume、setSkipAllPauses、setBreakpointsActive 或全局断点重置。出现意外暂停时结束本次采集并报告，协调现有调试客户端处理暂停。启用 Debugger 本身可能让原有 debugger 语句生效；不要在多个客户端同时控制页面时无协调地启用 points。正常清理和 lease 恢复沿用 hooks-and-diagnostics.md；进程强制退出后的旧断点 ID 可能无法在新调试连接确认，明确报告未确认项。

CDP 行为依据官方 [条件断点与 hash 匹配](https://chromedevtools.github.io/devtools-protocol/tot/Debugger/#method-setBreakpointByUrl)，实际支持以当前两种浏览器验收为准。

## VM 状态配对与 handler 表

before/after payload 使用相同的 vm、invocation、step、pc、opcode。invocation 是**本次调用唯一标识**，递归和重复调用不能复用；step 在该调用内唯一递增。after 的新 PC 放在 nextPc，pc 仍指本条指令的位置。两侧提供 sp 和选定 stack 数组；reads/writes、寄存器切片和 branch 按实际观察附加，工具不会凭栈差分虚构真实内存读取。

```bash
python3 SKILL_DIR/scripts/summarize_trace.py ./vm-run/capture.json --handlers ./handlers.json --output ./vm-summary.json
```

```json
{
  "handlers":[
    {"opcode":1,"meaning":"将已确认的操作数入栈","evidence":"本轮脚本 hash、handler 位置与三组 before/after 对照"}
  ],
  "requiredOpcodes":[1,2,3]
}
```

输出有配对的状态迁移、栈首个差异、SP 变化、sink 和按 opcode 汇总的次数/PC/样例。meaning/evidence 明确标为分析者提供的解释，不冒充自动证明的指令语义；不传 handlers 时保留未知指令。opcode 的数字与字符串区分。

出现未知 opcode、缺失或重复的前后记录、跨 realm/调用错配、乱序、未解析/偏移日志点或丢失证据时返回 unproven/2。observed/0 只覆盖记录的窗口，不能宣布整个 VM 等价。coverage.observed 提供 `opcode:1`、`branch:even`、`point:vm-before` 等标签，可用于回归所需覆盖项。根据这些状态记录恢复目标最小切片，再比较多组输入；未见 opcode 不填成 no-op。

## 批量执行与比较

准备原浏览器实际采集的 `{input,checkpoints:[{name,value}]}` 基线；可来自 cdp_probe eval 的 result.value，或 collect_hooks 的 probe.result.value，先提取为独立文件。批处理本身不启动真实页面或自动触发线上请求。

脚本模式的 suite 示例：

```json
{
  "schema":1,
  "requiredCoverage":["branch:even","branch:odd"],
  "cases":[
    {"id":"even","baseline":"even/browser.json","repeat":2,"replay":{"kind":"scripts","scripts":["restored.js"],"input":{"n":2},"result":"globalThis.caseResult","timeout":20}},
    {"id":"odd","baseline":"odd/browser.json","repeat":2,"replay":{"kind":"scripts","scripts":["restored.js"],"input":{"n":3},"result":"globalThis.caseResult","timeout":20}}
  ]
}
```

文件路径相对原 suite 所在目录，也支持明确的绝对路径。input 可选，通过第一段 bootstrap 注入 `globalThis.__workbenchCaseInput`；恢复脚本须将实际消费的输入和计算出的检查点放入 caseResult，不能直接复制预期输出。脚本按列表顺序运行；environment/config 可指定 iv8 JSON 文件，advanceMs/drain 显式推进事件循环。更换 AST 产物时把 scripts 指向相应 final.js，保存基线不变。

返回值可附带基于实际执行轨迹的覆盖信息：

```js
globalThis.caseResult = {
  input: {n: actuallyUsedN},
  checkpoints: [{name:'output', value:computedOutput}],
  coverage: {observed:executedBranchLabels, unknown:unknownOpcodes, complete:traceWasNotTruncated}
};
```

纯函数案例可省略 coverage；若 suite 声明 requiredCoverage 而实际运行没有产生所需标签，总报告保持 unproven。coverage.unknown 非空或 complete=false 也不能算匹配成功。覆盖标签和基线均来自案例探针，工具不独立认证其真实性。

已有 HAR 回放包也可放进同一 suite：

```json
{"id":"page-case","baseline":"page/browser.json","replay":{"kind":"package","package":"page/replay-case","result":"globalThis.caseResult","advanceMs":100,"drain":true,"timeout":20}}
```

package 模式先验证并复制包中声明的文件，继续使用 replay_case.py 的状态阶段、资源选择和离线边界，不把模拟响应当成真实服务验证。

```bash
python3 SKILL_DIR/scripts/batch_cases.py --suite ./suite.json --out ./batch-001 --uv /opt/homebrew/bin/uv
```

每个案例先保存基线、输入、源文件与哈希，每轮在新的 iv8 工作进程执行。单案例 repeat 为 1–20，最多 100 个案例、总计 200 次，串行执行；重复轮次的失败不会被后续成功覆盖。超时与日志超限会结束对应进程组；外层额外给 uv 准备依赖 180 秒，JS 执行仍受 timeout 限制。控制端要求 macOS/Linux，日志总量限制 8 MiB，输出目录必须不存在。Ctrl-C/SIGTERM 停止当前进程组并保存已获得的汇总。

每轮保留 execution、actual、comparison、stdout/stderr 和命令参数；总 report.json 包含首个输入/检查点差异、全部尝试、重复结果是否变化、匹配率和缺少的覆盖项。总体退出码：match/0、diverge/1、unproven/2；有超时、运行错误、未知项或缺少覆盖时优先返回 2，即使其他样本全部相同。匹配率的分母包含计划的全部尝试，不把失败和未执行样本排除后美化结果。
