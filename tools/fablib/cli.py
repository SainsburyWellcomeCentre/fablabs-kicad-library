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

def cmd_audit(args) -> int:
    lib = Library(args.root, args.config)
    issues = _filter(run(lib), args)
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


def cmd_rules(args) -> int:
    for r in RULES.values():
        print(f"{SEV_LABEL[r.severity]}  {'fix' if r.fixable else '   '}  {r.id:26}  {r.title}")
    return 0


# --------------------------------------------------------------------------- entry point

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
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return args.func(args)
