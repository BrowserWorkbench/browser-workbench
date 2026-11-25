---
name: browser-images
description: Build, archive, verify and transfer Browser Workbench Docker images between local and SSH targets, including mainland China mirror configuration.
---

Use the plugin's `../../scripts/browserctl`, resolving from this skill directory. Follow the [automatic task history workflow](../browser-setup/references/task-history.md) for the image task. Inspect `target list` and `--target NAME doctor`. Build and runtime targets are independent. A user operating only an SSH target does not need local Docker.

Supported operations:

```sh
browserctl --target server image pull
browserctl --target builder image build --platform linux/amd64
browserctl --target builder image save browserworkbench/browser-workbench:0.7.0 ./image.tar
browserctl --target server image load ./image.tar
browserctl --target builder image transfer browserworkbench/browser-workbench:0.7.0 --to server --archive ./image.tar
browserctl --target server session start --project /absolute/project
```

For the default published image, `image pull` without an image argument races the same version from GHCR and Docker Hub on the selected execution host. The first completed pull passing the existing architecture/storage/gateway checks wins; the other pull is stopped. The result reports the actual source and tags its immutable image ID with the default local name `browserworkbench/browser-workbench:0.7.0`, so normal session creation and runtime downloads work regardless of the winner. The remote GHCR address retains its `ghcr.io/` prefix. An unavailable or unauthenticated source does not prevent the other from succeeding. Both failures are reported without falling back to an older version. Explicit `image pull IMAGE` keeps a single requested source. Reuse an existing matching image when available; image pulls use the target host's registry credentials.

When this workflow creates, resumes or recreates a browser environment, present its returned `markdown` card as rendered Markdown. Keep access, environment information (including data persistence), and next steps together. Follow the [environment card access rules](../browser-capture/references/environment-card.md) for local hosts and SSH tunnels; a build or transfer alone does not create an environment card.

The build command sends an allowlisted source archive to the build host. Select the runtime platform; cross-build execution requires a capable builder/emulation. For the bundled checkout the source root is detected automatically; an installed Python wheel requires `image build --source PATH_TO_PLUGIN`.

`image save` creates a tar and adjacent `.json` manifest containing SHA-256, image ID and architecture on the machine executing browserctl. `load` verifies the archive before uploading, checks runtime architecture, and verifies the loaded image ID. Transfers use SSH and retain the local archive; if interrupted, retry `image load` using that archive. This release retries the load from the beginning, not byte-level resumption. Do not overwrite an existing archive.

Use an image built from the current single-port Dockerfile (default local name `browserworkbench/browser-workbench:0.7.0`). Default builds include Chromium, iv8 0.1.4, pinned JsRpc 1.099 and the CloakBrowser Python wrapper. JsRpc processes stay disabled until the user requests a page-function export. Its official binary and vendor client retain GPL-3.0 notices and corresponding-source review. Never bake the CloakBrowser binary into any image layer. Image save/load checks every layer for known CloakBrowser binary/cache paths and refuses old bundled images. See the [iv8 authorization record](../../THIRD_PARTY_NOTICES.md#iv8-授权记录) for its maintainer-confirmed redistribution scope and evidence. Startup checks `io.browser-workbench.network=single-port-v2`. Prefer an existing matching image or explicit pull/build. Container startup never implicitly builds or pulls.

Handle session data and browser caches separately from image transfers. For test sessions, set `--project` to the user's project root. See [project and SSH storage, shared caches, and migration](../../docs/storage.md).

Use `--mirror cn-ustc` when the target needs USTC HTTPS apt and Tsinghua PyPI at runtime. See [mirror configuration](references/china-mirrors.md). Diagnose the failed download source rather than disabling TLS checks. Build success does not prove browser health: start a separate session, verify its health and capture a known HTTPS page. Report tested platform and any unverified target/platform explicitly.
