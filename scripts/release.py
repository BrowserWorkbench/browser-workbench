#!/usr/bin/env python3
"""Validate and package a desktop plugin from an explicit source allowlist."""

from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from browser_workbench.distribution import (
    collect,
    dockerignore_text,
    read_checked,
    validate_content,
)

FILES = {
    "plugin.json",
    "pyproject.toml",
    "Dockerfile",
    ".dockerignore",
    ".gitignore",
    "README.md",
    "README.en.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "PRIVACY.md",
    "CHANGELOG.md",
    ".editorconfig",
    ".prettierrc.json",
    ".prettierignore",
    ".taplo.toml",
}
PLUGIN_DIRS = {
    ".codex-plugin",
    ".agents",
    "skills",
    "scripts",
    "src",
    "runtime",
    "assets",
    "docs",
    "legal",
}
SOURCE_DIRS = PLUGIN_DIRS | {"tests", ".github"}
VERSION_FILES = (
    "plugin.json",
    "pyproject.toml",
    "src/browser_workbench/__init__.py",
    "src/browser_workbench/sessions.py",
    ".codex-plugin/plugin.json",
)


def validate_version(version: str) -> None:
    # Use the same spelling in Python metadata, plugin manifests and Docker tags.
    number = r"(?:0|[1-9][0-9]*)"
    if (
        not isinstance(version, str)
        or len(version) > 128
        or not re.fullmatch(rf"{number}\.{number}\.{number}(?:(?:a|b|rc){number})?", version)
    ):
        raise ValueError("version must be X.Y.Z with optional aN, bN or rcN prerelease")


def string_assignment(source: str, name: str, filename: str) -> ast.Constant:
    """Read a literal top-level assignment without importing the inspected source."""
    try:
        matches = [
            item.value
            for item in ast.parse(source, filename=filename).body
            if isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
            and item.targets[0].id == name
        ]
    except SyntaxError as exc:
        raise ValueError(f"invalid Python source in {filename}") from exc
    if (
        len(matches) != 1
        or not isinstance(matches[0], ast.Constant)
        or not isinstance(matches[0].value, str)
    ):
        raise ValueError(f"{filename} must declare one literal {name} string")
    return matches[0]


def replace_assignment(source: str, name: str, value: str, filename: str) -> str:
    node = string_assignment(source, name, filename)
    lines = source.encode().splitlines(keepends=True)
    start = sum(map(len, lines[: node.lineno - 1])) + node.col_offset
    end = sum(map(len, lines[: node.end_lineno - 1])) + node.end_col_offset
    return (source.encode()[:start] + json.dumps(value).encode() + source.encode()[end:]).decode()


def image_repository(image: str) -> str:
    match = re.fullmatch(r"([^@\s]+):([^/:@\s]+)", image)
    if not match:
        raise ValueError("default IMAGE must have an explicit tag and no digest")
    return match[1]


def write_updates(root: Path, updates: dict[str, bytes], originals: dict) -> None:
    """Validate every destination before writing; keep descriptors for rollback."""
    with ExitStack() as stack:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root_fd)
        handles = {}
        for name in updates:
            directory = root_fd
            for component in Path(name).parts[:-1]:
                directory = os.open(
                    component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
                )
                stack.callback(os.close, directory)
            descriptor = os.open(
                Path(name).name,
                os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory,
            )
            handle = stack.enter_context(os.fdopen(descriptor, "r+b"))
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError(f"unsafe version update destination: {name}")
            if handle.read() != originals[name].data:
                raise ValueError(f"source changed during version validation: {name}")
            handles[name] = handle
        try:
            for name, data in updates.items():
                handle = handles[name]
                handle.seek(0)
                handle.write(data)
                handle.truncate()
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            for name, handle in handles.items():
                handle.seek(0)
                handle.write(originals[name].data)
                handle.truncate()
                handle.flush()
                os.fsync(handle.fileno())
            raise


def paths(root: Path, *, source=False) -> list[Path]:
    directories = SOURCE_DIRS if source else PLUGIN_DIRS
    return collect(root, directories | FILES)


def compatibility_manifest(manifest: dict) -> dict:
    extension = manifest["extensions"]["com.openai"]
    result = {key: value for key, value in manifest.items() if key not in {"$schema", "extensions"}}
    result.update(
        skills="./skills/",
        requires_local_executor=extension["requires_local_executor"],
        interface=extension["interface"],
    )
    result["extensions"] = {"com.openai": {"onboardingSkill": extension["onboardingSkill"]}}
    return result


def set_version(root: Path, version: str) -> dict:
    """Validate a complete prospective source snapshot before updating metadata."""
    validate_version(version)
    selected = paths(root, source=True)
    originals = {path.relative_to(root).as_posix(): read_checked(root, path) for path in selected}
    for name in VERSION_FILES:
        if name not in originals:
            raise ValueError(f"missing version update input: {name}")

    manifest = json.loads(originals["plugin.json"].data)
    manifest["version"] = version
    updates = {"plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"}
    project = originals["pyproject.toml"].data.decode()
    tomllib.loads(project)
    section = re.search(r"(?ms)^\[project\][ \t]*(?:#[^\n]*)?\n(?P<body>.*?)(?=^\[|\Z)", project)
    if section is None:
        raise ValueError("pyproject.toml must contain a [project] table")
    body, count = re.subn(
        r"(?m)^([ \t]*version[ \t]*=[ \t]*)(?:\"[^\"\n]*\"|'[^'\n]*')([ \t]*(?:#[^\n]*)?)$",
        lambda match: match[1] + json.dumps(version) + match[2],
        section["body"],
    )
    if count != 1:
        raise ValueError("pyproject.toml must declare one literal project version")
    updates["pyproject.toml"] = (
        project[: section.start("body")] + body + project[section.end("body") :]
    )
    runtime_name = "src/browser_workbench/__init__.py"
    updates[runtime_name] = replace_assignment(
        originals[runtime_name].data.decode(), "__version__", version, runtime_name
    )
    sessions_name = "src/browser_workbench/sessions.py"
    session_source = originals[sessions_name].data.decode()
    image = string_assignment(session_source, "IMAGE", sessions_name).value
    updates[sessions_name] = replace_assignment(
        session_source, "IMAGE", image_repository(image) + ":" + version, sessions_name
    )
    updates[".codex-plugin/plugin.json"] = (
        json.dumps(compatibility_manifest(manifest), ensure_ascii=False, indent=2) + "\n"
    )
    encoded = {name: body.encode() for name, body in updates.items()}
    for name, data in encoded.items():
        validate_content(Path(name), data)
    with tempfile.TemporaryDirectory(prefix="browser-workbench-version-") as temporary:
        snapshot = Path(temporary)
        for name, source in originals.items():
            destination = snapshot / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(encoded.get(name, source.data))
            destination.chmod(source.mode)
        report = inspect(snapshot)
        if report["errors"]:
            raise ValueError(json.dumps(report, ensure_ascii=False, indent=2))
    write_updates(root, encoded, originals)
    return {"version": version, "updated": list(VERSION_FILES)}


def inspect(root: Path, *, tag=None) -> dict:
    errors, blockers = [], []

    def text(name):
        return read_checked(root, root / name).data.decode()

    manifest = json.loads(text("plugin.json"))
    project = tomllib.loads(text("pyproject.toml"))["project"]
    version = manifest["version"]
    try:
        validate_version(version)
    except ValueError as exc:
        errors.append(str(exc))
    if project["version"] != version:
        errors.append("Python and plugin versions differ")
    if project.get("license") != manifest.get("license") or project.get("authors", [{}])[0] != {
        key: value for key, value in manifest.get("author", {}).items() if key in {"name", "email"}
    }:
        errors.append("Python and plugin publisher/license metadata differ")
    runtime = text("src/browser_workbench/__init__.py")
    try:
        if string_assignment(runtime, "__version__", "__init__.py").value != version:
            errors.append("runtime __version__ differs from the manifest")
        image = string_assignment(
            text("src/browser_workbench/sessions.py"), "IMAGE", "sessions.py"
        ).value
        if image != f"{image_repository(image)}:{version}":
            errors.append("default IMAGE tag differs from the manifest version")
    except ValueError as exc:
        errors.append(str(exc))
    if tag is not None and tag != f"v{version}":
        errors.append(f"tag {tag!r} must equal v{version}")
    extension = manifest.get("extensions", {}).get("com.openai", {})
    if extension.get("interface", {}).get("developerName") != manifest.get("author", {}).get(
        "name"
    ):
        errors.append("interface developerName differs from the publisher")
    if extension.get("requires_local_executor") is not True:
        errors.append("desktop execution must be declared")
    if json.loads(text(".codex-plugin/plugin.json")) != compatibility_manifest(manifest):
        errors.append("compatibility manifest is stale: run scripts/release.py sync-manifest")
    if text(".dockerignore") != dockerignore_text():
        errors.append("stale .dockerignore: run scripts/build_context.py --sync-dockerignore")
    marketplace = json.loads(text(".agents/plugins/marketplace.json"))
    entries = marketplace.get("plugins", [])
    if (
        len(entries) != 1
        or entries[0].get("name") != manifest["name"]
        or entries[0].get("source") != {"source": "local", "path": "./"}
    ):
        errors.append("repo marketplace must resolve this plugin's root")
    required = [
        "Dockerfile",
        "README.md",
        "README.en.md",
        "THIRD_PARTY_NOTICES.md",
        "legal/GPL-3.0.txt",
        "legal/Apache-2.0.txt",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "PRIVACY.md",
        "CHANGELOG.md",
        "docs/installation.md",
        "docs/releasing.md",
    ]
    required += [
        "runtime/jsrpc/install.py",
        "runtime/jsrpc/bridge.mjs",
        "runtime/jsrpc/vendor/LICENSE",
        "skills/jsrpc/SKILL.md",
    ]
    required += [
        "legal/requests-go-MIT.txt",
        "skills/requests-go/SKILL.md",
    ]
    required += [extension.get("onboardingSkill", "missing")]
    required += [
        extension.get("interface", {}).get(key, "missing") for key in ("composerIcon", "logo")
    ]
    for name in required:
        destination = (root / name).resolve()
        if not destination.is_relative_to(root.resolve()) or not destination.is_file():
            errors.append(f"missing or external package resource: {name}")
    try:
        selected = paths(root, source=True)
    except ValueError as exc:
        errors.append(str(exc))
        selected = []
    selected_names = {p.relative_to(root).as_posix() for p in selected}
    # Check literal local Markdown links so packaged skills don't depend on siblings
    # outside this project. URLs and same-page anchors are not filesystem links.
    for path in selected:
        if path.suffix not in {".md", ".json", ".py", ".toml", ".sh", ".yml", ".yaml"}:
            continue
        body = read_checked(root, path).data.decode()
        if path.suffix == ".md":
            for link in re.findall(r"\]\(([^)]+)\)", body):
                link = link.split("#", 1)[0].strip("<>")
                if not link or "://" in link or link.startswith("mailto:"):
                    continue
                target = (path.parent / link).resolve()
                if not target.is_relative_to(root.resolve()) or not target.exists():
                    errors.append(f"broken/external local link in {path.relative_to(root)}: {link}")
                elif (
                    target.is_file()
                    and target.relative_to(root.resolve()).as_posix() not in selected_names
                ):
                    errors.append(
                        f"link targets an excluded file in {path.relative_to(root)}: {link}"
                    )
    for skill in sorted((root / "skills").iterdir()):
        if not skill.is_dir():
            continue
        entry = skill / "SKILL.md"
        body = read_checked(root, entry).data.decode() if entry.is_file() else ""
        front = body.split("---", 2)
        if (
            len(front) < 3
            or not re.search(r"(?m)^name: " + re.escape(skill.name) + r"\s*$", front[1])
            or not re.search(r"(?m)^description: .+", front[1])
        ):
            errors.append(f"invalid skill entrypoint: {skill.name}")
    if not (root / "LICENSE").is_file() or not manifest.get("license"):
        blockers.append("Choose the project license; add LICENSE and manifest license metadata.")
    author = manifest.get("author", {})
    if author.get("name", "") in {"", "Local developer"}:
        blockers.append("Provide the public publisher/copyright-holder name.")
    if (
        not author.get("email")
        or author["email"] == "a@b.c"
        or author["email"].endswith("@example.com")
    ):
        blockers.append(
            "Replace the placeholder contact email with a working public support/security address."
        )
    repository = manifest.get("repository", "")
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        blockers.append("Provide the actual GitHub repository URL.")
    return {
        "version": version,
        "errors": errors,
        "blockers": blockers,
        "public_ready": not errors and not blockers,
        "source_file_count": len(selected),
    }


def package(root: Path, output: Path, *, preview=False) -> list[Path]:
    report = inspect(root)
    if report["errors"] or (report["blockers"] and not preview):
        raise ValueError(json.dumps(report, ensure_ascii=False, indent=2))
    version = report["version"]
    stem = f"browser-workbench-{version}" + ("-preview" if preview else "")
    output.mkdir(parents=True, exist_ok=True)
    names = [stem + ".zip", stem + "-source.tar.gz", "SHA256SUMS"]
    if any((output / name).exists() for name in names):
        raise ValueError("output artifacts already exist; choose a new output directory")
    with tempfile.TemporaryDirectory(prefix=".package-", dir=output) as temporary:
        stage = Path(temporary)
        with zipfile.ZipFile(stage / names[0], "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in paths(root):
                source = read_checked(root, path)
                info = zipfile.ZipInfo(
                    "browser-workbench/" + path.relative_to(root).as_posix(), (1980, 1, 1, 0, 0, 0)
                )
                info.create_system = 3
                info.external_attr = (0o100000 | source.mode) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, source.data)
        with (
            (stage / names[1]).open("wb") as stream,
            gzip.GzipFile(fileobj=stream, mode="wb", filename="", mtime=0) as compressed,
        ):
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                for path in paths(root, source=True):
                    source = read_checked(root, path)
                    info = tarfile.TarInfo(stem + "/" + path.relative_to(root).as_posix())
                    info.size, info.mode, info.mtime = len(source.data), source.mode, 0
                    archive.addfile(info, io.BytesIO(source.data))
        sums = [
            hashlib.sha256((stage / name).read_bytes()).hexdigest() + "  " + name
            for name in names[:2]
        ]
        (stage / names[2]).write_text("\n".join(sums) + "\n")
        for name in names:
            # Exclusive creation also handles a concurrent invocation safely.
            with (output / name).open("xb") as destination:
                destination.write((stage / name).read_bytes())
    return [output / name for name in names]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument(
        "--public", action="store_true", help="fail on missing release identity/license"
    )
    check.add_argument("--tag")
    build = commands.add_parser("package")
    build.add_argument(
        "--preview",
        action="store_true",
        help="allow incomplete publisher/license metadata for local testing only",
    )
    build.add_argument("--output", type=Path, default=ROOT / "dist")
    commands.add_parser("sync-manifest")
    update = commands.add_parser("set-version", help="synchronize project version metadata")
    update.add_argument("version", metavar="VERSION")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "set-version":
            print(json.dumps(set_version(root, args.version), ensure_ascii=False, indent=2))
        elif args.command == "sync-manifest":
            data = compatibility_manifest(json.loads((root / "plugin.json").read_text()))
            (root / ".codex-plugin/plugin.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            )
        elif args.command == "check":
            result = inspect(root, tag=args.tag)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1 if result["errors"] or (args.public and result["blockers"]) else 0
        else:
            print(
                json.dumps(
                    {
                        "artifacts": [
                            str(p.resolve())
                            for p in package(root, args.output, preview=args.preview)
                        ],
                        "preview": args.preview,
                    },
                    indent=2,
                )
            )
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, str(exc) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
