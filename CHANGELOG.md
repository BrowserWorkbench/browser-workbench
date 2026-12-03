# Changelog

## 0.7.1

- Workbench sessions on macOS Docker hosts mount the system font directory read-only. A target can use a custom font directory or disable the mount. SSH sessions use the remote host’s fonts.
- CloakBrowser selects its desktop profile from the Docker host OS. macOS targets use the `mba-m3-13` preset with a 1470×956 screen and 16 GB of device memory. Other targets keep the Windows profile.
- The responsive environment dashboard groups browser and developer tools in a compact, cover-free layout. Session-card links open noVNC and mitmweb with the appropriate credentials. When opening the gateway directly, users can enter credentials for either tool in the current page.

## 0.7.0 — Initial public release

- Run Browser Workbench as a ChatGPT or Codex desktop plugin or through its standalone CLI. Choose local Docker or Docker on an SSH server.
- Operate Chromium or CloakBrowser through a single gateway for noVNC, mitmweb and CDP. Capture browser traffic, export results and record the desktop on demand.
- Analyze JavaScript with CDP, Babel and iv8. Replay HTTP requests with curl_cffi or requests-go, and export page functions on demand with JsRpc.
- Build images from source on the selected host, or reuse a compatible published image when available. Download CloakBrowser separately into the target host's shared cache.
- Keep profiles, certificates, captures and recordings in persistent session directories. Save, verify and transfer images separately from session data.
