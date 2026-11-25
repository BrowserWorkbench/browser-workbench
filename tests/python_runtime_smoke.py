"""Exercise offline virtual environment creation in an image.

Run with the image's application Python, without network access and as an
unprivileged user. Only the disposable virtual environment under /tmp is written.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    report = {"tests": [], "python": sys.version.split()[0]}
    with tempfile.TemporaryDirectory(prefix="bw-offline-venv-", dir="/tmp") as directory:
        environment = Path(directory) / "venv"
        subprocess.run(
            [sys.executable, "-I", "-m", "venv", str(environment)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=90,
        )
        python = str(environment / "bin/python")
        probe = """import json, pip, sys
print(json.dumps({'python':sys.version.split()[0], 'pip':pip.__version__,
                  'pip_file':pip.__file__, 'prefix':sys.prefix,
                  'base_prefix':sys.base_prefix, 'executable':sys.executable}))"""
        result = json.loads(
            subprocess.check_output([python, "-I", "-c", probe], text=True, timeout=20)
        )
        assert Path(result["prefix"]).resolve() == environment.resolve(), result
        assert Path(result["base_prefix"]).resolve() == Path(sys.base_prefix).resolve(), result
        assert result["prefix"] != result["base_prefix"], result
        assert Path(result["executable"]) == Path(python), result
        assert Path(result["pip_file"]).resolve().is_relative_to(environment.resolve()), result
        subprocess.run(
            [python, "-I", "-m", "pip", "--version"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
        )
        report["seeded_venv"] = {key: result[key] for key in ("python", "pip")}
    report["tests"].append("offline_new_venv_seeds_isolated_pip")
    report["status"] = "passed"
    print(json.dumps(report))


if __name__ == "__main__":
    main()
