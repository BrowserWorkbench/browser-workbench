"""Record a Workbench session's actual host, container and CDP mapping without credentials."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from browser_workbench.config import Store
from browser_workbench.sessions import bound, owned_container, endpoints


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    parser.add_argument("--home", type=Path, help="Same state directory as browserctl --home")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    session, ex = bound(Store(args.home), args.session)
    data = owned_container(ex, session)
    if not data["State"]["Running"]:
        raise ValueError("Session is stopped; resume it explicitly before connecting")
    ports = endpoints(data)
    transport = session["target"]["transport"]
    result = {
        "session": session["id"],
        "target_name": session["target_name"],
        "transport": transport,
        "runtime_host": session["host"]["hostname"],
        "docker_id": session["host"]["docker_id"],
        "container": session["container"],
        "image_id": data["Image"],
        "ports": ports,
        "runtime_host_cdp": f"http://127.0.0.1:{ports['gateway']}",
        "client_cdp": f"http://127.0.0.1:{ports['gateway']}" if transport == "local" else None,
        "client_instruction": "Use client_cdp"
        if transport == "local"
        else "Run browserctl session tunnel on the MCP client machine; use its returned cdp URL",
        "browser_note": "CDP becomes ready only after the browser starts; select an exact target ID",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
