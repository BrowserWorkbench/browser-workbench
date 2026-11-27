"""One entry point for local and SSH browser workspaces."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from . import __version__, diagnostics, environment, images, recordings, sessions, rpc, http_client
from .access import choose_tunnel_port, connection_links, tunnel_command, ui
from .config import MACOS_SYSTEM_FONTS, Store, WorkbenchError, write_json
from .executor import executor


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def emit_environment(value, output_format):
    if output_format == "markdown":
        print(value["markdown"], end="")
    else:
        emit(value)


def parser():
    p = argparse.ArgumentParser(prog="browserctl", description=__doc__)
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    p.add_argument("--home", type=Path, help="control state directory (on this execution machine)")
    p.add_argument("--target", help="named runtime/build target")
    sub = p.add_subparsers(dest="command", required=True)
    target = sub.add_parser("target").add_subparsers(dest="action", required=True)
    add = target.add_parser("add")
    add.add_argument("name")
    add.add_argument("--transport", choices=["local", "ssh"], required=True)
    add.add_argument("--ssh-alias")
    add.add_argument(
        "--ssh-config", type=Path, help="optional SSH config on this execution machine"
    )
    add.add_argument("--docker-context", default="default")
    add.add_argument(
        "--docker-bin", default="docker", help="Docker executable path on the target host"
    )
    add.add_argument("--mirror", choices=["global", "cn-ustc"], default="global")
    add.add_argument(
        "--project-dir", help="default project directory on an SSH target (absolute or ~/)"
    )
    add.add_argument(
        "--runtime-home", help="target runtime cache root (default: ~/.BrowserWorkbench)"
    )
    fonts = add.add_mutually_exclusive_group()
    fonts.add_argument(
        "--macos-font-dir",
        default=MACOS_SYSTEM_FONTS,
        metavar="PATH",
        help=f"read-only font directory on a macOS target (default: {MACOS_SYSTEM_FONTS})",
    )
    fonts.add_argument(
        "--no-macos-fonts",
        dest="macos_font_dir",
        action="store_const",
        const=None,
        help="disable the host font mount on a macOS target",
    )
    target.add_parser("list")
    use = target.add_parser("use")
    use.add_argument("name")
    doctor = sub.add_parser("doctor")
    doctor.add_argument(
        "--client",
        action="store_true",
        help="check this control machine without connecting to Docker or SSH",
    )
    session = sub.add_parser("session").add_subparsers(dest="action", required=True)
    start = session.add_parser("start")
    start.add_argument("--image", default=sessions.IMAGE)
    start.add_argument(
        "--project", type=Path, help="local project directory (default: current directory)"
    )
    start.add_argument(
        "--remote-project",
        help="override the saved SSH project directory (absolute or ~/); with neither, store data under ~/.BrowserWorkbench/sessions/",
    )
    start.add_argument("--format", choices=["json", "markdown"], default="json")
    session.add_parser("list")
    for name in ["status", "stop", "resume", "recreate", "logs", "ui", "credentials", "info"]:
        a = session.add_parser(name)
        a.add_argument("session")
        if name in {"resume", "recreate", "info"}:
            a.add_argument("--format", choices=["json", "markdown"], default="json")
    tunnel = session.add_parser("tunnel", help="foreground SSH tunnel; run on the user's computer")
    tunnel.add_argument("session")
    tunnel.add_argument(
        "--port", type=int, help="local port override; defaults to the server's gateway port"
    )
    add_history_commands(sub)
    browser = sub.add_parser("browser").add_subparsers(dest="action", required=True)
    op = browser.add_parser("open")
    op.add_argument("session")
    op.add_argument("url")
    op.add_argument("--browser", choices=["chromium", "cloakbrowser"], default="chromium")
    close = browser.add_parser("close")
    close.add_argument("session")
    for action in ["install", "status"]:
        browser.add_parser(
            action, help="install or inspect the session's CloakBrowser runtime"
        ).add_argument("session")
    http = sub.add_parser(
        "http", help="HTTP fingerprints: curl_cffi by default, optional requests-go"
    ).add_subparsers(dest="action", required=True)
    http_profiles = http.add_parser("profiles")
    http_profiles.add_argument("session")
    http_profiles.add_argument("--backend", choices=["curl_cffi", "requests-go"])
    http_request = http.add_parser("request")
    http_request.add_argument("session")
    http_request.add_argument(
        "--spec", type=Path, required=True, help="local private request JSON, sent over stdin"
    )
    http_request.add_argument("--backend", choices=["curl_cffi", "requests-go"])
    remote_js = sub.add_parser(
        "rpc", help="opt-in export of selected page functions; inactive during ordinary analysis"
    ).add_subparsers(dest="action", required=True)
    for action in ["start", "stop", "status", "clients", "targets", "ui"]:
        remote_js.add_parser(action).add_argument("session")
    attach = remote_js.add_parser("attach")
    attach.add_argument("session")
    attach.add_argument(
        "--target", dest="page_target", required=True, help="exact browser page target ID"
    )
    attach.add_argument(
        "--frame", help="frame ID within the selected target; default is its main frame"
    )
    register = remote_js.add_parser("register")
    register.add_argument("session")
    register.add_argument("--client", required=True)
    register.add_argument(
        "--file",
        type=Path,
        required=True,
        help="JS expression returning an object of exported functions",
    )
    call = remote_js.add_parser("call")
    call.add_argument("session")
    call.add_argument("--client", required=True)
    call.add_argument("--action", dest="name", required=True)
    call.add_argument("--params-file", type=Path)
    call.add_argument("--timeout", type=float, default=15)
    detach = remote_js.add_parser("detach")
    detach.add_argument("session")
    detach.add_argument("--client", required=True)
    for action in ["endpoint", "export"]:
        command = remote_js.add_parser(action)
        command.add_argument("session")
        command.add_argument("--client", required=True)
        command.add_argument("--action", dest="name", required=True)
        if action == "export":
            command.add_argument(
                "output", type=Path, help="new Python caller file, without embedded credentials"
            )
    record = sub.add_parser(
        "record", help="on-demand desktop video: 5 FPS, MP4 +faststart by default"
    ).add_subparsers(dest="action", required=True)
    rec_start = record.add_parser("start")
    rec_start.add_argument("session")
    rec_start.add_argument("--fps", type=int, default=5)
    rec_start.add_argument(
        "--duration", type=float, help="optional automatic stop after this many seconds"
    )
    for action in ["status", "stop", "list"]:
        record.add_parser(action).add_argument("session")
    rec_export = record.add_parser("export")
    rec_export.add_argument("session")
    rec_export.add_argument("recording", help="recording ID returned by record start/list")
    rec_export.add_argument("output", type=Path)
    flows = sub.add_parser("flows", help="run capture commands inside the selected session")
    flows.add_argument("session")
    flows.add_argument("arguments", nargs=argparse.REMAINDER)
    export = sub.add_parser("export")
    export.add_argument("session")
    export.add_argument("output", type=Path)
    export.add_argument("--filter")
    export.add_argument("--format", choices=["mitm", "har"], default="mitm")
    upload = sub.add_parser("upload", help="copy an addon or override to session storage")
    upload.add_argument("session")
    upload.add_argument("file", type=Path)
    upload.add_argument("--kind", choices=["addons", "overrides"], required=True)
    im = sub.add_parser("image").add_subparsers(dest="action", required=True)
    build = im.add_parser("build")
    build.add_argument("--image", default=sessions.IMAGE)
    build.add_argument("--platform", choices=["linux/amd64", "linux/arm64"])
    build.add_argument(
        "--source", type=Path, help="plugin source directory; needed when using an installed wheel"
    )
    pull = im.add_parser("pull")
    pull.add_argument(
        "image",
        nargs="?",
        help="explicit image; omit to race the default version from GHCR and Docker Hub",
    )
    save = im.add_parser("save")
    save.add_argument("image")
    save.add_argument("output", type=Path)
    load = im.add_parser("load")
    load.add_argument("archive", type=Path)
    transfer = im.add_parser("transfer")
    transfer.add_argument("image")
    transfer.add_argument("--to", required=True)
    transfer.add_argument(
        "--archive", type=Path, required=True, help="retained archive for retrying image load"
    )
    return p


def add_history_commands(sub):
    history = sub.add_parser("history", help="local Workbench task and environment history")
    actions = history.add_subparsers(dest="action", required=True)
    search = actions.add_parser("search", help="find related records across projects")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--project", type=Path, help="prefer matches in this project")
    search.add_argument("--kind", choices=["environment", "task", "note"])
    search.add_argument("--limit", type=int, default=5)
    actions.add_parser("show").add_argument("id")
    actions.add_parser("import-sessions", help="add existing session metadata to history")
    task = actions.add_parser("task").add_subparsers(dest="task_action", required=True)
    start = task.add_parser("start")
    start.add_argument("title")
    start.add_argument("--project", type=Path)
    start.add_argument("--tag", action="append", default=[])
    finish = task.add_parser("finish")
    finish.add_argument("id")
    finish.add_argument("--status", choices=["completed", "blocked"], required=True)
    finish.add_argument("--summary", required=True)
    finish.add_argument("--session", action="append", default=[])
    finish.add_argument("--artifact", action="append", default=[])
    note = actions.add_parser("note", help="record a sanitized problem and its verified solution")
    note.add_argument("title")
    note.add_argument("--symptom", required=True)
    note.add_argument("--solution", default="")
    note.add_argument("--task")
    note.add_argument("--project", type=Path)
    note.add_argument("--tag", action="append", default=[])


def history_result(store, args):
    from .task_history import History

    history = History(store.root)
    if args.action == "show":
        return history.show(args.id)
    if args.action == "import-sessions":
        return {"imported": history.import_sessions(store.list_sessions())}
    if args.action == "task" and args.task_action == "finish":
        return history.finish_task(
            args.id,
            status=args.status,
            summary=args.summary,
            sessions=args.session,
            artifacts=args.artifact,
        )
    cwd = str(Path.cwd())
    project = str(args.project.expanduser().resolve()) if args.project else cwd
    if args.action == "search":
        return history.search(args.query, project=project, kind=args.kind, limit=args.limit)
    if args.action == "task":
        return history.start_task(args.title, project=project, cwd=cwd, tags=args.tag)
    return history.add_note(
        args.title,
        symptom=args.symptom,
        solution=args.solution,
        task_id=args.task,
        project=None if args.task and args.project is None else project,
        cwd=cwd,
        tags=args.tag,
    )


def export_capture(store, args):
    session, ex = sessions.bound(store, args.session)
    sessions.owned_container(ex, session)
    output = args.output.expanduser().resolve()
    if output.exists():
        raise WorkbenchError("output exists; choose another path")
    snapshot = "/data/exports/" + uuid.uuid4().hex + ".mitm"
    remote = snapshot
    command = ["save"] + ([args.filter] if args.filter else []) + [remote]
    result = sessions.capture_command(store, args.session, command)
    if result.returncode:
        raise WorkbenchError(result.stderr.decode(errors="replace"))
    if args.format == "har":
        har = remote + ".har"
        ex.docker(
            "exec",
            session["container"],
            "mitmdump",
            "-nr",
            remote,
            "--set",
            "hardump=" + har,
            timeout=300,
        )
        remote = har
    checksum = (
        ex.docker("exec", session["container"], "sha256sum", remote).stdout.decode().split()[0]
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".capture-", dir=output.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            ex.docker("exec", session["container"], "cat", remote, stdout=stream, timeout=None)
        if images.digest(Path(temporary)) != checksum:
            raise WorkbenchError("capture transfer checksum mismatch")
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    if args.format == "har":
        try:
            ex.docker("exec", session["container_id"], "rm", "--", snapshot)
        except WorkbenchError as exc:
            print(
                f"browserctl: warning: HAR saved to {output}, but could not remove {snapshot}: {exc}",
                file=sys.stderr,
            )
    return {
        "session": session["id"],
        "local_path": str(output),
        "container_path": remote,
        "sha256": checksum,
    }


def main(argv=None):
    args = parser().parse_args(argv)
    store = Store(args.home)
    try:
        if args.command == "target":
            if args.action == "add":
                target = {
                    "transport": args.transport,
                    "docker_context": args.docker_context,
                    "docker_bin": args.docker_bin,
                    "mirror": args.mirror,
                }
                if args.ssh_alias:
                    target["ssh_alias"] = args.ssh_alias
                if args.ssh_config:
                    target["ssh_config"] = str(args.ssh_config.expanduser().resolve())
                if args.project_dir:
                    target["project_dir"] = args.project_dir
                if args.runtime_home:
                    target["runtime_home"] = args.runtime_home
                if args.macos_font_dir != MACOS_SYSTEM_FONTS:
                    target["macos_font_dir"] = args.macos_font_dir
                store.add_target(args.name, target)
            elif args.action == "use":
                store.target(args.name)
                config = store.config()
                config["default_target"] = args.name
                write_json(store.root / "config.json", config)
            emit(store.config())
        elif args.command == "doctor":
            client = diagnostics.client_report()
            if args.client:
                emit(client)
                return 0 if client["ok"] else 1
            name, target = store.target(args.target)
            emit({"target": name, **executor(target).inspect_host(), "client": client})
        elif args.command == "history":
            emit(history_result(store, args))
        elif args.command == "session":
            if args.action == "start":
                session = sessions.start(
                    store,
                    args.target,
                    args.image,
                    project=args.project,
                    remote_project=args.remote_project,
                )
                emit_environment(environment.describe(store, session, "start"), args.format)
            elif args.action == "info":
                emit_environment(
                    environment.describe(store, store.session(args.session)), args.format
                )
            elif args.action == "list":
                emit(store.list_sessions())
            elif args.action in {"status", "stop", "resume", "recreate"}:
                session = getattr(sessions, args.action)(store, args.session)
                if args.action in {"resume", "recreate"}:
                    emit_environment(environment.describe(store, session, args.action), args.format)
                else:
                    emit(session)
            elif args.action == "ui":
                emit(ui(store, args.session))
            else:
                session, ex = sessions.bound(store, args.session)
                data = sessions.owned_container(ex, session)
                if args.action == "logs":
                    result = ex.docker("logs", "--tail", "100", session["container"])
                    sys.stdout.buffer.write(result.stdout)
                    sys.stderr.buffer.write(result.stderr)
                elif args.action == "credentials":
                    result = ex.docker("exec", session["container"], "cat", "/data/secrets.json")
                    sys.stdout.buffer.write(result.stdout)
                elif args.action == "tunnel":
                    if session["target"]["transport"] != "ssh":
                        raise WorkbenchError("local sessions do not need SSH tunnels")
                    ports = sessions.endpoints(data)
                    port = choose_tunnel_port(ports["gateway"] if args.port is None else args.port)
                    session["tunnel_port"] = port
                    store.save_session(session)
                    emit(
                        {
                            **connection_links(ex, session, {"gateway": port}),
                            "local_port": port,
                            "remote_port": ports["gateway"],
                            "note": "URLs apply to this execution machine after SSH connects; tunnel stays in foreground",
                        }
                    )
                    sys.stdout.flush()
                    return subprocess.call(tunnel_command(ex, session, port, ports["gateway"]))
        elif args.command == "browser":
            if args.action in {"install", "status"}:
                emit(sessions.browser_runtime(store, args.session, args.action))
            elif args.action == "close":
                emit(sessions.browser_close(store, args.session))
            else:
                emit(sessions.browser_open(store, args.session, args.url, args.browser))
        elif args.command == "http":
            result = http_client.control(
                store, args.session, args.action, getattr(args, "spec", None), backend=args.backend
            )
            emit(result)
            return 0 if result.get("ok") and result.get("http_success", True) else 1
        elif args.command == "rpc":
            if args.action == "ui":
                result = rpc.ui(store, args.session)
            elif args.action == "endpoint":
                result = rpc.endpoint(store, args.session, args.client, args.name)
            elif args.action == "export":
                result = rpc.export_caller(store, args.session, args.client, args.name, args.output)
            else:
                payload = {}
                if args.action == "attach":
                    payload = {"target_id": args.page_target, "frame_id": args.frame}
                elif args.action == "register":
                    if args.file.stat().st_size > 1024 * 1024:
                        raise WorkbenchError("action source must not exceed 1 MiB")
                    payload = {
                        "client_id": args.client,
                        "source": args.file.read_text(encoding="utf-8-sig"),
                    }
                elif args.action == "call":
                    payload = {
                        "client_id": args.client,
                        "name": args.name,
                        "timeout": args.timeout,
                        "params": json.loads(args.params_file.read_text())
                        if args.params_file
                        else {},
                    }
                elif args.action == "detach":
                    payload = {"client_id": args.client}
                result = rpc.control(store, args.session, args.action, **payload)
            emit(result)
            return 0 if result.get("ok") else 2
        elif args.command == "record":
            if args.action == "export":
                emit(recordings.export(store, args.session, args.recording, args.output))
            elif args.action == "start":
                emit(
                    recordings.control(
                        store, args.session, "start", fps=args.fps, duration=args.duration
                    )
                )
            else:
                emit(recordings.control(store, args.session, args.action))
        elif args.command == "flows":
            result = sessions.capture_command(
                store, args.session, args.arguments or ["--help"], stdout=sys.stdout.buffer
            )
            sys.stderr.buffer.write(result.stderr)
            return result.returncode
        elif args.command == "export":
            emit(export_capture(store, args))
        elif args.command == "upload":
            session, ex = sessions.bound(store, args.session)
            sessions.owned_container(ex, session)
            remote = f"/data/{args.kind}/{uuid.uuid4().hex}-{args.file.name}"
            body = args.file.read_bytes()
            ex.docker(
                "exec",
                "-i",
                session["container"],
                "python3",
                "-c",
                "import sys;from pathlib import Path;p=Path(sys.argv[1]);p.write_bytes(sys.stdin.buffer.read())",
                remote,
                input=body,
            )
            emit({"container_path": remote, "loaded": False})
        elif args.command == "image":
            _, target = store.target(args.target)
            if args.action == "build":
                emit(
                    images.build(target, images.source_root(args.source), args.image, args.platform)
                )
            elif args.action == "pull":
                if args.image is None:
                    emit(images.pull_default(target))
                else:
                    result = executor(target).docker("pull", args.image, timeout=None)
                    sys.stdout.buffer.write(result.stdout)
            elif args.action == "save":
                emit(images.save(target, args.image, args.output))
            elif args.action == "load":
                emit(images.load(target, args.archive))
            elif args.action == "transfer":
                _, dest = store.target(args.to)
                images.save(target, args.image, args.archive)
                emit(images.load(dest, args.archive))
        return 0
    except (WorkbenchError, OSError, ValueError, KeyError) as exc:
        print(f"browserctl: {exc}", file=sys.stderr)
        if args.command == "session" and args.action in {"start", "resume", "recreate"}:
            saved = getattr(exc, "session", None)
            if saved is None and args.action != "start":
                try:
                    saved = store.session(args.session)
                except (WorkbenchError, OSError, ValueError):
                    pass
            if saved is not None:
                emit_environment(environment.failure(saved, args.action, exc, store), args.format)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
