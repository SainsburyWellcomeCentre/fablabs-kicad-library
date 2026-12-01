"""Entry point for `python tools/fablib ...` (from the repo root) and `python -m fablib ...` (from tools/)."""

import sys
from pathlib import Path

if __package__ in (None, ""):
    # Run as a directory: make the `fablib` package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from fablib.cli import main
else:
    from .cli import main

sys.exit(main())
