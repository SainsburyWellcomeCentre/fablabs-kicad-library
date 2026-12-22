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


def board_stackups(d: Data, max_layers: int | None = None) -> list[Stackup]:
    """The stackups that get a stackup board (fab.toml [stackup_boards] max_layers)."""
    limit = max_layers or d.cfg.get("stackup_boards", {}).get("max_layers", 8)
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
    from .generate import board_path, describe

    d = load(args.fab)
    s = _stackup(d, args.id)
    o = _opts(args)
    r = rules_for(d, s, o)
    print(describe(d, s, o))
    print(f"stackup board: {board_path(d, s, o).relative_to(REPO_ROOT).as_posix()}")
    if s.note:
        print(f"note: {s.note}")
    print()
    for a, b in r.summary:
        print(f"  {a:24} {b}")
    if r.impedance:
        print("\n  Impedance netclasses (L1 ref L2):")
        for p in r.impedance:
            print(f"    {p.name:15} {p.target_ohms:5.0f} ohm {p.kind:9}  {p.format_geometry():38}  (Z={p.achieved_ohms:.1f} ohm)")
    print("\n  Custom rules (.kicad_dru):")
    for x in r.dru:
        lim = " ".join(f"{k} {v:g} mm" for k, v in (("min", x.min), ("max", x.max)) if v is not None)
        lim = lim or x.expression
        print(f"    {x.name:52} {x.constraint} {lim}" + (f"  [{x.layer} layers]" if x.layer else "")
              + (f"  ({x.severity})" if x.severity else ""))
    return 0


# --------------------------------------------------------------------------- template / stackup boards

def _canonicalize(cli: str | None, files: list[Path]) -> list[str]:
    """Let KiCad re-save boards and schematics in its own canonical format."""
    if not cli:
        return ["kicad-cli not found: files are not re-saved by KiCad (they still open fine)"]
    problems = []
    for f in files:
        kind = "pcb" if f.suffix == ".kicad_pcb" else "sch"
        p = subprocess.run([cli, kind, "upgrade", "--force", str(f)], capture_output=True, text=True)
        if p.returncode:
            problems.append(f"kicad-cli {kind} upgrade of {f.name} failed: {(p.stdout + p.stderr).strip()[:300]}")
        for junk in f.parent.glob(f"{f.stem}.kicad_prl"):
            junk.unlink()
    return problems


def cmd_template(args) -> int:
    from .check import find_kicad_cli
    from .generate import TEMPLATE_NAME, prefix, template_stackup, write_template

    d = load(args.fab)
    s = template_stackup(d)
    out = Path(args.output)
    folder = out / prefix(d)
    if folder.exists():
        shutil.rmtree(folder)
    write_template(d, s, Options(), out)
    problems = [] if args.no_kicad else _canonicalize(
        find_kicad_cli(), [folder / f"{TEMPLATE_NAME}.kicad_pcb", folder / f"{TEMPLATE_NAME}.kicad_sch"])
    for p in problems:
        print(f"  {p}")
    print(f"Wrote the {d.name} template ({s.id}) to {folder}")
    return 1 if any("failed" in p for p in problems) else 0


def _options_of(stem: str) -> tuple[str, list[str]]:
    """A stackup board's file name -> (stackup ID, the options board_name() appended)."""
    known = {*PROFILES, *FINISHES, *MASK_COLOURS}
    opts = []
    while "-" in stem and stem.rsplit("-", 1)[1] in known:
        stem, opt = stem.rsplit("-", 1)
        opts.insert(0, opt)
    return stem, opts


def cmd_boards(args) -> int:
    from .check import find_kicad_cli
    from .generate import board_name, board_path, boards_dir, write_board

    d = load(args.fab)
    o = _opts(args)
    if args.all:
        stackups = board_stackups(d, args.max_layers)
    elif args.ids:
        stackups = [_stackup(d, sid) for sid in args.ids]
    else:
        print("Give stackup IDs or --all.", file=sys.stderr)
        return 2
    out = Path(args.output) if args.output else boards_dir(d)
    cli = None if args.no_kicad else find_kicad_cli()

    def one(s: Stackup) -> tuple[Path, list[str]]:
        pcb = write_board(d, s, o, out)
        return pcb, ([] if args.no_kicad else _canonicalize(cli, [pcb]))

    rc = 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for pcb, problems in pool.map(one, stackups):
            if args.verbose or problems:
                print(f"{pcb}" + ("" if not problems else "\n    " + "\n    ".join(problems)))
            rc = rc or (1 if any("failed" in p for p in problems) else 0)
    removed = []
    if args.all:                    # drop boards of stackups the fab no longer lists (made with the same options)
        keep = {board_path(d, s, o, out) for s in stackups}
        mine = _options_of(board_name(stackups[0], o))[1] if stackups else []
        for old in sorted(out.glob("*-layer/*.kicad_pcb")):
            if old not in keep and _options_of(old.stem)[1] == mine:
                for f in old.parent.glob(f"{old.stem}.kicad_*"):
                    f.unlink()
                removed.append(old.stem)
    print(f"Wrote {len(stackups)} {d.name} stackup boards to {out}"
          + (f"; removed {len(removed)} stale ones" if removed else ""))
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
        print(f"wrote {target}. Regenerate the stackup boards and the template: "
              f"python tools/fabstack boards --all --fab {args.fab}; python tools/fabstack template --fab {args.fab}")
    else:
        print("Dry run: nothing written (add --write).")
    return 0


def cmd_impedance(args) -> int:
    from . import impedance as imp

    d = load(args.fab)
    s = _stackup(d, args.id)
    tw = rules_for(d, s, _opts(args)).board["min_track_width"]

    layer = args.layer
    if layer < 1 or layer > s.layers:
        print(f"error: --layer must be between 1 and {s.layers} for {s.id}", file=sys.stderr)
        return 1

    outer = layer in (1, s.layers)
    if outer:
        side = "top" if layer == 1 else "bottom"
        g = imp.outer_geometry(d, s, side=side)
        print(f"{s.id} L{layer} ({side}, ref L{2 if layer == 1 else s.layers - 1}): "
              f"H={g.h1:.4f} mm, Er={g.er1:g}, T1={g.t1:.4f} mm, dW={g.etch_delta:.4f} mm, "
              f"mask C1/C2/C3={g.c1:.3f}/{g.c2:.3f}/{g.c3:.3f} mm Er={g.c_er:g}")
    else:
        up = args.up if args.up is not None else layer - 1
        down = args.down if args.down is not None else layer + 1
        try:
            g = imp.stripline_geometry(d, s, layer, up, down)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(f"{s.id} L{layer} (stripline, ref L{up} & L{down}): "
              f"H1={g.h1:.4f} mm (Er={g.er1:g}), H2={g.h2:.4f} mm (Er={g.er2:g}), "
              f"T1={g.t1:.4f} mm, dW={g.etch_delta:.4f} mm")

    # Single-target interactive mode vs preset table
    if args.single is not None or args.diff is not None or args.cpwg is not None or args.width is not None:
        w_lo = max(g.etch_delta + 0.01, 0.02)
        w_hi = max(8.0 * (g.h1 if outer else g.h1 + g.h2), 5.0)
        if args.width is not None:
            w = args.width
            if outer:
                z_se = imp.coated_microstrip_z0(g.h1, g.er1, w, w - g.etch_delta, g.t1, g.c1, g.c2, g.c_er)
                print(f"  Single-ended microstrip (W={w:.3f} mm): {z_se:.2f} ohm")
                if args.clearance is not None:
                    z_cp = imp.cpwg_coated_z0(g.h1, g.er1, w, w - g.etch_delta, args.clearance, g.t1, g.c1, g.c2, g.c_er)
                    print(f"  Coplanar waveguide (W={w:.3f} mm, gap={args.clearance:.3f} mm): {z_cp:.2f} ohm")
                if args.gap is not None:
                    z_df = imp.diff_coated_microstrip_zdiff(
                        g.h1, g.er1, w, w - g.etch_delta, args.gap, g.t1, g.c1, g.c2, g.c3, g.c_er)
                    print(f"  Differential microstrip (W={w:.3f} mm, S={args.gap:.3f} mm): {z_df:.2f} ohm")
                    if args.clearance is not None:
                        z_dc = imp.diff_cpwg_coated_zdiff(
                            g.h1, g.er1, w, w - g.etch_delta, args.gap, args.clearance,
                            g.t1, g.c1, g.c2, g.c3, g.c_er)
                        print(f"  Differential CPWG (W={w:.3f} mm, S={args.gap:.3f} mm, "
                              f"gap={args.clearance:.3f} mm): {z_dc:.2f} ohm")
            else:
                z_se = imp.offset_stripline_z0(g.h1, g.er1, g.h2, g.er2, w, w - g.etch_delta, g.t1)
                print(f"  Single-ended stripline (W={w:.3f} mm): {z_se:.2f} ohm")
                if args.gap is not None:
                    z_df = imp.diff_offset_stripline_zdiff(
                        g.h1, g.er1, g.h2, g.er2, w, w - g.etch_delta, args.gap, g.t1)
                    print(f"  Differential stripline (W={w:.3f} mm, S={args.gap:.3f} mm): {z_df:.2f} ohm")
            return 0
        if args.single is not None:
            fn = ((lambda x: imp.coated_microstrip_z0(g.h1, g.er1, x, x - g.etch_delta, g.t1, g.c1, g.c2, g.c_er))
                  if outer else
                  (lambda x: imp.offset_stripline_z0(g.h1, g.er1, g.h2, g.er2, x, x - g.etch_delta, g.t1)))
            w = imp.solve_width(fn, args.single, w_lo, w_hi)
            print(f"  SE {args.single:g} ohm: " + (f"W={w:.3f} mm (Z={fn(round(w, 3)):.2f} ohm)" if w else "out of range"))
        if args.cpwg is not None:
            if not outer:
                print("error: --cpwg is only supported on outer layers", file=sys.stderr)
                return 1
            cl = args.clearance if args.clearance is not None else max(0.20, tw)
            fn = lambda x: imp.cpwg_coated_z0(g.h1, g.er1, x, x - g.etch_delta, cl, g.t1, g.c1, g.c2, g.c_er)
            w = imp.solve_width(fn, args.cpwg, w_lo, w_hi)
            print(f"  CPWG {args.cpwg:g} ohm (gap={cl:.2f} mm): "
                  + (f"W={w:.3f} mm (Z={fn(round(w, 3)):.2f} ohm)" if w else "out of range"))
        if args.diff is not None:
            gap = args.gap if args.gap is not None else max(0.15, tw)
            if outer and args.clearance is not None:
                fn = lambda x: imp.diff_cpwg_coated_zdiff(
                    g.h1, g.er1, x, x - g.etch_delta, gap, args.clearance, g.t1, g.c1, g.c2, g.c3, g.c_er)
                w = imp.solve_width(fn, args.diff, w_lo, w_hi)
                print(f"  DIFF CPWG {args.diff:g} ohm (S={gap:.2f} mm, gap={args.clearance:.2f} mm): "
                      + (f"W={w:.3f} mm (Z={fn(round(w, 3)):.2f} ohm)" if w else "out of range"))
            else:
                fn = ((lambda x: imp.diff_coated_microstrip_zdiff(
                          g.h1, g.er1, x, x - g.etch_delta, gap, g.t1, g.c1, g.c2, g.c3, g.c_er))
                      if outer else
                      (lambda x: imp.diff_offset_stripline_zdiff(
                          g.h1, g.er1, g.h2, g.er2, x, x - g.etch_delta, gap, g.t1)))
                w = imp.solve_width(fn, args.diff, w_lo, w_hi)
                print(f"  DIFF {args.diff:g} ohm (S={gap:.2f} mm): "
                      + (f"W={w:.3f} mm (Z={fn(round(w, 3)):.2f} ohm)" if w else "out of range"))
        return 0

    if outer and layer == 1:
        presets = imp.presets_for(d, s, tw)
        print(f"\n  Standard presets (min track width {tw} mm):")
        for p in presets:
            print(f"    {p.name:15} {p.target_ohms:5.0f} ohm {p.kind:9}  {p.format_geometry():38}  (Z={p.achieved_ohms:.1f} ohm)")
    else:
        print("\n  Pass --single Z, --diff Z [--gap MM], --cpwg Z [--clearance MM], or --width MM to calculate.")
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

    t = sub.add_parser("template", help="write the KiCad project template (templates/<fab>/), "
                                        "with the stackup from fab.toml [template]")
    fab(t)
    t.add_argument("-o", "--output", default=str(TEMPLATES_DIR))
    t.add_argument("--no-kicad", action="store_true", help="don't re-save the files with kicad-cli")
    t.set_defaults(func=cmd_template)

    b = sub.add_parser("boards", help="write stackup boards for Board Setup -> Import Settings "
                                      "(fabs/<fab>/stackups/<n>-layer/<ID>.kicad_pcb)")
    b.add_argument("ids", nargs="*")
    b.add_argument("--all", action="store_true",
                   help="every stackup up to the layer limit in fab.toml [stackup_boards]; removes stale ones")
    b.add_argument("--max-layers", type=int, help="with --all: override the layer limit")
    b.add_argument("-o", "--output", help="output folder (default: fabs/<fab>/stackups)")
    b.add_argument("--no-kicad", action="store_true", help="don't re-save the boards with kicad-cli")
    b.add_argument("-j", "--jobs", type=int, default=4, help="kicad-cli processes at once (default 4)")
    b.add_argument("-v", "--verbose", action="store_true")
    opts(b)
    b.set_defaults(func=cmd_boards)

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

    im = sub.add_parser("impedance", help="calculate controlled-impedance track widths for a stackup "
                                        "(matches JLCPCB's Si9000 calculator)")
    im.add_argument("id")
    im.add_argument("--layer", type=int, default=1, help="copper layer number (1 = top, default 1)")
    im.add_argument("--up", type=int, help="upper reference plane layer (inner stripline)")
    im.add_argument("--down", type=int, help="lower reference plane layer (inner stripline)")
    im.add_argument("--single", type=float, metavar="OHMS", help="solve width for single-ended target impedance")
    im.add_argument("--cpwg", type=float, metavar="OHMS", help="solve width for outer CPWG target impedance")
    im.add_argument("--diff", type=float, metavar="OHMS", help="solve width for differential target impedance")
    im.add_argument("--gap", type=float, metavar="MM", help="differential pair gap S1 (mm)")
    im.add_argument("--clearance", type=float, metavar="MM", help="CPWG gap D1 to coplanar GND pour (mm)")
    im.add_argument("--width", type=float, metavar="MM", help="evaluate impedance for a given track width W1 (mm)")
    opts(im)
    im.set_defaults(func=cmd_impedance)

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
