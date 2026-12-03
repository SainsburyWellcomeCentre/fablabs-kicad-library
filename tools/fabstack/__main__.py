"""Entry point for `python tools/fabstack ...` and `python -m fabstack ...` (from tools/)."""

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from fabstack.cli import main
else:
    from .cli import main

sys.exit(main())
