"""Opt-in Docker smoke checks; requires root, sshd and a built Workbench image.

Creates disposable sessions and removes only their owned containers and volumes.
Never accesses the user's configured targets or changes the chosen image.
"""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "src"), str(root / "tests")]
from browser_workbench import cli, sessions
from browser_workbench.config import Store
from browser_workbench.executor import executor
from test_ssh_integration import SSHIntegrationTests


def run(store, *args):
    output, error = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
        code = cli.main(["--home", str(store.root), *args])
    if code:
        raise RuntimeError(f"{args[:2]} failed: {error.getvalue()}")
    return json.loads(output.getvalue())


def check_target(target, name, image):
    with tempfile.TemporaryDirectory(prefix="bw-card-smoke-") as directory:
        store = Store(Path(directory))
        target = {
            **target,
            "project_dir": str(Path(directory) / "remote-project"),
            "runtime_home": str(Path(directory) / "runtimes"),
        }
        store.add_target(name, target)
        ex = executor(target)
        try:
            result = run(store, "session", "start", "--image", image, "--project", directory)
            sid = result["id"]
            report = result["environment"]
            assert report["services"] == {"novnc": "ready", "mitmweb": "ready", "cdp": "waiting"}, (
                report["services"]
            )
            assert report["browser"]["status"] == "not_started"
            assert report["storage"]["mount_verified"]
            assert report["image"]["platform"].startswith("linux/"), report["image"]
            assert report["access"]["status"] == (
                "tunnel_unconfirmed" if target["transport"] == "ssh" else "host_local"
            )
            print(
                f"{name}: new environment reports desktop/capture ready, browser pending, correct host and volume",
                flush=True,
            )
            for browser in ["chromium", "cloakbrowser"]:
                run(store, "browser", "open", sid, "about:blank", "--browser", browser)
                deadline = time.monotonic() + 35
                while time.monotonic() < deadline:
                    current = run(store, "session", "info", sid)["environment"]
                    if (
                        current["browser"]["status"] == "ready"
                        and current["services"]["cdp"] == "ready"
                    ):
                        break
                    time.sleep(0.5)
                else:
                    raise AssertionError(f"{browser} readiness timed out: {current['browser']}")
                assert current["browser"]["engine"] == browser, current["browser"]
                run(store, "browser", "close", sid)
                print(f"{name}: {browser} and mapped CDP readiness confirmed", flush=True)
            run(store, "session", "stop", sid)
            stopped = run(store, "session", "info", sid)
            assert stopped["ui"] == {} and stopped["environment"]["services"]["novnc"] == "stopped"
            resumed = run(store, "session", "resume", sid)
            assert resumed["environment"]["event"] == "resume"
            assert resumed["ports"] == result["ports"]
            recreated = run(store, "session", "recreate", sid)
            assert recreated["environment"]["event"] == "recreate"
            assert recreated["container"] != result["container"]
            assert recreated["storage"] == result["storage"]
            assert recreated["environment"]["storage"]["mount_verified"]
            assert recreated["environment"]["created_at"] == report["created_at"]
            print(
                f"{name}: stop hides links; resume preserves ports; recreate refreshes identity and retains volume",
                flush=True,
            )
        finally:
            for path in (store.root / "sessions").glob("*.json"):
                record = json.loads(path.read_text())
                try:
                    data = sessions.owned_container(ex, record)
                    if data["State"]["Running"]:
                        sessions.stop(store, record["id"])
                    ex.docker("rm", record["container_id"])
                    if record.get("volume"):
                        ex.docker("volume", "rm", record["volume"])
                except Exception as error:
                    print(
                        "Test cleanup requires inspection:",
                        type(error).__name__,
                        str(error),
                        flush=True,
                    )
                    raise


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image",
        default=sessions.IMAGE,
        help="image built from the current checkout, with CDP support",
    )
    args = parser.parse_args()
    check_target({"transport": "local"}, "local-test", args.image)
    SSHIntegrationTests.setUpClass()
    try:
        check_target(SSHIntegrationTests.ex.target, "ssh-test", args.image)
    finally:
        SSHIntegrationTests.tearDownClass()
    print(
        "Environment card smoke checks passed for local Docker and isolated loopback SSH.",
        flush=True,
    )
