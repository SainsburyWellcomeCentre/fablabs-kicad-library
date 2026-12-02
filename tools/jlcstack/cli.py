"""Command line: python tools/jlcstack <command> [options]"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .data import FINISHES, PROFILES, REPO_ROOT, Data, Options, load, rules_for

TEMPLATES_DIR = REPO_ROOT / "templates"
# Templates kept in the repository (regenerate with `template --all`).
SHIPPED = ["JLC-2L-1.6mm", "JLC-2L-1.0mm", "JLC04161H-7628", "JLC04161H-3313", "JLC04161H-1080",
           "JLC06161H-3313", "JLC06161H-1080"]


def _opts(args) -> Options:
    return Options(profile=args.profile, outer_oz=args.outer_oz, inner_oz=args.inner_oz, finish=args.finish)


def _stackup(d: Data, sid: str):
    s = d.stackups.get(sid) or next((x for x in d.stackups.values() if x.id.lower() == sid.lower()), None)
    if s is None:
        raise SystemExit(f"unknown stackup {sid!r} - see `python tools/jlcstack list`")
    return s


def cmd_list(args) -> int:
    d = load()
    print(f"{'ID':18} {'LAYERS':>6} {'MM':>5} {'TOTAL':>6}  DIELECTRICS (top to bottom)")
    for s in d.stackups.values():
        total = s.total(d.copper_mm(1, False), d.copper_mm(0.5, True))
        diel = " | ".join("+".join(f"{m} {t:g}" for m, t in x.plies) for x in s.dielectrics)
        flag = " (derived)" if s.derived else ""
        print(f"{s.id:18} {s.layers:6d} {s.thickness:5.2f} {total:6.3f}  {diel}{flag}")
    print(f"\nStackups: {d.stack_cfg['source']} (checked {d.stack_cfg['verified_on']}); "
          f"rules: {d.caps['source']} (checked {d.caps['verified_on']})")
    return 0


def cmd_show(args) -> int:
    d = load()
    s = _stackup(d, args.id)
    o = _opts(args)
    r = rules_for(d, s, o)
    from .generate import describe

    print(describe(s, o))
    if s.note:
        print(f"note: {s.note}")
    print()
    for a, b in r.summary:
        print(f"  {a:24} {b}")
    print("\n  Custom rules (.kicad_dru):")
    for x in r.dru:
        lim = " ".join(f"{k} {v:g} mm" for k, v in (("min", x.min), ("max", x.max)) if v is not None)
        print(f"    {x.name:52} {x.constraint} {lim}" + (f"  [{x.layer} layers]" if x.layer else ""))
    return 0


def _canonicalize(folder: Path, name: str) -> list[str]:
    """Let KiCad re-save the board and schematic in its own canonical format."""
    from .check import find_kicad_cli

    cli = find_kicad_cli()
    if not cli:
        return ["kicad-cli not found: files are not re-saved by KiCad (they still open fine)"]
    problems = []
    for kind, ext in (("pcb", ".kicad_pcb"), ("sch", ".kicad_sch")):
        p = subprocess.run([cli, kind, "upgrade", "--force", str(folder / f"{name}{ext}")], capture_output=True, text=True)
        if p.returncode:
            problems.append(f"kicad-cli {kind} upgrade failed: {(p.stdout + p.stderr).strip()[:300]}")
    for junk in folder.glob("*.kicad_prl"):
        junk.unlink()
    return problems


def cmd_template(args) -> int:
    from .generate import write_template

    d = load()
    ids = SHIPPED if args.all else args.ids
    if not ids:
        print("Give stackup IDs or --all.", file=sys.stderr)
        return 2
    out = Path(args.output)
    rc = 0
    for sid in ids:
        s = _stackup(d, sid)
        o = _opts(args)
        name = s.id if o.profile == "standard" and o.outer_oz == 1 and o.inner_oz == 0.5 else \
            f"{s.id}-{o.profile}-{o.outer_oz:g}oz"
        if (out / name).exists():
            shutil.rmtree(out / name)
        folder = write_template(d, s, o, out, name)
        problems = [] if args.no_kicad else _canonicalize(folder, name)
        print(f"{folder}" + ("" if not problems else "\n    " + "\n    ".join(problems)))
        rc = rc or (1 if any("failed" in p for p in problems) else 0)
    return rc


def cmd_apply(args) -> int:
    from .apply import ApplyError, apply

    d = load()
    s = _stackup(d, args.id)
    try:
        changes = apply(d, s, _opts(args), Path(args.project), args.write)
    except ApplyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for c in changes:
        print(f"  {c}")
    if not args.write:
        print("\nDry run - nothing written. Close the project in KiCad, then re-run with --write.")
    else:
        print("\nDone. Open the project and check Board Setup -> Board Stackup and Constraints, then run DRC.")
    return 0


def cmd_check(args) -> int:
    from .check import check, find_kicad_cli

    cli = find_kicad_cli()
    if not cli:
        print("kicad-cli not found (install KiCad 10 or set KICAD_CLI).", file=sys.stderr)
        return 2
    d = load()
    ids = args.ids or ["JLC-2L-1.6mm", "JLC04161H-7628", "JLC06161H-3313"]
    rc = 0
    for sid in ids:
        for profile in PROFILES:
            o = Options(profile=profile)
            problems = check(d, _stackup(d, sid), o, cli)
            print(f"{'ok  ' if not problems else 'FAIL'} {sid} ({profile})")
            for p in problems:
                print(f"     {p}")
            rc = rc or (1 if problems else 0)
    return rc


def cmd_footprints(args) -> int:
    from fnmatch import fnmatchcase

    from .check import find_kicad_cli
    from .footprints import check_footprints, joined_pads

    cli = find_kicad_cli()
    if not cli:
        print("kicad-cli not found (install KiCad 10 or set KICAD_CLI).", file=sys.stderr)
        return 2
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from fablib.rules import Library

    lib = Library()
    paths = sorted(lib.fp_dir.glob("*.kicad_mod"))
    if args.only:
        paths = [p for p in paths if any(fnmatchcase(p.stem, pat) for pat in args.only)]
    d = load()
    s = _stackup(d, args.stackup)
    results = check_footprints(d, s, _opts(args), cli, paths, lib.name, joined_pads(lib))
    errors = 0
    for r in sorted(results.values(), key=lambda r: r.name.lower()):
        shown = [v for v in r.violations if not args.type or any(v[1].startswith(t) for t in args.type)]
        if not shown:
            continue
        print(r.name)
        for sev, typ, desc in shown:
            print(f"    {sev:7} {typ:22} {desc}")
            errors += sev == "error"
    bad = sum(1 for r in results.values() if r.violations)
    print(f"\nChecked {len(paths)} footprints on {s.id} ({_opts(args).profile} rules): "
          f"{bad} with DRC findings, {errors} errors shown.")
    return 1 if errors and not args.no_fail else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jlcstack", description="JLCPCB stackups and design rules for KiCad 10 projects.")
    p.add_argument("--version", action="version", version=f"jlcstack {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def opts(sp):
        sp.add_argument("--profile", choices=PROFILES, default="standard",
                        help="standard = JLC's recommended / no-extra-cost limits (default); minimum = absolute limits")
        sp.add_argument("--outer-oz", type=float, default=1, choices=[1, 2])
        sp.add_argument("--inner-oz", type=float, default=0.5, choices=[0.5, 1, 2])
        sp.add_argument("--finish", default="ENIG", choices=sorted(FINISHES))

    sub.add_parser("list", help="list the known JLCPCB stackups").set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="show the rules a stackup/profile produces")
    s.add_argument("id")
    opts(s)
    s.set_defaults(func=cmd_show)

    t = sub.add_parser("template", help="write KiCad project templates (templates/<ID>/)")
    t.add_argument("ids", nargs="*")
    t.add_argument("--all", action="store_true", help=f"regenerate the shipped templates: {', '.join(SHIPPED)}")
    t.add_argument("-o", "--output", default=str(TEMPLATES_DIR))
    t.add_argument("--no-kicad", action="store_true", help="don't re-save the files with kicad-cli")
    opts(t)
    t.set_defaults(func=cmd_template)

    a = sub.add_parser("apply", help="apply a stackup and its rules to an existing project (dry run unless --write)")
    a.add_argument("project", help="the .kicad_pro (or .kicad_pcb) file")
    a.add_argument("id")
    a.add_argument("--write", action="store_true")
    opts(a)
    a.set_defaults(func=cmd_apply)

    c = sub.add_parser("check", help="run KiCad DRC on a board with planted violations to prove the rules work")
    c.add_argument("ids", nargs="*")
    c.set_defaults(func=cmd_check)

    f = sub.add_parser("footprints", help="DRC every library footprint against a JLC stackup's rules")
    f.add_argument("--stackup", default="JLC-2L-1.6mm")
    f.add_argument("--only", nargs="+", metavar="NAME", help="only these footprints (globs allowed)")
    f.add_argument("--type", nargs="+", metavar="TYPE", help="only these violation types (prefix, e.g. silk)")
    f.add_argument("--no-fail", action="store_true", help="exit 0 even if errors are found (reports)")
    opts(f)
    # "Can JLC make this footprint?" is a question about JLC's absolute limits; --profile standard
    # also flags values below JLC's recommendations.
    f.set_defaults(func=cmd_footprints, profile="minimum")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return args.func(args)
