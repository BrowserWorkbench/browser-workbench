"use strict";
const byId = (id) => document.getElementById(id);
async function refresh() {
  const token = new URLSearchParams(location.hash.slice(1)).get("token");
  if (!token) {
    byId("rpc-status").textContent = "尚未载入访问凭据，请从环境信息卡中的 JsRpc 入口打开。";
    return;
  }
  try {
    const response = await fetch("/jsrpc/api/status", {
      headers: { Authorization: "Bearer " + token },
      cache: "no-store",
      signal: AbortSignal.timeout(4000),
    });
    if (!response.ok)
      throw new Error(
        response.status === 401
          ? "访问凭据无效，请刷新环境信息后重新进入。"
          : "服务未启用或暂不可用。"
      );
    const info = await response.json();
    byId("rpc-status").textContent =
      "JsRpc " +
      (info.version || "版本未知") +
      " · " +
      (info.service === "running" ? "服务已启用" : "服务暂不可用");
    byId("clients").replaceChildren();
    byId("empty").hidden = info.clients.length > 0;
    for (const client of info.clients) {
      const article = document.createElement("article");
      article.className = "tool";
      const title = document.createElement("h2");
      title.textContent = client.state === "ready" ? "页面已连接" : "需要重新连接";
      const url = document.createElement("p");
      url.className = "rpc-url";
      url.textContent = client.url;
      const id = document.createElement("code");
      id.textContent = client.client_id;
      const actions = document.createElement("p");
      actions.className = "description";
      actions.textContent = client.actions.length
        ? "已导出：" + client.actions.join("、")
        : "尚未注册函数";
      const reason = document.createElement("p");
      reason.className = "detail";
      reason.textContent = client.reason || "";
      article.append(title, url, id, actions, reason);
      byId("clients").append(article);
    }
  } catch (error) {
    byId("rpc-status").textContent = error.message;
  }
}
byId("refresh").addEventListener("click", refresh);
window.addEventListener("hashchange", refresh);
refresh();
