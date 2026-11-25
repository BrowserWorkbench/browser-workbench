# 来源、固定版本与取舍

2026-09-10 克隆并对照文档和实现。此目录是为 Browser Workbench 编写的流程综合与原创小工具，不依赖克隆目录运行，不打包上游的整个技能集、案例库、native addon 或环境引擎。

| 项目与固定提交 | 阅读重点 | 本 skill 的采用方式 |
| --- | --- | --- |
| [xbsReverseSkill @ 5688300](https://github.com/lwjjike/xbsReverseSkill/tree/5688300f0f94ceda20fdf7f7ba2dde6899ec6064) | web-reverse-algorithm/SKILL.md、01-decision-tree、02-algorithm-families；web-js-env-patcher 的 cookie-generation-analysis、high-intensity-env-diff、native-capability-gap、tls-request-validation；ast-deobfuscation 的 safe-rewrite-rules、control-flow-and-opcode-patterns 及 inline-literals.js、if-chain-to-switch.js | writer 倒查、字节/中间状态证据、Cookie 消费链、环境语义差分、保守 AST 与分层协议判断 |
| [js-env-patcher @ 7b92af9](https://github.com/zhizhuodemao/js-env-patcher/tree/7b92af9a480f5af0875a2e27134a3082e53f0be9) | SKILL.md、references/loading-order.md、scripts/diagnose.js、env/core/ProxyEnv.js、env/webapi/xhr.js | SDK 初始化优先、依赖有序补环境、监控与模拟语义分开；不复制 Node 全局环境到 iv8 |
| [reverse-skill @ a3e116e](https://github.com/715494637/reverse-skill/tree/a3e116e3c0c57075a096db696240fed20b73cfa6) | zh/jsr-reverse/SKILL.md；crypto-entry-locating、jsvmp-and-ast、wasm-worker-webpack、protocol-and-long-connection、runtime-diagnosis、rs-collection-and-two-hop-routing、rs-recovery-anchors | 证据→定位→恢复→验证；JSVMP 分级恢复、跨线程/WASM、长连接状态机、同轮两跳挑战证据 |

上述简称的完整路径位于对应项目的技能 references 目录。实际阅读集中在与本任务相关的文档和代码，不声称审计了每个站点案例、原生二进制或所有历史项目。

实现检查影响了以下取舍：

- js-env-patcher 的诊断 runner 含占位定时器；XHR send 能产出模拟 200 和模拟正文。新流程要求显式完成状态及真实消费证据，不将它们视为成功请求。
- AST if-chain 转换中，仅比较判别表达式文本可能遗漏重复求值的副作用。本 skill 要求额外证明纯净性和值稳定，并逐步进行等价检查。
- xbs 部分原生组件按平台发布，不能直接复用 macOS 原生模块到 Linux 容器；不引入未验证的 ABI 或私有必选依赖。
- 上游对单一运行时、其他 skill 的启停、完整 VM 恢复范围的偏好不作为全局约束。用户要求独立 JS 优先 iv8，真实浏览器仍是当前 Workbench session。
- 当前 mitmproxy 终止 TLS，QUIC/HTTP3 默认关闭，因此增加代理两端与真实 wire 证据限制，避免照搬直接浏览器网络假设。

许可检查：xbsReverseSkill 根目录有 MIT LICENSE；此次克隆的另外两项根目录未找到 LICENSE，内部第三方目录可能有各自许可。这里采用方法概念并重新编写文本和工具，保留来源，不复制这些项目的引擎、案例代码或二进制；后续若引入具体上游代码，先检查该文件对应许可及归属。

自带能力边界：会话绑定检查、现有 CDP 目标查询/有限表达式执行/JS 源码导出、显式有界轨迹记录、JSON 检查点比较。完整去虚拟化、WASM 反编译、TLS impersonation 与目标算法仍由具体分析和可用工具完成；这些不是额外宣称已经实现的自动化引擎。

后续工具化补充参考了 xbs web-reverse-env 的 collect-browser-env/observe-runtime/analyze-gap-log、AST run-pipeline/collect-residue-metrics、算法 new_case_scaffold，js-env-patcher 的 env-modules，以及 reverse-skill 的 request-chain-recording/equivalence-and-validation。新增采集器、诊断器、AST passes、字段记录和回放包均重新实现：分别修正 Canvas/WebGL 共用 context、Cookie 丢失作用域、流水线失败仍可能退出 0、相同 URL 响应歧义等具体问题。AST 只纳入已限定边界并有测试的基础转换，Babel 通过 package-lock 单独安装，不直接打包上游站点适配脚本。

动态 Hook 与诊断继续参考 reverse-skill 的 hook-and-boundary-patterns、anti-debug-and-risk-branches：采用 writer 边界优先、调试阻碍与真实风险分支分开、证据支持的最小干预。新增 CDP 采集/撤销、成对诊断和 AST 候选扫描为原创实现，不打包上游 Hook 代码或自动绕过逻辑。

定点追踪与批量回归延续上述 JSVMP 状态边界、未知指令保留和多输入验证方法；新增 hash 定位 CDP 日志点、状态配对器和 batch runner 均为原创实现。handler 解释保留人工证据来源，不生成未经验证的通用解释器。
