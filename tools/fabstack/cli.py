"""Command line: python tools/fabstack <command> [options]   (run from anywhere; --fab defaults to jlcpcb)"""

from __future__ import annotations

import argparse
import importlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__
from .data import DEFAULT_FAB, FABS_DIR, FINISHES, MASK_COLOURS, PROFILES, REPO_ROOT, Data, Options, Stackup, load, rules_for

TEMPLATES_DIR = REPO_ROOT / "templates"
CHECK_STACKUPS = ["JLC-2L-1.6mm-1oz", "JLC-2L-1.6mm-2oz", "JLC-2L-0.8mm-1oz", "JLC04161H-7628", "JLC04081H-1080",
                  "JLC06161H-3313", "JLC08161H-2116"]


def _opts(args) -> Options:
    return Options(profile=args.profile, finish=args.finish, mask=args.mask)


def _stackup(d: Data, sid: str) -> Stackup:
    s = d.stackups.get(sid) or next((x for x in d.stackups.values() if x.id.lower() == sid.lower()), None)
    if s is None:
        raise SystemExit(f"unknown stackup {sid!r} - see `python tools/fabstack list --fab {d.fab}`")
    return s


def template_stackups(d: Data, max_layers: int | None = None) -> list[Stackup]:
    limit = max_layers or d.cfg.get("templates", {}).get("max_layers", 8)
    return [s for s in d.stackups.values() if s.layers <= limit]


# --------------------------------------------------------------------------- list / show

def cmd_list(args) -> int:
    d = load(args.fab)
    rows = [s for s in d.stackups.values()
            if (not args.layers or s.layers in args.layers) and (not args.thickness or s.thickness in args.thickness)]
    print(f"{'ID':24} {'LAYERS':>6} {'MM':>5} {'COPPER':>11}  DIELECTRICS (top to bottom)")
    for s in sorted(rows, key=lambda s: (s.layers, s.thickness, s.outer_oz, s.inner_oz, not s.default, s.id)):
        diel = " | ".join("+".join(f"{m} {t:g}" for m, t in x.plies) for x in s.dielectrics)
        flag = " (derived)" if s.derived else (" (default)" if s.default else "")
        print(f"{s.id:24} {s.layers:6d} {s.thickness:5.2f} {s.copper_label():>11}  {diel}{flag}")
    print(f"\n{len(rows)} of {len(d.stackups)} {d.name} stackups. Sources: "
          + "; ".join(f"{name} ({info.get('fetched_on') or info.get('verified_on', '?')})" for name, info in d.sources.items()))
    return 0


def cmd_show(args) -> int:
    from .generate import describe, template_folder

    d = load(args.fab)
    s = _stackup(d, args.id)
    o = _opts(args)
    r = rules_for(d, s, o)
    print(describe(d, s, o))
    print(f"template folder: templates/{template_folder(d, s, o)}")
    if s.note:
        print(f"note: {s.note}")
    print()
    for a, b in r.summary:
        print(f"  {a:24} {b}")
    print("\n  Custom rules (.kicad_dru):")
    for x in r.dru:
        lim = " ".join(f"{k} {v:g} mm" for k, v in (("min", x.min), ("max", x.max)) if v is not None)
        lim = lim or x.expression
        print(f"    {x.name:52} {x.constraint} {lim}" + (f"  [{x.layer} layers]" if x.layer else "")
              + (f"  ({x.severity})" if x.severity else ""))
    return 0


# --------------------------------------------------------------------------- templates

def _canonicalize(cli: str | None, folder: Path, name: str) -> list[str]:
    """Let KiCad re-save the board and schematic in its own canonical format."""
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
    from .check import find_kicad_cli
    from .generate import template_folder, write_template

    d = load(args.fab)
    o = _opts(args)
    if args.all:
        stackups = template_stackups(d, args.max_layers)
    elif args.ids:
        stackups = [_stackup(d, sid) for sid in args.ids]
    else:
        print("Give stackup IDs or --all.", file=sys.stderr)
        return 2
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    cli = None if args.no_kicad else find_kicad_cli()

    def one(s: Stackup) -> tuple[Path, list[str]]:
        folder = out / template_folder(d, s, o)
        if folder.exists():
            shutil.rmtree(folder)
        write_template(d, s, o, out)
        return folder, ([] if args.no_kicad else _canonicalize(cli, folder, s.id))

    rc = 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for folder, problems in pool.map(one, stackups):
            if args.verbose or problems:
                print(f"{folder}" + ("" if not problems else "\n    " + "\n    ".join(problems)))
            rc = rc or (1 if any("failed" in p for p in problems) else 0)
    removed = []
    if args.all:                    # drop templates of stackups the fab no longer lists
        keep = {template_folder(d, s, o) for s in stackups}
        prefix = f"{d.cfg.get('template_prefix', d.fab)}-"
        for old in sorted(out.iterdir()):
            if old.is_dir() and old.name.startswith(prefix) and old.name not in keep and (old / "meta").is_dir():
                shutil.rmtree(old)
                removed.append(old.name)
    print(f"Wrote {len(stackups)} {d.name} templates to {out}" + (f"; removed {len(removed)} stale ones" if removed else ""))
    for name in removed:
        print(f"  removed {name}")
    return rc


# --------------------------------------------------------------------------- apply / check / footprints

def cmd_apply(args) -> int:
    from .apply import ApplyError, apply

    d = load(args.fab)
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
    d = load(args.fab)
    ids = args.ids or [i for i in CHECK_STACKUPS if i in d.stackups]
    rc = 0
    for sid in ids:
        for profile in PROFILES:
            o = Options(profile=profile, mask=args.mask)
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
    d = load(args.fab)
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


# --------------------------------------------------------------------------- fetch / order

def cmd_fetch(args) -> int:
    try:
        mod = importlib.import_module(f".fetch_{args.fab}", __package__)
    except ModuleNotFoundError:
        print(f"no fetcher for {args.fab} (tools/fabstack/fetch_{args.fab}.py)", file=sys.stderr)
        return 2
    target = FABS_DIR / args.fab / "stackups-impedance.toml"
    fetch = mod.from_raw(Path(args.from_raw)) if args.from_raw else mod.fetch_one
    res = mod.fetch_all(args.layers, Path(args.raw) if args.raw else None, fetch=fetch,
                        delay=0 if args.from_raw else mod.DELAY, log=print if args.verbose else (lambda *a: None))
    print(f"{len(res.stackups)} stackups from {res.answered} of {res.asked} combinations; {len(res.skipped)} skipped")
    for s in res.skipped:
        print(f"  skipped {s}")
    text = mod.to_toml(res)
    if target.exists():
        import tomllib
        old = {s["id"]: s for s in tomllib.loads(target.read_text(encoding="utf-8")).get("stackup", [])}
        new = {s["id"]: s for s in tomllib.loads(text).get("stackup", [])}
        added, gone = sorted(set(new) - set(old)), sorted(set(old) - set(new))
        changed = sorted(k for k in set(new) & set(old) if new[k] != old[k])
        print(f"against {target.relative_to(REPO_ROOT)}: {len(added)} new, {len(gone)} gone, {len(changed)} changed")
        for label, ids in (("new", added), ("gone", gone), ("changed", changed)):
            for i in ids[:40]:
                print(f"  {label:8} {i}")
            if len(ids) > 40:
                print(f"  ... and {len(ids) - 40} more")
    if args.layers and args.write:
        print("refusing to --write a partial fetch (--layers): it would drop the other layer counts", file=sys.stderr)
        return 2
    if args.write:
        target.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {target}. Regenerate the templates: python tools/fabstack template --all --fab {args.fab}")
    else:
        print("Dry run: nothing written (add --write).")
    return 0


def cmd_order(args) -> int:
    from .order import OrderError, make_order

    from .order import VIOLATIONS_EXIT

    d = load(args.fab)
    try:
        report = make_order(d, Path(args.project) if args.project else None, Path(args.out) if args.out else None,
                            skip_drc=args.skip_drc)
    except OrderError as e:
        print(f"error: {e}")
        return 1
    print(report.text())
    return VIOLATIONS_EXIT if report.errors else 0


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fabstack", description="PCB fab stackups, design rules and order files for KiCad 10.")
    p.add_argument("--version", action="version", version=f"fabstack {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def fab(sp):
        sp.add_argument("--fab", default=DEFAULT_FAB, help=f"fab folder under fabs/ (default {DEFAULT_FAB})")

    def opts(sp):
        fab(sp)
        sp.add_argument("--profile", choices=PROFILES, default="standard",
                        help="standard = the fab's recommended / no-extra-cost limits (default); minimum = absolute limits")
        sp.add_argument("--finish", default="ENIG", choices=sorted(FINISHES))
        sp.add_argument("--mask", default="green", choices=MASK_COLOURS, help="solder mask colour (black and white need wider dams)")

    s = sub.add_parser("list", help="list the fab's stackups")
    fab(s)
    s.add_argument("--layers", type=int, nargs="+")
    s.add_argument("--thickness", type=float, nargs="+")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="show the rules a stackup/profile produces")
    s.add_argument("id")
    opts(s)
    s.set_defaults(func=cmd_show)

    t = sub.add_parser("template", help="write KiCad project templates (templates/<fab>-<ID>/)")
    t.add_argument("ids", nargs="*")
    t.add_argument("--all", action="store_true",
                   help="every stackup up to the fab's template layer limit (fab.toml [templates]); removes stale ones")
    t.add_argument("--max-layers", type=int, help="with --all: override the layer limit")
    t.add_argument("-o", "--output", default=str(TEMPLATES_DIR))
    t.add_argument("--no-kicad", action="store_true", help="don't re-save the files with kicad-cli")
    t.add_argument("-j", "--jobs", type=int, default=4, help="kicad-cli processes at once (default 4)")
    t.add_argument("-v", "--verbose", action="store_true")
    opts(t)
    t.set_defaults(func=cmd_template)

    a = sub.add_parser("apply", help="apply a stackup, its rules and the order jobset to an existing project "
                                     "(dry run unless --write)")
    a.add_argument("project", help="the .kicad_pro (or .kicad_pcb) file")
    a.add_argument("id")
    a.add_argument("--write", action="store_true")
    opts(a)
    a.set_defaults(func=cmd_apply)

    c = sub.add_parser("check", help="run KiCad DRC on a board with planted violations to prove the rules work")
    c.add_argument("ids", nargs="*")
    fab(c)
    c.add_argument("--mask", default="green", choices=MASK_COLOURS)
    c.set_defaults(func=cmd_check)

    f = sub.add_parser("footprints", help="DRC every library footprint against a stackup's rules")
    f.add_argument("--stackup", default="JLC-2L-1.6mm-1oz")
    f.add_argument("--only", nargs="+", metavar="NAME", help="only these footprints (globs allowed)")
    f.add_argument("--type", nargs="+", metavar="TYPE", help="only these violation types (prefix, e.g. silk)")
    f.add_argument("--no-fail", action="store_true", help="exit 0 even if errors are found (reports)")
    opts(f)
    # "Can the fab make this footprint?" is a question about its absolute limits; --profile standard
    # also flags values below its recommendations.
    f.set_defaults(func=cmd_footprints, profile="minimum")

    g = sub.add_parser("fetch", help="download the fab's stackups (dry run unless --write)")
    fab(g)
    g.add_argument("--write", action="store_true", help="write fabs/<fab>/stackups-impedance.toml")
    g.add_argument("--layers", type=int, nargs="+", help="only these layer counts (for testing; can't --write)")
    g.add_argument("--raw", metavar="DIR", help="also save the fab's raw answers here (not in the repository)")
    g.add_argument("--from-raw", metavar="DIR", help="re-read answers saved with --raw instead of asking the fab")
    g.add_argument("-v", "--verbose", action="store_true")
    g.set_defaults(func=cmd_fetch)

    o = sub.add_parser("order", help="make the fab's BOM, placement and zipped Gerbers (the jobset's last step)")
    fab(o)
    o.add_argument("--project", help="the project folder or .kicad_pro (default: KiCad's KIPRJMOD, else this folder)")
    o.add_argument("--out", help="output folder (default: the jobset's work folder, else <project>/<fab>-order)")
    o.add_argument("--skip-drc", action="store_true", help="don't require a DRC report or Gerbers (BOM and placement only)")
    o.set_defaults(func=cmd_order)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return args.func(args)
