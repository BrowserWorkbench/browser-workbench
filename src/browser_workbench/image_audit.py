"""Check every saved Docker layer, including files hidden by later deletions."""

import json
from pathlib import PurePosixPath
import tarfile

from .config import WorkbenchError


def restricted_path(name):
    parts = PurePosixPath(name).parts
    return (
        ".cloakbrowser" in parts
        or ("cache" in parts and "cloakbrowser" in parts)
        or ("runtimes" in parts and "cloakbrowser" in parts)
        or bool(parts and parts[-1] == "chrome")
    )


def audit_archive(path):
    with tarfile.open(path) as archive:
        manifest = json.load(archive.extractfile("manifest.json"))
        layers = {layer for image in manifest for layer in image["Layers"]}
        for name in layers:
            with (
                archive.extractfile(name) as stream,
                tarfile.open(fileobj=stream, mode="r|*") as layer,
            ):
                for member in layer:
                    if not member.isdir() and (
                        restricted_path(member.name) or restricted_path(member.linkname)
                    ):
                        raise WorkbenchError(
                            f"image contains a browser binary/cache in layer {name}: {member.name}; rebuild without bundled CloakBrowser"
                        )
    return {"layers_checked": len(layers), "cloakbrowser_cache_entries": 0}
