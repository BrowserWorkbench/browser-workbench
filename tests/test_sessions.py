"""Container names follow allocated ports without weakening session ownership."""

import copy
import csv
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from browser_workbench import sessions
from browser_workbench.config import Store, WorkbenchError
from browser_workbench.task_history import History


class DockerHost:
    def __init__(self):
        self.target = {"transport": "ssh"}
        self.stamp = "260910_1704"
        self.host_os = "Linux"
        self.fonts_shared = True
        self.image_labels = {
            sessions.NETWORK_LABEL: sessions.NETWORK_VERSION,
            "io.browser-workbench.storage": "project-bind-v1",
        }
        self.containers = {}
        self.calls = []
        self.counter = 0
        self.start_failures = []
        self.create_conflict = False
        self.download_failure = False

    def inspect_host(self):
        return {"docker_id": "test-daemon", "os": self.host_os}

    def run(self, argv):
        if argv[0] == "python3":
            return subprocess.CompletedProcess(argv, 0, b"[]", b"")
        assert argv == ["date", "+%y%m%d_%H%M"]
        return subprocess.CompletedProcess(argv, 0, (self.stamp + "\n").encode(), b"")

    def find(self, reference):
        return next(
            c
            for c in self.containers.values()
            if reference in [c["Id"], c["Name"].removeprefix("/")]
        )

    def docker(self, *args, **kwargs):
        self.calls.append(args)
        output, error = b"", b""
        if args[:2] == ("image", "inspect"):
            output = json.dumps([{"Config": {"Labels": self.image_labels}}]).encode()
        elif args[0] == "run" and "/usr/bin/test" in args:
            if not self.fonts_shared:
                error = b"Mounts denied"
        elif args[0] == "run":
            if self.download_failure:
                error = b"CloakBrowser download failed"
            else:
                output = b'{"status":"ready","binary":"/cache/cloakbrowser/chromium-1/chrome","reused":true}'
        elif args[0] == "inspect" and args[1].startswith("bw-cloak-download-"):
            return subprocess.CompletedProcess(args, 1, b"", b"No such container")
        elif args[:2] == ("ps", "-a"):
            output = "\n".join(self.containers).encode()
        elif args[0] == "create":
            self.counter += 1
            cid = f"{self.counter:064x}"
            name = args[args.index("--name") + 1]
            label, value = args[args.index("--label") + 1].split("=", 1)
            ports = {}
            for i, arg in enumerate(args):
                if arg == "-p":
                    host, port, internal = args[i + 1].split(":")
                    assert host == "127.0.0.1" and port
                    ports[internal + "/tcp"] = [{"HostIp": host, "HostPort": port}]
            self.containers[cid] = {
                "Id": cid,
                "Name": "/" + name,
                "Config": {"Labels": {label: value}},
                "State": {"Running": False, "StartedAt": "0001-01-01T00:00:00Z"},
                "HostConfig": {"PortBindings": ports},
                "NetworkSettings": {"Ports": {}},
            }
            if self.create_conflict:
                self.create_conflict = False
                self.containers[cid]["Config"]["Labels"][label] = "s-other"
                error = b"Conflict. The container name is already in use"
            else:
                output = (cid + "\n").encode()
        elif args[0] == "inspect":
            output = json.dumps([self.find(ref) for ref in args[1:]]).encode()
        elif args[0] == "rename":
            self.find(args[1])["Name"] = "/" + args[2]
        elif args[0] == "exec":
            self.find(args[2] if args[1] == "-i" else args[1])
        elif args[0] == "stop":
            self.find(args[-1])["State"]["Running"] = False
        elif args[0] == "start":
            data = self.find(args[1])
            if self.start_failures:
                error = self.start_failures.pop(0)
            else:
                data["State"].update(Running=True, StartedAt="2026-09-10T09:04:00Z")
                ports = copy.deepcopy(data["HostConfig"]["PortBindings"])
                data["NetworkSettings"]["Ports"] = ports
        elif args[0] == "rm":
            data = self.find(args[1])
            assert not data["State"]["Running"]
            del self.containers[data["Id"]]
        else:
            raise AssertionError(args)
        if error and kwargs.get("check", True):
            raise WorkbenchError(error.decode())
        return subprocess.CompletedProcess(args, int(bool(error)), output, error)


class SessionNamingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name))
        self.store.add_target("server-test", {"transport": "ssh", "ssh_alias": "root@192.168.1.1"})
        self.host = DockerHost()

        def prepare(ex, host, sid, project, remote):
            root = str(Path(temp.name) / "project")
            return root, {
                "kind": "bind",
                "project": root,
                "data": root + "/sessions/" + sid,
                "runtime_home": str(Path(temp.name) / "runtime"),
                "uid": 0,
                "gid": 0,
                "cloakbrowser_cache": str(Path(temp.name) / "cache"),
            }

        storage_patch = patch("browser_workbench.sessions.storage.prepare", side_effect=prepare)
        storage_patch.start()
        self.addCleanup(storage_patch.stop)
        runtime_patch = patch(
            "browser_workbench.sessions.storage.prepare_runtime",
            side_effect=lambda ex, host, **kwargs: prepare(ex, host, "unused", None, None)[1],
        )
        runtime_patch.start()
        self.addCleanup(runtime_patch.stop)
        save_patch = patch(
            "browser_workbench.sessions.storage.save",
            side_effect=lambda store, ex, session: store.save_session(session),
        )
        save_patch.start()
        self.addCleanup(save_patch.stop)
        patcher = patch("browser_workbench.sessions.executor", return_value=self.host)
        patcher.start()
        self.addCleanup(patcher.stop)
        local_ports = patch("browser_workbench.ports.local_unavailable_ports", return_value=[])
        local_ports.start()
        self.addCleanup(local_ports.stop)

    def test_same_minute_sessions_use_target_time_and_distinct_allocated_ports(self):
        first = sessions.start(self.store, None)
        second = sessions.start(self.store, None)
        self.assertEqual(first["container"], "workbench_260910_1704_32772")
        self.assertEqual(second["container"], "workbench_260910_1704_32773")
        self.assertNotEqual(first["storage"]["data"], second["storage"]["data"])
        for item in [first, second]:
            self.assertEqual(self.store.session(item["id"]), item)
            self.assertEqual(
                sessions.status(self.store, item["id"])["container"], item["container"]
            )
            self.assertEqual(
                sessions.owned_container(self.host, item)["Name"], "/" + item["container"]
            )
            self.assertEqual(item["status"], "running")

    def test_runtime_is_ready_before_each_new_workbench_container(self):
        sessions.start(self.store, None)
        sessions.start(self.store, None)
        relevant = [call[0] for call in self.host.calls if call[0] in {"run", "create"}]
        self.assertEqual(relevant, ["run", "create", "run", "create"])

    def test_default_macos_fonts_are_mounted_read_only_on_create_and_recreate(self):
        self.host.host_os = "Darwin"
        session = sessions.start(self.store, None)
        del session["host"]["os"]  # Session metadata written by earlier versions.
        self.store.save_session(session)
        sessions.recreate(self.store, session["id"])
        spec = "type=bind,source=/System/Library/Fonts,target=/usr/local/share/fonts/macos,readonly"
        creates = [args for args in self.host.calls if args[0] == "create"]
        self.assertEqual([args.count(spec) for args in creates], [1, 1])
        for args in creates:
            self.assertIn("WORKBENCH_HOST_OS=Darwin", args)

    def test_custom_font_directory_opt_out_and_linux_targets(self):
        source = "/Shared Fonts, Family"
        destination = "target=/usr/local/share/fonts/macos"
        for name, system, directory, expected in (
            (
                "custom-fonts",
                "Darwin",
                source,
                [["type=bind", "source=" + source, destination, "readonly"]],
            ),
            ("no-fonts", "Darwin", None, []),
            ("linux", "Linux", source, []),
        ):
            with self.subTest(target=name):
                self.host.host_os = system
                self.store.add_target(name, {"transport": "local", "macos_font_dir": directory})
                sessions.start(self.store, name)
                create = next(args for args in reversed(self.host.calls) if args[0] == "create")
                fonts = [next(csv.reader([arg])) for arg in create if destination in arg]
                self.assertEqual(fonts, expected)
                environment = [create[i + 1] for i, arg in enumerate(create) if arg == "-e"]
                self.assertIn(f"WORKBENCH_HOST_OS={system}", environment)

    def test_unshared_macos_fonts_preserve_running_container_on_recreate(self):
        self.host.host_os = "Darwin"
        session = sessions.start(self.store, None)
        self.host.fonts_shared = False
        with self.assertRaises(WorkbenchError):
            sessions.recreate(self.store, session["id"])
        self.assertTrue(self.host.find(session["container_id"])["State"]["Running"])
        self.assertFalse(any(call[0] in {"stop", "rm"} for call in self.host.calls))

    def test_invalid_custom_font_mount_fails_before_workbench_creation(self):
        self.host.host_os = "Darwin"
        self.host.fonts_shared = False
        self.store.add_target("bad-fonts", {"transport": "local", "macos_font_dir": "/Bad Fonts"})
        with self.assertRaisesRegex(sessions.SessionOperationError, "cannot mount.*Bad Fonts"):
            sessions.start(self.store, "bad-fonts")
        self.assertFalse(self.host.containers)

    def test_download_failure_aborts_creation_and_preserves_running_session_on_recreate(self):
        self.host.download_failure = True
        with self.assertRaisesRegex(
            sessions.SessionOperationError, "download container failed"
        ) as failure:
            sessions.start(self.store, None)
        self.assertFalse(self.host.containers)
        failed_id = failure.exception.session["id"]
        self.assertEqual(self.store.session(failed_id)["status"], "failed")
        history = History(self.store.root)
        self.assertEqual(history.search(failed_id, kind="environment")[0]["status"], "failed")
        self.host.download_failure = False
        item = sessions.start(self.store, None)
        self.host.download_failure = True
        before = len(self.host.calls)
        with self.assertRaisesRegex(WorkbenchError, "download container failed"):
            sessions.recreate(self.store, item["id"])
        self.assertTrue(self.host.find(item["container_id"])["State"]["Running"])
        self.assertFalse(any(c[0] in {"stop", "rm"} for c in self.host.calls[before:]))
        self.assertEqual(
            {record["action"]: record["status"] for record in history.search(item["id"])},
            {"start": "running", "recreate": "failed"},
        )

    def test_unavailable_history_does_not_prevent_a_container_start(self):
        history = History(self.store.root)
        history.path.write_bytes(b"invalid fixture database")
        history.path.chmod(0o600)
        with redirect_stderr(StringIO()) as messages:
            item = sessions.start(self.store, None)
        self.assertEqual(item["status"], "running")
        self.assertIn("could not record environment history", messages.getvalue())
        self.assertEqual(history.path.read_bytes(), b"invalid fixture database")

    def test_resume_preserves_ports_and_recreate_advances_with_new_time(self):
        first = sessions.start(self.store, None)
        first["tunnel_port"] = 42117
        self.store.save_session(first)
        sessions.stop(self.store, first["id"])
        self.host.stamp = "260911_0800"
        resumed = sessions.resume(self.store, first["id"])
        self.assertEqual(resumed["container"], first["container"])
        self.assertEqual(resumed["ports"], first["ports"])
        self.assertEqual(resumed["container_id"], first["container_id"])
        self.assertEqual(resumed["tunnel_port"], 42117)
        history = History(self.store.root)
        self.assertEqual(len(history.search(first["id"], kind="environment")), 1)
        recreated = sessions.recreate(self.store, first["id"])
        self.assertEqual(
            {record["action"]: record["status"] for record in history.search(first["id"])},
            {"start": "running", "recreate": "running"},
        )
        self.assertEqual(recreated["container"], "workbench_260911_0800_32773")
        self.assertNotEqual(recreated["container_id"], first["container_id"])
        self.assertEqual(recreated["storage"], first["storage"])
        self.assertNotIn("tunnel_port", recreated)
        create = [call for call in self.host.calls if call[0] == "create"][-1]
        self.assertEqual(create[create.index("--hostname") + 1], "workbench-32773")
        self.assertIn("WORKBENCH_DESKTOP_NAME=32773", create)

    def test_ports_are_reserved_while_stopped_and_new_container_never_renames(self):
        first = sessions.start(self.store, None)
        sessions.stop(self.store, first["id"])
        second = sessions.start(self.store, None)
        self.assertEqual(second["ports"], {"gateway": 32773})
        self.assertFalse(any(c[0] == "rename" for c in self.host.calls))
        self.assertEqual(sessions.resume(self.store, first["id"])["ports"], first["ports"])

    def test_resume_refuses_occupied_fixed_port_and_preserves_stopped_session(self):
        item = sessions.start(self.store, None)
        sessions.stop(self.store, item["id"])
        count = len(self.host.calls)
        with patch(
            "browser_workbench.sessions.unavailable_ports", return_value=[item["ports"]["gateway"]]
        ):
            with self.assertRaisesRegex(WorkbenchError, "occupied"):
                sessions.resume(self.store, item["id"])
        self.assertEqual(self.store.session(item["id"])["status"], "stopped")
        self.assertEqual(self.store.session(item["id"])["ports"], item["ports"])
        self.assertFalse(any(c[0] in {"start", "rm", "rename"} for c in self.host.calls[count:]))

    def test_resume_of_running_container_does_not_probe_its_own_listeners(self):
        item = sessions.start(self.store, None)
        with patch("browser_workbench.sessions.unavailable_ports") as probe:
            self.assertEqual(
                sessions.resume(self.store, item["id"])["container"], item["container"]
            )
            probe.assert_not_called()

    def test_host_port_conflict_discards_only_own_never_started_attempt(self):
        self.host.start_failures = [b"failed to bind: address already in use"]
        item = sessions.start(self.store, None)
        self.assertEqual(item["container"], "workbench_260910_1704_32773")
        self.assertEqual(len(self.host.containers), 1)
        self.assertEqual([c for c in self.host.calls if c[0] == "rm"], [("rm", f"{1:064x}")])
        creates = [call for call in self.host.calls if call[0] == "create"]
        for create, port in zip(creates, (32772, 32773), strict=True):
            self.assertEqual(create[create.index("--hostname") + 1], f"workbench-{port}")
            self.assertIn(f"WORKBENCH_DESKTOP_NAME={port}", create)
        mounts = [c[c.index("--mount") + 1] for c in creates]
        self.assertEqual(mounts[0], mounts[1])

    def test_concurrent_name_reservation_is_skipped_without_touching_winner(self):
        self.host.create_conflict = True
        item = sessions.start(self.store, None)
        self.assertEqual(item["ports"]["gateway"], 32773)
        self.assertEqual(len(self.host.containers), 2)
        self.assertFalse(any(c[0] in {"rm", "rename"} for c in self.host.calls))

    def test_unrelated_start_failure_retains_container_and_error(self):
        self.host.start_failures = [b"permission denied"]
        with self.assertRaisesRegex(WorkbenchError, "permission denied"):
            sessions.start(self.store, None)
        item = json.loads(next((self.store.root / "sessions").glob("*.json")).read_text())
        self.assertEqual(item["status"], "failed")
        self.assertIn(item["container_id"], self.host.containers)
        self.assertFalse(any(c[0] == "rm" for c in self.host.calls))

    def test_interrupted_name_save_recovers_by_id_not_reused_old_name(self):
        item = sessions.start(self.store, None)
        old_name = item["container"]
        self.host.find(item["container_id"])["Name"] = "/workbench_260910_1704_40000"
        impostor = copy.deepcopy(self.host.find(item["container_id"]))
        impostor.update(
            Id="f" * 64, Name="/" + old_name, Config={"Labels": {sessions.LABEL: "s-other"}}
        )
        self.host.containers[impostor["Id"]] = impostor
        result = sessions.stop(self.store, item["id"])
        self.assertEqual(result["container"], "workbench_260910_1704_40000")
        self.assertTrue(impostor["State"]["Running"])
        self.assertEqual(self.store.session(item["id"])["container"], result["container"])

    def test_id_does_not_bypass_ownership_label(self):
        item = sessions.start(self.store, None)
        self.host.find(item["container_id"])["Config"]["Labels"][sessions.LABEL] = "s-other"
        count = len(self.host.calls)
        with self.assertRaisesRegex(WorkbenchError, "ownership"):
            sessions.stop(self.store, item["id"])
        self.assertEqual([c[0] for c in self.host.calls[count:]], ["inspect"])

    def test_invalid_host_date_does_not_create_container(self):
        self.host.stamp = "invalid"
        with self.assertRaisesRegex(WorkbenchError, "timestamp"):
            sessions.start(self.store, None)
        self.assertFalse(self.host.containers)

    def test_incompatible_image_fails_before_creation_or_recreate_removal(self):
        self.host.image_labels = {}
        with self.assertRaisesRegex(WorkbenchError, "single-port"):
            sessions.start(self.store, None)
        self.assertFalse(self.host.containers)
        self.host.image_labels = {
            sessions.NETWORK_LABEL: sessions.NETWORK_VERSION,
            "io.browser-workbench.storage": "project-bind-v1",
        }
        item = sessions.start(self.store, None)
        self.host.image_labels = {}
        count = len(self.host.calls)
        with self.assertRaisesRegex(WorkbenchError, "single-port"):
            sessions.recreate(self.store, item["id"])
        self.assertTrue(self.host.find(item["container_id"])["State"]["Running"])
        self.assertFalse(any(c[0] in {"stop", "rm"} for c in self.host.calls[count:]))

    def test_create_publishes_only_the_gateway(self):
        item = sessions.start(self.store, None)
        data = self.host.find(item["container_id"])
        self.assertEqual(
            data["HostConfig"]["PortBindings"],
            {"7070/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(item["ports"]["gateway"])}]},
        )


if __name__ == "__main__":
    unittest.main()
