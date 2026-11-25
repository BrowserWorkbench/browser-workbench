# 镜像对应源码

每个镜像版本的对应源码、清单和校验值应放在同名 [GitHub Release](https://github.com/BrowserWorkbench/browser-workbench/releases)，使镜像接收者能取得与版本及架构匹配的源码。镜像推送之前，发布工作流必须完成源码收集、校验和上传。

## 下载与使用

选择与镜像相同的版本及架构，下载：

- `browser-workbench-VERSION-ARCH-sources-partNN.tar`：全部分卷，每卷是可单独解包的 tar。
- `browser-workbench-VERSION-ARCH-sources.json`：镜像 ID、准确源码版本、上游地址、文件哈希及分卷哈希。
- `SHA256SUMS-sources-ARCH`：分卷校验值。
- `image-inventory-ARCH.json`：实际安装的 Python／Debian 软件包版本、构建选项、版权文本和镜像层检查。
- `browser-workbench-VERSION-source.tar.gz`：本项目代码、Dockerfile、构建脚本、固定 Python 直接依赖的 `pyproject.toml` 和 npm 锁文件。Python 传递依赖以同次构建的镜像清单为准。

以 0.7.0 / AMD64 为例，在仅放置此次下载文件的目录执行：

```bash
sha256sum -c SHA256SUMS-sources-amd64
for archive in browser-workbench-0.7.0-amd64-sources-part*.tar; do
    tar -xf "$archive"
done
```

解包后的 `sources/` 中包含 Debian `.dsc`、原始源码、Debian 补丁和打包规则。使用 `dpkg-source -x sources/PACKAGE_VERSION.dsc` 展开对应包；构建规则在该包的 `debian/` 下。清单覆盖基础镜像和后续安装的全部 Debian 软件包，包括 FFmpeg、Chromium、其动态链接库及准确的 Debian 修订版本；不能用另一个版本的上游源码替代。

录像使用 FFmpeg／libx264 输出 H.264；其 GPL／LGPL 适用范围受实际构建启用项影响。公开镜像前需按准确安装版本、构建选项核对许可及对应源码交付要求，参见 [FFmpeg 许可说明](https://ffmpeg.org/legal.html)。

JsRpc 按目标架构使用上游发布的预编译 Linux 资产，保留 GPL-3.0 许可和上游源码链接。发布流程不生成单独的安装来源清单或 `jsrpc-source.tar.gz`。[JsRpc 上游来源与许可](jsrpc.md#上游来源与许可)

当前收集器只打包 Debian 源码。JsRpc、curl_cffi 和 requests-go 等上游二进制组件的来源、许可和已知边界见 [第三方说明](../THIRD_PARTY_NOTICES.md)，不将 Debian 归档冒称为这些原生组件的完整源码。

## 维护者收集流程

```bash
python3 scripts/image_inventory.py --image IMAGE --output inventory.json --check-layers
python3 scripts/collect_image_sources.py \
  --image IMAGE --inventory inventory.json --output dist/image-sources
```

`scripts/image_inventory.py` 从指定镜像只读导出实际软件包、构建信息和版权文件；清单不等于完整对应源码，也不构成许可合规认证。Caddy／uv 的许可来源见 [legal/README](../legal/README.md)。

收集器要求清单与镜像 ID 一致。它从经过 apt 验证的源索引选择**准确版本**；当前镜像源已经移除的版本改用 Debian Snapshot，并核对 `.dsc` 的源码身份、文件大小和 SHA-256。下载或校验失败会中止发布。所有源码文件保留原样，归档中统一时间与所有者信息，分卷不超过 GitHub 单资产大小限制。

源码发布是持续维护责任：维护者应保留已发布镜像的源码归档和清单，不要在镜像仍可下载时删除对应源码。不同组件的许可分别适用，CloakBrowser 浏览器二进制不进入镜像。iv8 开源集成和打包分发的上游授权及条件见 [授权记录](../THIRD_PARTY_NOTICES.md#iv8-授权记录)。
