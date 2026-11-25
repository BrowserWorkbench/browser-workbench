# Mainland China downloads

`--mirror cn-ustc` selects USTC HTTPS endpoints for Debian apt, including security updates. `global` uses the base image's Debian apt settings. Both profiles use official PyPI during the image build. The runtime uv default is official PyPI for `global` and Tsinghua PyPI for `cn-ustc`. The mirror settings apply inside the image.

Node.js and npm come from the pinned `node:26.13.1-trixie-slim` base. apt installs Debian's `/usr/bin/python3` alongside uv-managed Python in `/opt/python`. Supervisord, supervisorctl, and websockify use the `/opt/venv` environment. `pyproject.toml` pins the direct Python dependencies. The build records resolved versions and hashes in its requirements file for installation and audit.

| Object | Source / setting | Caveat |
| --- | --- | --- |
| Debian with `cn-ustc` | https://mirrors.ustc.edu.cn/debian | Keep distro suites and signing key |
| Debian security with `cn-ustc` | https://mirrors.ustc.edu.cn/debian-security | Keep security updates |
| Build-time uv package index | https://pypi.org/simple | Both profiles |
| Runtime uv default index with `global` | https://pypi.org/simple | Official PyPI |
| Runtime uv default index with `cn-ustc` | https://pypi.tuna.tsinghua.edu.cn/simple | Tsinghua PyPI |

The current Dockerfile obtains Node and Caddy from Docker Hub, pinned uv from its GHCR image, managed Python from uv's upstream Python distributions, and noVNC from `https://github.com/novnc/noVNC/archive/refs/tags/v1.7.0.tar.gz`. These build downloads are not covered by apt/PyPI settings. CloakBrowser binaries are downloaded separately at runtime from official sources on the selected Docker host, never from the apt/PyPI mirror or a Workbench image. Transferring an image does not transfer this cache; a fresh target still needs access to the official download. Build on a target that can reach these sources; image save/SSH/load is also available when transferring images is acceptable to the user. Full offline builds and a custom mirror catalog are not implemented in this release.

[USTC Debian](https://mirrors.ustc.edu.cn/help/debian.html) · [Tsinghua PyPI](https://mirrors.tuna.tsinghua.edu.cn/help/pypi/)

构建镜像时，JsRpc 安装器按目标架构从上游固定版本的 GitHub Release 通过 HTTPS 下载 Linux 预编译二进制，原样安装到 `/opt/jsrpc/jsrpc`。此下载独立于 apt 和 uv 镜像源。运行时直接使用镜像中的二进制，已构建镜像可通过 save/SSH/load 迁移。
