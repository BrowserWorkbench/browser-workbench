"""Scope shared browser caches to one acceptance batch and its fixture users."""

import os
from pathlib import Path
from unittest.mock import patch

from browser_workbench import cloak_download, sessions
from browser_workbench.executor import executor

CACHE_ENV = "BW_ACCEPTANCE_CLOAK_CACHE"
NONROOT_OWNER = (65532, 65532)


def runtime_home(target, fallback, *, owner=None):
    shared = os.environ.get(CACHE_ENV)
    if not shared:
        return str(fallback)
    transport = target["transport"]
    if owner is not None:
        uid, gid = owner
    elif transport == "ssh":
        result = executor(target).run(
            ["python3", "-c", "import os; print(os.getuid(), os.getgid())"]
        )
        uid, gid = map(int, result.stdout.split())
    else:
        uid, gid = os.getuid(), os.getgid()
    # Storage already creates a separate Linux architecture directory below this root.
    return str(Path(shared) / f"{transport}-{uid}-{gid}")


def nonroot_storage(project, layout):
    layout.update(uid=NONROOT_OWNER[0], gid=NONROOT_OWNER[1])
    data = Path(layout["data"])
    for path in (data, *data.rglob("*"), Path(layout["cloakbrowser_cache"])):
        os.chown(path, *NONROOT_OWNER)
    return project, layout


def start_with_first_download(store, target, image, *, project, owner=None):
    """Assert the real pre-start install used a cold cache and the official source."""
    install = cloak_download.ensure

    def check(ex, image, host, layout):
        cache = Path(layout["cloakbrowser_cache"])
        assert not any(cache.iterdir()), f"first download requires an empty cache: {cache}"
        if owner is not None:
            assert not host.get("rootless"), "non-root download requires rootful Docker"
            assert (layout["uid"], layout["gid"]) == owner
        result = install(ex, image, host, layout)
        assert result["source"] == "official" and result["reused"] is False
        if owner is not None:
            path = cache / Path(result["binary"]).relative_to("/cache/cloakbrowser")
            stat = path.stat()
            assert (stat.st_uid, stat.st_gid) == owner
        return result

    with patch.object(cloak_download, "ensure", side_effect=check) as prefetch:
        session = sessions.start(store, target, image, project=project)
    prefetch.assert_called_once()
    return session
