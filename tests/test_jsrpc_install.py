import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "jsrpc_install", Path(__file__).resolve().parents[1] / "runtime/jsrpc/install.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class JsRpcInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def download(self, data, failure=False):
        def run(args, **kwargs):
            Path(args[args.index("--output") + 1]).write_bytes(data)
            if failure:
                raise subprocess.CalledProcessError(22, args)
            return subprocess.CompletedProcess(args, 0)

        return patch.object(installer.subprocess, "run", side_effect=run)

    def test_both_architectures_use_official_urls_and_install_executable_bytes(self):
        for arch in ["amd64", "arm64"]:
            data = ("synthetic upstream " + arch).encode()
            with self.subTest(arch=arch), self.download(data) as download:
                result = installer.install(self.root, arch)
                self.assertEqual(result, self.root / "jsrpc")
                self.assertEqual(result.read_bytes(), data)
                self.assertEqual(result.stat().st_mode & 0o777, 0o755)
                self.assertEqual(
                    download.call_args.args[0][-1],
                    f"https://github.com/jxhczhl/JsRpc/releases/download/v{installer.VERSION}/linux_{arch}",
                )
                self.assertEqual(set(p.name for p in self.root.iterdir()), {"jsrpc"})

    def test_failed_download_is_cleaned_up_without_replacing_binary(self):
        (self.root / "jsrpc").write_bytes(b"previous binary")
        with (
            self.download(b"partial", failure=True),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            installer.install(self.root, "arm64")
        self.assertEqual((self.root / "jsrpc").read_bytes(), b"previous binary")
        self.assertFalse(list(self.root.glob(".jsrpc-download-*")))

    def test_unsupported_architecture_is_rejected_before_download(self):
        with patch.object(installer.subprocess, "run") as run, self.assertRaises(ValueError):
            installer.install(self.root, "riscv64")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
