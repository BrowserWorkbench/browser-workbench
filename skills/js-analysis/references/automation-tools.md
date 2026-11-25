# 环境、AST、请求依赖与回放工具

先按 container-session.md 绑定实际 session/host/CDP target。以下 `SKILL_DIR` 是本 skill 的绝对目录；文件与脚本位于执行命令的机器。先检查控制端 Python、uv 和 Node 的实际路径与版本。输出使用新文件/新目录，避免覆盖原始证据。

## 1. 环境采集与诊断

```bash
node SKILL_DIR/scripts/capture_environment.mjs --endpoint CDP_URL --target TARGET_ID --output ./browser-env.json

# 任务需要保存当前页面的 Cookie/storage 时显式开启
node SKILL_DIR/scripts/capture_environment.mjs --endpoint CDP_URL --target TARGET_ID --include-state true --output ./browser-state.json

# 生成同一份可供 iv8 执行的探针，不连接浏览器
node SKILL_DIR/scripts/capture_environment.mjs --write-probe ./env-probe.js
uv run --no-project --python 3.13 --default-index https://pypi.org/simple --script IV8_SKILL_DIR/scripts/run_iv8.py --script ./env-probe.js --output ./iv8-env.json
python3 SKILL_DIR/scripts/diagnose_environment.py ./browser-env.json ./iv8-env.json --output ./env-diff.json
```

`IV8_SKILL_DIR` 指相邻 iv8 skill 的绝对目录。诊断器接受原始 probe 或 run_iv8 的结果 JSON；结果为 match/0、diverge/1、unproven/2。差异按 navigator、DOM/window、指纹、时间、原型/描述符等分组，给出下一步检查方向。它不会自动安装补丁，也不会把“指纹不同”自动判成风控拒绝原因。

采集内容是选定的 navigator/screen/window 值、插件与 MIME 关系、时区、Canvas/WebGL 结果及若干属性描述符。2D 与 WebGL 使用独立 canvas；采集会运行有限的绘制探针但不安装永久 hook。错误单独记录，采集失败不降格成正常空值。检查页面 URL 和 loaderId，导航期间的样本会被拒绝。采样不是浏览器全部状态的原子快照。

`--include-state true` 保存当前 origin 的 localStorage/sessionStorage、JS 可见 Cookie，以及 CDP 返回的适用于当前页面 URL 的 Cookie 列表，保留 domain/path/HttpOnly/partition 等字段。它不是所有 origin/路径的完整 cookie jar。状态文件可能含业务凭据，按案例保存；普通诊断不比较这些秘密字段。

## 2. 分阶段 AST 反混淆

AST 工具在控制端使用 Node/Babel；目标脚本的独立行为回放仍优先 iv8。第一次使用时准备固定 lockfile 中的依赖，不运行 npm 生命周期脚本：

```bash
npm ci --prefix SKILL_DIR/scripts/ast --ignore-scripts --no-audit --no-fund
node SKILL_DIR/scripts/ast/pipeline.cjs --input ./original.js --out ./ast-run
```

默认流水线：format → inline → fold → branches → fold。每一步独立子进程，默认 20 秒超时，保存输入、输出、SHA-256、变化数量和耗时。`report.json` 含前后症状统计、失败步骤和 lastGoodFile；final.js 始终来自最后成功步骤。流水线失败/超时返回非零，不能只看 final.js 是否存在。

可用 `--passes format,fold,branches` 选择步骤，`--timeout-ms 30000` 调整每步上限。输入上限 8 MiB，大文件先提取相关切片。

- inline 仅处理已初始化、绑定稳定、同一词法块/函数中的 const 字面量引用，保留声明；不折叠闭包或跨作用域依赖。
- fold 仅计算显式基础字面量上的受限运算；不调用目标解码函数、不执行 eval、不预计算未知函数调用。
- branches 只消除确定条件，遇到会影响 var/function 提升的分支保持原样。
- 含 direct eval 或 with 时跳过语义转换。自校验/toString、未覆盖语法和复杂作用域仍需人工检查。

模式提示是启发式线索，非厂商/算法识别证明。当前没有自动字符串解码器、通用控制流拍平或任意 JSVMP 去虚拟化；对应样本仍按 jsvmp-ast.md 定位后做专项恢复。`status:ok` 只证明各步处理完成；逐样本在 iv8/浏览器对照检查点后，才能记录行为验证通过。

## 3. 请求字段来源与依赖记录

从当前案例过滤后的 HAR 生成结构化记录：

```bash
python3 SKILL_DIR/scripts/request_ledger.py create --har ./run.har --output ./ledger.json
python3 SKILL_DIR/scripts/request_ledger.py render --ledger ./ledger.json --output ./request-chain.md
```

默认保存字段值的类型与 SHA-256，`--include-values` 才将原值写入 ledger。请求 URL 仍保留完整 query，记录文件也应按证据处理。headers/query/cookies 的重复项用 occurrence 区分；Cookie 保留 HAR 提供的作用域元数据。JSON/form 字段与 body 原文分别记录。

上游响应与下游请求中相同的较长字符串只产生 candidateLinks。HAR 列表顺序、值相同都不能证明实际消费，更不能自动判为 fixed/dynamic 或一次性。用 CDP writer、调用栈、响应→请求的实际消费等证据补充注释：

```json
{
  "fields": [
    {"id": "复制 ledger 中的真实字段 ID", "tags": ["dynamic", "session-bound"], "evidence": "两轮独立采样的字段对照及来源位置"}
  ],
  "links": [
    {"from": "来源字段 ID", "to": "目标字段 ID", "status": "confirmed", "evidence": "run-1 / app.js:42 的 writer 参数与响应 token 对照"}
  ]
}
```

```bash
python3 SKILL_DIR/scripts/request_ledger.py annotate --ledger ./ledger.json --annotations ./annotations.json --output ./ledger-verified.json
python3 SKILL_DIR/scripts/request_ledger.py render --ledger ./ledger-verified.json --output ./request-chain-verified.md
```

链接状态支持 confirmed/rejected/unproven，必须附证据说明。工具校验 ID 和格式，不能替代对证据内容的判断。字段标签支持 known/unknown、fixed/dynamic、plaintext/encrypted、local-computation/response-derived/environment-derived、session-bound/risk-related/time-related、one-time/reusable、HttpOnly。

## 4. 构建与执行 iv8 回放包

先确定 HAR 中代表本次导航的主文档 entry 索引（从 0 开始）。使用原响应 HTML，不拿执行后的 outerHTML 代替原始页面。

```bash
python3 SKILL_DIR/scripts/replay_case.py pack --har ./run.har --entry 0 --environment ./browser-env.json --output ./replay-case

# 如有同轮状态样本，明确采样相对于这次 page.load 的位置
python3 SKILL_DIR/scripts/replay_case.py pack --har ./run.har --entry 0 --environment ./browser-env.json --state ./before-state.json --state-phase before-load --output ./replay-with-state

python3 SKILL_DIR/scripts/replay_case.py verify ./replay-case
python3 SKILL_DIR/scripts/replay_case.py run ./replay-case --uv /opt/homebrew/bin/uv --result 'window.result' --advance-ms 100 --drain --output ./replay-result.json --environment-output ./replayed-env.json
```

回放包保存 capture.har、snapshot、映射后的 environment、可选状态、响应字节、覆盖范围报告及每文件 SHA-256。执行前验证所有声明文件，拒绝路径越界和内容篡改。运行通过既有 run_iv8 helper 创建独立 Context 并限制执行时间；环境报告可继续交给 diagnose_environment 比较。

回放顺序：映射环境 → 可选 before-load 状态 → page.load → 可选 after-load 状态 → 显式事件循环推进 → 结果及可选环境探针。不要把加载后采集的状态标成 before-load；两者可导致不同初始化路径。状态 origin 必须匹配。

同 URL 的多个不同响应默认报歧义；用 `--select selection.json` 明确选取 `{"完整资源URL": HAR索引}`。相同 URL 的多个方法/body/时序不能被这个选择机制恢复成完整协议：POST 等响应会明确排除，按阶段分别打包。主导航 URL 的其他轮次也不自动合并。

文本资源才加入 URL→响应 bundle；WASM/图片等二进制可保留证据，但不会假装已获得 iv8 二进制加载能力。缺失正文、其他 pageref、非 GET 等资源写入 report.excluded，结合运行的 netlog 检查是否影响目标。headers 保留重复项；普通 HAR text 已经解码，保存的 UTF-8 字节不是原始 wire bytes。

Cookie 仅恢复 JS 可见部分，保留 domain/path/Secure/SameSite/expiry；HttpOnly 和 partitioned Cookie 作为证据保留，不通过 JS setter 模拟完整 HTTP cookie jar。环境映射只覆盖已知支持的基本字段，Canvas/WebGL/native 描述符不会因打包而等价。执行成功与检查点吻合、真实服务端接受分别报告。
