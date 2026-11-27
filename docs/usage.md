# 使用手册

通过 `browserctl` 管理本机或 SSH 服务器上的浏览器环境，Caddy 将 noVNC、mitmweb 和 CDP 合并到一个入口。插件包含所需控制代码和构建文件。

## 使用

在用户电脑或具备连接权限的执行主机上运行 `browserctl`。先按[安装指南](installation.md#先选择执行位置)准备控制端和 Docker 目标。目标缺少兼容镜像时，先按[镜像准备步骤](installation.md#准备镜像)获取镜像。

```bash
# 在插件目录执行，或使用 scripts/browserctl 的绝对路径
./scripts/browserctl target add laptop --transport local
./scripts/browserctl target add cn-server --transport ssh --ssh-alias my-server --mirror cn-ustc
./scripts/browserctl target use laptop
./scripts/browserctl --target laptop doctor

# 目标上的兼容镜像就绪后创建环境
./scripts/browserctl --target laptop session start

# 用 start 返回的真实 SESSION 值替换以下 SESSION
./scripts/browserctl browser open SESSION https://example.com --browser chromium
./scripts/browserctl session ui SESSION
./scripts/browserctl flows SESSION ls '~d example.com' --json
./scripts/browserctl flows SESSION wait '~d example.com' --timeout 60
./scripts/browserctl export SESSION ./example.har --filter '~d example.com' --format har
./scripts/browserctl session stop SESSION
./scripts/browserctl session resume SESSION
```

`local` 指执行 browserctl 的机器。在远端 Codex 任务执行 local 时，运行位置是那台服务器，不是用户电脑。`doctor` 返回实际主机和 Docker daemon ID。非默认本地 Docker socket context 可通过 `target add --docker-context desktop-linux` 等指定；继承的 DOCKER_HOST 不会改变已选择的目标。

`session start`、`resume`、`recreate` 的 `ui` 字段及 `session ui` 会直接给出一键访问链接：noVNC 使用 `/novnc/vnc.html?autoconnect=1&resize=scale&path=%2Fnovnc%2Fwebsockify#password=...` 自动连接并缩放桌面；mitmweb 使用 `/mitmweb/?token=...` 自动认证。插件会以可点击的 Markdown 链接呈现，无需另填密码。端口和凭据取自当前会话，示例端口不能固定套用。需要单独查看密码时仍可运行 `session credentials SESSION`。

统一首页 `/` 展示三个入口卡片：noVNC、mitmweb、CDP。`ui.home` 和信息卡的「打开工作台」提供导航链接，带入每个会话的访问凭据；点击桌面或抓包会在新标签页打开。CDP 支持复制 HTTP 地址、查看 discovery 和自动刷新就绪状态。地址取浏览器当前 origin，因此本机映射或 SSH 改端口都无需另配导航。页面适配电脑与手机，无外部 CDN 依赖。

导航凭据只通过 URL fragment 传入页面，再填入工具链接，不写入静态文件、localStorage 或 sessionStorage。首页本身不要求登录；直接打开裸地址也能导航，但桌面、抓包仍要求各自的凭据。请从信息卡进入以使用一键认证。`mitmctl` 从宿主机直连网关时，使用 `--url http://127.0.0.1:PORT/mitmweb`；容器内 `flows` 工作流不变。

创建、恢复和重建后，插件会展示环境信息卡，列出访问入口、状态和数据路径。CLI 默认输出 JSON，使用 `--format markdown` 可直接查看卡片。

```bash
./scripts/browserctl --target laptop session start --format markdown
./scripts/browserctl session info SESSION --format markdown
./scripts/browserctl session resume SESSION --format markdown
./scripts/browserctl session recreate SESSION --format markdown
```

`session info` 显示远程桌面、抓包服务、浏览器及 CDP 的状态。浏览器启动后 CDP 才可用。停止的环境会隐藏访问链接，连接失败时显示状态未确认。[环境信息卡](../skills/browser-capture/references/environment-card.md)

卡片中的 `local` 明确指运行 browserctl 的主机；SSH 链接默认标注建立用户电脑上的隧道后可用，不能仅凭生成链接就认定隧道已连接。控制端环境记录保存选定的本机隧道端口，供后续 `info`／`ui` 生成一致链接；卡片与认证链接本身不写入记录。新建中途失败时，如已分配环境 ID，会返回带身份信息和错误原因的卡片，进程仍以非零状态退出。

新建容器按运行主机的本地时间和入口端口命名，例如 `workbench_260910_1704_32772`。容器的 hostname 为 `workbench-32772`，连接后的 noVNC 标签页显示 `32772 - noVNC`，mitmweb 首页和登录页都显示 `32772 - mitmweb`。SSH 模式取服务器上的映射端口，浏览器侧的隧道端口可以不同。

入口端口会避开占用，SSH 目标优先使用两端都空闲的同号端口。恢复会话沿用原名称和端口，端口被占用时会报错。重建会话后，以新信息卡返回的访问地址为准。[端口与网关说明](../skills/browser-capture/references/network-debugging.md)

用 `browser open SESSION URL --browser chromium` 或 `--browser cloakbrowser` 打开页面。每个会话可打开一个浏览器。`launch_requested` 表示已发起启动，随后可用 `session info` 查看状态，启动失败时查看容器内 `/data/browser.log`。用 `browser close SESSION` 或桌面窗口关闭浏览器。[CloakBrowser 安装与预下载](storage.md#cloakbrowser-安装)

浏览器抓包支持 HTTP/2。QUIC／HTTP/3 在该路径下关闭。

CloakBrowser 按运行 Docker 的宿主机选择默认指纹，SSH 模式按远端主机选择。两套配置的语言均为 `zh-CN`，时区均为 `Asia/Shanghai`。

| Docker 宿主机 | 浏览器平台 | 种子 | 屏幕 | 设备内存 |
| --- | --- | --- | --- | --- |
| macOS | macOS，预设名 `mba-m3-13` | 54321 | 1470×956，任务栏 25 像素 | 16 GB |
| 其他系统 | Windows | 42617 | 1920×1080 | 8 GB |

Mac 预设将平台版本设为 `27.2.1`，关闭指纹噪声，存储配额余量设为 10240 MB。字体挂载可独立配置。使用这个默认选择需要更新控制端和镜像，再创建或重建会话。[宿主机字体](storage.md#macos-宿主机字体)

noVNC、mitmweb 和 CDP 共用一个入口。连接 MCP 时，直接使用 `session ui SESSION` 返回的 `cdp` 地址。SSH 模式在建立隧道后使用实际报告的本机地址。[单端口路由与 CDP 调试](../skills/browser-capture/references/network-debugging.md)

## 服务器模式和镜像传输

SSH 使用标准配置和已信任主机密钥；首次连接/授权应先通过普通 `ssh my-server` 完成。可用 `--ssh-config PATH` 指定单独配置文件。若非交互 SSH 的 PATH 中没有 Docker，在添加目标时用 `--docker-bin /实际路径/docker` 指定目标机可执行文件。SSH 配置及私钥位于控制端，不放进镜像。

指定远程项目时，可用 `session start --remote-project PATH`，或在 `target add` 时保存 `--project-dir PATH`。[SSH 会话数据位置](storage.md#ssh)

优先复用服务器上的兼容镜像，缺失时可在服务器拉取、手动构建，或从另一台主机传入。示例中的 `cn-server` 目标使用 `cn-ustc` 镜像源配置。[镜像准备步骤](installation.md#准备镜像) · [apt 和 uv 镜像源](../skills/browser-images/references/china-mirrors.md)

```bash
# 在服务器并行尝试两个发布源
./scripts/browserctl --target cn-server image pull

# 或手动在服务器构建
./scripts/browserctl --target cn-server image build

# 或在其他主机为服务器架构构建并传输
./scripts/browserctl --target laptop image build --platform linux/amd64
./scripts/browserctl --target laptop image transfer IMAGE --to cn-server --archive ./image.tar

# 单独导入、失败后重试：同时保留 image.tar 和 image.tar.json
./scripts/browserctl --target cn-server image load ./image.tar

# 服务器镜像就绪后创建环境
./scripts/browserctl --target cn-server session start

# 在用户电脑的终端运行并保持打开
./scripts/browserctl session tunnel SESSION
```

每个 session 都绑定创建时的目标快照；修改默认目标不迁移旧会话。SSH 隧道只有一个 `-L`，三项服务共用一个本地端口。`session tunnel SESSION` 默认优先使用与服务器相同的端口，容器内部仍为 `7070`；`--port PORT` 可显式覆盖本机端口。建立隧道时再次检查本机端口，若后来被占用则另选空闲端口，保留服务器映射并输出更新后的全部 URL。选定的本机端口保存在当前控制端的环境记录中，后续 `session info`／`ui` 使用同一选择，但记录不代表隧道已连接。若创建时的控制端不是用户电脑，创建过程只能检查控制端；在用户电脑建立隧道时仍需检查该电脑的端口。使用 `session ui` 返回的 SSH 命令时，配置文件路径和 SSH alias 也必须在该电脑可用。

镜像导出保留标签、架构、image ID 和 SHA-256；导入前校验，导入后再次核对 image ID。运行数据不在镜像归档里。传输失败保留归档，重试 load 会从头发送，尚不支持字节级续传。跨架构 build 需要构建机已配置相应能力。

`IMAGE` 使用构建结果中的镜像标签。

## 抓包

`flows SESSION --help` 列出请求／响应、搜索、等待、离线读取和 addon 等命令。需要在宿主机独立运行 `mitmctl` 时，安装 `capture` extra，使用 `--url` 指定网关并通过 `MITMPROXY_WEB_PASSWORD` 提供认证。[独立 CLI 安装](installation.md#独立-cli)

每个会话的 mitmproxy CA 保存在容器的 `/data/ca/`。启动时，工作台将 Debian 系统信任库和该会话的 CA 合并为 `/data/ca/ca-bundle.crt`，把会话 CA 导入浏览器信任库。以 root 运行时也会将它导入容器的系统信任库。重建同一会话会沿用原有 CA。

查询和等待都能匹配界面筛选隐藏的流量。要改变界面筛选，使用 `flows SESSION filter`。

`export` 支持 mitm/HAR，在容器生成稳定快照，再下载并验证 SHA-256。输出路径属于控制端。HAR 校验并保存成功后会清理本次临时快照，原始抓包和最终 HAR 保留。`upload SESSION FILE --kind addons|overrides` 上传文件后返回容器内路径，不自动加载。修改 `scripts` 选项时保留 `/opt/workbench/capture_api.py`。

## 桌面录像

镜像内置 FFmpeg / ffprobe。仅在用户需要录像时开始，默认 **5 FPS、H.264、yuv420p、MP4 +faststart**，录制容器内整个桌面（包含鼠标，不含音频），适用于 Chromium、CloakBrowser 和 noVNC 手动操作。

```bash
./scripts/browserctl record start SESSION
./scripts/browserctl record status SESSION
./scripts/browserctl record stop SESSION
./scripts/browserctl record list SESSION
# RECORDING_ID 取 start/list 返回的 id
./scripts/browserctl record export SESSION RECORDING_ID ./desktop.mp4
# 可选：10 FPS，录制 30 秒后自动停止
./scripts/browserctl record start SESSION --fps 10 --duration 30
```

每会话同时只允许一段录像。`start` 返回 `starting` 或 `recording`，后续用 `status` 检查；`stop` 等待封装结束，只有 `completed` 才可导出。视频保存于 `/data/recordings`，环境信息卡会显示该持久化目录。导出通过本机或 SSH 传输并校验 SHA-256，目标路径属于执行 browserctl 的主机，不覆盖已有文件。已停止的容器需先恢复再导出。

正常 `session stop` 或 `recreate` 会先结束录像。若强行终止或容器崩溃，可检查保留的 `.partial.mp4` 和日志。恢复环境后可重新开始录像。

## 持久化与恢复

从环境信息卡查看浏览器配置、抓包和录像的保存位置。可用 `--project` 选择控制端项目，SSH 模式另可指定远程项目。[存储与运行时安装](storage.md)

`session stop` 不删除容器和数据；`resume` 等待健康恢复。明确需要替换容器时使用 `session recreate SESSION`：核对主机 ID 和容器标签，停止并替换该容器，保留原环境目录及 CA，端口可能变化，需要重新建立隧道。SSH 或认证失败不触发自动删除。当前不提供自动删除卷的命令。

## iv8 JavaScript 执行

独立执行 JavaScript、计算函数或离线复现浏览器环境时，可用镜像中的 `/opt/workbench/run_iv8.py`。需要查看真实页面时继续使用浏览器和 CDP。[iv8 使用说明](../skills/iv8/SKILL.md)

## JS 分析与协议复现

先确认会话、实际 CDP 地址和页面目标，再选择对应流程。[JS 分析入口](../skills/js-analysis/SKILL.md)

- [环境诊断、AST 和 iv8 回放](../skills/js-analysis/references/automation-tools.md)
- [动态 Hook 与反调试诊断](../skills/js-analysis/references/hooks-and-diagnostics.md)
- [定点追踪与批量回归](../skills/js-analysis/references/targeted-tracing-and-batches.md)
- [iframe、Worker 与 WASM 取证](../skills/js-analysis/references/contexts-and-wasm-tools.md)
- [动态 Cookie 与 Webpack 工具](../skills/js-analysis/references/cookie-webpack-tools.md)

## 可选的页面函数导出

仅在需要将某些页面 JavaScript 函数提供给外部程序调用时，按 [JsRpc 使用说明](jsrpc.md) 显式启用。普通浏览器、抓包、CDP 分析和 iv8 流程保持原样。JsRpc 不属于环境基础健康检查的必需服务。

## Go/uTLS 请求对照

普通 `http profiles` / `http request` 继续选择 curl_cffi。选择 requests-go：

```bash
browserctl http profiles SESSION --backend requests-go
browserctl http request SESSION --backend requests-go --spec /absolute/private/request.json
```

也可在请求 JSON 中添加 `"backend": "requests-go"`。接口沿用当前 session 的本机或 SSH 目标；不更改浏览器、抓包服务或 JsRpc。版本、上游发布包、快照导入和协议报告边界见 [requests-go 说明](requests-go.md)。
