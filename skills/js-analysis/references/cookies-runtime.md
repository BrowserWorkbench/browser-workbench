# 动态 Cookie、初始化与补环境

[配套工具](automation-tools.md) 可采集当前容器页面的环境和状态、归类环境差异，并按明确的 before-load/after-load 顺序生成 iv8 回放包。保持下面的来源与消费验证要求。

专用采集、分阶段校验、哈希证据包与 iv8 suite 生成见 [Cookie 与 Webpack 工具](cookie-webpack-tools.md)。

## Cookie 的生成与消费

先分类来源：服务端 `Set-Cookie`；JS `document.cookie` 写入；storage/内存状态派生；挑战/指纹结果；认证会话。HttpOnly 无法从 `document.cookie` 读取是正常隔离，不是要补的缺失属性。使用抓包和浏览器 cookie 接口观察它的设置与发送。

记录 name、domain、path、expiry/Max-Age、Secure、HttpOnly、SameSite，以及可观察的 partition key。相同 name 在不同作用域可并存，不能扁平化成一个 dict。跟踪初始响应 → 页面/脚本执行 → 写入 → 实际下个请求的 Cookie header → 服务响应，并检查更新、删除、过期和重定向。

JS writer 可在已知路径设断点，或只在需要时包装 setter 捕获值和调用栈；保持 getter/setter 接收者与异常语义，保存原描述符并撤销。包装会改变可观察函数身份，先采未经改动的样本。刷新后早期 writer 要在导航前注入；事后 hook 没捕获不证明没有生成。

## 两跳与动态挑战

保存同一轮首跳 HTML、响应头、内联脚本、外联脚本、元数据和 Cookie，给每个资源哈希。恢复挑战计算后证明第二跳实际消费了新值并获得预期业务数据，不能只停在 `document.cookie` 出现字符串。

瑞数类结构仅在样本匹配时使用对应锚点：如 `$_ts.nsd/cd`、`r2mKa`、`meta[r=m]`、`$_ts.l__` 及 cp/动态任务偏移。先识别当前版本的数据流，再沿参数/常量池 → appcode → writer 追踪；名称相似不代表可复用其他样本的偏移、key 或解码公式。采样轮次、浏览器环境、cookie jar 与脚本配套，不能混搭。

## 先查初始化，再补 API

脚本加载无异常却不产生签名，先检查 SDK init/setup 的配置、URL 过滤、业务 ID、版本开关、ready 标志、全局状态，以及请求是否按真实 `open` → headers → `send` 顺序触发。静默分支不是 `ReferenceError`，缺失属性日志发现不了它。

按首次差异区分：缺对象；有对象但属性/原型/品牌检查不同；缺状态；事件循环未推进；anti-debug 改变路径；时钟/随机/资源不一致。每次补最小依赖，记录它改变了哪个检查点。浏览器和 iv8 使用同一输入与样本，不把 iv8 默认 Windows/Chrome 环境当当前容器环境。

对照属性描述符、继承、enumeration、异常与栈、函数 `toString`、跨 realm 行为、DOM/事件时序；必要时再检查 UA/Client Hints、字体、Canvas/WebGL 等任务相关探针。`typeof x` 一样不证明语义一致。`document.all`/HTMLDDA、原生 brand、真实布局与跨 realm 等差距需最小复现证明，不通过堆叠空函数掩盖。

iv8 使用其内置浏览器环境，按实际支持的 environment/config 路径覆盖；HTML 用 page.load，资源按采样 URL 注入，显式推进 timers/microtasks，再读取完成状态。需要首次页面脚本之前安装探针时写 Python driver，在 page.load 前 eval，不能误用 helper 的后置 `--script`。

上游 js-env-patcher 的监控与模块依赖思路可用于自写诊断：监控/基础对象 → 所需 DOM/事件 → network 接口 → 目标 SDK → 正确初始化 → 触发。其诊断 runner 存在占位定时器，XHR 模块能返回模拟 200；这些只用于分析局部代码，不作为真实网络后端或复现成功标准。不要混装整套 ProxyEnv 与 iv8 原生对象，更不能将 Node vm 当成强隔离执行边界。
