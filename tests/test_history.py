"""Control-side history persists only the intended Workbench metadata."""

import json
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from browser_workbench.config import WorkbenchError
from browser_workbench.task_history import History


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.cwd = self.project / "nested"
        self.home = self.root / "history home #1?"
        self.history = History(self.home)
        self.session = {
            "id": "s-example",
            "target_name": "my-server",
            "target": {
                "transport": "ssh",
                "ssh_alias": "user@private-host",
                "ssh_config": "/ssh/private-config",
            },
            "project": str(self.project),
            "storage": {"data": "/remote/sessions/s-example/data", "uid": 1000, "gid": 1000},
            "image": "browserworkbench/browser-workbench:0.6.0",
            "created_at": 1730000000,
            "status": "running",
            "host": {"docker_id": "private-docker-id"},
            "ui": {"novnc": "http://127.0.0.1:9999?password=private-password"},
            "token": "private-token",
        }

    def test_search_without_database_has_no_side_effect(self):
        self.assertEqual(self.history.search("CloakBrowser"), [])
        with self.assertRaisesRegex(WorkbenchError, "unknown"):
            self.history.show("t-none")
        self.assertFalse(self.home.exists())

    def test_environment_uses_a_single_start_row_and_distinguishes_recreate(self):
        args = {"cwd": self.cwd, "action": "start"}
        creating = self.history.record_environment(self.session, status="creating", **args)
        updated = self.history.record_environment(
            {**self.session, "project": str(self.root / "other")},
            cwd=self.root,
            status="running",
            action="start",
        )
        self.assertEqual(creating["id"], updated["id"])
        self.assertEqual(updated["status"], "running")
        self.assertEqual(updated["cwd"], str(self.cwd))
        self.assertEqual(updated["project"], str(self.project))
        self.assertGreaterEqual(updated["updated_at"], creating["updated_at"])
        self.assertEqual(
            self.history.record_environment(self.session, status="creating", **args), updated
        )
        recreate = self.history.record_environment(
            self.session, cwd=self.project, action="recreate", status="failed", event_id="e-retry"
        )
        self.assertEqual(recreate["status"], "failed")
        self.assertEqual(recreate["session_id"], "s-example")
        self.assertEqual(recreate["transport"], "ssh")
        self.assertEqual(recreate["target_name"], "my-server")
        self.assertEqual(recreate["data_path"], "/remote/sessions/s-example/data")
        self.assertEqual(self.history.show(creating["id"]), updated)
        self.assertEqual(len(self.history.search("s-example", kind="environment")), 2)
        self.assertEqual(stat.S_IMODE(self.history.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertNotIn(b"private-", self.history.path.read_bytes())

    def test_import_is_idempotent_and_preserves_recorded_cwd(self):
        original = self.history.record_environment(
            self.session, cwd=self.cwd, action="start", status="running"
        )
        old = {**self.session, "id": "s-old", "status": "stopped", "storage": None}
        self.assertEqual(self.history.import_sessions([self.session, old]), 1)
        self.assertEqual(self.history.import_sessions([old]), 0)
        imported = self.history.show("e-old")
        self.assertEqual(imported["action"], "import")
        self.assertEqual(imported["status"], "stopped")
        self.assertEqual(imported["created_at"], old["created_at"])
        self.assertIsNone(imported["cwd"])
        self.assertIsNone(imported["data_path"])
        self.assertEqual(self.history.show(original["id"]), original)

    def test_search_prioritizes_project_then_full_query_and_matching_words(self):
        distant = self.history.add_note(
            "CloakBrowser 首次下载", symptom="Timed out", project=self.root / "elsewhere"
        )
        partial = self.history.add_note(
            "CloakBrowser 缓存", symptom="Cache was present", project=self.project
        )
        full = self.history.add_note(
            "CloakBrowser 首次下载", symptom="空缓存", project=self.project
        )
        self.history.add_note("录屏导出", symptom="Window", project=self.project)
        matches = self.history.search(
            "CLOAKBROWSER 首次下载", project=self.project, kind="note", limit=3
        )
        self.assertEqual(
            [match["id"] for match in matches], [full["id"], partial["id"], distant["id"]]
        )
        self.assertEqual(
            self.history.search("下载", project=self.project, limit=1)[0]["id"], full["id"]
        )
        self.assertEqual(self.history.search("首次下载", kind="environment"), [])
        with self.assertRaises(WorkbenchError):
            self.history.search("CloakBrowser", limit=21)

    def test_task_and_note_linkage_and_known_secrets_are_masked_before_writing(self):
        registry_token = "dckr_pat_" + "a" * 30
        private_key = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
        task = self.history.start_task(
            "Diagnose setup", cwd=self.cwd, project=self.project, tags=["cache"]
        )
        note = self.history.add_note(
            "Check noVNC",
            symptom=(
                "Authorization: Bearer bearer-fixture\n"
                "Cookie: SID=cookie-fixture; another=another-cookie\n"
                "vnc_password='quoted fixture'\n"
                "https://user:pass@[::1]/link-fixture?password=url-fixture\n"
                f"{private_key}\nprivate-fixture\n"
                "-----END OPENSSH PRIVATE KEY-----"
            ),
            solution="Try again with the shared cache",
            task_id=task["id"],
        )
        self.assertEqual(note["project"], str(self.project))
        self.assertEqual(note["task_id"], task["id"])
        result = self.history.finish_task(
            task["id"],
            status="completed",
            summary=f"Verified the cache. API_KEY=api-fixture {registry_token}",
            sessions=["s-example", "s-example"],
            artifacts=["/reports/install.json", "http://localhost/auth-fixture"],
        )
        self.assertEqual(result["cwd"], str(self.cwd))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["sessions"], ["s-example"])
        self.assertEqual(result["artifacts"][0], "/reports/install.json")
        self.assertEqual(History(self.home).show(task["id"]), result)
        self.assertIn("Verified the cache", result["summary"])
        for secret in (
            "bearer-fixture",
            "cookie-fixture",
            "another-cookie",
            "quoted fixture",
            "link-fixture",
            "url-fixture",
            "private-fixture",
            "api-fixture",
            "auth-fixture",
            registry_token,
        ):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, json.dumps([note, result]))
                self.assertNotIn(secret.encode(), self.history.path.read_bytes())

    def test_concurrent_writers_keep_every_task(self):
        def add_task(index):
            return History(self.home).start_task(f"Job {index}")["id"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            expected = set(pool.map(add_task, range(12)))
        self.assertEqual(
            {record["id"] for record in self.history.search("Job", limit=20)}, expected
        )

    def test_writes_refuse_insecure_or_nonregular_history_files(self):
        self.home.mkdir()
        self.history.path.touch()
        self.history.path.chmod(0o644)
        with self.assertRaisesRegex(WorkbenchError, "private file"):
            self.history.start_task("check")
        self.history.path.unlink()
        target = self.root / "target"
        target.touch(mode=0o600)
        self.history.path.symlink_to(target)
        with self.assertRaisesRegex(WorkbenchError, "private file"):
            self.history.start_task("check")
        self.assertEqual(target.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
