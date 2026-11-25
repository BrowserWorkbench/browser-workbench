---
name: browser-capture
description: Run Chromium or CloakBrowser in a local or SSH Docker session, let the user operate noVNC, inspect HTTP/HTTPS/WebSocket flows, record the desktop on request, and export captures or video.
---

Use the plugin's `../../scripts/browserctl` (resolve relative to this skill directory) as the command entry point. Host control needs Python 3.12+ and SSH for remote targets. An SSH runtime host also needs `python3` for a standard-library loopback port check; capture dependencies run inside the image.

Use the [automatic task history workflow](../browser-setup/references/task-history.md) when starting, diagnosing, or finishing the capture task.

For standalone JavaScript execution, extracted functions, or browser-environment replay, prefer the adjacent [iv8 skill](../iv8/SKILL.md) for the first executable attempt. Keep live page inspection and interaction on this session's browser/CDP; respect an explicitly requested runtime.

For algorithm/signature recovery, dynamic cookies, environment diagnosis, JSVMP/AST, WASM/Worker or protocol analysis, use the adjacent [js-analysis skill](../js-analysis/SKILL.md). It binds evidence to this container's actual mapped CDP target and uses iv8 for independent replay.

Read `browserctl --help` and subcommand help for exact arguments. A session ID permanently selects its runtime host; never reinterpret it through the current default target.

For a new environment, list targets. Respect an explicitly selected target or the saved default. If neither exists, ask once whether the user wants their computer or an SSH server. “Local” means the machine executing browserctl; in a remote Codex task, do not present that machine as the user's computer. Add a local target or SSH alias with `target add`, then run `--target NAME doctor`. If the image is missing, use the image workflow; do not treat a missing image or failed SSH connection as a damaged running container.

Create a session with `--target NAME session start --project PATH`, using the user's project root on the control machine. Set `--remote-project` when the user specifies a server project. See [project and SSH storage](../../docs/storage.md) for defaults and shared caches. Session creation prepares CloakBrowser before starting the workbench. If the download fails, resolve the error and retry creation. Open a page with `browser open SESSION URL --browser chromium|cloakbrowser`. Use `browser install SESSION` to retry installation explicitly and `browser status SESSION` to inspect it. One browser can be active per session. If the window does not appear, inspect `/data/browser.log` in the session's container. Reuse the same session for its saved profile or create a new session for clean state.

After each `session start`, `resume`, or `recreate`, present the returned `markdown` environment card in the conversation as rendered Markdown (not a fenced code block). Its three sections are **访问入口**, **环境信息**, and **下一步**; persistence, the control project directory, host data directory, shared runtime cache and container paths belong in the same environment-information table. Keep the actual session identity, host, states and links. The default JSON retains existing session fields and `ui`, and adds `environment` plus `markdown`; `--format markdown` returns just the card. Refresh any session with `session info SESSION --format markdown`, including after opening a browser as part of initial setup, so the final card reflects the latest browser/CDP state. A launch request alone does not prove CDP readiness. If startup fails and a card is returned, present it with the failure instead of reporting a ready environment.

`session ui SESSION` retrieves `home`, `novnc`, `mitmweb` and `cdp` links. Present `home` as the primary “打开工作台” navigation entry and retain individual tool links. The home URL fragment carries credentials; preserve it exactly. The static page builds same-origin links and checks CDP readiness without starting or stopping the browser. noVNC includes `/novnc/vnc.html?autoconnect=1&resize=scale&path=%2Fnovnc%2Fwebsockify#password=...`; mitmweb includes `/mitmweb/?token=...`. Preserve the actual ports, query and fragment exactly, including ordinary `&` characters in the Markdown destination. Use the returned authenticated links rather than asking the user to enter a separate password or reusing example credentials. See [environment cards](references/environment-card.md) when adapting access information for the user's computer or an established SSH tunnel.

New sessions also return a `cdp` HTTP endpoint for MCP browser attachment after a browser is opened. Pass that URL to an existing-browser connection option, such as js-reverse `--browserUrl` or jshook `browser_attach.browserURL`. Host ports are allocated per session; do not assume host port 9222. Read [network debugging](references/network-debugging.md) for routing and lifecycle details.

All three services share one Caddy port; only container port 7070 is published. Use the current single-port image (default `browserworkbench/browser-workbench:0.7.0`); startup rejects incompatible images.

For SSH, creation prefers a gateway port free on both the server and the control host. Run `session tunnel SESSION` on the user's computer; it prefers that same port locally, rechecks availability, and stays in the foreground. Use `--port PORT` for an explicit local override. If the local port has since become occupied, the command chooses another free local port, keeps the server mapping, and prints updated authenticated links for every service. The selected local port is recorded on that control host for later `session info`/`ui` links; it does not confirm a connected tunnel. If the control host differs from the user's computer, creation cannot probe the user's computer in advance. `session ui` also supplies a manual SSH command and conditional `after_tunnel` links. Retrieve a separate password with `session credentials SESSION` only when requested; keep credentials out of unrelated status reports. Use noVNC for manual login/navigation and keep the capture running while waiting for the user's action.

Capture commands use `flows SESSION <command>`:

```sh
browserctl flows SESSION ls '~d example.com' --json
browserctl flows SESSION wait '~d example.com & ~m POST' --timeout 60
browserctl flows SESSION show FLOW_ID
browserctl flows SESSION resp FLOW_ID
browserctl export SESSION ./result.har --filter '~d example.com' --format har
```

Queries, search, wait and export are independent of mitmweb's UI filter. `wait` includes already captured matching responses and polls every 0.5 seconds; use a new session when only fresh traffic is wanted. `filter` explicitly changes the UI. `new` is retained for legacy capture-file rotation within one session and clears its in-memory view; it does not create a workbench session.

Use `upload SESSION FILE --kind addons|overrides` for local resources. It returns the target container path; uploading does not load code. Only for requested traffic modifications, load the addon with `flows SESSION set scripts '["/opt/workbench/capture_api.py","RETURNED_PATH"]'`. Preserve the capture API addon and record active changes. Read [network debugging](references/network-debugging.md) for replacement and CDP work.

`export` saves a snapshot in the session data directory, transfers it to the machine executing browserctl, and verifies SHA-256. Do not call a remote task's exported path a file on the user's computer. A `.mitm` is an application-flow archive, not raw PCAP. Report session/target, relevant filters, artifact path, remaining modifications and whether the session is still running. `browser close SESSION` gracefully closes only that session's browser. `session stop` preserves session data; `session resume` restarts the same container. Explicit `session recreate` replaces the owned container while retaining its data and CA; this is never an automatic response to SSH failure.

For requested screen recording, use `record start SESSION` (default **5 FPS**, H.264/yuv420p **MP4 with `-movflags +faststart`**, no audio). Recording is opt-in: creating/opening a browser must not automatically start it. `--fps` overrides the frame rate; `--duration SECONDS` optionally stops automatically. `record status SESSION` and `record list SESSION` return recording IDs and paths. Stop with `record stop SESSION`, wait for `completed`, then `record export SESSION RECORDING_ID ./video.mp4`. This records the container's entire desktop, including manual noVNC interactions, independently of which browser engine is active.

Video lives in the container at `/data/recordings`. While recording/finalizing, `.partial.mp4` is not a completed artifact and cannot be exported. Graceful session stop/recreate finalizes video before closing the browser/desktop. Do not kill FFmpeg to stop a normal recording: MP4 needs finalization for playback and faststart. After a forced stop or crash, report `failed`/`interrupted` and preserve the partial file/log; never describe it as a completed video. Export verifies SHA-256 and reports the actual destination host/path. Resume a stopped session before listing or exporting its recordings.

仅当用户明确需要把页面中的某个 JavaScript 函数导出为外部 RPC/HTTP 调用时，使用相邻 [jsrpc](../jsrpc/SKILL.md)。普通浏览、抓包、CDP 分析与 iv8 执行保持本技能原有流程，不启动或注入 JsRpc。

HTTP 客户端请求复现及 TLS／HTTP 指纹差异使用相邻 [curl-cffi](../curl-cffi/SKILL.md)。直连验证客户端指纹，显式 capture 路径用于 mitmproxy 内容调试；不自动改变已有浏览器代理，也不因此启动 JsRpc。
