"""Start optional services only after browserctl prepares their private state."""

import json
import os
from pathlib import Path
import sys

root = Path("/data/rpc")
kind = sys.argv[1]
if kind not in {"core", "bridge"} or not (root / "access.json").is_file():
    raise SystemExit("run browserctl rpc start SESSION first")
os.umask(0o077)
(root / "logs").mkdir(exist_ok=True)
fd = os.open(root / "logs" / (kind + ".log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.dup2(fd, 1)
os.dup2(fd, 2)
os.close(fd)
if kind == "core":
    # Fail closed instead of invoking upstream's all-interface default config.
    from browser_workbench.rpc_client import CONFIG

    if (root / "config.yaml").read_text() != CONFIG:
        raise SystemExit("invalid Workbench JsRpc configuration; run rpc start to regenerate")
else:
    from browser_workbench.rpc_client import jsrpc_version

    os.environ["WORKBENCH_JSRPC_VERSION"] = jsrpc_version() or ""
argv = (
    ["/opt/jsrpc/jsrpc", "-c", str(root / "config.yaml")]
    if kind == "core"
    else ["/usr/local/bin/node", "/opt/jsrpc/bridge.mjs"]
)
os.execv(argv[0], argv)
