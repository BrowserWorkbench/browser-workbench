#!/usr/bin/env python3
"""Validate and emit a Docker context, or refresh its generated filename filter."""

import argparse
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from browser_workbench.distribution import (
    DistributionError,
    dockerignore_text,
    image_inputs,
    write_image_context,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--sync-dockerignore", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.sync_dockerignore:
            destination = root / ".dockerignore"
            if destination.is_symlink():
                raise DistributionError("refusing to overwrite a symlink .dockerignore")
            destination.write_text(dockerignore_text())
        elif args.check:
            print(f"Validated {len(image_inputs(root))} image build inputs.")
        else:
            # No partial archive (or sensitive bytes) reaches a pipe on failure.
            with tempfile.TemporaryFile() as stream:
                write_image_context(root, stream)
                stream.seek(0)
                shutil.copyfileobj(stream, sys.stdout.buffer)
    except (OSError, DistributionError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
