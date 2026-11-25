"""Live environment descriptions and the Markdown card used by the capture skill."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import json
from pathlib import Path
import shlex
import socket
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import access, sessions, rpc
from .config import WorkbenchError

PATHS = {
    "浏览器配置与登录状态": "/data/profiles",
    "抓包文件": "/data/captures",
    "导出文件": "/data/exports",
    "桌面录像": "/data/recordings",
    "抓包证书": "/data/ca",
    "扩展脚本": "/data/addons",
    "替换资源": "/data/overrides",
    "HTTP 请求结果（按需生成）": "/data/http",
}
BROWSERS = {"chromium": "Chromium", "cloakbrowser": "CloakBrowser"}
RECOVERABLE = (WorkbenchError, OSError, ValueError, KeyError, IndexError, TypeError)


def timestamp(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
    return value or "未记录"


def snapshot(session, event="info", store=None):
    """Saved identity only: a failed refresh must never manufacture ready links."""
    return {
        "schema_version": 2,
        "event": event,
        "observed_at": timestamp(datetime.now().timestamp()),
        "id": session["id"],
        "name": session["container"],
        "target_name": session["target_name"],
        "transport": session["target"]["transport"],
        "hostname": session["host"].get("hostname", "未记录"),
        "control_hostname": socket.gethostname(),
        "created_at": timestamp(session.get("created_at")),
        "image": {"tag": session["image"], "id": None, "platform": None},
        "container_status": "unknown",
        "container_created_at": None,
        "services": dict.fromkeys(("novnc", "mitmweb", "cdp"), "unknown"),
        "browser": {"status": "unknown", "engine": None, "available": []},
        "rpc": {"service": "unknown", "clients": []},
        "http_client": {"status": "unknown"},
        "http_go_client": {"status": "unknown"},
        "storage": {
            **session.get("storage", {}),
            "volume": session.get("volume"),
            "local_project": session.get("project"),
            "mount_verified": False,
            "cache_mount_verified": False,
            "paths": PATHS.copy(),
        },
        "access": {"status": "unconfirmed", "links": {}, "ports": {}, "local_port": None},
        "notes": [],
        "command_prefix": ["browserctl", *(["--home", str(store.root)] if store else [])],
    }


def collect(store, session_id, event="info"):
    session, ex = sessions.bound(store, session_id)
    data = sessions.owned_container(ex, session)
    report = snapshot(session, event, store)
    report["container_status"] = data["State"].get(
        "Status", "running" if data["State"]["Running"] else "stopped"
    )
    report["container_created_at"] = data.get("Created")
    report["image"]["id"] = data.get("Image")
    layout = session.get("storage")
    report["storage"]["mount_verified"] = any(
        (
            (mount.get("Type") == "bind" and mount.get("Source") == layout["data"])
            if layout
            else (mount.get("Type") == "volume" and mount.get("Name") == session["volume"])
        )
        and mount.get("Destination") == "/data"
        and mount.get("RW", False)
        for mount in data.get("Mounts", [])
    )
    if layout:
        report["storage"]["cache_mount_verified"] = any(
            mount.get("Type") == "bind"
            and mount.get("Source") == layout["cloakbrowser_cache"]
            and mount.get("Destination") == "/cache/cloakbrowser"
            and mount.get("RW")
            for mount in data.get("Mounts", [])
        )
    try:
        # Tags can move after creation; inspect the image actually used by this container.
        image = json.loads(ex.docker("image", "inspect", data["Image"]).stdout)[0]
        report["image"]["platform"] = image["Os"] + "/" + image["Architecture"]
    except RECOVERABLE:
        report["notes"].append("镜像架构未能读取。")
    ui = {}
    if not data["State"]["Running"]:
        report["services"] = dict.fromkeys(report["services"], "stopped")
        report["browser"]["status"] = "stopped"
        report["access"]["status"] = "unavailable"
    else:
        try:
            result = ex.docker(
                "exec",
                "-i",
                session["container"],
                "python3",
                "-",
                input=Path(__file__).with_name("environment_probe.py").read_bytes(),
                timeout=15,
            )
            probe = json.loads(result.stdout)
            report["services"] = probe["services"]
            report["browser"] = probe["browser"]
            report["rpc"] = probe.get("rpc", report["rpc"])
            report["http_client"] = probe.get("http_client", report["http_client"])
            report["http_go_client"] = probe.get("http_go_client", report["http_go_client"])
        except RECOVERABLE:
            report["notes"].append("服务状态未能确认，可重新运行 session info 刷新。")
        try:
            ports = sessions.endpoints(data)
            session["ports"] = ports
            report["access"]["ports"] = ports
            report["access"]["local_port"] = access.client_port(session, ports)
            ui = access.describe(ex, session, ports)
            report["access"].update(
                status="tunnel_unconfirmed" if report["transport"] == "ssh" else "host_local",
                links=ui.get("after_tunnel", ui),
            )
            if "run_tunnel_on_user_computer" in ui:
                report["access"]["tunnel_command"] = ui["run_tunnel_on_user_computer"]
            if report["rpc"]["service"] == "running":
                rpc_link = rpc.ui(store, session_id)
                if rpc_link.get("ok"):
                    report["access"]["links"]["jsrpc"] = rpc_link["url"]
                    # Only an explicitly enabled RPC session adds this optional
                    # credential to the authenticated navigation link.
                    links = report["access"]["links"]
                    if links.get("home"):
                        home = urlsplit(links["home"])
                        credentials = dict(parse_qsl(home.fragment))
                        credentials["rpc"] = dict(parse_qsl(urlsplit(rpc_link["url"]).fragment))[
                            "token"
                        ]
                        links["home"] = urlunsplit((*home[:4], urlencode(credentials)))
        except RECOVERABLE:
            report["notes"].append("访问入口未能确认，可重新运行 session info 刷新。")
    return {**session, "ui": ui, "environment": report, "markdown": render(report)}


def describe(store, session, event="info"):
    """Presentation errors do not turn an already successful start into a failure."""
    try:
        return collect(store, session["id"], event)
    except RECOVERABLE as exc:
        report = snapshot(session, event, store)
        report["notes"].append(
            "环境信息刷新失败，以下仅为已保存的身份信息；运行状态和访问入口待确认。"
        )
        report["notes"].append(str(exc))
        return {**session, "ui": {}, "environment": report, "markdown": render(report)}


def failure(session, event, error, store=None):
    report = snapshot(session, event, store)
    report["error"] = str(error)
    report["notes"].append("以下为已保存的环境记录，容器与数据卷是否已创建需进一步检查。")
    return {**session, "ui": {}, "environment": report, "markdown": render(report)}


def cell(value):
    return (
        html.escape(str(value), quote=False)
        .replace("\n", " ")
        .replace("\r", " ")
        .replace("|", "&#124;")
        .replace("`", "&#96;")
        .replace("*", "&#42;")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
    )


def code(value):
    return "`" + cell(value) + "`"


def display_time(value):
    try:
        return datetime.fromisoformat(value).isoformat(sep=" ", timespec="seconds")
    except (ValueError, TypeError):
        return value or "未记录"


def render(report):
    event = report["event"]
    services = report["services"]
    ready = all(services[key] == "ready" for key in ("novnc", "mitmweb"))
    stopped = report["container_status"] in {"stopped", "exited", "created", "dead"}
    titles = {
        "start": "浏览器环境已创建",
        "resume": "浏览器环境已恢复",
        "recreate": "浏览器环境已重建",
        "info": "浏览器环境信息",
    }
    if report.get("error"):
        title = "🔴 " + {
            "start": "浏览器环境创建失败",
            "resume": "浏览器环境恢复失败",
            "recreate": "浏览器环境重建失败",
        }.get(event, "环境操作失败")
    else:
        title = ("🟢 " if ready else "⚪ " if stopped else "🟡 ") + titles.get(
            event, titles["info"]
        )
    location = "SSH 服务器" if report["transport"] == "ssh" else "当前执行主机（local）"
    browser = report["browser"]
    browser_status = {
        "ready": "已就绪",
        "running": "运行中（CDP 未就绪）",
        "starting": "启动中",
        "not_started": "尚未启动",
        "stopped": "已停止",
        "unknown": "状态未确认",
    }.get(browser["status"], "状态未确认")
    engine = BROWSERS.get(browser["engine"], "浏览器")
    service_text = (
        "容器服务已就绪" if ready else "容器未运行" if stopped else "容器服务未完全就绪或状态未确认"
    )
    lines = [
        f"## {title}",
        "",
        f"> **运行位置：{location} {code(report['hostname'])}**  ",
        f"> {service_text}，{engine}{browser_status}。",
        "",
        "### 🖥️ 访问入口",
        "",
        "| 入口 | 状态 | 操作 |",
        "|---|---|---|",
    ]
    states = {
        "ready": "🟢 就绪",
        "waiting": "⚪ 等待浏览器启动",
        "unavailable": "🔴 暂不可用",
        "unknown": "🟡 状态未确认",
        "stopped": "⚪ 已停止",
    }
    links = report["access"]["links"]
    if links.get("home") and ready:
        lines.append(f"| **环境导航 · 首页** | 🟢 就绪 | [打开工作台]({links['home']}) |")
    if links.get("jsrpc") and report.get("rpc", {}).get("service") == "running":
        lines.append(f"| **函数导出 · JsRpc** | 🟢 已启用 | [查看导出函数]({links['jsrpc']}) |")
    for key, label, action in [
        ("novnc", "远程桌面 · noVNC", "打开远程桌面"),
        ("mitmweb", "抓包界面 · mitmweb", "打开抓包界面"),
        ("cdp", "自动化连接 · CDP", "连接地址"),
    ]:
        state = services[key]
        url = links.get(key)
        operation = f"[{action}]({url})" if state == "ready" and url else "—"
        if key == "cdp":
            if state == "ready" and url:
                operation = code(url)
            elif state == "waiting":
                operation = "启动后提供连接地址"
        lines.append(f"| **{label}** | {states.get(state, states['unknown'])} | {operation} |")
    access_status = report["access"]["status"]
    if access_status == "tunnel_unconfirmed":
        connection = "🟡 SSH 隧道尚未确认。上述链接仅在用户电脑建立对应隧道后可用。"
    elif access_status == "host_local":
        connection = (
            f"链接适用于 {code(report['hostname'])} 的本机回环地址；从其他电脑访问需要转发。"
        )
    elif access_status == "unavailable":
        connection = "⚪ 容器未运行，访问入口不可用。"
    else:
        connection = "🟡 访问入口尚未确认。"
    lines += [
        "",
        f"**连接状态：** {connection}",
        "",
        "### 📋 环境信息",
        "",
        "| 项目 | 内容 |",
        "|---|---|",
    ]
    storage = report["storage"]
    items = [
        ("环境名称", code(report["name"])),
        ("环境 ID", code(report["id"])),
        ("运行目标", code(report["target_name"]) + " · " + report["transport"].upper()),
        ("实际主机", code(report["hostname"])),
        ("创建时间", code(display_time(report["created_at"]))),
        ("容器镜像", code(report["image"]["tag"])),
        ("镜像架构", code(report["image"]["platform"] or "未确认")),
        ("当前浏览器", (engine + " · " if browser["engine"] else "") + browser_status),
        (
            "已安装浏览器",
            " / ".join(BROWSERS.get(b, cell(b)) for b in browser["available"]) or "未确认",
        ),
    ]
    if storage.get("kind") == "bind":
        items.extend(
            [
                ("本地项目目录", code(storage["local_project"])),
                (
                    "运行主机项目目录",
                    code(storage["project"])
                    if storage.get("project")
                    else "未指定，使用默认会话目录",
                ),
                (
                    "环境数据 · 宿主机",
                    code(storage["data"]) + ("" if storage["mount_verified"] else "（挂载未确认）"),
                ),
                ("环境数据 · 容器", code("/data")),
                (
                    "浏览器缓存 · 宿主机",
                    code(storage["cloakbrowser_cache"])
                    + ("" if storage["cache_mount_verified"] else "（挂载未确认）"),
                ),
                ("浏览器缓存 · 容器", code("/cache/cloakbrowser")),
            ]
        )
    else:
        items.append(
            (
                "持久化数据卷（旧环境）",
                code(storage["volume"]) + ("" if storage["mount_verified"] else "（挂载未确认）"),
            )
        )
    cloak = browser.get("cloakbrowser", {})
    cloak_states = {
        "not_installed": "未安装（首次选择时从官方安装）",
        "installing": "下载 / 安装中",
        "ready": "已就绪",
        "failed": "安装失败，可重试",
        "interrupted": "安装中断，可重试",
    }
    items.extend(
        [
            ("CloakBrowser 安装状态", cloak_states.get(cloak.get("status"), "未确认")),
            (
                "CloakBrowser 版本 / 架构",
                cell(str(cloak.get("version") or "—") + " / " + str(cloak.get("platform") or "—")),
            ),
        ]
    )
    if cloak.get("source") == "official":
        items.append(("CloakBrowser 来源", "运行时从官方获取，缓存在宿主机"))
    http_info = report.get("http_client", {})
    http_status = http_info.get("status")
    items.append(
        (
            "HTTP 客户端 · curl_cffi",
            (code(http_info.get("version")) + " · 社区版，按需请求")
            if http_status == "installed"
            else "此镜像未安装"
            if http_status == "not_installed"
            else "未确认",
        )
    )
    go_info = report.get("http_go_client", {})
    items.append(
        (
            "HTTP 客户端 · requests-go",
            (code(go_info.get("version")) + " · Go/uTLS，按需选择")
            if go_info.get("status") == "installed"
            else "此镜像未安装"
            if go_info.get("status") == "not_installed"
            else "未确认",
        )
    )
    rpc_info = report.get("rpc", {})
    rpc_states = {
        "running": "已启用",
        "stopped": "已内置，未启用",
        "not_installed": "此镜像未安装",
        "partial": "部分服务运行，需检查日志",
        "unavailable": "服务不可用",
        "unknown": "状态未确认",
    }
    items.append(
        (
            "JsRpc · 按需导出函数",
            cell(rpc_info.get("version") or "—")
            + " · "
            + rpc_states.get(rpc_info.get("service"), "状态未确认"),
        )
    )
    if rpc_info.get("service") == "running":
        clients = rpc_info.get("clients", [])
        items.append(
            ("JsRpc 页面连接", str(sum(c.get("state") == "ready" for c in clients)) + " 个就绪")
        )
        for client in clients:
            if client.get("state") == "ready":
                items.append(
                    (
                        "JsRpc 目标页面",
                        code(client["target_id"]) + " · " + cell(client.get("url", "")),
                    )
                )
                items.append(
                    (
                        "JsRpc 已导出函数",
                        ", ".join(code(a) for a in client.get("actions", [])) or "尚未注册",
                    )
                )
        items.append(("JsRpc 数据 · 容器", code("/data/rpc")))
    if event == "recreate" and report.get("container_created_at"):
        items.insert(5, ("本次容器创建时间", code(display_time(report["container_created_at"]))))
    gateway = report["access"]["ports"].get("gateway")
    local_port = report["access"].get("local_port")
    if gateway and report["transport"] == "ssh":
        entry = code(f"本机 {local_port} → 服务器 127.0.0.1:{gateway} → 容器 7070 · Caddy")
        items.insert(4, ("控制端主机", code(report["control_hostname"])))
    else:
        entry = code(f"127.0.0.1:{gateway} → 容器 7070 · Caddy") if gateway else "未确认"
    items.insert(4, ("统一入口", entry))
    items.extend((label, code(path)) for label, path in storage["paths"].items())
    items.append(
        (
            "数据保留策略",
            "停止、恢复和重建容器时保留环境数据；共享缓存独立保留"
            if storage["mount_verified"]
            else "设计为保留环境数据；本次挂载状态未确认",
        )
    )
    lines.extend(f"| **{key}** | {value} |" for key, value in items)
    lines += [
        "",
        "> 已标明宿主机与容器路径；浏览器配置、抓包、录像等分类路径均位于容器 /data。导出后另行显示保存位置。",
        "",
        "### 👉 下一步",
        "",
    ]

    def command(*args):
        return code(shlex.join([*report["command_prefix"], *args]))

    if report.get("error"):
        lines += [
            "**失败原因：** " + cell(report["error"]),
            "",
            "检查环境记录和日志后再决定恢复方式。",
        ]
    elif stopped:
        lines.append("恢复环境后重新查看访问入口：" + command("session", "resume", report["id"]))
    elif not ready:
        lines.append("刷新环境信息并检查服务日志：" + command("session", "logs", report["id"]))
    elif browser["status"] == "ready":
        lines.append(
            "打开远程桌面操作网页，或使用 CDP 连接地址连接自动化工具。"
            if services["cdp"] == "ready"
            else "打开远程桌面操作网页。CDP 入口当前不可用。"
        )
    elif browser["status"] == "starting":
        lines.append("浏览器正在启动，稍后刷新信息获取 CDP 连接地址。")
    elif browser["status"] == "running":
        lines.append(
            "打开远程桌面操作网页。CDP 尚未就绪，请刷新信息；若持续不可用，检查浏览器日志及镜像是否支持 CDP。"
        )
    elif browser["status"] == "not_started":
        lines.append(
            "启动 **Chromium** 或 **CloakBrowser**，然后打开远程桌面操作网页。浏览器就绪后显示 CDP 连接地址。"
        )
    else:
        lines.append("浏览器状态未确认，请刷新信息或检查容器内 /data/browser.log。")
    if report["access"].get("tunnel_command"):
        lines += [
            "",
            "在用户电脑上建立 SSH 隧道（SSH 别名与配置文件须在该电脑可用）：",
            "",
            "```bash",
            shlex.join(report["access"]["tunnel_command"]),
            "```",
        ]
    lines += ["", "刷新信息：" + command("session", "info", report["id"], "--format", "markdown")]
    lines.extend("\n> " + cell(note) for note in report["notes"])
    return "\n".join(lines) + "\n"
