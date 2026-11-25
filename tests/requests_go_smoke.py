"""Requests-go upstream package, CA handling and routing on local/SSH sessions."""

import argparse
import json
from pathlib import Path

from curl_cffi_smoke import check
from test_ssh_integration import SSHIntegrationTests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--ssh", action="store_true")
    args = parser.parse_args()
    checks = []
    check({"transport": "local"}, "local", args.image, checks, backend="requests-go")
    if args.ssh:
        SSHIntegrationTests.setUpClass()
        try:
            check(SSHIntegrationTests.ex.target, "ssh", args.image, checks, backend="requests-go")
        finally:
            SSHIntegrationTests.tearDownClass()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    result = {"status": "passed", "image": args.image, "tests": checks}
    args.report.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
