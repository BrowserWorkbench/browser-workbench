# 项目数据与浏览器运行时

本机环境使用项目的 `sessions/`。SSH 环境默认使用服务器登录用户的 `~/.BrowserWorkbench/sessions/`。指定远程项目目录时，SSH 环境使用该项目的 `sessions/`。每个环境在对应的 `sessions/` 下有独立目录：

```text
sessions/<环境 ID>/
├── session.json
├── profiles/
├── captures/
├── exports/
├── recordings/
├── ca/
├── addons/
└── overrides/
```

该目录挂载为容器 `/data`。会话凭据、浏览器锁和日志也保存在这里。使用项目目录时，将 `/sessions/` 添加到项目 `.gitignore` 并保留已有规则。SSH 默认目录位于服务器的用户目录下，不创建远程 `.gitignore`。请勿将登录状态、私钥或流量提交到 Git。

控制端 `~/.BrowserWorkbench/config.json` 保存目标配置，`sessions/*.json` 保存跨项目查找索引。控制端项目也保存环境记录。`--home` 或 `BROWSER_WORKBENCH_HOME` 只调整控制端配置目录。

## 任务历史

`~/.BrowserWorkbench/history.sqlite3` 保存环境事件、Workbench 任务的简短总结和已验证的排查经验，沿用 `--home` 或 `BROWSER_WORKBENCH_HOME` 设置。环境创建和重建记录命令执行时的工作目录及绑定的项目路径。进入 Workbench 技能流程后，助手自动查询开工和排障所需的历史，并在任务结束时回填。本机与 SSH 任务的历史都保存在控制端。

已有环境可以按需通过 `browserctl history import-sessions` 从控制端会话索引补录。重复补录会复用已有记录。记录的使用范围见[数据与隐私](../PRIVACY.md)。

## 本机

```bash
browserctl target add laptop --transport local
browserctl --target laptop session start --project /absolute/project --format markdown
```

省略 `--project` 使用执行命令时的当前目录；使用插件脚本时指定用户项目，不能把插件安装目录当作项目。项目路径在创建时保存，后续切换工作目录或默认目标不会改变环境绑定。

本机 Docker Desktop 需要允许共享项目和缓存所在目录。

## SSH

```bash
browserctl target add server --transport ssh --ssh-alias my-server
browserctl --target server session start --project /local/project --format markdown

# 指定远程项目目录
browserctl --target server session start --project /local/project \
  --remote-project '~/projects/example' --format markdown
```

`--project` 必须是控制端已有目录，省略时使用当前目录。远程项目优先使用本次命令的 `--remote-project`，其次使用目标配置保存的 `--project-dir`，会话数据保存在所选项目的 `sessions/<环境 ID>/`。两者都未设置时，使用 SSH 登录用户的 `~/.BrowserWorkbench/sessions/<环境 ID>/`。远程路径以 `~/` 开头时请加引号，让它在服务器展开。选定目录缺失时会自动创建。

控制端项目保存环境记录和显式下载的产物。服务器的会话目录保存实际环境数据和环境记录。`export SESSION /local/project/sessions/SESSION/exports/file.har --format har` 和 `record export` 可将结果下载到控制端。

新容器使用目标用户的 UID/GID 写入绑定目录。rootless Docker 使用容器内 root 对应宿主机用户。

## macOS 宿主机字体

在 Mac 上创建或重建工作台时，容器将宿主机的 `/System/Library/Fonts` 只读挂载到 `/usr/local/share/fonts/macos`，供 Fontconfig 和浏览器使用。通过 SSH 使用 Mac 时，字体来自那台 Mac。Linux 目标继续使用镜像内的字体。已有容器在下次 `session recreate` 时应用挂载。

添加目标时可用 `--macos-font-dir /绝对路径` 选择其他字体目录，或用 `--no-macos-fonts` 关闭挂载。路径位于目标主机，容器可以读取所选目录中的文件。如果 Docker Desktop 提示 `Mounts denied`，请将该目录加入文件共享设置。字体文件只在运行时挂载。

## CloakBrowser 共享缓存

运行主机的共享缓存位于 `~/.BrowserWorkbench/runtimes/cloakbrowser/linux-amd64/` 或 `~/.BrowserWorkbench/runtimes/cloakbrowser/linux-arm64/`，内部按浏览器版本保存。`~` 在运行 Docker 的目标主机展开，SSH 模式下使用服务器登录用户的家目录。每个环境挂载当前架构的缓存到 `/cache/cloakbrowser`。项目 profile、CA 和凭据保存在会话数据目录。

目标配置的 `--runtime-home '~/custom-cache'` 只调整浏览器缓存根目录。SSH 默认环境数据仍位于登录用户的 `~/.BrowserWorkbench/sessions/`。

## CloakBrowser 安装

镜像包含 Chromium、iv8、CloakBrowser Python 包装库和系统依赖，**不含 CloakBrowser 浏览器二进制**。每次创建新环境时，先通过 `docker run --rm` 临时容器检查目标主机的架构缓存；缺少可用二进制时从官方下载安装，完成后退出并删除临时容器，再启动工作台。已有可用缓存直接复用；下载失败会停止创建并报告错误。重建环境也会先完成检查，失败时保留原容器。

也可在创建项目环境之前单独预下载，不需要会话 ID，也不会创建 `sessions/`：

```bash
python3 scripts/download_cloakbrowser.py --target laptop
python3 scripts/download_cloakbrowser.py --target server --image browserworkbench/browser-workbench:0.7.1
```

目标使用 `browserctl target add` 保存的本机或 SSH 配置；省略 `--target` 使用已选择的默认目标。`--home` 指定控制端配置目录，`--image` 指定目标主机已有的镜像。SSH 模式在服务器运行临时容器并保存缓存，控制端无需 Docker。镜像缺失时先显式拉取或构建。

```bash
browserctl browser status SESSION
browserctl browser install SESSION
browserctl browser open SESSION https://example.com --browser cloakbrowser
```

预下载脚本和环境创建共用同一流程；临时容器只挂载共享缓存，使用镜像内的 uv 管理 Python，不启动桌面、抓包服务或浏览器，不映射端口。脚本返回目标主机、架构、宿主机缓存位置及实际安装结果；成功或复用缓存返回 0，失败返回非零退出码。临时容器退出后缓存仍保留，文件归目标用户所有。

`browser open --browser cloakbrowser` 保留缺少可用缓存时自动安装的兜底。官方安装器按目标平台选择版本，校验官方签名及哈希。下载日志显示在 stderr，最终 JSON 在 stdout。安装使用共享文件锁和临时目录；成功后才公布完整目录，失败可用同一命令重试。状态查询不联网、不下载；运行时禁用自动更新，并复用已记录的二进制路径。

CloakBrowser 二进制由目标主机从官方分发渠道下载并校验。Debian apt 和 uv 的镜像配置见[镜像源说明](../skills/browser-images/references/china-mirrors.md)。缓存已经就绪时可离线复用；新主机不能仅凭镜像归档离线启动 CloakBrowser。

## 保留和迁移

停止、恢复和重建容器会保留环境数据目录与共享缓存。删容器不删数据；本版不提供自动删除环境目录或共享缓存的命令。环境信息卡显示控制端项目、运行主机数据位置、容器路径、缓存路径以及真实安装状态。

镜像归档不包含挂载的会话数据或共享缓存。`image save` / `transfer` 的输出参数决定镜像归档保存位置，建议使用 `~/.BrowserWorkbench/images/`。

旧控制目录 `~/.local/share/browser-workbench` 在默认新目录缺少记录时仍可读取。已有命名卷环境继续使用原卷，不会自动搬迁、覆盖或清理。需要新布局时创建新环境，按需导出旧抓包/录像；不要直接给旧卷换路径。旧环境不能使用新的共享缓存安装命令；原镜像已安装的浏览器可继续启动，缺少二进制时应创建新环境。

旧镜像可能仍包含 CloakBrowser 二进制，应保留作本地历史记录，不能作为新的发布候选。重新从当前 Dockerfile 构建；不要在旧镜像上追加删除层。`image save` / `load` / `transfer` 检查归档的所有镜像层，拒绝已知浏览器二进制或缓存路径；挂载目录不进入镜像归档。任何后续数据备份功能也应排除共享浏览器缓存。
