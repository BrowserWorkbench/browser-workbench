# Browser Workbench

<img align="right" src="assets/icon.svg" width="144" height="144" alt="Browser Workbench logo">

[简体中文](README.md) · [Quick start](#quick-start) · [Features](#features) · [Data storage](#data-storage) · [Documentation and releases](#documentation-and-releases) · [Contact](#contact)

Browser Workbench is a **ChatGPT / Codex desktop plugin** and an **open-source browser workbench for web scraping engineers**. Run a browser “cloud computer” in Docker on your machine or on your own SSH server. From the conversation, you can operate the browser, inspect network traffic, analyze JavaScript, reproduce requests, and export your results.

[![GitHub releases and downloads](https://img.shields.io/badge/GitHub-Releases-24292f?style=flat-square&logo=github&logoColor=white)](https://github.com/BrowserWorkbench/browser-workbench/releases)
[![GHCR image](https://img.shields.io/badge/GHCR-Image-0969da?style=flat-square&logo=github&logoColor=white)](https://github.com/orgs/BrowserWorkbench/packages/container/package/browser-workbench)
[![Docker Hub image](https://img.shields.io/badge/Docker_Hub-Image-2496ed?style=flat-square&logo=docker&logoColor=white)](https://hub.docker.com/r/browserworkbench/browser-workbench/tags)
[![MIT license](https://img.shields.io/badge/License-MIT-287a45?style=flat-square&logo=opensourceinitiative&logoColor=white)](LICENSE)
[![Supports macOS and Linux](https://img.shields.io/badge/macOS%20%7C%20Linux-4493F8?style=flat-square)](docs/installation.md#先选择执行位置)
[![LINUX DO](https://img.shields.io/badge/Community-LINUX%20DO-ffb000?style=flat-square)](https://linux.do/)

## Quick start

### Install the plugin

#### Ask ChatGPT or Codex to install it

Paste this prompt into a desktop conversation that can run commands on your computer.

```text
Install and enable Browser Workbench from the BrowserWorkbench/browser-workbench GitHub repository.
Reuse an existing installation. Follow the plugin's browser-setup workflow and stop before creating an environment.

1. Use the target I specify, or use my configured default. If neither is available, ask me to choose local Docker or an SSH server.
2. Use the plugin's browserctl to run doctor --client and --target NAME doctor, replacing NAME with the selected target.
   Install missing dependencies and check again. If I need to sign in or grant access, tell me what to do.
3. Reuse a compatible image on the Docker host. If it is missing, pull from GHCR and Docker Hub in parallel
   and use the first image that passes the compatibility check. If both pulls fail, stop, report both errors,
   and ask me to check the Docker host's network connection.
4. From the plugin directory, run python3 scripts/download_cloakbrowser.py --target NAME.
   Reuse the target's cache or complete the download, then confirm that cloakbrowser.status is ready.

Report the plugin version and whether it is enabled, the selected target, the dependency check results,
the image source and architecture, and the CloakBrowser version and cache path.
```

#### Manual installation

Run these commands in the terminal of a Codex client with plugin support. In ChatGPT desktop, use the plugin installation option if your client offers it.

```bash
codex plugin marketplace add BrowserWorkbench/browser-workbench
codex plugin add browser-workbench@browser-workbench
```

Alternatively, run the first command, restart the client, and select **Browser Workbench** in the plugin directory to install it. [Installation guide](docs/installation.md)

### Choose where to run containers

The computer running the plugin (the control machine) needs Python 3.12+ and Git for installation from GitHub. Install Docker on the machine that will run the containers and configure it to run Linux containers.

| Run location | What you need | How to connect |
| --- | --- | --- |
| **Local Docker** | Install and start Docker on the control machine. | Open the local address shown in the session details. |
| **SSH server** | Install Docker and `python3` on the server and configure SSH access from the control machine. | Start the SSH tunnel on your computer and open the address it reports. |

Workbench first looks for a compatible image on the selected Docker host. If the image is missing, run the following command from the full plugin directory or a source checkout. Replace `NAME` with a configured target name. The Docker host pulls from GHCR and Docker Hub in parallel and uses the first compatible image.

```bash
python3 scripts/browserctl --target NAME image pull
```

If both pulls fail, check the Docker host's network connection. You can also build the image from source on the selected host. [Build from source](docs/installation.md#手动从源码构建镜像) · [Configure a target](docs/installation.md#本机或-ssh-服务器)

### Create your first environment

Open your project directory, start a new conversation, and copy the prompt for your Docker host.

**Local Docker**

> Use Browser Workbench to check local dependencies and prepare the image. Create a Chromium capture environment in the current project, open example.com, and show me the workbench address, service status, and where the data is saved.

**SSH server**

> Use Browser Workbench to check the server configured as SSH alias my-server and prepare the image there. Create a Chromium capture environment on that server and give me the SSH tunnel command, the workbench address, and the full environment details.

Replace `my-server` with your SSH alias. Once the environment is ready, the session details list the Docker host, access address, service status, and session directory. [Usage guide](docs/usage.md)

## Features

The **noVNC desktop, mitmweb traffic inspector, and Chrome DevTools Protocol (CDP)** share a single port. By default, the gateway listens on the Docker host's loopback interface.

| Task | What you can do |
| --- | --- |
| **Operate the browser** | Use Chromium or CloakBrowser through noVNC, or connect automation tools over CDP. |
| **Inspect and export traffic** | Query, filter, or wait for HTTP, HTTPS, and WebSocket flows. Export and verify HAR or mitm files. |
| **Analyze and reproduce JavaScript** | Inspect page behavior with CDP, hooks, and AST tools. Use iv8 to reproduce function calls, replay scripts offline, and compare execution environments. |
| **Reproduce HTTP requests** | Use curl_cffi by default or the optional requests-go client with Go/uTLS. Reproduce browser TLS fingerprints, save snapshots, and compare ClientHello messages. |
| **Export page functions** | Start JsRpc on demand, select a page and a function, and generate a client with credentials scoped to that function. |
| **Record the desktop** | Record on demand at 5 FPS by default. Recordings are video-only H.264 MP4 files with `+faststart`. |
| **Build and transfer images** | Build, save, and verify images, or transfer an image over SSH and import it on another Docker host. |

The image includes the CloakBrowser Python wrapper. When Workbench creates an environment, it checks the Docker host's shared cache and downloads the browser binary from the official source if needed. You can also download it in advance. [Download and cache details](docs/installation.md#创建第一个环境)

## Data storage

| Data | Default location |
| --- | --- |
| Local environment | `sessions/<ID>/` in the current project |
| SSH environment | `~/.BrowserWorkbench/sessions/<ID>/` in the SSH user's home directory on the server |
| Environment with a specified remote project | `sessions/<ID>/` in that project on the server |
| Shared CloakBrowser cache | `~/.BrowserWorkbench/runtimes/cloakbrowser/` on the Docker host |

Each environment has its own browser profile, proxy certificates, captures, and recordings. Stopping the container preserves these files so you can resume or recreate the session. Image archives let you transfer images between hosts. Session data stays in the directories listed above. Check captures, profiles, and recordings for private information before sharing them. [Storage guide](docs/storage.md) · [Privacy](PRIVACY.md)

## Documentation and releases

| Topic | Guide |
| --- | --- |
| Installation, updates, and SSH setup | [Installation guide](docs/installation.md) |
| Session management, traffic capture, recording, and export | [Usage guide](docs/usage.md) |
| Exporting page functions | [JsRpc](docs/jsrpc.md) |
| HTTP requests and fingerprint comparisons | [curl_cffi](docs/curl-cffi.md) · [requests-go](docs/requests-go.md) |
| Debian apt and uv package mirrors | [Mirror configuration](skills/browser-images/references/china-mirrors.md) |
| Development, testing, and releases | [Contributing](CONTRIBUTING.md) · [Testing](docs/testing.md) · [Release guide](docs/releasing.md) |

Plugin packages and source archives are available on GitHub Releases. Container images are distributed through GHCR and Docker Hub. Check the release tags for available versions and architectures. [GitHub Releases](https://github.com/BrowserWorkbench/browser-workbench/releases) · [GHCR](https://github.com/orgs/BrowserWorkbench/packages/container/package/browser-workbench) · [Docker Hub](https://hub.docker.com/r/browserworkbench/browser-workbench/tags)

## License and acknowledgements

KingFalse maintains Browser Workbench. The project's own code is licensed under the MIT License. Third-party components retain their respective licenses. The notices and image documentation list their terms, sources, and distribution methods. [MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Image sources](docs/image-sources.md) · [Report a security issue](SECURITY.md)

Thanks to the [LINUX DO](https://linux.do/) community for sharing open-source projects and development tips.

- **CloakBrowser** provides an optional browser. The Docker host downloads the binary from official sources. [CloakBrowser](https://github.com/CloakHQ/CloakBrowser) · [Upstream reply](https://github.com/CloakHQ/CloakBrowser/issues/599#issuecomment-6181714140)
- **mitmproxy and mitmweb** provide the proxy, traffic capture, and web interface for inspecting flows. [mitmproxy](https://github.com/mitmproxy/mitmproxy)
- **iv8 Community** runs JavaScript offline. Thanks to HanZzzzz000 for permitting integration with this open-source project and distribution in the image. [iv8](https://github.com/HanZzzzz000/iv8) · [Upstream permission](https://github.com/HanZzzzz000/iv8/issues/39#issuecomment-6310786519)
- **JsRpc** lets users export page functions on demand. [JsRpc](https://github.com/jxhczhl/JsRpc)
- **curl_cffi Community Edition and curl-impersonate** provide the default HTTP client and support for browser transport fingerprints. Thanks to lexiforest for confirming that this project can use curl_cffi. [Upstream reply](https://github.com/lexiforest/curl_cffi/issues/892#issuecomment-6312317527)
- **requests-go, its Go core, and uTLS** provide an optional Go networking stack and support for TLS comparisons. [requests-go](https://github.com/wangluozhe/requests-go) · [Go core](https://github.com/wangluozhe/requests) · [uTLS](https://github.com/refraction-networking/utls)
- **Babel** provides AST parsing, traversal, and code generation. [Babel](https://babeljs.io/)

The JavaScript analysis tools draw on methods from the following projects. Browser Workbench maintains its own implementations. [xbsReverseSkill](https://github.com/lwjjike/xbsReverseSkill/tree/5688300f0f94ceda20fdf7f7ba2dde6899ec6064) · [js-env-patcher](https://github.com/zhizhuodemao/js-env-patcher/tree/7b92af9a480f5af0875a2e27134a3082e53f0be9) · [reverse-skill](https://github.com/715494637/reverse-skill/tree/a3e116e3c0c57075a096db696240fed20b73cfa6)

## Contact

Scan the QR code to add me on WeChat, or get in touch by email. [Send an email](mailto:browserworkbench@gmail.com)

<p>
  <a href="assets/WechatQR.jpg"><img src="assets/WechatQR.jpg" width="260" alt="WeChat contact QR code"></a>
</p>
