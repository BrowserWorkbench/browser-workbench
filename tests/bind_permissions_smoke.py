"""Opt-in root-run integration test for a non-root container and host-owned data."""

import argparse
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from browser_workbench import environment, recordings, sessions, storage
from browser_workbench.config import Store
from browser_workbench.executor import executor
from smoke_cache import NONROOT_OWNER, nonroot_storage, runtime_home


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("needs root to create an isolated fixture owned by another UID")
    report = {"tests": []}
    with tempfile.TemporaryDirectory(prefix="bw-bind-uid-") as directory:
        root = Path(directory)
        store = Store(root / "state")
        target = {"transport": "local"}
        target["runtime_home"] = runtime_home(target, root / "runtime", owner=NONROOT_OWNER)
        store.add_target("test", target)
        ex = executor(target)
        prepare = storage.prepare

        def host_user(*args, **kwargs):
            return nonroot_storage(*prepare(*args, **kwargs))

        try:
            with patch("browser_workbench.sessions.storage.prepare", side_effect=host_user):
                session = sessions.start(store, "test", args.image, project=root)
            sid = session["id"]
            assert ex.docker("exec", session["container"], "id", "-u").stdout.strip() == b"65532"
            card = environment.collect(store, sid)["environment"]
            assert card["storage"]["mount_verified"] and card["storage"]["cache_mount_verified"]
            assert card["browser"]["cloakbrowser"]["status"] == "ready"
            report["tests"].append("nonroot_host_uid_and_bind_mounts")
            for browser in ("chromium", "cloakbrowser"):
                sessions.browser_open(store, sid, "https://example.com/?bw-uid=" + browser, browser)
                flow = sessions.capture_command(
                    store, sid, ["wait", "~u bw-uid=" + browser, "--timeout", "45", "--jsonl"]
                )
                assert flow.returncode == 0, flow.stderr
                assert json.loads(flow.stdout)["response"]["status_code"] == 200
                sessions.browser_close(store, sid)
                profile = (
                    Path(session["storage"]["data"]) / "profiles" / browser / "Default/Preferences"
                )
                assert profile.stat().st_uid == 65532
                report["tests"].append(browser + "_nonroot_https_and_host_owned_profile")
            recordings.control(store, sid, "start")
            time.sleep(3)
            recording = recordings.control(store, sid, "stop")["recording"]
            assert recording["status"] == "completed" and recording["frame_rate"] == "5/1"
            assert recording["faststart"]
            report["tests"].append("nonroot_recording_5fps_faststart")
            session = sessions.recreate(store, sid)
            assert sessions.browser_runtime(store, sid, "install")["cloakbrowser"]["reused"]
            report["tests"].append("nonroot_recreate_preserves_runtime_cache")
        finally:
            for record in store.list_sessions():
                data = sessions.owned_container(ex, record)
                if data["State"]["Running"]:
                    sessions.stop(store, record["id"])
                ex.docker("rm", record["container_id"])
        args.report.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
