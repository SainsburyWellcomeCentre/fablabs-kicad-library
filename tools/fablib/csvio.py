"""export-csv / import-csv: edit every symbol's fields in a spreadsheet.

The CSV has one row per symbol. ``Name``, ``Base`` and ``Issues`` are for
reference only; every other column is a symbol field and is written back by
``import-csv``. Files are UTF-8 with a BOM so Excel shows Ω, ℃, ± correctly.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

from .fixes import fix_field_order, set_field
from .rules import Issue, Library

INFO_COLUMNS = ("Name", "Base", "Issues")


def export_csv(lib: Library, path: Path, only=None, issues: list[Issue] | None = None) -> int:
    fields = list(lib.cfg["symbol"]["fields"]["order"])
    by_item: dict[str, list[str]] = defaultdict(list)
    for i in issues or []:
        if i.kind == "symbol" and i.severity != "info":
            by_item[i.item].append(i.rule)
    rows = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Name", "Base", *fields, "Issues"])
        for s in sorted(lib.symbols.values(), key=lambda s: s.name.lower()):
            if only and not only(s.name):
                continue
            w.writerow([s.name, s.extends or "", *[s.field(x) or "" for x in fields],
                        "; ".join(sorted(set(by_item.get(s.name, []))))])
            rows += 1
    return rows


def import_csv(lib: Library, path: Path, write: bool) -> tuple[dict[Path, list[str]], list[str]]:
    """Apply changed cells. Returns ({symbol path: [changes]}, [problems])."""
    known = set(lib.cfg["symbol"]["fields"]["order"]) | set(lib.cfg["symbol"]["fields"]["extra_allowed"])
    results: dict[Path, list[str]] = {}
    problems: list[str] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        cols = reader.fieldnames or []
        if "Name" not in cols:
            raise ValueError(f"{path.name}: no 'Name' column")
        ignored = [c for c in cols if c not in known and c not in INFO_COLUMNS]
        if ignored:
            problems.append("ignored unknown columns: " + ", ".join(ignored))
        editable = [c for c in cols if c in known]
        for n, row in enumerate(reader, start=2):
            name = (row.get("Name") or "").strip()
            if not name:
                continue
            s = lib.symbols.get(name)
            if s is None:
                problems.append(f"row {n}: no symbol named {name!r}")
                continue
            changes = []
            for col in editable:
                new = (row.get(col) or "").strip()
                if col == "Manufacturer" and new:      # old spellings in a sheet must not undo the standard names
                    new = lib.canonical_manufacturer(new) or new
                old = s.field(col)
                if old is None and not new:
                    continue
                if (old or "").strip() != new:
                    set_field(lib, s, col, new)
                    changes.append(f"{col}: {old or ''!r} -> {new!r}")
            if changes:
                fix_field_order(lib, s)
                results[s.path] = changes
                if write:
                    s.save()
    return results, problems
