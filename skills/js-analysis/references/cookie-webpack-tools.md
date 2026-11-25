# 动态 Cookie 与 Webpack 工具

这两条流程复用当前容器浏览器的真实 CDP 地址。工具在控制端运行；容器宿主机使用映射端口，其他机器须用 SSH 隧道。不要另外启动一个宿主机浏览器来充当原会话。Node 22+；Cookie 整理用 Python 3.12+；Webpack 静态解析复用固定 Babel 依赖。

## Cookie：采集同一轮实际发送证据

准备 Hook 配置，例如 `{"surfaces":["cookie"],"maxString":4096}`，再运行：

```bash
node SKILL_DIR/scripts/collect_hooks.mjs collect --endpoint http://127.0.0.1:PORT --target PAGE_ID --config ./case/hooks.json --network-evidence true --navigate https://目标/挑战页 --seconds 15 --out ./case/capture
python3 SKILL_DIR/scripts/cookie_round.py inspect --capture ./case/capture/capture.json --output ./case/index.json
```

`--navigate` 会跳转当前页面，仅在当前取证任务需要重跑挑战时使用；默认仍可附加已有页面。开启 `network-evidence` 后增加选定页面的 Document/Script/Fetch/XHR 响应正文，直接使用 CDP，不消费页面的 fetch 流，也不重新请求 URL。默认最多 64 个正文、每个 2 MiB、累计 16 MiB。`bodies/` 保存 SHA-256；CDP 返回的解码文本以 UTF-8 存储，不冒充 TLS/HTTP 线上原始字节。

采集包含 `requestWillBeSentExtraInfo` 的实际请求头、associatedCookies 和阻止原因。普通 `requestWillBeSent.request.headers`、`document.cookie` 字符串均不能代替实际发送证据。相同 requestId 的重定向按 hop 编号；只有预期 extra-info 与实际队列完整对应时才配对，否则标未证明。重定向中间正文通常不可取，需要的 HTML/资源正文必须实际捕获。

从 index 选出导航、脚本、Cookie setter 和消费请求，创建 spec：

```json
{
  "schema": 1,
  "runId": "CAPTURE_RUN_ID",
  "target": "PAGE_ID",
  "navigation": {"requestId": "NAV_ID", "hop": 0},
  "resources": [{"requestId": "SCRIPT_ID", "hop": 0}],
  "seeds": [{
    "name": "nonce", "source": {"requestId": "NAV_ID", "hop": 0},
    "kind": "between", "prefix": "data-seed=\"", "suffix": "\""
  }],
  "cookie": {"name": "token", "writer": {"kind": "js", "eventIndex": 12}},
  "consumption": {"requestId": "API_ID", "hop": 0},
  "business": {
    "source": {"requestId": "API_ID", "hop": 0},
    "status": 200,
    "checks": [{"pointer": "/ok", "equals": true}, {"pointer": "/data/id", "equals": "expected-id"}]
  }
}
```

这里的 SCRIPT_ID 是 **Network requestId**，与 Debugger.scriptId 不同。seed 还支持 `kind:"json-pointer", pointer:"/nonce"`；`between` 要求 prefix 唯一且 suffix 存在，不执行任意正则或目标代码。seed 是实际资源内的已选输入；工具不推断它必然参与 Cookie 运算。

服务端 Cookie（包括 HttpOnly）改用：

```json
{"kind":"response","source":{"requestId":"NAV_ID","hop":0},"occurrence":0}
```

occurrence 是实际 `Set-Cookie` 头按换行展开后的零基序号，不按逗号拆分 Expires。JS writer 必须有同 realm/callId 的成功 return，字符串不能被截断。successful setter 不代表浏览器已接纳；仍需后续实际发送与 associatedCookies 校验。

```bash
python3 SKILL_DIR/scripts/cookie_round.py pack --capture ./case/capture/capture.json --spec ./case/spec.json --out ./case/round
python3 SKILL_DIR/scripts/cookie_round.py verify ./case/round
```

验证顺序：采样轮次 → 导航与资源 → seed → writer → domain/path/expiry/partition → 实际 Cookie 头 → 业务 JSON 字段。资源必须来自所选导航的 frame/loader 和时间窗口；同 frame 的下一跳 Document 可作为消费，穿插的其他根导航会阻止拼接。完整多轮挑战分开建包，不拼接不同 runId 或将旧 seed 配新 Cookie。

保留同名 Cookie 的多条记录；若实际请求包含多个同名值，服务端取值优先级未知，工具不猜测。Max-Age/删除/Expires、domain/path、浏览器 blockedReasons 参与诊断；SameSite/分区以浏览器实际 associatedCookies 为依据，不自造完整 cookie jar。localhost 的 Secure 例外、自定义时钟、非常规 cookie 语法、跨 frame writer 或跨 Service Worker 的完整生成链可能仍需额外取证。本流程当前专用采集入口是顶层页面 `collect_hooks`。

输出包包含原 capture、正文、spec、重新可算的 report、browser.json 和文件哈希清单：

- `chain-observed` / 0：选定 Cookie 的写入、作用域、实际发送和预期业务响应均观察到。
- `rejected` / 1：存在明确不匹配，例如错误 Path、发送旧值、过期或业务字段拒绝。
- `unproven` / 2：正文/extra-info/作用域证据不足、同名歧义、采样混轮、截断或清理失败。

业务验证须有实际内容判据，HTTP 200 不足以通过。`chain-observed` 也不证明 seed 的算法依赖、Cookie 是被接受的唯一原因，或其他输入通用有效。报告单列 generationDependency 与 causality，不将离线匹配升级为服务端成功。

## Cookie 接入 iv8 回归

`browser.json` 使用现有 input/checkpoints schema，input 为已提取 seeds 与 cookieName，checkpoint 为观察到的 cookie-value。准备实际还原代码与 driver，driver 从 `globalThis.__workbenchCaseInput` 读取输入，返回自己计算的值：

```js
globalThis.actual = {
  input: __workbenchCaseInput,
  checkpoints: [{name: "cookie-value", value: recovered(__workbenchCaseInput.seeds)}]
};
```

```bash
python3 SKILL_DIR/scripts/cookie_round.py suite ./case/round --script ./case/restored.js --script ./case/driver.js --result globalThis.actual --output ./case/suite.json
python3 SKILL_DIR/scripts/batch_cases.py --suite ./case/suite.json --out ./case/batch --uv uv
```

生成 suite 前重新验证包哈希；既有 batch 工具冻结脚本和 baseline，每次创建新 iv8 worker，默认重复两次。离线回放只比较生成值；错误 Cookie 也可能被正确复现，仍要保留原 round 的 rejected/unproven 状态。对 HttpOnly 值一般应复现其服务端来源或使用已捕获状态，不能据此声称浏览器 JS 能生成/读取 HttpOnly。

## Webpack：从容器浏览器保存源码

先用 `cdp_probe scripts` 列出确切 Debugger.scriptId，按已观察的加载次序保存一个 JSON 数组，例如 `["12","18"]`：

```bash
node SKILL_DIR/scripts/webpack_capture.mjs --endpoint http://127.0.0.1:PORT --target TARGET_ID --ids ./case/script-ids.json --out ./case/sources
node SKILL_DIR/scripts/ast/webpack.cjs scan --sources ./case/sources/sources.json --out ./case/scan
```

捕获器只读取已存在的 JS script，不导航、不执行模块、不往 `webpackChunk.push` 注入假 chunk 以夺取 require。默认世界、iframe 与 Worker 的 scriptId 不可跨 target 混用。记录 target/context/script/URL/hash；用户提供的数组顺序是显式顺序，不伪称 CDP 自动证明了初始化顺序。

已有磁盘源码也可用 `[{"file":"main.js","url":"https://站点/main.js","sha256":"..."}]` 作为 sources。每份最多 8 MiB，累计 32 MiB，最多 64 文件/10,000 模块。静态解析在 20 秒子进程中执行；不求值输入脚本或 decoder。

识别范围：Webpack 4/5 常见 JSONP `.push([[chunkIds], moduleMap, runtime])`，以及可识别的 classic IIFE/`__webpack_modules__` 模块表。工厂保留原始文本、源码行/偏移/hash、字面量 require 依赖、ensure chunk 依赖、runtime helper、外层闭包和所需全局对象。命中只是候选模块表，要核对 URL/源码/hash，不能把任意类似对象当作完整 Webpack 程序。

## 提取所需闭包与初始化

根据 scan 的模块 ID、packet.chunkIds、重复版本和原入口初始化证据，创建 spec：

```json
{
  "schema": 1,
  "entry": "./src/sign.js",
  "initialChunks": ["bootstrap:0"],
  "initialize": ["./src/init.js"],
  "initializationEvidence": "原入口先执行 init，再暴露签名函数；init 设置共享 config",
  "publicPath": "https://站点/assets/"
}
```

```bash
node SKILL_DIR/scripts/ast/webpack.cjs pack --scan ./case/scan --spec ./case/webpack-spec.json --out ./case/webpack
node SKILL_DIR/scripts/ast/webpack.cjs verify --package ./case/webpack
```

提取闭包包含 entry、显式 initialize、静态依赖及涉及 chunk runtime 的依赖。`initialChunks` 按顺序注册工厂并运行已捕获的函数型 chunk runtime；`initialize` 按顺序执行模块。`require.e` 只加载包内已捕获的 chunk，并保留 Promise 边界，不自动联网、不把缺 chunk 当空模块。兼容运行时提供 `.d/.r/.n/.o/.e/.g/.p` 与循环引用所需的模块缓存；Webpack 4/5 getter 定义形式均支持。

这是可验证的最小兼容包，不是原版完整 runtime。网络加载时序、异常后的缓存策略、热更新、异步 module runtime、Module Federation、Worker loader、`.O/.a/.t/.f` 等未实现 helper 均不能推断为兼容；已识别的未支持 helper、闭包引用、缺模块/缺 chunk 会阻止生成可执行包。`blocked`/2 仍保留报告及一个明确抛错的 bundle，不能把它算作完成。

同 ID 在不同源码中工厂 hash 不同时，用 `select:{"MODULE_ID":"RECORD_ID"}` 指定具体版本；相同 hash 也仍需核对来源版本。动态 require/chunk 默认阻止；只有已有观察依据时才提供有限 allowlist：

```json
{"dynamicRequires":{"MODULE_ID":{"ids":["42","43"],"evidence":"本轮两种输入观察到的实际 require IDs"}}}
```

`dynamicChunks` 同结构；chunk runtime 的 owner 用 `runtime:PACKET_ID`。allowlist 只覆盖已观察输入，其余路径保持未验证。requiredGlobals 是需要检查的环境依赖，工具不自动创建假的 DOM/SDK。外层词法变量被捕获时不能直接抽离 factory；先定位并恢复闭包，再重新验证。

原 bootstrap 模块表之外的初始化代码不会自动执行。确有需要时用显式 `bootstrapScripts:["./captured-init.js"]` 保存有证据支持的初始化片段，文件相对 spec；它们会在兼容 runtime 创建前运行。模块自身引用浏览器全局仍优先由 iv8 最小尝试；遇到真实布局/网络/原生品牌差异按证据回退到容器浏览器。

`assembled`/0 只表示静态依赖和已支持 runtime 前提满足；semanticValidation 始终提示需要真实结果对比。工厂执行时缺模块、chunk 或重复模块替换均报错，不吞错误。

## Webpack 接入 iv8 回归

独立浏览器基线保存 `input/checkpoints`。包加载后入口位于 `globalThis.__workbenchWebpack.entry`；driver 使用 `__workbenchCaseInput` 调用入口，保存自己的输出：

```js
globalThis.actual = {
  input: __workbenchCaseInput,
  checkpoints: [{name: "signature", value: __workbenchWebpack.entry.sign(__workbenchCaseInput.seed)}]
};
```

```bash
node SKILL_DIR/scripts/ast/webpack.cjs suite --package ./case/webpack --baseline ./case/browser.json --driver ./case/call.js --result globalThis.actual --drain true --out ./case/webpack-suite.json
python3 SKILL_DIR/scripts/batch_cases.py --suite ./case/webpack-suite.json --out ./case/webpack-batch --uv uv
```

异步入口由 driver 将 Promise 结果写入 actual，明确 drain/advance 后再读，不能用未完成的 Promise 充当结果。runtime 的 trace 最多 2,000 条；`coverage()` 返回观察到的模块 ID 和是否丢失，`loss()` 返回丢弃数。输出相同只证明本次样本；还应按实际任务增加边界、初始化缺失和不同分支案例。

回归原始源码位于插件 `tests/fixtures/cookie_webpack`；fixture-only package.json 固定 Webpack 4.47.0 与 5.101.3，仅构建测试产物使用，分析工具自身只需现有 Babel。`build.cjs` 生成 dist4/dist5；`server.py --assets FIXTURE_DIR` 在自有测试容器中提供动态 Cookie 与打包资源。

依据：[CDP 实际请求头/associatedCookies](https://chromedevtools.github.io/devtools-protocol/tot/Network/)、[Webpack JSONP runtime](https://github.com/webpack/webpack/blob/main/lib/web/JsonpChunkLoadingRuntimeModule.js)、[Webpack runtime 字段](https://github.com/webpack/webpack/blob/main/lib/RuntimeGlobals.js)。当前支持范围以已安装浏览器和固定 fixture 构建的实际回归为准。
