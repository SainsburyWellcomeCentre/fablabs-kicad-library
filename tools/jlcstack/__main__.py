"""Entry point for `python tools/jlcstack ...` (from the repo root) and `python -m jlcstack ...` (from tools/)."""

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from jlcstack.cli import main
else:
    from .cli import main

sys.exit(main())
