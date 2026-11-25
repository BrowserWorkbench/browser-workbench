#!/usr/bin/env python3
"""Run Python/npm dependency audits and save non-blocking findings."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from browser_workbench.dependency_audit import main


if __name__ == "__main__":
    raise SystemExit(main())
