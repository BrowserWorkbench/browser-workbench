"""Real SSH transport against an isolated loopback sshd, never the user's servers."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from browser_workbench.executor import executor


@unittest.skipUnless(
    os.geteuid() == 0 and shutil.which("sshd") and Path("/run/sshd").exists(),
    "requires root and local sshd runtime directory",
)
class SSHIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bw-ssh-test-")
        cls.root = Path(cls.temp.name)
        for name in ["host", "client"]:
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(cls.root / name)],
                check=True,
            )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        (cls.root / "sshd_config").write_text(f"""Port {port}
ListenAddress 127.0.0.1
HostKey {cls.root}/host
AuthorizedKeysFile {cls.root}/client.pub
PidFile {cls.root}/sshd.pid
StrictModes no
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin yes
UsePAM no
""")
        host_key = " ".join((cls.root / "host.pub").read_text().split()[:2])
        (cls.root / "known_hosts").write_text(f"[127.0.0.1]:{port} {host_key}\n")
        (cls.root / "ssh_config").write_text(f"""Host bw-test
  HostName 127.0.0.1
  Port {port}
  User root
  IdentityFile {cls.root}/client
  IdentitiesOnly yes
  UserKnownHostsFile {cls.root}/known_hosts
  StrictHostKeyChecking yes
""")
        cls.log = (cls.root / "sshd.log").open("w+")
        cls.process = subprocess.Popen(
            [shutil.which("sshd"), "-D", "-e", "-f", str(cls.root / "sshd_config")],
            stdout=cls.log,
            stderr=cls.log,
        )
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        cls.ex = executor(
            {"transport": "ssh", "ssh_alias": "bw-test", "ssh_config": str(cls.root / "ssh_config")}
        )

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=5)
        cls.log.close()
        cls.temp.cleanup()

    def test_real_ssh_preserves_arguments_and_binary_stdin(self):
        argument = 'https://example.test/a?x=$(touch /tmp/bw-unwanted); quote=" and space'
        result = self.ex.run(
            [
                "python3",
                "-c",
                "import json,sys; print(json.dumps(sys.argv[1:]));sys.stdout.flush();sys.stdout.buffer.write(sys.stdin.buffer.read())",
                argument,
            ],
            input=b"\x00\xffpayload",
        )
        first, binary = result.stdout.split(b"\n", 1)
        self.assertEqual(json.loads(first), [argument])
        self.assertEqual(binary, b"\x00\xffpayload")


if __name__ == "__main__":
    unittest.main()
