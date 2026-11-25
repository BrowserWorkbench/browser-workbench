# WASM、Worker 与模块边界

执行工具与配置见 [跨上下文与 WASM 工具](contexts-and-wasm-tools.md)：递归 target 采集、WASM 原始字节/元数据、浏览器原生反汇编及指定调用前后内存快照。

## WebAssembly

先建立 JS wrapper → 加载 URL/内联字节 → compile/instantiate → imports/exports → 实际调用的证据链。保存原始 `.wasm` 字节与 SHA-256、响应/缓存来源及采样轮次。`instantiateStreaming` 与 ArrayBuffer 路径都可能存在，不要只 hook 一个入口。

从 imports/exports 名称、函数签名与调用参数开始，记录时间、随机、内存分配、字符串编码等 JS import 的实际行为。将 Wasm 当可调用黑盒先验证输入/输出；只有定位所需逻辑时再用已安装的 WABT `wasm2wat`/`wasm-objdump` 或其他分析器。先检查工具版本和可用性，此 skill 未捆绑反编译器或承诺自动恢复高级源码。

对内存接口记录 memory index、pointer、length、offset、字节序和编码；返回数字可能是指针/句柄而非计算值。调用前后只截取已知有效范围，识别 allocator、表间接调用与跨边界状态。`memory.grow` 后重新获取 buffer/view，旧视图可能失效；SharedArrayBuffer/多线程下的快照还需说明同步边界。

自带 `cdp_probe source` 只导出 JS；WASM 字节使用 `wasm_tools capture` 或 `collect_contexts` 的 `wasm:true`，再与捕获的响应/加载脚本核对来源，不能把空 scriptSource 当成功拿到模块。带哈希的原始模块和 JS wrapper 应配套保存。

## Worker / Service Worker

主页面的 hook 不自动覆盖 Dedicated/Shared/Service Worker。先枚举目标和执行上下文，按父子关系绑定；blob/string Worker 在 URL revoke 前保留创建时脚本或从其调试 target 提取。需要首次执行前观察时使用经过确认的 Target auto-attach，并管理暂停/恢复，不让其他页面一直停在 debugger。

记录 main → worker → main 的 postMessage 消息类型、序号、payload 与相关状态。structured clone、transfer list、ArrayBuffer 转移后的失效语义不能用 JSON 字符串简单代替；二进制用副本/hex/base64 记录，避免取证本身转移业务 buffer。

Service Worker、CacheStorage 或浏览器缓存能让请求不经过 mitmproxy；结合 Network 的缓存/worker 标记与对应 target 证明来源。页面有结果而 mitm 无请求时先查这里，不立即判断抓包失效。

## Webpack / 分块模块

已有 [Webpack 提取与回归工具](cookie-webpack-tools.md)：从指定 CDP script 保存源码、静态分析模块/chunk、按明确初始化生成最小兼容包；不支持的闭包和 runtime helper 保留为阻塞项。

保存 runtime、目标 chunk URL/hash、模块 ID 与加载顺序。查明 loader/模块缓存、lazy chunk 和动态 import 如何提供目标依赖；同一个模块 ID 在其他部署版本可能指向不同代码。提取时保留闭包和初始化副作用，只拼接包含目标函数的文本常会丢状态。

跨 VM、WASM、Worker 或模块边界统一保存可对照的输入/输出检查点，恢复哪一层就验证哪一层；不要用外层 wrapper 成功调用推断内部算法已经理解。
