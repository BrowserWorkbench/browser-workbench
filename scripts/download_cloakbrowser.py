#!/usr/bin/env python3
"""Download CloakBrowser through Docker, without creating a browser session."""

from pathlib import Path
import sys

if sys.version_info < (3, 12):
    sys.exit("CloakBrowser setup requires Python 3.12+; run with a supported interpreter.")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from browser_workbench.cloak_download import main

if __name__ == "__main__":
    raise SystemExit(main())
