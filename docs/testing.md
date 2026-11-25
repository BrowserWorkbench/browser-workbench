# 测试与支持范围

## 源码与安装包

在完整源码目录准备 Python 虚拟环境和 Node 依赖，再运行单元测试。[开发环境](../CONTRIBUTING.md#development-setup)

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_*.py'
node --test tests/test_*.cjs tests/test_*.mjs
```

CI 只构建一次插件 ZIP 和 wheel，分别用 Python 3.12 和 3.13 对同一份产物验证解包、安装、CLI 及本机／SSH 目标配置。要在本地复查，先按发布指南将这两份产物放入 `dist/release/`，然后运行以下命令。[发布指南](releasing.md)

```bash
uv run --no-project --python 3.12 python scripts/smoke_install.py --artifacts dist/release
uv run --no-project --python 3.13 python scripts/smoke_install.py --artifacts dist/release
```

## 容器验收

在原生 AMD64、ARM64 的 Linux 主机上分别使用同一份源码。使用可访问本机 Docker 默认 context 的普通用户，准备好上述虚拟环境、uv／uvx、sudo 和 OpenSSH 服务端。验收使用临时密钥、回环端口和隔离的 sshd。脚本在需要提权的阶段调用 sudo。主机需能下载构建依赖和 CloakBrowser 官方二进制。

从源码根目录用 Bash 执行。每轮选择新的报告目录，并在整轮验收中使用同一个镜像 ID。

```bash
set -eo pipefail
sudo mkdir -p /run/sshd
.venv/bin/python scripts/build_context.py | docker --context default build -t browser-workbench:release-check -
.venv/bin/python scripts/acceptance.py \
  --image browser-workbench:release-check --report-dir artifacts/acceptance
```

验收覆盖本机和 SSH 的环境及任务历史、浏览器网关、HTTPS 抓包、录像、持久化和镜像交付，也检查依赖一致性、运行时进程、普通用户权限和镜像分发边界。阶段名可用 `.venv/bin/python scripts/acceptance.py --help` 查看。[构建输入规则](distribution.md)

先看报告目录里的 `acceptance-summary.json`，按失败阶段查同名 `.log`。总览列出镜像 ID、架构、阶段结果和检查数。`image-inventory.json` 记录实际安装的软件，`base-os.txt` 记录 apt 模拟升级结果。功能、依赖一致性、敏感输入和镜像层检查必须通过。apt 待更新包只记录，apt 命令执行失败会中止验收。

要单独复查网关和浏览器连接，在另一个报告目录运行该阶段。

```bash
sudo "$PWD/.venv/bin/python" scripts/acceptance.py \
  --image browser-workbench:release-check --stage gateway --report-dir artifacts/acceptance-gateway
```

双架构结论以两台主机的完整验收报告为准。隔离 SSH 覆盖本机回环上的传输流程。真实服务器的网络条件和桌面客户端的 marketplace 首次安装需要分别实测。Linux 上 WebSocket 同步客户端曾在等待 TLS 数据的线程关闭时挂起，项目使用 asyncio 客户端，回归覆盖握手前和升级后的超时关闭。[上游问题 #1787](https://github.com/python-websockets/websockets/issues/1787)

## 依赖审计

CI 审计当前 Python 平台全部 extras 的解析结果和 AST 工具的 npm 依赖。容器验收审计被测镜像构建时保存的 Python 依赖清单。要复查 CI 结果，在对应提交安装 npm 依赖，并将该次 CI 的哈希清单保存为 `artifacts/python-requirements.txt`。

```bash
.venv/bin/python scripts/dependency_audit.py python --requirements artifacts/python-requirements.txt --report artifacts/python-audit.json
.venv/bin/python scripts/dependency_audit.py npm --prefix skills/js-analysis/scripts/ast --report artifacts/node-audit.json
```

Python、npm 和镜像依赖审计只生成报告。原始 JSON 旁的 `*-audit-summary.json` 保留退出码、已审计包数、受影响包数及已知漏洞数。未知计数为 `null`。状态为 `clean`（完成且无发现）、`vulnerable`（有已知漏洞）、`incomplete`（覆盖不完整）或 `error`（工具或报告异常）。容器验收总览的 `dependency_audit` 字段保留当次镜像审计摘要。
