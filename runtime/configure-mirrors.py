"""Configure the image's apt mirror profile."""

import pathlib
import sys

profile = sys.argv[1]
if profile not in {"global", "cn-ustc"}:
    raise SystemExit("unknown mirror profile")
if profile == "cn-ustc":
    source = pathlib.Path("/etc/apt/sources.list.d/debian.sources")
    source.write_text(
        source.read_text().replace("http://deb.debian.org", "https://mirrors.ustc.edu.cn")
    )
pathlib.Path("/etc/browser-workbench-mirror").write_text(profile + "\n")
