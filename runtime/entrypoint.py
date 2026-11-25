"""Initialize persistent state and CA, then supervise the desktop and proxy."""

import json
import os
from pathlib import Path
import subprocess
import time

os.umask(0o077)
# Bind-mounted files belong to the target host user, including browser profiles
# created with mode 0700. NSS supplies an account for arbitrary host UIDs.
home = Path(os.environ.get("HOME", "/root"))
home.mkdir(parents=True, exist_ok=True)
if os.geteuid():
    uid, gid = os.geteuid(), os.getegid()
    passwd = [
        line
        for line in Path("/etc/passwd").read_text().splitlines()
        if line.split(":")[2] != str(uid) and not line.startswith("workbench:")
    ]
    passwd.append(f"workbench:x:{uid}:{gid}:Browser Workbench:{home}:/bin/sh")
    Path("/tmp/workbench-passwd").write_text("\n".join(passwd) + "\n")
    groups = [
        line
        for line in Path("/etc/group").read_text().splitlines()
        if line.split(":")[2] != str(gid) and not line.startswith("workbench:")
    ]
    groups.append(f"workbench:x:{gid}:")
    Path("/tmp/workbench-group").write_text("\n".join(groups) + "\n")
for name in ["ca", "profiles", "captures", "exports", "recordings", "addons", "overrides"]:
    Path("/data", name).mkdir(parents=True, exist_ok=True)
secret_file = Path("/data/secrets.json")
while not secret_file.exists():
    time.sleep(0.1)
secrets = json.loads(secret_file.read_text())
os.environ["MITMPROXY_WEB_PASSWORD"] = secrets["mitm"]
ca = Path("/data/ca/mitmproxy-ca-cert.pem")
if not ca.exists():
    bootstrap_env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {"SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"}
    }
    bootstrap = subprocess.Popen(
        [
            "mitmdump",
            "--set",
            "confdir=/data/ca",
            "--listen-host",
            "127.0.0.1",
            "--listen-port",
            "18080",
        ],
        env=bootstrap_env,
    )
    try:
        deadline = time.monotonic() + 30
        while not ca.exists():
            if bootstrap.poll() is not None or time.monotonic() > deadline:
                raise SystemExit("mitmproxy CA initialization failed")
            time.sleep(0.1)
    finally:
        bootstrap.terminate()
        bootstrap.wait(timeout=10)
Path("/data/ca/ca-bundle.crt").write_bytes(
    Path("/etc/ssl/certs/ca-certificates.crt").read_bytes() + b"\n" + ca.read_bytes()
)
if os.geteuid() == 0:
    Path("/usr/local/share/ca-certificates/mitmproxy.crt").write_bytes(ca.read_bytes())
    subprocess.run(["update-ca-certificates"], check=True)
nss = home / ".pki/nssdb"
nss.mkdir(parents=True, exist_ok=True)
if not (nss / "cert9.db").exists():
    subprocess.run(["certutil", "-N", "-d", "sql:" + str(nss), "--empty-password"], check=True)
subprocess.run(["certutil", "-D", "-d", "sql:" + str(nss), "-n", "mitmproxy"], capture_output=True)
subprocess.run(
    ["certutil", "-A", "-d", "sql:" + str(nss), "-n", "mitmproxy", "-t", "C,,", "-i", str(ca)],
    check=True,
)
with open("/run/vncpasswd", "wb") as output:
    subprocess.run(
        ["vncpasswd", "-f"], input=(secrets["vnc"] + "\n").encode(), stdout=output, check=True
    )
os.execv(
    "/opt/venv/bin/supervisord",
    ["/opt/venv/bin/supervisord", "-c", "/etc/supervisor/workbench.conf"],
)
