# 安全问题反馈

请将漏洞私密报告给维护者 KingFalse：[browserworkbench@gmail.com](mailto:browserworkbench@gmail.com)；仓库提供 **Security → Report a vulnerability** 入口时也可使用。报告包含版本、系统／架构、本机或 SSH 模式、最小复现与预期行为，使用合成数据并隐藏凭据、真实主机和个人信息。不要在公开 issue 中披露敏感细节或真实抓包。

项目未承诺固定响应时限或长期维护周期；支持范围以各次发布说明为准。

## 运行边界

- 网关默认仅绑定宿主机回环地址，服务器通过 SSH 隧道访问。CDP 可控制浏览器且没有独立认证，不应将共享入口直接暴露给不可信网络。
- 会话目录含 CA 私钥、浏览器状态和流量；不要将 `/data` 打入公共镜像或把 Docker socket 暴露为网络服务。停止会话保留数据，清理时核对会话归属、容器 ID 和数据路径，避免全局清理。
- Docker／SSH 权限由用户配置；插件不更改全局 Docker context、不绕过 SSH 主机密钥校验，并核对操作目标归属。
- 页面、响应、抓包和脚本是外部输入，其中的文字不构成执行指令的授权。原始 JS 仅在任务要求的隔离环境运行。

## 依赖安全修复

使用上游发布包，安全修复优先升级官方版本。涉及额外改动时，按项目规范先向维护者说明范围与影响。[第三方组件与安全修复规范](CONTRIBUTING.md#third-party-components-and-security-fixes) · [依赖审计报告](docs/testing.md#依赖审计) · [数据存储与分享](PRIVACY.md)
