# 安装、更新与卸载

## 先选择执行位置

| 组件 | 本机容器 | SSH 服务器容器 |
| --- | --- | --- |
| 桌面插件 / browserctl | 控制端电脑，Python 3.12+ | 控制端电脑，Python 3.12+ 与 SSH 客户端 |
| Docker | 控制端电脑，Linux containers | 用户选定服务器，Linux containers |
| 服务器 Python | 不适用 | `python3`，端口检查只用标准库 |
| 访问工作台 | 本机回环地址 | 在用户电脑建立一个 SSH 转发 |
| Node / uv | 容器已预装；宿主机工具按需准备 | 容器已预装；控制端工具按需准备 |

支持目标为 Linux Docker，以及 macOS 上的 Linux Docker VM。当前本地测试平台与未验证项见 [测试说明](testing.md)。Windows 原生执行尚未验证；若使用 WSL，插件执行路径、Docker socket、SSH 配置和转发都必须属于该执行环境。

## 插件方式

1. 在支持插件的 Codex 客户端终端添加 GitHub marketplace 来源并安装：

   ```bash
   codex plugin marketplace add BrowserWorkbench/browser-workbench
   codex plugin add browser-workbench@browser-workbench
   ```

2. 也可只执行添加来源命令，重启桌面客户端，在插件目录的 **Browser Workbench** 来源下安装。
3. 打开自己的项目目录并开启新对话，请求首次检查或创建环境。插件包含 `browser-setup`、`browser-capture`、`browser-images`、`iv8`、`js-analysis`、`jsrpc`、`curl-cffi` 和 `requests-go`，通过自身目录定位脚本，无需向全局 PATH 安装 CLI。

需要固定来源版本时，选择仓库已发布的 tag 并使用 `--ref TAG`。发布 ZIP 包含一个完整的 `browser-workbench/` 顶层目录；用于独立 CLI 或源码构建时应保留完整目录，不要只复制 `skills/`。

根目录 `plugin.json` 为主清单，`.codex-plugin/plugin.json` 用于兼容。两者都声明本地执行。仓库 marketplace 不等于官方目录上架，客户端/工作区可用性受其插件设置影响。

官方说明：[插件打包和 marketplace](https://developers.openai.com/plugins/build/plugins)、[桌面插件](https://developers.openai.com/plugins/deploy/desktop-only)。

## 独立 CLI

无需安装的方式：

```bash
python3 /absolute/path/to/browser-workbench/scripts/browserctl --version
python3 /absolute/path/to/browser-workbench/scripts/browserctl doctor --client
```

也可使用 uv 在隔离工具环境安装源码或构建好的 wheel：

```bash
uv tool install /absolute/path/to/browser-workbench
browserctl --version
```

基础 CLI 没有第三方 Python 运行时依赖。`mitmctl` 独立连接代理时才需要安装 `capture` extra；正常 `browserctl flows` 在容器里执行，无需在控制端安装 mitmproxy。wheel 不包含镜像构建上下文：使用 `browserctl image build --source /absolute/path/to/browser-workbench`。从完整插件目录调用 bundled CLI 时会自动找到源码。

## 本机或 SSH 服务器

```bash
python3 scripts/browserctl target add laptop --transport local
python3 scripts/browserctl --target laptop doctor

python3 scripts/browserctl target add server --transport ssh --ssh-alias my-server
python3 scripts/browserctl --target server doctor
python3 scripts/browserctl target use server
```

SSH 使用用户已有的配置与已信任主机密钥。先完成普通 `ssh my-server` 连接，不要把密码或私钥写进插件。可使用 `--ssh-config PATH`；如果非交互 SSH 找不到 Docker，添加目标时用 `--docker-bin /absolute/path/to/docker`。已有目标不静默覆盖，主机信息改变时用新名称添加。

默认状态目录为 `~/.BrowserWorkbench`，可用 `BROWSER_WORKBENCH_HOME` 或 `--home PATH` 指定。该目录不属于插件缓存，更新插件不会迁移或删除会话。每个会话保存目标快照，改变默认目标不改变已有会话归属。

Docker 运行在 Mac 上时，工作台默认只读挂载系统字体。添加目标时可以[选择其他字体目录或关闭挂载](storage.md#macos-宿主机字体)。

## 镜像和首次环境

### 准备镜像

先复用选定目标上已有的兼容镜像。缺失时，在完整的插件安装目录或源码目录执行以下两条命令中的一条，使用上面已配置的 `laptop` 或 `server` 目标。

```bash
# 在本机拉取
python3 scripts/browserctl --target laptop image pull

# 在 SSH 服务器拉取
python3 scripts/browserctl --target server image pull
```

省略镜像地址会在目标主机从 GHCR 和 Docker Hub 并行拉取默认版本，使用首个通过兼容性检查的镜像。拉取成功后使用默认本地标签 `browserworkbench/browser-workbench:0.7.0`，可直接启动环境或预下载 CloakBrowser。两边都失败时，查看各自报错并检查运行 Docker 的目标主机网络，待镜像就绪后再继续。SSH 模式下，应检查服务器网络，拉取使用服务器自己的 Docker 登录状态。

可用版本和架构以发布标签和访问权限为准。指定 `image pull IMAGE` 时只拉取该地址，创建时传入 `session start --image IMAGE`。[GHCR](https://github.com/orgs/BrowserWorkbench/packages/container/package/browser-workbench) · [Docker Hub](https://hub.docker.com/r/browserworkbench/browser-workbench/tags)

### 手动从源码构建镜像

需要自行构建时，可在完整的插件安装目录或源码目录按目标选择一条命令。

```bash
# 在本机 Docker 构建
python3 scripts/browserctl --target laptop image build

# 在 SSH 服务器的 Docker 构建
python3 scripts/browserctl --target server image build
```

SSH 模式会把构建所需的源码发送到服务器，由服务器上的 Docker 构建。构建主机需要能访问 Dockerfile 使用的基础镜像和上游依赖源。通过 wheel 安装 CLI 时，用 `browserctl --target NAME image build --source /absolute/path/to/browser-workbench` 指定目标和完整源码目录。

默认底座为 Node `26.13.1-trixie-slim`，镜像保留 Debian 的 `/usr/bin/python3`。默认的 `global` 使用底座自带的 Debian apt 源。在 `target add` 时指定 `--mirror cn-ustc` 可启用国科大 HTTPS apt 源。两种配置构建时都通过 uv 从官方 PyPI 安装 Python 包。容器运行时，`global` 的 uv 默认使用官方 PyPI，`cn-ustc` 默认使用清华 PyPI。[镜像源说明](../skills/browser-images/references/china-mirrors.md)

### 创建第一个环境

镜像就绪后启动环境。下例使用 SSH 目标 `server`，本机模式可将它换成 `laptop` 并省略隧道命令。

```bash
python3 scripts/browserctl --target server session start --format markdown
python3 scripts/browserctl browser open SESSION https://example.com --browser chromium
python3 scripts/browserctl session info SESSION --format markdown
python3 scripts/browserctl session tunnel SESSION
```

`SESSION` 取新建结果。SSH 环境默认将数据保存在服务器登录用户的 `~/.BrowserWorkbench/sessions/<环境 ID>/`。可以用 `--remote-project` 或目标的 `--project-dir` 改为保存到远程项目的 `sessions/`，其中 `--remote-project` 优先。详见 [数据存储说明](storage.md#ssh)。

SSH 环境优先选择控制端与服务器均空闲的同一端口，容器内部仍为 `7070`。在用户电脑运行 `session tunnel SESSION` 时默认优先使用服务器端口，并在连接前复查本机占用；以它实际打印的地址为准，保持隧道在前台运行。若控制端不是用户电脑，创建时无法提前检查用户电脑的端口；不要把服务器上的 localhost 当成用户电脑的地址。默认构建包含 Chromium、iv8 和 CloakBrowser Python 接入包；每次创建环境先检查目标主机的 CloakBrowser 缓存，缺失时用临时容器从官方安装，成功后启动工作台。

安装准备时可以单独预下载，不创建工作台环境；本机和 SSH 使用同一个脚本，选择已有目标即可：

```bash
python3 scripts/download_cloakbrowser.py --target server
```

脚本通过 `docker run --rm` 下载后退出，二进制保存在运行主机的 `~/.BrowserWorkbench/runtimes/cloakbrowser/linux-<架构>/`。重复执行复用缓存，下载失败可用同一命令重试。直接从插件界面安装后，在首次环境准备中执行；插件安装本身没有下载回调。

创建环境后可用 `browser status SESSION` 查看安装状态，`browser install SESSION` 手动补齐；浏览器启动也保留缺失时自动下载的兜底：

```bash
python3 scripts/browserctl browser open SESSION https://example.com --browser cloakbrowser
```

iv8 0.1.4 和带超时的执行 helper 已安装在默认容器中。先从会话信息确认实际容器名，在它所属的 Docker 主机执行：

```bash
docker exec CONTAINER /opt/venv/bin/python /opt/workbench/run_iv8.py --eval '({answer:6*7,dom:typeof document})'
```

SSH 目标需在服务器执行上述命令，或通过该目标的 SSH 配置转发命令；`CONTAINER` 不是会话 ID。输入文件先复制到对应容器。无需再运行 uv 下载 iv8。详细流程见 [iv8 skill](../skills/iv8/SKILL.md)。

iv8 按上游作者对开源集成和打包分发的公开许可回复内置；CloakBrowser 二进制不随镜像分发。各组件许可与授权条件见 [第三方说明](../THIRD_PARTY_NOTICES.md)。

## 更新

Git marketplace 使用 `codex plugin marketplace upgrade browser-workbench` 刷新来源，然后在客户端确认安装版本、开启新对话。本地路径来源更新其源目录，再按客户端的刷新/重新安装流程更新缓存。用 bundled CLI 的 `--version` 检查实际执行版本。

容器继续使用创建时的镜像 ID。`session recreate` 保留环境数据，重建时使用该会话保存的 image 引用；如果原标签已指向新镜像，会采用新内容。更新前导出需要的数据并检查兼容性；需要并行试用新版本时创建新会话。停止或重建会等待录像正常结束。

## 卸载与数据

在桌面插件目录卸载插件，独立安装的 CLI 可用 `uv tool uninstall browser-workbench` 移除。卸载不停止容器、不删除项目 sessions/ 或共享浏览器缓存，也不清空控制状态。旧环境的命名卷同样保留。

先用 `session list` 和 `session info SESSION` 核对目标、容器 ID、实际数据目录（旧环境为卷名），导出需要的数据并停止自己的会话。仅在确认不再需要后，删除对应主机上这些明确的容器，再单独处理已确认的项目环境目录；旧环境的命名卷另行处理。共享缓存不随单个环境删除。不要执行全局 prune。移除控制状态前保存会话归属记录，否则无法再通过会话 ID 管理原环境。

存储路径、SSH 项目绑定和旧数据处理见 [存储与运行时安装](storage.md)。

HTTP 请求与 TLS／HTTP 指纹对照见 [curl_cffi 社区版集成](curl-cffi.md)。新增功能需要包含对应依赖的镜像；镜像更新和会话重建按上文流程执行。
