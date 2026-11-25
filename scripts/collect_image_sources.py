#!/usr/bin/env python3
"""Archive exact Debian package sources for an image."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request


def paragraphs(text):
    for paragraph in text.split("\n\n"):
        fields = {}
        key = None
        for line in paragraph.splitlines():
            if line.startswith((" ", "\t")) and key:
                fields[key] += "\n" + line.strip()
            elif ":" in line and not line.startswith("-"):
                key, value = line.split(":", 1)
                fields[key] = value.strip()
        if fields:
            yield fields


def digest(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def request(url):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "BrowserWorkbench-source-delivery"}),
        timeout=120,
    )


def json_url(url):
    for attempt in range(4):
        try:
            with request(url) as response:
                return json.load(response)
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def safe_name(name):
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError(f"Unsafe source filename: {name!r}")
    return name


def download(item, destination):
    path = destination / safe_name(item["name"])
    algorithm = "sha256" if item.get("sha256") else "sha1"
    expected = item[algorithm]
    if path.is_file() and digest(path, algorithm) == expected:
        return path
    temporary = path.with_name(path.name + ".partial")
    for attempt in range(4):
        for url in item["urls"]:
            try:
                with request(url) as response, temporary.open("wb") as stream:
                    shutil.copyfileobj(response, stream, 1024 * 1024)
                if digest(temporary, algorithm) != expected:
                    raise ValueError(f"Checksum mismatch: {item['name']}")
                if temporary.stat().st_size != item["bytes"]:
                    raise ValueError(f"Size mismatch: {item['name']}")
                temporary.replace(path)
                return path
            except (OSError, ValueError):
                temporary.unlink(missing_ok=True)
                if attempt == 3 and url == item["urls"][-1]:
                    raise
        time.sleep(2**attempt)
    raise RuntimeError(f"Download failed: {item['name']}")


def source_files(record):
    directory = record["Directory"]
    if not directory.startswith("pool/") or ".." in directory.split("/"):
        raise ValueError("Unexpected Debian source directory")
    return [
        {
            "sha256": sha,
            "bytes": int(size),
            "name": safe_name(name),
            "urls": [
                f"https://deb.debian.org/{archive}/{directory}/{name}"
                for archive in ("debian", "debian-security")
            ],
        }
        for sha, size, name in (
            line.split() for line in record["Checksums-Sha256"].splitlines() if line.strip()
        )
    ]


def snapshot_files(package, version, destination):
    base = "https://snapshot.debian.org"
    data = json_url(
        f"{base}/mr/package/{urllib.parse.quote(package, safe='')}/"
        f"{urllib.parse.quote(version, safe='')}/srcfiles"
    )
    locations = []
    for entry in data["result"]:
        sha1 = entry["hash"]
        for info in json_url(f"{base}/mr/file/{sha1}/info")["result"]:
            locations.append(
                {
                    "name": safe_name(info["name"]),
                    "bytes": info["size"],
                    "sha1": sha1,
                    "urls": [f"{base}/file/{sha1}"],
                }
            )
    # Identical source tarballs may have been published under several filenames.
    dsc_name = f"{package}_{version.split(':')[-1]}.dsc"
    dsc = next(item for item in locations if item["name"] == dsc_name)
    path = download(dsc, destination)
    fields = next(p for p in paragraphs(path.read_text()) if "Checksums-Sha256" in p)
    if fields.get("Source") != package or fields.get("Version") != version:
        raise ValueError(f"Snapshot source identity mismatch: {package} {version}")
    checks = {
        name: (sha, int(size))
        for sha, size, name in (
            line.split() for line in fields["Checksums-Sha256"].splitlines() if line.strip()
        )
    }
    dsc["sha256"] = digest(path)
    files = [dsc]
    for name, (sha, size) in checks.items():
        item = next(item for item in locations if item["name"] == name)
        if size != item["bytes"]:
            raise ValueError("Snapshot source size mismatch")
        item["sha256"] = sha
        files.append(item)
    return files


def bundle(directory, files, prefix, limit=1_500_000_000):
    groups = [[]]
    size = 0
    for path in sorted(files):
        if path.stat().st_size > limit:
            raise ValueError(f"Source file exceeds archive limit: {path.name}")
        if size + path.stat().st_size > limit and groups[-1]:
            groups.append([])
            size = 0
        groups[-1].append(path)
        size += path.stat().st_size
    archives = []
    for number, group in enumerate(groups, 1):
        archive = directory / f"{prefix}-part{number:02}.tar"
        with tarfile.open(archive, "w") as tar:
            for path in group:
                info = tar.gettarinfo(str(path), "sources/" + path.name)
                info.mtime = info.uid = info.gid = 0
                info.uname = info.gname = ""
                with path.open("rb") as stream:
                    tar.addfile(info, stream)
        archives.append(
            {"name": archive.name, "sha256": digest(archive), "bytes": archive.stat().st_size}
        )
    return archives


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-index", type=Path, help="Reuse apt-cache showsrc output")
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text())
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", args.image, "--format", "{{.Id}}"], text=True
    ).strip()
    if image_id != inventory["image_id"]:
        raise SystemExit("Inventory does not describe this exact image")
    needed = sorted(
        {tuple(row.split("\t")[2:]) for row in inventory["debian_packages"]["output"].splitlines()}
    )
    destination = args.output / "files"
    destination.mkdir(parents=True, exist_ok=True)
    index = args.source_index or args.output / "apt-source-index.txt"
    if not index.is_file():
        packages = sorted({package for package, _ in needed})
        # Positional shell arguments avoid interpolating package names into shell code.
        script = (
            "set -eu\nsed -i 's/Types: deb$/Types: deb deb-src/' "
            "/etc/apt/sources.list.d/debian.sources\napt-get update >&2\n"
            'exec apt-cache showsrc --only-source "$@"'
        )
        with index.open("wb") as output:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--entrypoint",
                    "sh",
                    image_id,
                    "-c",
                    script,
                    "sources",
                    *packages,
                ],
                stdout=output,
                check=True,
                timeout=600,
            )
    records = {
        (p["Package"], p["Version"]): p
        for p in paragraphs(index.read_text())
        if "Package" in p and "Version" in p
    }
    sources = []
    all_files = {}
    for package, version in needed:
        record = records.get((package, version))
        files = source_files(record) if record else snapshot_files(package, version, destination)
        for item in files:
            previous = all_files.get(item["name"])
            if previous and previous["sha256"] != item["sha256"]:
                raise ValueError("Conflicting source filenames")
            all_files[item["name"]] = item
        sources.append(
            {"package": package, "version": version, "files": [f["name"] for f in files]}
        )
    print(f"Collecting {len(sources)} exact source packages / {len(all_files)} files", flush=True)
    with ThreadPoolExecutor(max_workers=6) as executor:
        for count, _ in enumerate(
            executor.map(lambda item: download(item, destination), all_files.values()), 1
        ):
            if count % 50 == 0:
                print(f"Verified {count}/{len(all_files)} files", flush=True)
    architecture = inventory["platform"].split("/")[-1]
    version = json.loads((Path(__file__).resolve().parents[1] / "plugin.json").read_text())[
        "version"
    ]
    prefix = f"browser-workbench-{version}-{architecture}-sources"
    archives = bundle(args.output, [destination / name for name in all_files], prefix)
    report = {
        "image_id": image_id,
        "platform": inventory["platform"],
        "debian_sources": sources,
        "files": list(all_files.values()),
        "archives": archives,
        "note": "Debian sources only; upstream native component source links and license boundaries are in THIRD_PARTY_NOTICES.md.",
    }
    (args.output / f"{prefix}.json").write_text(json.dumps(report, indent=2) + "\n")
    shutil.copyfile(args.inventory, args.output / f"image-inventory-{architecture}.json")
    (args.output / f"SHA256SUMS-sources-{architecture}").write_text(
        "".join(f"{entry['sha256']}  {entry['name']}\n" for entry in archives)
    )
    print(json.dumps({"source_packages": len(sources), "archives": archives}), flush=True)


if __name__ == "__main__":
    main()
