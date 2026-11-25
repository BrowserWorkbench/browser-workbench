---
name: browser-setup
description: Set up or diagnose Browser Workbench on a desktop, choose local Docker or an SSH server, and prepare the first browser environment. Use for installation, first use, or missing runtime dependencies.
---

Resolve `../../scripts/browserctl` relative to this skill. This desktop plugin runs commands on the control machine; installing it does not provision a Docker host or grant SSH access.

Use the [automatic task history workflow](references/task-history.md) for setup and diagnostics as soon as `browserctl` is runnable. Carry the same task ID into image preparation and session creation.

1. Run `browserctl --version`, `doctor --client`, and `target list`. Reuse an explicitly selected target or the saved default. If neither exists, ask whether the user wants Docker on this machine or on an SSH server. A local target always means the machine running browserctl, which may differ from the user's computer.
2. For local use, add a named `--transport local` target; Docker must run Linux containers. For remote use, add `--transport ssh --ssh-alias ALIAS`; the control machine needs an SSH client but does not need Docker. Use an existing SSH alias/configuration. Keep private keys in the user's SSH setup, never in the plugin or a chat message. The target host needs Docker and `python3`.
3. Run `--target NAME doctor` to verify the actual host and Docker daemon. A successful client check does not prove Docker or SSH connectivity. If SSH reports an unknown host key or authentication failure, explain the failure and let the user establish the normal SSH connection; do not disable host-key checking or replace running sessions.
4. Use `--mirror cn-ustc` for USTC HTTPS apt and Tsinghua PyPI at runtime. The default `global` profile uses the base Debian apt sources and official PyPI at runtime. Both profiles use official PyPI for image builds. [Mirror details](../browser-images/references/china-mirrors.md)
5. Reuse a compatible image on the selected Docker target. If it is missing, run `browserctl --target NAME image pull` without an image argument to try GHCR and Docker Hub in parallel on that host. Use the first image that passes the compatibility checks. If both sources fail, report both errors, ask the user to check the Docker target's network, and pause environment preparation. For SSH, this is the server's network. Use `image pull IMAGE` for a specifically requested source. Building from source is a separate option when the user requests it. See the [image workflow](../browser-images/SKILL.md).
6. Once the image is ready, run `python3 ../../scripts/download_cloakbrowser.py --target NAME` to prepare CloakBrowser for installation (resolve the path from this skill; pass `--image IMAGE` when selected). The command exits without creating a session. Diagnostics alone do not require a download. See [CloakBrowser installation and cache](../../docs/storage.md#cloakbrowser-安装), [third-party notices](../../THIRD_PARTY_NOTICES.md) and the [iv8 authorization record](../../THIRD_PARTY_NOTICES.md#iv8-授权记录).
7. When the user requested an environment, continue through [browser-capture](../browser-capture/SKILL.md) to create it and present the returned Markdown card, including persistence and actual access links. Pass `--project` with the user's project root. See [project and SSH storage](../../docs/storage.md). An install or diagnostic request by itself does not request a new container.

Detailed installation, upgrades, and removal: [installation guide](../../docs/installation.md). Use bundled helpers without global Python dependencies; Node.js and uv are optional until a selected analysis workflow requires them.

For HTTP request reproduction or TLS/HTTP fingerprint comparisons, use the adjacent [curl-cffi](../curl-cffi/SKILL.md). Existing sessions can run it without starting a browser or JsRpc; HTTP-only work does not require creating a browser environment.
