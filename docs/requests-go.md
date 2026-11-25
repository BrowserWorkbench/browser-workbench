# requests-go 可选后端

默认 HTTP 客户端继续使用 curl_cffi。显式 `--backend requests-go` 或 JSON 的 `backend` 字段才选择 Go/uTLS，沿用原 session 的本机/SSH 目标、`/data/http/` 私有结果目录、显式代理和会话 CA。环境信息卡展示它的安装版本，不启动后台服务。

当前固定 `requests-go==1.0.10b1`，使用公开预设，不自动加载顶层付费 `tls_config` 包。该版本是上游已发布的测试版，提供这里使用的原生流式接口。输入约束和示例见 [请求配置](../skills/requests-go/references/requests.md)。

## 上游发布包

通过上游推荐的 [PyPI 渠道](https://pypi.org/project/requests-go/1.0.10b1/) 安装，直接版本由 `pyproject.toml` 固定；传递 Python 依赖由 uv 在上游约束内解析，沿用构建时生成的通用 requirements 哈希清单和依赖审计。该版本以 `.tar.gz` 发布，内部已包含原生共享库；安装器仅对 Python 包装层打包，不编译 Go 核心。

本机和 SSH 的 Docker 构建均使用相同的直接版本固定、传递依赖即时解析流程。使用 [requests-go](https://github.com/wangluozhe/requests-go) 上游发布包及其随包原生库；Go 核心来源为 [requests](https://github.com/wangluozhe/requests)。不应用 Workbench 补丁、不维护单独的 Go 依赖锁，也不生成自定义原生库或对应源码包。镜像清单记录实际安装的 Python 包版本，不再维护单独的原生库哈希基线或来源记录。

## 分发

Python 包装层是 MIT，Go 核心是 GPL-3.0，许可文本分别保存在 [requests-go-MIT.txt](../legal/requests-go-MIT.txt) 和 [GPL-3.0.txt](../legal/GPL-3.0.txt)。其他依赖保留各自许可，自有代码的 MIT 声明不覆盖这些组件。

此前随此依赖核查的 `chttp` 分支保留 Go Authors 的 BSD 版权头，但缺少其引用的 LICENSE 文件；Go 原始条款保存在 [Go-BSD-3-Clause.txt](../legal/Go-BSD-3-Clause.txt)。上游随包原生库的源码／构建入口见 [requests v1.5.2](https://github.com/wangluozhe/requests/tree/v1.5.2)，其依赖声明与当前发布包的内嵌 Go 模块版本一致；包未记录主模块的准确 VCS 修订，不将这一关联描述为逐字节重建证明。许可证和这些边界继续保留，交付方式见 [镜像对应源码](image-sources.md)。

## 行为边界

当前上游原生接口没有返回真实 HTTP 协议版本，工作台返回 `actual_http_version: null`、`protocol_reported: false`。Python 包合成的 HTTP/1.1 状态行不能作为协商结果；需要判断实际 TLS/H2 指纹时使用服务端独立观测。

Go 的系统 CA 状态在进程内缓存；共享库还可能保留启动时的环境。每次请求使用新的隔离 Python/Go 进程，在进程启动前传入唯一 CA 文件和空 CA 目录。代理变量被移除，代理地址由请求显式指定。原生崩溃或超时返回失败，不切换后端、关掉证书验证或自动重试。上游错误 JSON 不完整时，记录私有错误并返回失败，不修改原生库。

公开预设描述 TLS/H2，不自带完整浏览器 HTTP 头。快照不自动导入 Cookie、Authorization 或 User-Agent 值。原始 ClientHello 仍需基础预设或有效 JA3；只有实际观测才能证明结果，不能把指定参数等同于远端指纹匹配。HTTP/3、WebSocket 使用 curl_cffi 或现有浏览器链路。

## 验证

本地 TLS/H2 合成服务验证预设差异、握手输入、快照、未知协议报告、正文限制、凭据输出边界与 CA 隔离。容器测试验证上游包在 AMD64/ARM64、本机和 SSH 上的直接请求及 mitmproxy 抓包，并检查默认 curl_cffi、浏览器和 RPC 行为。

```bash
uv venv --python 3.13
uv pip install --python .venv/bin/python '.[capture,http,http-go]'
uv pip check --python .venv/bin/python
PYTHONPATH=src:tests .venv/bin/python -m unittest test_go_probe
PYTHONPATH=src:tests .venv/bin/python tests/requests_go_smoke.py --ssh --image IMAGE --report artifacts/requests-go.json
```

Python 和 Node 继续走现有 CI 依赖审计。移除自编译链路后，不再运行针对自建 Go 源码的审计，也不声称随包二进制已应用此前自行升级的 Go 依赖修复；其内嵌依赖随上游发布版本维护。
