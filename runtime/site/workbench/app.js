"use strict";

const byId = (id) => document.getElementById(id);
const origin = window.location.origin;
byId("origin").textContent = origin;
byId("cdp-address").value = origin;

// Fragments never travel in HTTP requests. Keep credentials in this tab's URL
// and memory only: no embedded runtime secrets, cookies, or browser storage.
function prepareLinks() {
  const credentials = new URLSearchParams(window.location.hash.slice(1));
  const desktop = new URL("/novnc/vnc.html", origin);
  desktop.search = new URLSearchParams({
    autoconnect: "1",
    resize: "scale",
    path: "/novnc/websockify",
  });
  const capture = new URL("/mitmweb/", origin);
  if (credentials.get("vnc"))
    desktop.hash = new URLSearchParams({ password: credentials.get("vnc") })
      .toString()
      .replaceAll("+", "%20");
  if (credentials.get("mitm")) capture.searchParams.set("token", credentials.get("mitm"));
  byId("novnc-link").href = desktop.href;
  byId("mitmweb-link").href = capture.href;
  const rpc = new URL("/jsrpc/", origin);
  if (credentials.get("rpc")) rpc.hash = new URLSearchParams({ token: credentials.get("rpc") });
  byId("jsrpc-link").href = rpc.href;
  byId("credential-note").textContent =
    credentials.get("vnc") && credentials.get("mitm")
      ? "访问凭据已随入口链接载入，直接打开桌面或抓包界面即可。各工具将在新标签页中打开。"
      : "从环境信息卡中的「打开工作台」进入，可自动携带访问凭据；直接打开工具也可以手动登录。";
}
prepareLinks();
window.addEventListener("hashchange", prepareLinks);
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
