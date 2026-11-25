# 数据与隐私

Browser Workbench 在用户选择的本机或 SSH 服务器运行，不要求注册账号，也没有项目自建的遥测收集服务。维护者 KingFalse；隐私问题联系 [browserworkbench@gmail.com](mailto:browserworkbench@gmail.com)。

## 数据位置与保留

| 数据 | 保存位置 |
| --- | --- |
| 目标配置、会话索引 | 控制端 `~/.BrowserWorkbench`，可用 `--home` 更改 |
| 环境工作目录、Workbench 任务摘要、排查经验 | 控制端 `~/.BrowserWorkbench/history.sqlite3`，沿用 `--home` 或 `BROWSER_WORKBENCH_HOME` |
| 浏览器 profile、代理 CA、凭据、抓包、录像 | Docker 运行主机的项目 `sessions/<ID>/`，挂载为 `/data` |
| CloakBrowser 二进制共享缓存 | 运行主机 `~/.BrowserWorkbench/runtimes/cloakbrowser/`，不存放项目登录状态或抓包，不随镜像上传 |
| HAR、mitm、视频、镜像归档 | 用户指定的导出路径 |

SSH 使用用户已有的配置和主机信任记录，不把私钥复制进镜像。停止、重建会话或卸载插件不会删除持久数据；删除会话数据需清理对应会话目录，共享缓存和导出文件另行清理。

任务历史由 Workbench 技能流程自动维护，可能包含本机目录、目标别名、环境 ID、简短的任务结果和产物路径。流程仅保存脱敏摘要，凭据、抓包内容和完整对话留在原有位置。历史库只写在控制端，即使任务使用 SSH；它不随镜像、构建上下文或 SSH 会话传送。

JsRpc 默认关闭，仅按需启用。函数源码、页面绑定和调用结果保存在会话 `rpc/`；管理凭据位于 `rpc/access.json`，调用凭据按 client/action 限定。凭据不注入网页或写入生成的 Python 调用器；环境恢复不会自动重建页面连接。

## 数据传输与分享

本机模式操作本机 Docker；SSH 模式通过指定连接传送命令、构建上下文和请求的文件。构建与安装会连接镜像仓库、包源及上游下载站；CloakBrowser 从官方渠道下载，镜像源选择会改变下载接收方。浏览器访问用户任务指定的网站。

抓包可能包含 Cookie、认证信息和请求／响应正文，导出的 HAR／mitm **不会自动脱敏**。录像需显式启动且默认无音频，可能记录登录信息；使用 `record stop` 结束录像、`session stop` 停止会话。运行目标、抓包和导出范围、录像及保存位置由用户选择。

在 ChatGPT／Codex 中，命令结果和请求分析的内容可能进入对话，受对应平台设置约束。环境卡的一键链接含会话凭据；只输出任务所需内容。导出文件不会由项目自动上传给维护者。公开反馈仅使用合成数据，不附真实抓包、profile、CA 私钥、访问链接或 SSH 配置；私密反馈见 [SECURITY](SECURITY.md)。
