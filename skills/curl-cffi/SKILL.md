---
name: curl-cffi
description: 使用 curl_cffi 社区版复现 HTTP 请求、选择浏览器 TLS 指纹、对照 JA3/JA4 与 HTTP/2/HTTP/3 行为，诊断浏览器成功但 HTTP 客户端失败的差异。适用于传输层指纹与接口请求复现；真实页面操作、DOM/Canvas/WebGL 指纹或 JavaScript 执行沿用浏览器和 JS 技能。
---

# curl_cffi 社区版 HTTP 指纹

使用本插件的 `../../scripts/browserctl`，解析成绝对路径。新镜像包含 `curl_cffi[cli]`；它是独立 HTTP 客户端，不是浏览器，也不是 JsRpc。普通浏览、抓包和 JS 分析不需要为了它切换已有链路。

发起请求前查阅并执行[任务历史流程](../browser-setup/references/task-history.md)。

## 选择位置与路径

- 已有工作台 session 时，使用 `browserctl http profiles SESSION` 查看实际安装版本、内置档案、别名映射及 HTTP/3 档案能力。命令沿 session 原来绑定的本机或 SSH 目标执行；不会打开浏览器或启动 JsRpc。
- 只需要 HTTP 请求且没有 session 时，不必创建浏览器。可在用户选定机器的独立 Python 环境运行 `python -m browser_workbench.http_probe`；依赖与命令见 [请求与运行位置](references/requests.md)。旧镜像缺少模块时明确报告，使用新的本地构建，不假设 Docker Hub 有可拉取镜像。
- 请求配置和结果放在用户项目的 `sessions/` 或明确指定的私有案例目录，不能写进插件的 `src/`、`runtime/`、`skills/`。原始 Cookie、认证头和响应可能敏感，不附到仓库或公共报告。

## 请求与对照

1. 确定要复现的请求、执行机器和路径。默认使用 `route: direct` 测试客户端本身的指纹；需要在 mitmweb 查看内容时显式使用 `route: capture`。经过 mitmproxy 解密转发后，目标看到的 TLS／HTTP/2 行为属于代理，不能据此验证 curl_cffi 的指纹。用户自有代理使用 `route: proxy`；先区分 CONNECT/SOCKS 隧道与 TLS 拦截。
2. 先选实际内置档案，保持 TLS、HTTP 头、User-Agent、Client Hints 与目标浏览器平台一致。`chrome` 等别名对应当前库内置的版本，不等于用户浏览器或网上最新版本；记录解析后的档案。具体版本、JA3N、JA4 和自定义字段读 [指纹对照](references/fingerprints.md)。
3. 将 JSON 请求配置保存为私有文件，执行 `browserctl http request SESSION --spec FILE`。控制端文件经 stdin 送到选定容器，凭据不放进命令参数；CA 路径属于执行端。默认单次请求、不自动重试、不跟随重定向、证书校验开启，不修改全局代理或浏览器设置。
4. 从返回的 `output_dir` 按任务需要读取 `response.json` 和 `body.bin`。这些路径位于 Docker 执行端；SSH 结果不是控制端文件。检查 `http_success`、实际 HTTP 版本、正文是否截断与失败类型；收到响应不代表业务成功，档案被设置也不代表远端指纹已经验证。
5. 指纹对照使用自有测试端点、握手抓取或用户选择的检测服务，记录观测数据及请求路径；不要把业务 Cookie、Authorization 或真实正文发送给第三方指纹检测站。Chrome 扩展顺序会变化，优先比较原始字段、GREASE 排除后的结构和 JA3N，再看 JA4 与 HTTP/2 设置。

需要执行页面 JS、初始化登录或读取当前浏览器状态时使用相邻 [browser-capture](../browser-capture/SKILL.md) 和 [js-analysis](../js-analysis/SKILL.md)；提取出的独立 JS 按 [iv8](../iv8/SKILL.md) 执行。只有用户要求导出页面函数时才进入 [jsrpc](../jsrpc/SKILL.md)。

本集成使用内置社区档案及用户明确给出的 JA3／Akamai／extra_fp／Perk 参数，不自动读取商业档案缓存、配置 API Key 或运行指纹更新。遇到 403、验证码或差异时检查证据，不将其自动扩展为轮换身份、批量重放或无限重试。
