import unittest
import socket
import subprocess
import sys
from unittest.mock import Mock, call, patch

from browser_workbench.config import WorkbenchError
from browser_workbench.ports import allocate, local_unavailable_ports, plan, PROBE


def container(name, declared=(), live=()):
    def mappings(values):
        return {
            f"{i}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(p)}] for i, p in enumerate(values)
        }

    return {
        "Name": "/" + name,
        "HostConfig": {"PortBindings": mappings(declared)},
        "NetworkSettings": {"Ports": mappings(live)},
    }


class PortPlanningTests(unittest.TestCase):
    def setUp(self):
        # Fake remote inventories must not depend on services on the test runner.
        probe = patch("browser_workbench.ports.local_unavailable_ports", return_value=[])
        self.local_probe = probe.start()
        self.addCleanup(probe.stop)

    def test_empty_inventory_uses_default_start(self):
        self.assertEqual(plan([]), {"gateway": 32772})

    def test_highest_name_includes_stopped_and_created_without_live_bindings(self):
        inventory = [
            container("workbench_260911_1113_32879", declared=[32879, 32880, 32881]),
            container("workbench_260901_0000_vnc40000", declared=[40000, 40001, 40002]),
        ]
        self.assertEqual(plan(inventory), {"gateway": 40003})

    def test_maximum_comes_from_exact_names_across_dates_without_requiring_labels(self):
        inventory = [
            container("workbench_260901_0000_10000"),
            container("prefix_workbench_260911_1113_65000"),
            container("workbench_260911_1113_65000_extra"),
            container("workbench_260911_1113_99999"),
        ]
        self.assertEqual(plan(inventory)["gateway"], 10001)

    def test_all_docker_mappings_are_skipped_including_stopped_unrelated_container(self):
        inventory = [
            container("workbench_260911_1113_32879"),
            container("database", declared=[32880, 32882], live=[32883]),
        ]
        self.assertEqual(plan(inventory), {"gateway": 32881})

    def test_unrelated_dynamic_ports_are_reserved(self):
        self.assertEqual(
            plan([container("unrelated-app", declared=[""], live=[32772, 32773, 32774])])[
                "gateway"
            ],
            32775,
        )

    def test_explicit_retry_or_recreate_lower_bound_is_respected(self):
        self.assertEqual(plan([], minimum=41000)["gateway"], 41000)

    def test_exhaustion_is_reported_without_wrapping_to_old_ports(self):
        self.assertEqual(plan([container("workbench_260911_1113_65534")]), {"gateway": 65535})
        with self.assertRaisesRegex(WorkbenchError, "65535"):
            plan([container("workbench_260911_1113_65535")])

    def test_inventory_retries_disappearance_but_not_auth_failure(self):
        ex = Mock()
        ex.target = {"transport": "ssh"}
        ex.run.return_value.stdout = b"[]"
        ex.docker.side_effect = [
            Mock(stdout=b"a\n"),
            WorkbenchError("Error: No such object: a"),
            Mock(stdout=b""),
        ]
        self.assertEqual(allocate(ex)["gateway"], 32772)
        self.assertEqual(ex.docker.call_args_list[0].args[:2], ("ps", "-a"))
        ex.docker.side_effect = [Mock(stdout=b"a\n"), WorkbenchError("permission denied")]
        with self.assertRaisesRegex(WorkbenchError, "permission denied"):
            allocate(ex)

    def test_probe_skips_host_listener_before_any_container_creation(self):
        ex = Mock()
        ex.target = {"transport": "ssh"}
        ex.docker.return_value.stdout = b""
        ex.run.side_effect = [Mock(stdout=b"[32772]"), Mock(stdout=b"[]")]
        self.assertEqual(allocate(ex), {"gateway": 32773})
        self.assertEqual(ex.run.call_args.args[0][0], "python3")
        self.assertEqual(ex.docker.call_count, 1)
        self.local_probe.assert_called_once_with({"gateway": 32773})

    def test_ssh_candidate_must_also_be_free_on_the_control_machine(self):
        ex = Mock(target={"transport": "ssh"})
        ex.docker.return_value.stdout = b""
        ex.run.return_value.stdout = b"[]"
        self.local_probe.side_effect = [[32772], []]
        self.assertEqual(allocate(ex), {"gateway": 32773})
        self.assertEqual(
            self.local_probe.call_args_list,
            [call({"gateway": 32772}), call({"gateway": 32773})],
        )
        self.assertEqual(ex.run.call_count, 2)

    def test_control_machine_probe_failure_does_not_create_an_unchecked_ssh_mapping(self):
        ex = Mock(target={"transport": "ssh"})
        ex.docker.return_value.stdout = b""
        ex.run.return_value.stdout = b"[]"
        self.local_probe.side_effect = WorkbenchError("local probe failed")
        with self.assertRaisesRegex(WorkbenchError, "local probe failed"):
            allocate(ex)

    def test_local_docker_target_is_probed_only_once(self):
        ex = Mock(target={"transport": "local"})
        ex.docker.return_value.stdout = b""
        ex.run.return_value.stdout = b"[]"
        self.assertEqual(allocate(ex), {"gateway": 32772})
        self.assertEqual(ex.run.call_count, 1)
        self.local_probe.assert_not_called()

    def test_actual_host_probe_detects_bound_socket_without_contacting_service(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            result = subprocess.check_output([sys.executable, "-c", PROBE, "[" + str(port) + "]"])
            self.assertEqual(result.strip(), ("[" + str(port) + "]").encode())
            self.assertEqual(local_unavailable_ports({"gateway": port}), [port])

    def test_probe_failure_is_not_treated_as_a_free_port(self):
        ex = Mock()
        ex.target = {"transport": "ssh"}
        ex.docker.return_value.stdout = b""
        ex.run.side_effect = WorkbenchError("python3 not found")
        with self.assertRaisesRegex(WorkbenchError, "python3 not found"):
            allocate(ex)
        self.local_probe.assert_not_called()

    def test_probe_accepts_released_time_wait_but_rejects_reusable_live_listener(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            output = subprocess.check_output([sys.executable, "-c", PROBE, f"[{port}]"])
            self.assertEqual(output.strip(), f"[{port}]".encode())
            with socket.create_connection(("127.0.0.1", port)) as client:
                accepted, _ = listener.accept()
                accepted.close()  # Server performs the active close and enters TIME_WAIT.
                self.assertEqual(client.recv(1), b"")
        output = subprocess.check_output([sys.executable, "-c", PROBE, f"[{port}]"])
        self.assertEqual(output.strip(), b"[]")


if __name__ == "__main__":
    unittest.main()
