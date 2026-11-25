"""Shared, dependency-free policy for publishing source and image build inputs."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
import gzip
import io
import os
from pathlib import Path
import re
import stat
import tarfile


class DistributionError(ValueError):
    """A source input cannot safely be included in a distribution."""


# Generated/dependency trees are omitted without opening their contents.
SKIP_DIRECTORIES = (
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
    "dist",
    "build",
    "*.egg-info",
)
SKIP_FILES = ("*.pyc", "*.pyo", ".ds_store")
PRIVATE_DIRECTORIES = (
    ".ssh",
    ".aws",
    ".azure",
    ".docker",
    ".gnupg",
    ".codex",
    ".browserworkbench",
    ".cloakbrowser",
    ".state",
    "sessions",
    "profiles",
    "captures",
    "recordings",
    "exports",
    "validation",
    "artifacts",
)
PRIVATE_NAMES = (
    "secrets.json",
    "access.json",
    "session.json",
    "bindings.json",
    "credentials.json",
    "credentials",
    "auth.json",
    "hosts.yml",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "known_hosts",
    "authorized_keys",
    "cookies",
    "cookies.txt",
    "history",
    "login data",
    "web data",
    "local state",
    "network persistent state",
)
PRIVATE_SUFFIXES = (
    ".har",
    ".mitm",
    ".mp4",
    ".pcap",
    ".pcapng",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".log",
    ".so",
    ".pyd",
    ".node",
    ".exe",
    ".dll",
    ".dylib",
    ".tar",
    ".gz",
    ".tgz",
    ".zip",
    ".whl",
    ".xz",
    ".bz2",
    ".7z",
    ".rar",
    ".zst",
)
PRIVATE_GLOBS = (
    ".env*",
    "*.env",
    "*.env.*",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "id_dsa*",
    *(
        variant
        for name in PRIVATE_NAMES
        for variant in (
            name,
            name + ".*",
            name + "~",
            name + "-journal",
            name + "-wal",
            name + "-shm",
        )
    ),
    *(
        variant
        for suffix in PRIVATE_SUFFIXES
        for variant in ("*" + suffix, "*" + suffix + ".*", "*" + suffix + "-*", "*" + suffix + "~")
    ),
)
IMAGE_REQUIRED = (
    "Dockerfile",
    ".dockerignore",
    "pyproject.toml",
    "src",
    "runtime",
    "skills/iv8/scripts/run_iv8.py",
)
IMAGE_OPTIONAL = ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "legal")
IMAGE_DIRECTORIES = {"src", "runtime", "legal"}
MAX_SOURCE_BYTES = 100 * 1024 * 1024
CONTENT_RULES = (
    (
        "private key material",
        re.compile(
            rb"-----BEGIN (?:(?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY"
            rb"|PGP PRIVATE KEY BLOCK)-----"
        ),
    ),
    (
        "GitHub token",
        re.compile(
            rb"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{40,})"
        ),
    ),
    ("Docker Hub token", re.compile(rb"(?<![A-Za-z0-9_])dckr_pat_[A-Za-z0-9_-]{20,}")),
    ("API key", re.compile(rb"(?<![A-Za-z0-9_])sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")),
    ("AWS access key", re.compile(rb"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])")),
)


def matches(name: str, patterns) -> bool:
    return any(fnmatchcase(name.casefold(), pattern) for pattern in patterns)


def include_path(relative: Path, *, directory=False) -> bool:
    """Return False for caches; reject private paths before reading any bytes."""
    if relative.is_absolute() or ".." in relative.parts or "\\" in str(relative):
        raise DistributionError("distribution input must have a safe relative path")
    parents = relative.parts if directory else relative.parts[:-1]
    if any(matches(part, SKIP_DIRECTORIES) for part in relative.parts):
        return False
    if not directory and matches(relative.name, SKIP_FILES):
        return False
    if any(matches(part, PRIVATE_DIRECTORIES) for part in parents):
        raise DistributionError(f"private/generated directory in distribution input: {relative}")
    if matches(relative.name, PRIVATE_GLOBS):
        raise DistributionError(f"private/generated file in distribution input: {relative}")
    return True


def validate_content(relative: Path, data: bytes) -> None:
    if data.startswith(
        (
            b"\x7fELF",
            b"MZ",
            b"\xfe\xed\xfa\xce",
            b"\xfe\xed\xfa\xcf",
            b"\xce\xfa\xed\xfe",
            b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe",
        )
    ):
        raise DistributionError(f"compiled binary in distribution input: {relative}")
    if data.startswith(b"SQLite format 3\x00"):
        raise DistributionError(f"database in distribution input: {relative}")
    if (
        data.startswith(
            (
                b"PK\x03\x04",
                b"PK\x05\x06",
                b"\x1f\x8b",
                b"\xfd7zXZ\x00",
                b"BZh",
                b"7z\xbc\xaf\x27\x1c",
                b"Rar!",
                b"\x28\xb5\x2f\xfd",
            )
        )
        or data[257:262] == b"ustar"
    ):
        raise DistributionError(f"opaque archive in distribution input: {relative}")
    for reason, pattern in CONTENT_RULES:
        if pattern.search(data):
            # Never include the matching secret or a source-line excerpt.
            raise DistributionError(f"{reason} in distribution input: {relative}")


@dataclass(frozen=True)
class SourceInput:
    data: bytes
    mode: int


def read_checked(root: Path, path: Path) -> SourceInput:
    """Open each component without following links and validate the bytes returned."""
    relative = path.relative_to(root)
    if not include_path(relative):
        raise DistributionError(f"excluded generated input: {relative}")
    directory = None
    fd = None
    try:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in relative.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise DistributionError(f"non-regular distribution input: {relative}")
        if metadata.st_nlink != 1:
            raise DistributionError(f"hard-linked distribution input: {relative}")
        if metadata.st_size > MAX_SOURCE_BYTES:
            raise DistributionError(f"distribution input exceeds 100 MiB: {relative}")
        with os.fdopen(fd, "rb") as stream:
            fd = None
            data = stream.read(MAX_SOURCE_BYTES + 1)
        if len(data) > MAX_SOURCE_BYTES:
            raise DistributionError(f"distribution input exceeds 100 MiB: {relative}")
    except OSError:
        raise DistributionError(f"unreadable or symlink distribution input: {relative}") from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)
    validate_content(relative, data)
    return SourceInput(data, 0o755 if metadata.st_mode & 0o111 else 0o644)


def collect(root: Path, entries) -> list[Path]:
    """Walk only explicitly selected entries; never recurse into dependency caches."""
    paths = []

    def visit(path):
        relative = path.relative_to(root)
        metadata = path.lstat()
        directory = stat.S_ISDIR(metadata.st_mode)
        if not include_path(relative, directory=directory):
            return
        if stat.S_ISLNK(metadata.st_mode):
            raise DistributionError(f"symlink distribution input: {relative}")
        if directory:
            for child in sorted(path.iterdir()):
                visit(child)
        else:
            read_checked(root, path)
            paths.append(path)

    for entry in sorted(set(entries)):
        path = root / entry
        # Reject linked ancestors of individually selected nested files as well.
        for parent in path.parents:
            if parent == root:
                break
            if parent.is_symlink():
                raise DistributionError(f"symlink distribution input: {parent.relative_to(root)}")
        if path.exists() or path.is_symlink():
            visit(path)
    return sorted(paths)


def _case_pattern(pattern):
    # Docker patterns are case-sensitive; the shared policy is not.
    return "".join(
        f"[{c.lower()}{c.upper()}]" if c.isascii() and c.isalpha() else c for c in pattern
    )


def dockerignore_text() -> str:
    lines = [
        "# Generated by scripts/build_context.py --sync-dockerignore; do not edit.",
        "# Content checks require browserctl image build or scripts/build_context.py.",
        "**",
    ]
    for name in IMAGE_REQUIRED + IMAGE_OPTIONAL:
        lines.append("!" + name + ("/**" if name in IMAGE_DIRECTORIES else ""))
    lines.append("# Exclusions follow allowlists so nested private inputs stay excluded.")
    for pattern in dict.fromkeys(
        (*SKIP_DIRECTORIES, *SKIP_FILES, *PRIVATE_DIRECTORIES, *PRIVATE_GLOBS)
    ):
        lines.append("**/" + _case_pattern(pattern))
    return "\n".join(lines) + "\n"


def image_inputs(root: Path) -> list[Path]:
    for entry in IMAGE_REQUIRED:
        if not (root / entry).exists() and not (root / entry).is_symlink():
            raise DistributionError(f"missing image build input: {entry}")
    paths = collect(root, IMAGE_REQUIRED + IMAGE_OPTIONAL)
    if read_checked(root, root / ".dockerignore").data.decode() != dockerignore_text():
        raise DistributionError(
            "stale .dockerignore; run python3 scripts/build_context.py --sync-dockerignore"
        )
    return paths


def write_image_context(root: Path, stream) -> None:
    """Produce a validated snapshot; callers send it only after this returns."""
    paths = image_inputs(root)
    with gzip.GzipFile(fileobj=stream, mode="wb", filename="", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.GNU_FORMAT) as archive:
            for path in paths:
                source = read_checked(root, path)
                info = tarfile.TarInfo(path.relative_to(root).as_posix())
                info.size, info.mode, info.mtime = len(source.data), source.mode, 0
                archive.addfile(info, io.BytesIO(source.data))
