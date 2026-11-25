"""Image archives, content verification and local/remote builds."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from collections import deque
from pathlib import Path

from .config import WorkbenchError, write_json
from .executor import executor
from .image_audit import audit_archive
from .distribution import DistributionError, image_inputs, write_image_context


SSH_PULL = """import os, subprocess, sys, threading
process = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
def disconnected():
    os.read(sys.stdin.fileno(), 1)
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
threading.Thread(target=disconnected, daemon=True).start()
sys.exit(process.wait())
"""


def _pull_output(process, source):
    tail = deque(maxlen=8)
    with process.stdout:
        for line in process.stdout:
            message = line.decode(errors="replace").rstrip()
            tail.append(message)
            print(f"[{source}] {message}", file=sys.stderr, flush=True)
    code = process.wait()
    if process.stdin:
        process.stdin.close()
    return time.monotonic(), code, "\n".join(tail).strip()


def _stop_pull(process):
    # SSH keeps stdin open for this job. EOF asks the remote Python wrapper to
    # stop its own Docker child, without requiring a PTY or a second connection.
    if process.stdin:
        process.stdin.close()
        try:
            process.wait(timeout=7)
            return
        except subprocess.TimeoutExpired:
            pass
    if process.poll() is not None:
        return
    try:
        # Each local Docker/SSH client has its own process group. Closing the
        # client connection cancels its pull without touching other Docker jobs.
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
    except ProcessLookupError:
        process.wait()


def pull_default(target):
    """Race the same default version from GHCR and Docker Hub on the chosen host."""
    from .sessions import IMAGE, require_image
    from .storage import runtime_architecture

    ex = executor(target)
    host = ex.inspect_host()
    platform = "linux/" + runtime_architecture(host)
    repository = IMAGE
    sources = [f"{registry}/{repository}" for registry in ("ghcr.io", "docker.io")]
    records = {source: {"image": source, "status": "pulling"} for source in sources}
    processes = {}
    pool = ThreadPoolExecutor(max_workers=len(sources))
    jobs = {}
    winner = metadata = None
    started = time.monotonic()
    try:
        for source in sources:
            print(f"Pulling {source} ({platform})…", file=sys.stderr, flush=True)
            try:
                remote = target["transport"] == "ssh"
                command = ex.docker_args("pull", "--platform", platform, source)
                if remote:
                    command = ["python3", "-c", SSH_PULL, *command]
                process = subprocess.Popen(
                    ex.command(command),
                    stdin=subprocess.PIPE if remote else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError as exc:
                records[source].update(status="failed", error=str(exc))
                continue
            processes[source] = process
            jobs[pool.submit(_pull_output, process, source)] = source
        pending = set(jobs)
        while pending and winner is None:
            completed, pending = wait(pending, return_when=FIRST_COMPLETED)
            for job in sorted(completed, key=lambda item: item.result()[0]):
                source = jobs[job]
                _, code, output = job.result()
                if code:
                    records[source].update(status="failed", error=output or f"pull exited ({code})")
                    continue
                try:
                    metadata = require_image(ex, source, project_storage=True, host=host)
                except (WorkbenchError, ValueError, KeyError) as exc:
                    records[source].update(status="failed", error=str(exc))
                    continue
                winner = source
                records[source]["status"] = "selected"
                break
    finally:
        try:
            for source, process in processes.items():
                if records[source]["status"] == "pulling" and process.poll() is None:
                    records[source]["status"] = "cancelled"
                _stop_pull(process)
        finally:
            pool.shutdown(wait=True)
    for job, source in jobs.items():
        if records[source]["status"] == "pulling":
            _, code, output = job.result()
            records[source]["status"] = "downloaded" if code == 0 else "failed"
            if code:
                records[source]["error"] = output or f"pull exited ({code})"
    if winner is None:
        errors = "; ".join(f"{source}: {record['error']}" for source, record in records.items())
        raise WorkbenchError("default image pull failed from both registries: " + errors)
    # Use the selected immutable image ID after the other clients have stopped,
    # so existing default session/download commands work whichever registry won.
    ex.docker("tag", metadata["Id"], IMAGE)
    return {
        "status": "pulled",
        "image": IMAGE,
        "source": winner,
        "image_id": metadata["Id"],
        "platform": platform,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "sources": list(records.values()),
    }


def source_root(explicit: Path | None = None) -> Path:
    candidates = (
        [explicit] if explicit is not None else [Path(__file__).resolve().parents[2], Path.cwd()]
    )
    for candidate in candidates:
        candidate = candidate.expanduser().resolve()
        if (candidate / "Dockerfile").is_file() and (candidate / "src/browser_workbench").is_dir():
            return candidate
    raise WorkbenchError("image build needs the plugin source: use --source PATH_TO_PLUGIN")


def context_files(root: Path) -> list[Path]:
    """Use the same source policy as plugin packaging and CI builds."""
    try:
        return image_inputs(root)
    except DistributionError as exc:
        raise WorkbenchError(str(exc)) from None


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(target: dict, image: str, output: Path):
    output = output.expanduser().resolve()
    if output.exists() or Path(str(output) + ".json").exists():
        raise WorkbenchError("archive or manifest already exists")
    ex = executor(target)
    metadata = json.loads(ex.docker("image", "inspect", image).stdout)[0]
    if (metadata.get("Config", {}).get("Labels") or {}).get(
        "io.browser-workbench.cloakbrowser-bundled"
    ) == "1":
        raise WorkbenchError(
            "this old image bundles CloakBrowser; rebuild the current Dockerfile before saving/transferring it"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=output.parent, prefix=".image-")
    try:
        with os.fdopen(fd, "wb") as stream:
            ex.docker("image", "save", image, stdout=stream, timeout=None)
        audit = audit_archive(temp)
        os.replace(temp, output)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    result = {
        "image": image,
        "image_id": metadata["Id"],
        "architecture": metadata["Architecture"],
        "os": metadata["Os"],
        "sha256": digest(output),
        "bytes": output.stat().st_size,
        "cloakbrowser_bundled": False,
        "layer_audit": audit,
    }
    write_json(Path(str(output) + ".json"), result)
    return result


def load(target: dict, archive: Path):
    archive = archive.expanduser().resolve()
    metadata = json.loads(Path(str(archive) + ".json").read_text())
    if digest(archive) != metadata["sha256"]:
        raise WorkbenchError("image archive SHA-256 mismatch; nothing was loaded")
    audit_archive(archive)
    ex = executor(target)
    info = ex.inspect_host()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(info["architecture"], info["architecture"])
    if metadata["os"] != "linux" or metadata["architecture"] != arch:
        raise WorkbenchError("image platform differs from the target Docker host")
    # Stream through SSH without buffering an entire image in memory.
    import subprocess

    with archive.open("rb") as stream:
        result = subprocess.run(
            ex.command(ex.docker_args("image", "load")),
            stdin=stream,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    if result.returncode:
        raise WorkbenchError(result.stderr.decode(errors="replace"))
    installed = json.loads(ex.docker("image", "inspect", metadata["image"]).stdout)[0]
    if installed["Id"] != metadata["image_id"]:
        raise WorkbenchError("loaded image ID does not match archive manifest")
    return metadata


def build(target: dict, root: Path, image: str, platform: str | None = None):
    # Seal the validated bytes before contacting Docker or an SSH target.
    with tempfile.TemporaryFile() as stream:
        try:
            write_image_context(root, stream)
        except DistributionError as exc:
            raise WorkbenchError(str(exc)) from None
        stream.seek(0)
        ex = executor(target)
        ex.inspect_host()
        import subprocess

        argv = ex.docker_args(
            "build", "--build-arg", "MIRROR_PROFILE=" + target.get("mirror", "global"), "-t", image
        )
        if platform:
            argv.extend(["--platform", platform])
        result = subprocess.run(ex.command([*argv, "-"]), stdin=stream)
        if result.returncode:
            raise WorkbenchError("image build failed")
    return {
        "image": image,
        "target": target,
        "status": "built",
        "cloakbrowser_bundled": False,
        "iv8_bundled": True,
    }
