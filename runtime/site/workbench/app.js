"use strict";

const byId = (id) => document.getElementById(id);
const origin = window.location.origin;
byId("origin").textContent = origin;
byId("cdp-address").value = origin;

// Read the card's credentials from the fragment. Manual edits live only in this page.
let credentials = new URLSearchParams(window.location.hash.slice(1));
const dialog = byId("credentials-dialog");
const form = byId("credentials-form");
const vncInput = byId("vnc-password");
const mitmInput = byId("mitm-token");
let openAfterSave = null;

function setToolLink(service, url) {
  const link = byId(service + "-link");
  if (url) link.href = url.href;
  else link.removeAttribute("href");
  link.hidden = !url;
  byId(service + "-unlock").hidden = Boolean(url);
}

function prepareLinks() {
  const vnc = credentials.get("vnc");
  const mitm = credentials.get("mitm");
  const desktop = new URL("/novnc/vnc.html", origin);
  desktop.search = new URLSearchParams({
    autoconnect: "1",
    resize: "scale",
    path: "/novnc/websockify",
  });
  const capture = new URL("/mitmweb/", origin);
  // noVNC decodes fragment values with decodeURIComponent, including literal spaces.
  if (vnc) desktop.hash = new URLSearchParams({ password: vnc }).toString().replaceAll("+", "%20");
  if (mitm) capture.searchParams.set("token", mitm);
  setToolLink("novnc", vnc && desktop);
  setToolLink("mitmweb", mitm && capture);
  const rpc = new URL("/jsrpc/", origin);
  if (credentials.get("rpc")) rpc.hash = new URLSearchParams({ token: credentials.get("rpc") });
  byId("jsrpc-link").href = rpc.href;
  byId("credential-note").textContent = vnc && mitm ? "凭据已就绪" : "设置凭据";
}
prepareLinks();
window.addEventListener("hashchange", () => {
  if (dialog.open) dialog.close();
  credentials = new URLSearchParams(window.location.hash.slice(1));
  prepareLinks();
});

function openCredentials(service = null) {
  openAfterSave = service;
  byId("vnc-field").hidden = service === "mitmweb";
  byId("mitm-field").hidden = service === "novnc";
  vncInput.required = service === "novnc";
  mitmInput.required = service === "mitmweb";
  vncInput.value = credentials.get("vnc") || "";
  mitmInput.value = credentials.get("mitm") || "";
  const titles = { novnc: "noVNC 访问密码", mitmweb: "mitmweb 访问令牌" };
  byId("credentials-title").textContent = titles[service] || "访问凭据";
  byId("credentials-save").textContent = service ? "保存并打开" : "保存";
  dialog.showModal();
  (service === "mitmweb" ? mitmInput : vncInput).focus();
}

byId("credentials-open").addEventListener("click", () => openCredentials());
byId("novnc-unlock").addEventListener("click", () => openCredentials("novnc"));
byId("mitmweb-unlock").addEventListener("click", () => openCredentials("mitmweb"));
byId("credentials-close").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => form.reset());
form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (openAfterSave !== "mitmweb") credentials.set("vnc", vncInput.value);
  if (openAfterSave !== "novnc") credentials.set("mitm", mitmInput.value);
  prepareLinks();
  dialog.close();
  if (openAfterSave) {
    const link = byId(openAfterSave + "-link");
    link.focus();
    link.click();
  }
});
// Preserve the authenticated entry when clicking the brand.
document.querySelector(".brand").addEventListener("click", (event) => {
  event.preventDefault();
  window.scrollTo({ top: 0, behavior: "auto" });
});

byId("copy-cdp").addEventListener("click", async () => {
  let copied = false;
  try {
    await navigator.clipboard.writeText(origin);
    copied = true;
  } catch {
    byId("cdp-address").focus();
    byId("cdp-address").select();
    copied = document.execCommand("copy");
  }
  byId("copy-cdp").textContent = copied ? "已复制" : "请手动复制";
  byId("copy-feedback").textContent = copied ? "CDP 地址已复制" : "地址已选中，请手动复制";
  window.setTimeout(() => {
    byId("copy-cdp").textContent = "复制";
  }, 2000);
});

async function checkBrowser() {
  try {
    const response = await fetch("/json/version", {
      cache: "no-store",
      signal: AbortSignal.timeout(4000),
    });
    if (!response.ok) throw new Error("CDP unavailable");
    const version = await response.json();
    if (!version.webSocketDebuggerUrl) throw new Error("CDP not ready");
    byId("cdp-status").dataset.state = "ready";
    byId("cdp-status-text").textContent = "浏览器已就绪，可连接";
    byId("cdp-status").title = version.Browser || "";
  } catch {
    byId("cdp-status").dataset.state = "waiting";
    byId("cdp-status-text").textContent = "CDP 未就绪，请确认浏览器已启动";
    byId("cdp-status").removeAttribute("title");
  }
}
checkBrowser();
window.setInterval(() => {
  if (!document.hidden) checkBrowser();
}, 10000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) checkBrowser();
});
