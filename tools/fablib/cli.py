"""Command line: python tools/fablib <command> [options]"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import io
import sys
from collections import Counter, defaultdict
from pathlib import Path

from . import __version__
from .rules import DEFAULT_CONFIG, REPO_ROOT, RULES, SEVERITIES, Issue, Library, run

SEV_LABEL = {"error": "ERROR", "warn": "WARN ", "info": "INFO "}


# --------------------------------------------------------------------------- filtering

def _match_item(item: str, patterns: list[str]) -> bool:
    for p in patterns:
        if any(c in p for c in "*?["):
            if fnmatch.fnmatchcase(item, p):
                return True
        elif item == p or item.lower() == p.lower():
            return True
    return False


def _filter(issues: list[Issue], args) -> list[Issue]:
    out = issues
    if args.only:
        out = [i for i in out if _match_item(i.item, args.only)]
    if args.rule:
        out = [i for i in out if any(i.rule == r or i.rule.startswith(r.rstrip("*")) for r in args.rule)]
    if args.severity:
        keep = SEVERITIES[: SEVERITIES.index(args.severity) + 1]
        out = [i for i in out if i.severity in keep]
    order = {s: n for n, s in enumerate(SEVERITIES)}
    return sorted(out, key=lambda i: (order[i.severity], i.rule, i.item.lower(), i.message))


# --------------------------------------------------------------------------- output

def _rule_title(rule_id: str) -> str:
    r = RULES.get(rule_id)
    return r.title if r else "File could not be parsed"


def _render_text(issues: list[Issue], lib: Library, summary: bool) -> str:
    out = io.StringIO()
    by_rule: dict[str, list[Issue]] = defaultdict(list)
    for i in issues:
        by_rule[i.rule].append(i)
    if summary:
        out.write(f"{'SEV':5}  {'COUNT':>5}  FIX  {'RULE':26}  DESCRIPTION\n")
        for rid, items in by_rule.items():
            fix = "yes" if items[0].fixable else " - "
            out.write(f"{SEV_LABEL[items[0].severity]}  {len(items):5d}  {fix}  {rid:26}  {_rule_title(rid)}\n")
    else:
        for rid, items in by_rule.items():
            fix = "  [auto-fixable]" if items[0].fixable else ""
            out.write(f"\n{SEV_LABEL[items[0].severity]} {rid} ({len(items)}) - {_rule_title(rid)}{fix}\n")
            width = min(max(len(i.item) for i in items), 40)
            for i in items:
                out.write(f"    {i.item:{width}}  {i.message}\n".rstrip() + "\n")
    sev = Counter(i.severity for i in issues)
    out.write(
        f"\n{len(issues)} issues ({sev['error']} errors, {sev['warn']} warnings, {sev['info']} info) - "
        f"{len(lib.symbols)} symbols, {len(lib.footprints)} footprints, "
        f"{len(lib.model_files)} 3D models, {len(lib.blocks)} design blocks\n"
    )
    return out.getvalue()


def _render_csv(issues: list[Issue]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["severity", "rule", "kind", "item", "message", "fixable", "path"])
    for i in issues:
        w.writerow([i.severity, i.rule, i.kind, i.item, i.message, "yes" if i.fixable else "", i.path])
    return out.getvalue()


def _render_md(issues: list[Issue], lib: Library) -> str:
    out = io.StringIO()
    by_rule: dict[str, list[Issue]] = defaultdict(list)
    for i in issues:
        by_rule[i.rule].append(i)
    out.write("# Library audit\n\n| Severity | Rule | Count | Auto-fix | Description |\n|---|---|---:|:---:|---|\n")
    for rid, items in by_rule.items():
        out.write(f"| {items[0].severity} | `{rid}` | {len(items)} | {'✓' if items[0].fixable else ''} | {_rule_title(rid)} |\n")
    for rid, items in by_rule.items():
        out.write(f"\n## `{rid}` — {_rule_title(rid)} ({len(items)})\n\n")
        for i in items:
            msg = f" — {i.message}" if i.message else ""
            out.write(f"- [ ] [{i.item}]({i.path.replace(' ', '%20')}){msg.replace('|', '/')}\n")
    return out.getvalue()


# --------------------------------------------------------------------------- commands

def _load_baseline(path: Path) -> set[tuple[str, str]]:
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    return {(rule, item) for rule, items in data.get("issues", {}).items() for item in items}


def _write_baseline(path: Path, issues: list[Issue]) -> None:
    import json

    by_rule: dict[str, set[str]] = defaultdict(set)
    for i in issues:
        by_rule[i.rule].add(i.item)
    data = {
        "comment": "Known audit issues. `audit --baseline` only fails on issues not listed here. "
                   "Regenerate with `python tools/fablib audit --write-baseline tools/audit_baseline.json` "
                   "after fixing things, so the list only ever shrinks.",
        "issues": {r: sorted(v, key=str.lower) for r, v in sorted(by_rule.items())},
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def cmd_audit(args) -> int:
    lib = Library(args.root, args.config)
    issues = _filter(run(lib), args)
    if args.write_baseline:
        _write_baseline(Path(args.write_baseline), issues)
        print(f"wrote {len(issues)} known issues to {args.write_baseline}")
        return 0
    if args.baseline:
        known = _load_baseline(Path(args.baseline))
        current = {(i.rule, i.item) for i in issues}
        fixed = len(known - current)
        old = len(issues)
        issues = [i for i in issues if (i.rule, i.item) not in known]
        print(f"baseline: {old - len(issues)} known issues hidden, {len(issues)} new"
              + (f"; {fixed} baseline entries are fixed - refresh the baseline with --write-baseline" if fixed else ""))
    if args.format == "csv":
        text = _render_csv(issues)
    elif args.format == "md":
        text = _render_md(issues, lib)
    else:
        text = _render_text(issues, lib, args.summary)
    if args.output:
        enc = "utf-8-sig" if args.format == "csv" else "utf-8"   # BOM so Excel reads Ω, ℃ etc.
        Path(args.output).write_text(text, encoding=enc, newline="")
        print(f"wrote {len(issues)} issues to {args.output}")
    else:
        sys.stdout.write(text)
    errors = sum(1 for i in issues if i.severity == "error")
    return 1 if errors and not args.no_fail else 0


def cmd_fix(args) -> int:
    from . import fixes

    lib = Library(args.root, args.config)
    only = (lambda name: _match_item(name, args.only)) if args.only else None
    results = fixes.apply(lib, args.rule, only, write=args.write)
    n_changes = 0
    for path, changes in sorted(results.items(), key=lambda kv: str(kv[0]).lower()):
        print(lib.rel(path))
        for c in changes:
            print(f"    {c}")
        n_changes += len(changes)
    verb = "Applied" if args.write else "Would apply"
    print(f"\n{verb} {n_changes} changes to {len(results)} files.")
    if not args.write and results:
        print("Dry run - nothing written. Re-run with --write to apply, then review with `git diff`.")
    return 0


def _find_kicad_cli() -> str | None:
    import os
    import shutil

    env = os.environ.get("KICAD_CLI")
    if env and Path(env).exists():
        return env
    found = shutil.which("kicad-cli")
    if found:
        return found
    for base in (Path("C:/Program Files/KiCad"), Path("/Applications/KiCad/KiCad.app/Contents/MacOS")):
        if base.exists():
            cands = sorted(base.glob("*/bin/kicad-cli.exe"), reverse=True) + list(base.glob("kicad-cli"))
            if cands:
                return str(cands[0])
    return None


def cmd_canonicalize(args) -> int:
    """Let KiCad itself re-save every symbol and footprint in the current (KiCad 10) format."""
    import subprocess

    cli = _find_kicad_cli()
    if not cli:
        print("kicad-cli not found. Install KiCad 10, add it to PATH or set KICAD_CLI.", file=sys.stderr)
        return 2
    lib = Library(args.root, args.config)
    jobs = []
    if args.what in ("all", "symbols"):
        jobs.append(["sym", "upgrade", "--force", str(lib.sym_dir)])
    if args.what in ("all", "footprints"):
        jobs.append(["fp", "upgrade", "--force", str(lib.fp_dir)])
    rc = 0
    for job in jobs:
        print(f"$ kicad-cli {' '.join(job[:3])} {lib.rel(Path(job[3]))}")
        p = subprocess.run([cli, *job], capture_output=True, text=True)
        out = (p.stdout + p.stderr).strip()
        if out:
            print("    " + out.replace("\n", "\n    "))
        rc = rc or p.returncode
    return rc


def cmd_render(args) -> int:
    """Load every symbol and footprint with kicad-cli and export SVG previews (CI uses this as a load test)."""
    import subprocess
    import tempfile

    from . import sexpr

    cli = _find_kicad_cli()
    if not cli:
        print("kicad-cli not found. Install KiCad 10, add it to PATH or set KICAD_CLI.", file=sys.stderr)
        return 2
    lib = Library(args.root, args.config)
    out = Path(args.output)
    rc = 0
    with tempfile.TemporaryDirectory() as tmp:
        # kicad-cli can't export from a .kicad_symdir, so merge it into one library first.
        k = lib.cfg["kicad"]
        merged = sexpr.parse(f'(kicad_symbol_lib\n\t(version {k["symbol_version"]})\n\t(generator "fablib")\n'
                             f'\t(generator_version "{k["generator_version"]}")\n)\n')
        for s in lib.symbols.values():
            if args.only and not _match_item(s.name, args.only):
                continue
            node = sexpr.parse(sexpr.Document([s.node], "").dumps().strip()).root
            merged.root.append(node, depth=0)
        merged_path = Path(tmp) / f"{lib.name}.kicad_sym"
        sexpr.save(merged, merged_path)
        jobs = [("symbols", ["sym", "export", "svg", "-o", str(out / "symbols"), str(merged_path)]),
                ("footprints", ["fp", "export", "svg", "-o", str(out / "footprints"), str(lib.fp_dir)])]
        for what, job in jobs:
            (out / what).mkdir(parents=True, exist_ok=True)
            p = subprocess.run([cli, *job], capture_output=True, text=True)
            n = len(list((out / what).glob("*.svg")))
            errors = [ln for ln in (p.stdout + p.stderr).splitlines() if "error" in ln.lower() or "fail" in ln.lower()]
            print(f"{what}: {n} SVGs in {out / what}" + (f", kicad-cli exit code {p.returncode}" if p.returncode else ""))
            for ln in errors[:20]:
                print(f"    {ln}")
            rc = rc or p.returncode or (1 if errors else 0)
    return rc


def cmd_rules(args) -> int:
    for r in RULES.values():
        print(f"{SEV_LABEL[r.severity]}  {'fix' if r.fixable else '   '}  {r.id:26}  {r.title}")
    return 0


def _print_changes(lib: Library, results: dict, write: bool, what: str = "changes") -> None:
    n = 0
    for path, changes in sorted(results.items(), key=lambda kv: str(kv[0]).lower()):
        print(lib.rel(Path(path)))
        for c in changes:
            print(f"    {c}")
        n += len(changes)
    print(f"\n{'Applied' if write else 'Would apply'} {n} {what} to {len(results)} files.")
    if not write and results:
        print("Dry run - nothing written. Re-run with --write to apply, then review with `git diff`.")


def _only(args):
    return (lambda name: _match_item(name, args.only)) if args.only else None


# --------------------------------------------------------------------------- spreadsheet

def cmd_export_csv(args) -> int:
    from .csvio import export_csv

    lib = Library(args.root, args.config)
    n = export_csv(lib, Path(args.output), _only(args), run(lib))
    print(f"wrote {n} symbols to {args.output}")
    print("Edit it in Excel (keep it as CSV UTF-8), then: python tools/fablib import-csv "
          f"{args.output}   (dry run, then --write)")
    return 0


def cmd_import_csv(args) -> int:
    from .csvio import import_csv

    lib = Library(args.root, args.config)
    results, problems = import_csv(lib, Path(args.file), args.write)
    for p in problems:
        print(f"note: {p}")
    _print_changes(lib, results, args.write, "field changes")
    return 0


# --------------------------------------------------------------------------- JLC

def _client(args):
    from .jlc import JLC

    return JLC(args.root / ".cache" / "jlc", refresh=args.refresh, offline=args.offline)


def cmd_jlc_enrich(args) -> int:
    from .enrich import OVERWRITE_KEYS, enrich

    lib = Library(args.root, args.config)
    overwrite = set(OVERWRITE_KEYS) if "all" in (args.overwrite or []) else set(args.overwrite or [])

    def progress(n, total, name):
        if not args.quiet and sys.stderr.isatty():
            sys.stderr.write(f"\r  looking up {n}/{total} {name[:40]:40}")
            sys.stderr.flush()
            if n == total:
                sys.stderr.write("\r" + " " * 70 + "\r")

    reports = enrich(lib, _client(args), _only(args), overwrite, args.write, progress)
    totals = Counter()
    for r in reports:
        if r.empty or (args.quiet and not (r.changes or r.errors)):
            continue
        head = r.name + (f"  ({r.code}, {r.mpn})" if r.code else "")
        print(head)
        for tag, items in (("set  ", r.changes), ("ERROR", r.errors), ("warn ", r.warnings), ("note ", r.notes)):
            if args.quiet and tag in ("warn ", "note "):
                continue
            for x in items:
                print(f"    {tag} {x}")
    for r in reports:
        totals["changes"] += len(r.changes)
        totals["errors"] += len(r.errors)
        totals["warnings"] += len(r.warnings)
        totals["symbols"] += 1 if r.changes else 0
    verb = "Filled/changed" if args.write else "Would fill/change"
    print(f"\nLooked up {len(reports)} symbols. {verb} {totals['changes']} fields in {totals['symbols']} symbols; "
          f"{totals['errors']} errors and {totals['warnings']} warnings need a person.")
    if not args.write and totals["changes"]:
        print("Dry run - nothing written. Re-run with --write, then review with `git diff`.")
    return 0


def cmd_new_passive(args) -> int:
    from . import create
    from .jlc import CODE_RE, JLCError

    lib = Library(args.root, args.config)
    client = _client(args)
    spec = args.spec
    try:
        candidates: list[dict] = []
        if len(spec) == 1 and CODE_RE.match(spec[0].upper()):
            code = spec[0].upper()
        elif len(spec) == 3 and spec[0].upper() in ("R", "C"):
            kind, package, value = spec[0].upper(), spec[1], spec[2]
            if kind == "R":
                candidates = create.find_resistors(client, package, value, args.tolerance)
            else:
                if args.voltage is None:
                    print("Capacitors need --voltage (the minimum voltage rating, e.g. --voltage 16).", file=sys.stderr)
                    return 2
                candidates = create.find_capacitors(client, package, value, args.voltage, args.dielectric)
            if not candidates:
                print(f"No JLCPCB part found for {' '.join(spec)}.", file=sys.stderr)
                return 1
            code = args.pick.upper() if args.pick else f"C{candidates[0]['lcsc']}"
        else:
            print("Usage: new-passive C25804 | new-passive R 0603 4k7 [--tolerance 1] | "
                  "new-passive C 0402 100n --voltage 16 [--dielectric X7R]", file=sys.stderr)
            return 2

        if candidates:
            print("JLCPCB candidates (Basic first, then Preferred, then price):")
            for row in candidates[:8]:
                tag = "Basic" if row.get("is_basic") else "Preferred" if row.get("is_preferred") else "Extended"
                mark = "->" if f"C{row['lcsc']}" == code else "  "
                print(f"  {mark} C{row['lcsc']:<9} {tag:9} {row.get('mfr', ''):24} {row.get('description', '')[:70]}")
            print()

        dupes = create.existing_with_code(lib, code)
        if dupes and not args.force:
            print(f"{code} is already in the library as {', '.join(dupes)} (use --force to add it again).")
            return 1
        part = client.part(code)
        if part is None:
            print(f"{code} is not known to JLCPCB or LCSC.", file=sys.stderr)
            return 1
        p = create.plan(lib, part, name=args.name, footprint=args.footprint, candidates=candidates)
        if p.name in lib.symbols:
            print(f"{p.name} already exists in the library.")
            return 1
        sym = create.build_symbol(lib, p)
    except JLCError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print(f"{p.name}  <- {part.code} {part.mpn} ({part.manufacturer}, {part.pcba_type or 'not at JLCPCB'})")
    for k in ("Value", "Footprint", "Description", "Datasheet", "JLCPCB Category"):
        print(f"    {k:16} {sym.field(k)}")
    for n in p.notes:
        print(f"    note: {n}")
    if args.dry_run:
        print("\nDry run - nothing written.")
        return 0
    path = create.write(sym)
    print(f"\nwrote {lib.rel(path)}  (Part Version {create.NEW_PART_VERSION}: review it, then set 1.0.0)")
    return 0


# --------------------------------------------------------------------------- renames / vendoring

def cmd_rename(args) -> int:
    from . import relink

    lib = Library(args.root, args.config)
    if args.kind == "auto":
        plan = relink.auto_renames(lib)
        if args.only:
            plan = [x for x in plan if _match_item(x[1], args.only)]
        for kind, old, new, why in plan:
            print(f"{kind:9} {old}  ->  {new}   ({why})")
        if not plan:
            print("Nothing to rename.")
            return 0
        if not args.write:
            print(f"\nWould rename {len(plan)} items. Dry run - re-run with --write to apply.")
            return 0
        for kind, old, new, _ in plan:
            lib = Library(args.root, args.config)          # reload: earlier renames change the library
            pool = {"symbol": lib.symbols, "footprint": lib.footprints, "model": lib.model_files}[kind]
            if old in pool:
                relink.rename(lib, kind, old, new, write=True)
        print(f"\nRenamed {len(plan)} items. Projects that use them: Update Symbols/Footprints from Library.")
        return 0
    if not (args.old and args.new):
        print("Usage: rename symbol|footprint|model OLD NEW [--write]   or   rename auto [--write]", file=sys.stderr)
        return 2
    try:
        results = relink.rename(lib, args.kind, args.old, args.new, args.write)
    except relink.RenameError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    _print_changes(lib, results, args.write)
    return 0


def cmd_vendor_stock(args) -> int:
    from . import relink

    share = Path(args.kicad_share) if args.kicad_share else relink.find_kicad_share()
    if share is None or not (share / "footprints").is_dir():
        print("KiCad's stock libraries were not found. Pass --kicad-share <KiCad>/share/kicad.", file=sys.stderr)
        return 2
    lib = Library(args.root, args.config)
    results, problems = relink.vendor_stock(lib, share, args.write)
    _print_changes(lib, results, args.write)
    for p in problems:
        print(f"PROBLEM: {p}")
    if results:
        print("Then run `python tools/fablib fix --write` to bring the copied footprints up to the standard.")
    return 1 if problems else 0


# --------------------------------------------------------------------------- entry point

def cmd_setup(args) -> int:
    from . import setup

    try:
        pl = setup.plan(shortcuts=not args.no_shortcuts)
    except setup.SetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for n in pl.notes:
        print(f"  {n}")
    for p in pl.problems:
        print(f"  PROBLEM: {p}")
    print()
    if not pl.changes and not pl.shortcuts:
        print("KiCad is already set up for this library. Nothing to do.")
        return 1 if pl.problems else 0
    for c in pl.changes:
        print(f"{c.path.name}:")
        for s in c.summary:
            print(f"    {s}")
    for label, lnk, _, _ in pl.shortcuts:
        print(f"shortcut: {label}")
    if args.confirm:
        try:
            args.write = input("\nMake these changes? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            args.write = False
        if not args.write:
            print("Nothing changed.")
            return 0
    if not args.write:
        print("\nDry run - nothing written. Close KiCad, then re-run with --write (or double-click setup.cmd).")
        return 0
    try:
        done = setup.apply(pl)
    except setup.SetupError as e:
        print(f"\nerror: {e}", file=sys.stderr)
        return 1
    print()
    for d in done:
        print(f"  {d}")
    print("\nDone. Start KiCad: the library appears as '!fablabs-kicad-library' in the symbol, footprint and "
          "design-block choosers, and File -> New Project from Template shows the JLCPCB templates.")
    return 1 if pl.problems else 0


def cmd_update(args) -> int:
    from . import setup

    result = setup.update()
    if result.message:
        (setup.notify if args.notify else print)(result.message)
    elif not args.notify:
        print("Updated." if result.changed else "The library is up to date.")
    return 0


def cmd_launch(args) -> int:
    from . import setup

    return setup.launch(args.kicad_args, do_update=not args.no_update)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fablib", description="Audit/fix tooling for the FabLabs KiCad library.")
    p.add_argument("--version", action="version", version=f"fablib {__version__}")
    p.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root (default: auto)")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="rules file (default: tools/library_rules.toml)")
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("audit", help="check the library against the part entry standards")
    a.add_argument("--format", choices=["text", "csv", "md"], default="text")
    a.add_argument("--summary", action="store_true", help="one line per rule (text format)")
    a.add_argument("--only", nargs="+", metavar="NAME", help="only these parts (exact name or glob, e.g. 'R_0603_*')")
    a.add_argument("--rule", nargs="+", metavar="RULE", help="only these rules (prefix allowed, e.g. 'sym-' or 'fp-*')")
    a.add_argument("--severity", choices=SEVERITIES, help="minimum severity to show")
    a.add_argument("-o", "--output", help="write to a file instead of the console")
    a.add_argument("--no-fail", action="store_true", help="exit 0 even if errors are found")
    a.add_argument("--baseline", metavar="FILE", help="hide issues listed in this baseline (fail only on new ones)")
    a.add_argument("--write-baseline", metavar="FILE", help="save the current issues as the baseline and exit")
    a.set_defaults(func=cmd_audit)

    fx = sub.add_parser("fix", help="apply the safe automatic fixes (dry run unless --write)")
    fx.add_argument("--write", action="store_true", help="write the changes (default: dry run)")
    fx.add_argument("--only", nargs="+", metavar="NAME", help="only these parts (exact name or glob)")
    fx.add_argument("--rule", nargs="+", metavar="RULE", help="only the fixers for these rules (prefix allowed)")
    fx.set_defaults(func=cmd_fix)

    c = sub.add_parser("canonicalize", help="re-save all files with kicad-cli in the KiCad 10 format")
    c.add_argument("what", nargs="?", choices=["all", "symbols", "footprints"], default="all")
    c.set_defaults(func=cmd_canonicalize)

    r = sub.add_parser("rules", help="list every rule")
    r.set_defaults(func=cmd_rules)

    rd = sub.add_parser("render", help="export SVG previews of every symbol and footprint with kicad-cli")
    rd.add_argument("-o", "--output", default="render", help="output folder (default: render/)")
    rd.add_argument("--only", nargs="+", metavar="NAME", help="only these symbols (footprints are all exported)")
    rd.set_defaults(func=cmd_render)

    e = sub.add_parser("export-csv", help="write every symbol's fields to a spreadsheet")
    e.add_argument("-o", "--output", default="parts.csv")
    e.add_argument("--only", nargs="+", metavar="NAME")
    e.set_defaults(func=cmd_export_csv)

    i = sub.add_parser("import-csv", help="apply the edited spreadsheet (dry run unless --write)")
    i.add_argument("file")
    i.add_argument("--write", action="store_true")
    i.set_defaults(func=cmd_import_csv)

    def net(sp):
        sp.add_argument("--refresh", action="store_true", help="ignore cached JLC/LCSC data")
        sp.add_argument("--offline", action="store_true", help="use only cached data")

    j = sub.add_parser("jlc-enrich", help="fill in / cross-check part data from JLCPCB and LCSC (dry run unless --write)")
    j.add_argument("--only", nargs="+", metavar="NAME")
    j.add_argument("--overwrite", nargs="+", metavar="FIELD",
                   choices=["description", "pcba", "category", "manufacturer", "mpn", "datasheet", "value", "all"],
                   help="also replace existing values of these fields (default: only fill empty ones)")
    j.add_argument("--write", action="store_true")
    j.add_argument("-q", "--quiet", action="store_true", help="only show changes and errors")
    net(j)
    j.set_defaults(func=cmd_jlc_enrich)

    n = sub.add_parser("new-passive", help="create a derived R/C/L/FB/LED symbol from a JLCPCB part",
                       description="Examples:  new-passive R 0603 4k7   |   new-passive C 0402 100n --voltage 16 "
                                   "--dielectric X7R   |   new-passive C25804")
    n.add_argument("spec", nargs="+", help="a JLCPCB part number, or R|C PACKAGE VALUE")
    n.add_argument("--tolerance", type=float, default=1.0, help="resistor tolerance in %% (default 1)")
    n.add_argument("--voltage", type=float, help="capacitor: minimum voltage rating")
    n.add_argument("--dielectric", help="capacitor: X5R, X7R, C0G ...")
    n.add_argument("--pick", metavar="CODE", help="use this candidate instead of the first one")
    n.add_argument("--name", help="override the generated symbol name")
    n.add_argument("--footprint", help="override the footprint (name in this library)")
    n.add_argument("--force", action="store_true", help="create it even if the JLC part is already in the library")
    n.add_argument("--dry-run", action="store_true")
    net(n)
    n.set_defaults(func=cmd_new_passive)

    rn = sub.add_parser("rename", help="rename a symbol/footprint/3D model and every reference to it")
    rn.add_argument("kind", choices=["symbol", "footprint", "model", "auto"],
                    help="'auto' = every rename the standard asks for (bad characters, .stp/.STEP models)")
    rn.add_argument("old", nargs="?")
    rn.add_argument("new", nargs="?")
    rn.add_argument("--only", nargs="+", metavar="NAME", help="auto: only these items")
    rn.add_argument("--write", action="store_true")
    rn.set_defaults(func=cmd_rename)

    v = sub.add_parser("vendor-stock", help="copy KiCad stock footprints/3D models used by the library into it")
    v.add_argument("--kicad-share", help="KiCad's share/kicad folder (default: auto-detect)")
    v.add_argument("--write", action="store_true")
    v.set_defaults(func=cmd_vendor_stock)

    st = sub.add_parser("setup", help="add this library and its templates to KiCad (dry run unless --write)")
    st.add_argument("--write", action="store_true", help="change KiCad's settings (close KiCad first)")
    st.add_argument("--confirm", action="store_true", help="show the changes, then ask before making them")
    st.add_argument("--no-shortcuts", action="store_true", help="don't add the Windows Start-menu/log-in shortcuts")
    st.set_defaults(func=cmd_setup)

    up = sub.add_parser("update", help="pull the latest library from GitHub if that is safe")
    up.add_argument("--notify", action="store_true", help="report problems in a message box (for shortcuts)")
    up.set_defaults(func=cmd_update)

    la = sub.add_parser("launch", help="update the library, then start KiCad")
    la.add_argument("--no-update", action="store_true")
    la.add_argument("kicad_args", nargs="*", help="passed on to KiCad (e.g. a project file)")
    la.set_defaults(func=cmd_launch)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return args.func(args)
