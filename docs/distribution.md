# 发布输入与敏感文件

插件 ZIP、源码包、本机镜像构建和 SSH 镜像构建共用 [distribution.py](../src/browser_workbench/distribution.py) 中的规则。GitHub 容器工作流也通过同一模块生成构建归档。规则用于筛选项目源码，不读取用户凭据目录，不修改会话数据。

## 文件如何处理

| 类型 | 行为 |
| --- | --- |
| 白名单之外的工作目录文件 | 不进入归档 |
| `.git`、`.venv`、`node_modules`、Python 缓存、`dist`、`build` | 跳过整个目录，不读取其中内容 |
| 待发布目录内的凭据、SSH 配置、浏览器 profile、抓包、录像、会话目录、日志和数据库 | 报错并中止 |
| 符号链接、硬链接、FIFO 等非普通文件 | 报错并中止 |
| 原生二进制、数据库、压缩归档改成普通文件名 | 根据文件头识别后中止 |
| 普通源码文件内的私钥或常见 GitHub、Docker Hub、API、AWS 密钥格式 | 报错并中止；只报告路径和原因，不输出命中内容 |

文件名规则忽略大小写，并包含常见备份后缀。`.env` 及其变体不设示例文件豁免；环境变量示例可写在 Markdown 中，使用占位符。源文件大小上限为 100 MiB。

根目录的 `sessions/`、`artifacts/` 和 `dist/` 本来就不在发布白名单中。将这些目录或数据误放进 `runtime/`、`src/` 等待发布目录时，会被拒绝或按明确的缓存规则排除。镜像所需的第三方二进制从上游发布包下载或由官方镜像复制，不从宿主机安装目录复制，也不自行编译。

## 构建与检查

`browserctl image build` 在连接本机 Docker 或 SSH 目标之前，先完成输入检查并生成临时归档。序列化时重新检查实际读取的字节，各级目录和文件均禁止跟随符号链接；之后只传输已经封装好的归档。

独立使用 Docker 时，用以下入口进行同样的检查：

```bash
python3 scripts/build_context.py --check
set -o pipefail
python3 scripts/build_context.py | docker build -t browser-workbench:check -
```

`build_context.py` 在完整校验通过前不向 stdout 写归档数据。错误写入 stderr，命令返回非零；GitHub 工作流启用 `pipefail`，检查失败时不能继续发布。

[.dockerignore](../.dockerignore) 从同一规则生成，作为直接执行 `docker build .` 时的文件名过滤。修改规则后运行：

```bash
python3 scripts/build_context.py --sync-dockerignore
python3 scripts/release.py check
```

插件打包与受控镜像构建都会检查 `.dockerignore` 是否与规则一致。直接执行 `docker build .` 只有 Docker 的文件名过滤，不能检测普通源码里的密钥内容；正式构建使用上面的归档入口或 `browserctl image build`。

## 验证范围

单元测试覆盖插件与源码打包、本机和 SSH 构建的共同拒绝规则、缓存排除、内容改名、链接及特殊文件、校验后的文件替换，以及错误信息和 stdout 不泄露敏感内容。

先按 [开发环境](../CONTRIBUTING.md#development-setup) 准备 `.venv`。真实 Docker 验收使用 `FROM scratch` 的合成构建，导出结果核对内容；可另启隔离的 loopback SSH 验证同一归档的远程传输：

```bash
.venv/bin/python tests/distribution_smoke.py --report artifacts/distribution.json
# Linux root、sshd 和 /run/sshd 已就绪时：
.venv/bin/python tests/distribution_smoke.py --ssh --report artifacts/distribution-ssh.json
```

这些检查用于阻止常见误打包，不能识别所有自定义凭据、经过编码的秘密或任意私有业务数据，也不会自动修复已发布的 Git 历史或旧镜像。镜像保存／加载时的 CloakBrowser 全层检查是另一项检查，不能代替这里的输入校验。

合法的对应源码和许可证继续随公开 Release 或镜像提供；收集器生成的第三方源码归档位于 `dist/`，不需要塞回 `runtime/` 来绕过源码输入规则。
