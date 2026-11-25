# 发布流程

本流程涵盖桌面插件、源码和容器镜像的版本发布。仓库地址为 `https://github.com/BrowserWorkbench/browser-workbench`，维护者 KingFalse；联系邮箱为 [browserworkbench@gmail.com](mailto:browserworkbench@gmail.com)。官方目录提交独立于 GitHub 发布。

版本使用 `vVERSION` tag，安装包和源码通过 GitHub Release 分发，容器镜像使用 GHCR 版本标签。版本同步、构建验收和正式发布分别执行；各工作流的发布条件见下文。

## 检查并打包

1. 核对插件清单中的发布者和联系邮箱，确认项目许可证和本次分发涉及的[第三方许可](../THIRD_PARTY_NOTICES.md)。
2. 用 `python3 scripts/release.py set-version VERSION` 同步主清单、Python 元数据、运行时版本、默认镜像引用和兼容清单；该命令不创建 tag 或发布产物。单独审阅 CHANGELOG 和版本示例，不批量改写历史验收记录。只需重新生成兼容清单时仍可运行 `python3 scripts/release.py sync-manifest`。
3. 核对待发布提交的 Python、Node CI 结果和依赖审计报告，按[测试说明](testing.md)完成验收。发布标签使用主清单中的版本并加上 `v` 前缀，打包前运行以下检查。

   ```bash
   RELEASE_TAG="$(python3 -c 'import json; print("v" + json.load(open("plugin.json"))["version"])')"
   python3 scripts/release.py check --public --tag "$RELEASE_TAG"
   ```

4. 在新的输出目录生成正式插件 ZIP、源码 tar.gz 和 SHA256SUMS；构建无依赖的控制端 wheel：

   ```bash
   python3 scripts/release.py package --output dist/release
   uv build --wheel --out-dir dist/release
   python3 scripts/smoke_install.py --artifacts dist/release
   ```

5. 在真实桌面客户端从仓库 marketplace 安装待发布版本，开启新对话完成首次准备。用合成数据验证本机／SSH 目标选择、环境信息卡、抓包、录像和镜像交付。核对归档内容并将校验值附在发布页。

未完成的发布信息可以用 `package --preview` 生成本地预览包，文件名包含 `-preview`。预览模式不绕过缺失资源、外部符号链接、版本不一致或敏感文件检查。

归档输入由 `scripts/release.py` 显式列举，与工作目录里的历史部署记录隔离。ZIP 保留一个顶层插件目录；源码归档另外包含测试和 GitHub 工作流。容器统一验收入口需要完整源码检出或源码归档，不能在不含 `tests/` 的插件 ZIP 或 wheel 中运行。内容相同的输入生成相同字节的归档。

插件打包、本机／SSH 镜像构建和容器 CI 共用敏感文件规则。缓存直接排除；待发布目录里的凭据、会话数据和明显密钥内容会中止操作。构建入口、生成 `.dockerignore` 的方法及检查边界见 [发布输入与敏感文件](distribution.md)。

## GitHub 工作流

- `ci.yml`：PR/main 的 Python 3.12、3.13 作业分别执行 Python 测试、依赖审计、包结构和干净安装检查；独立 Node 作业执行一次 AST 依赖安装、全部 JS 测试、npm 审计和格式检查。Python／npm 审计通过统一入口保存原始报告和真实计数，只报告、不阻断。
- `containers.yml`：手动在原生 AMD64/ARM64 上构建包含 Chromium、iv8 和 CloakBrowser 接入包的默认镜像，通过共享验收 action 调用 `scripts/acceptance.py`，运行本机及隔离 SSH 验收，保存分阶段报告、软件与许可清单。默认不上传镜像。
- `images.yml`：手动选择已有版本 tag，固定其 commit，在原生 AMD64/ARM64 runner 验收。默认只验证；勾选 publish 后完成本机／隔离 SSH 验收、镜像层检查及源码归档上传后，再推送通过测试的架构镜像并合成版本标签。使用工作流的 `GITHUB_TOKEN` 和 `packages: write` 权限登录 GHCR；不更新 latest。
- `release.yml`：版本 tag 复用 `ci.yml` 的完整检查，通过严格发布检查后生成包并创建 GitHub **draft release**，不自动公开发布，也不自动发布到 PyPI 或 OpenAI 目录。

`containers.yml` 与 `images.yml` 通过 `prepare-container-tests` 共享 uv／Python、隔离依赖和 sshd 准备；Android SDK 清理与构建缓存回收仅在 GitHub hosted runner 执行。两者通过 `container-acceptance` 一次调用完整验收入口，17 个阶段的清单只在 `scripts/acceptance.py` 维护；依赖审计、apt 模拟升级报告、离线虚拟环境创建、真实服务进程、发布输入、普通用户权限和全镜像层检查随功能验收一同执行。镜像依赖审计只记录真实数量和异常状态，不阻断验收；apt 待变更包只作报告观察，但 apt 命令失败仍阻断。功能测试、依赖一致性、敏感输入和镜像层分发检查必须通过，失败仍保存分阶段日志和总览。源码上传、架构镜像推送及 manifest 发布均受默认值为 false 的 `inputs.publish` 控制；日常构建不启用该开关。手动执行及按阶段诊断见 [测试说明](testing.md)。只运行单个阶段不能替代完整发布验收。

在 GitHub 启用 Actions，为主分支设置保护规则，将 Python 与 Node CI 设为必需检查，并配置私密漏洞报告。发布镜像前核对 registry 访问权限和发布凭据。

## 镜像二进制分发

发布镜像时，保存待发布提交在原生 AMD64 和 ARM64 上的本机／SSH 验收报告，以及各架构构建时生成的依赖哈希清单、实际安装清单和审计报告。将对应源码、清单和校验值上传至同版本 GitHub Release。分卷格式和收集命令见[镜像源码说明](image-sources.md)。

CloakBrowser 二进制不得随镜像分发；安装准备或创建环境时通过临时容器从官方下载安装到宿主机挂载目录。发布前执行 `scripts/image_inventory.py --image IMAGE --output inventory.json --check-layers`，检查所有历史镜像层；不能通过在后续层删除文件来清除旧层。iv8 分发范围与依据见 [授权记录](../THIRD_PARTY_NOTICES.md#iv8-授权记录)；镜像发布工作流收集准确构建的源码归档并先上传 GitHub Release。镜像使用版本标签，例如 `ghcr.io/browserworkbench/browser-workbench:0.7.0`；安装和交付时核对 GHCR 已发布的标签与目标架构。

## 官方插件目录

GitHub 安装验证通过后，按 [桌面插件要求](https://developers.openai.com/plugins/deploy/desktop-only) 和 [提交指南](https://developers.openai.com/plugins/deploy/submission) 准备账号身份验证、可访问的支持与隐私 URL、示例提示词及干净安装演示。当前方案是 skills-only + 本地 CLI，声明 `requires_local_executor: true`；不引入本地 MCP 或生命周期 hooks。

公开源码、生成 ZIP 或建立 marketplace 都不等于获得官方审核通过。正式提交前重新核对当时规则及账号权限。
