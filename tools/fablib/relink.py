"""Rename symbols / footprints / 3D models (updating every reference), and vendor KiCad stock parts.

Every function returns ``{path: [change, ...]}`` and only touches the disk when
``write`` is true. Files tracked by git are moved with ``git mv`` so history is
kept and case-only renames (``.STEP`` -> ``.step``) work on Windows.

Renames change names that existing *projects* refer to. After pulling a rename,
use KiCad's "Update Symbols/Footprints from Library" (or "Change Symbols" for a
renamed symbol) in each open project.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from . import sexpr
from .fixes import set_field
from .rules import Library, sanitize_name

Changes = dict[Path, list[str]]


class RenameError(Exception):
    pass


# --------------------------------------------------------------------------- file moves

def _git(lib: Library, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(lib.root), *args], capture_output=True, text=True)


def _tracked(lib: Library, path: Path) -> bool:
    try:
        return _git(lib, "ls-files", "--error-unmatch", "--", str(path)).returncode == 0
    except OSError:
        return False


def move(lib: Library, src: Path, dst: Path) -> None:
    if str(src) == str(dst):        # not `src == dst`: Windows paths compare case-insensitively
        return
    case_only = src.name.lower() == dst.name.lower() and src.parent == dst.parent
    if dst.exists() and not case_only:
        raise RenameError(f"{dst.name} already exists")
    if _tracked(lib, src):
        p = _git(lib, "mv", "--", str(src), str(dst))
        if p.returncode != 0:
            raise RenameError(f"git mv failed: {p.stderr.strip()}")
    elif case_only:
        tmp = src.with_name(src.name + ".renaming")
        src.rename(tmp)
        tmp.rename(dst)
    else:
        src.rename(dst)


def _check_new_name(lib: Library, new: str) -> None:
    if not re.match(lib.cfg["names"]["allowed"], new):
        raise RenameError(f"{new!r} contains characters that are not allowed")


# --------------------------------------------------------------------------- design blocks

def _rewrite_blocks(lib: Library, mapping, changes: Changes, write: bool, what: str) -> None:
    """Apply ``mapping(value) -> new value | None`` to every string atom in the design blocks."""
    for b in lib.blocks:
        for f in (b.path / f"{b.name}.kicad_sch", b.path / f"{b.name}.kicad_pcb"):
            if not f.exists():
                continue
            doc = sexpr.load(f)
            n = 0
            for node in doc.root.walk():
                for a in node.atoms():
                    if a.is_string:
                        new = mapping(a.value)
                        if new is not None and new != a.value:
                            a.text = sexpr.quote(new)
                            n += 1
            if n:
                changes.setdefault(f, []).append(f"{what} ({n} references)")
                if write:
                    sexpr.save(doc, f)


# --------------------------------------------------------------------------- symbols

def rename_symbol(lib: Library, old: str, new: str, write: bool) -> Changes:
    if old not in lib.symbols:
        raise RenameError(f"no symbol {old!r}")
    if new in lib.symbols and new.lower() != old.lower():
        raise RenameError(f"symbol {new!r} already exists")
    _check_new_name(lib, new)
    changes: Changes = {}
    s = lib.symbols[old]
    s.node.set_value(0, new, string=True)
    for unit in s.node.lists("symbol"):
        uname = unit.value(0, "")
        if uname.startswith(old + "_"):
            unit.set_value(0, new + uname[len(old):], string=True)
    changes[s.path] = [f"renamed symbol {old} -> {new} ({new}.kicad_sym)"]

    for other in lib.symbols.values():
        if other.extends == old:
            other.node.first("extends").set_value(0, new, string=True)
            changes.setdefault(other.path, []).append(f"extends {old} -> {new}")
            if write:
                other.save()

    lib_id_old, lib_id_new = f"{lib.name}:{old}", f"{lib.name}:{new}"
    unit_re = re.compile(rf"^{re.escape(old)}(_\d+_\d+)$")

    def mapping(v: str) -> str | None:
        if v == lib_id_old:
            return lib_id_new
        m = unit_re.match(v)
        return new + m.group(1) if m else None
    _rewrite_blocks(lib, mapping, changes, write, f"symbol {old} -> {new}")

    if write:
        s.save()
        move(lib, s.path, lib.sym_dir / f"{new}.kicad_sym")
    return changes


# --------------------------------------------------------------------------- 3D models

def rename_model(lib: Library, old: str, new: str, write: bool) -> Changes:
    if old not in lib.model_files:
        raise RenameError(f"no 3D model {old!r}")
    if new in lib.model_files and new.lower() != old.lower():
        raise RenameError(f"3D model {new!r} already exists")
    prefix = lib.cfg["models"]["prefix"]
    changes: Changes = {lib.model_files[old]: [f"renamed 3D model {old} -> {new}"]}
    for fp in lib.footprints.values():
        hit = False
        for m in fp.node.lists("model"):
            if lib.model_file_for(m.value(0, "")) == old:
                m.set_value(0, prefix + new, string=True)
                hit = True
        if hit:
            changes.setdefault(fp.path, []).append(f"model {old} -> {new}")
            if write:
                fp.save()
    _rewrite_blocks(lib, lambda v: prefix + new if v == prefix + old else None, changes, write, f"model {old} -> {new}")
    if write:
        move(lib, lib.model_files[old], lib.model_dir / new)
    return changes


# --------------------------------------------------------------------------- footprints

def rename_footprint(lib: Library, old: str, new: str, write: bool, with_model: bool = True) -> Changes:
    if old not in lib.footprints:
        raise RenameError(f"no footprint {old!r}")
    if new in lib.footprints and new.lower() != old.lower():
        raise RenameError(f"footprint {new!r} already exists")
    _check_new_name(lib, new)
    changes: Changes = {}
    fp = lib.footprints[old]
    fp.node.set_value(0, new, string=True)
    changes[fp.path] = [f"renamed footprint {old} -> {new} ({new}.kicad_mod)"]

    lib_id_old, lib_id_new = f"{lib.name}:{old}", f"{lib.name}:{new}"
    for s in lib.symbols.values():
        if s.field("Footprint") == lib_id_old:
            set_field(lib, s, "Footprint", lib_id_new)
            changes.setdefault(s.path, []).append(f"Footprint -> {lib_id_new}")
            if write:
                s.save()
    _rewrite_blocks(lib, lambda v: lib_id_new if v == lib_id_old else None, changes, write, f"footprint {old} -> {new}")

    if write:
        fp.save()
    if with_model:   # a model named after the footprint follows it
        ext = lib.cfg["models"]["extension"]
        for m in fp.node.lists("model"):
            f = lib.model_file_for(m.value(0, ""))
            if f and f in lib.model_files and Path(f).stem == old and f"{new}{ext}" not in lib.model_files:
                for k, v in rename_model(lib, f, f"{new}{ext}", write).items():
                    changes.setdefault(k, []).extend(v)
    if write:
        move(lib, fp.path, lib.fp_dir / f"{new}.kicad_mod")
    return changes


# --------------------------------------------------------------------------- automatic renames

def auto_renames(lib: Library) -> list[tuple[str, str, str, str]]:
    """(kind, old, new, reason) for every mechanical rename the standard asks for."""
    out = []
    allowed = re.compile(lib.cfg["names"]["allowed"])
    ext = lib.cfg["models"]["extension"]
    # models first, then footprints, then symbols: later renames never invalidate earlier ones
    users: dict[str, set[str]] = defaultdict(set)
    for fp in lib.footprints.values():
        for m in fp.models:
            f = lib.model_file_for(m)
            if f:
                users[f].add(fp.name)
    taken = {n.lower() for n in lib.model_files}
    for f in lib.model_files:
        stem, suffix = os.path.splitext(f)
        if suffix.lower() not in (".step", ".stp"):
            continue                                  # .wrl etc. need converting, not renaming
        fps = users.get(f, set())
        target = (f"{next(iter(fps))}{ext}" if len(fps) == 1 else f"{stem}{ext}")
        target = sanitize_name(Path(target).stem) + ext if not allowed.match(Path(target).stem) else target
        if target != f and (target.lower() not in taken or target.lower() == f.lower()):
            why = "lower-case .step extension" if target.lower() == f.lower() or Path(target).stem == stem \
                else "name the model after its footprint"
            out.append(("model", f, target, why))
            taken.add(target.lower())
    for name in lib.footprints:
        if not allowed.match(name):
            new = sanitize_name(name)
            if new not in lib.footprints:
                out.append(("footprint", name, new, "characters not allowed"))
    for name in lib.symbols:
        if not allowed.match(name):
            new = sanitize_name(name)
            if new not in lib.symbols:
                out.append(("symbol", name, new, "characters not allowed"))
    return out


def rename(lib: Library, kind: str, old: str, new: str, write: bool) -> Changes:
    fn = {"symbol": rename_symbol, "footprint": rename_footprint, "model": rename_model}[kind]
    return fn(lib, old, new, write)


# --------------------------------------------------------------------------- vendor KiCad stock parts

def find_kicad_share() -> Path | None:
    env = os.environ.get("KICAD_SHARE")
    cands = [Path(env)] if env else []
    if sys.platform == "win32":
        cands += sorted(Path("C:/Program Files/KiCad").glob("*/share/kicad"), reverse=True)
    elif sys.platform == "darwin":
        cands += [Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport")]
    cands += [Path("/usr/share/kicad"), Path("/usr/local/share/kicad")]
    return next((c for c in cands if (c / "footprints").is_dir()), None)


def house_footprint_name(name: str) -> str:
    """Stock name -> this library's: short metric suffix on chip passives (R_1206_3216Metric -> R_1206_3216M)
    and none of the characters the naming rules forbid (MKDS-1,5 -> MKDS-1_5)."""
    return sanitize_name(re.sub(r"^(R|C|L|LED|D|FB)_(\d{4,5})_(\d{4,5})Metric$", r"\1_\2_\3M", name))


STOCK_MODEL_VAR = re.compile(r"^\$\{(KICAD\d*_3DMODEL_DIR|KISYS3DMOD)\}/(.+)$")


def _vendor_models(lib: Library, fp_node: sexpr.SList, fp_name: str, share: Path, changes: list[str],
                   problems: list[str], write: bool, planned: set[str]) -> None:
    prefix, ext = lib.cfg["models"]["prefix"], lib.cfg["models"]["extension"]
    models = list(fp_node.lists("model"))
    for m in models:
        path = m.value(0, "")
        mm = STOCK_MODEL_VAR.match(path)
        if not mm:
            continue
        rel = Path(mm.group(2))
        src = share / "3dmodels" / rel
        if not src.exists():
            alt = src.with_suffix(".step")
            if alt.exists():
                src = alt
            else:
                problems.append(f"stock model not installed: {rel.as_posix()}")
                continue
        target = sanitize_name(fp_name if len(models) == 1 else src.stem) + ext
        existing = lib.model_files.get(target)
        if existing is not None and existing.read_bytes() != src.read_bytes():
            # a different model already has that name: fall back to the stock file name
            target = sanitize_name(src.stem) + ext
            existing = lib.model_files.get(target)
            if existing is not None and existing.read_bytes() != src.read_bytes():
                problems.append(f"{fp_name}: {target} already exists with different contents - relink by hand")
                continue
        dst = lib.model_dir / target
        if target not in lib.model_files and target not in planned:
            planned.add(target)
            changes.append(f"copy 3D model {rel.as_posix()} -> {target}")
            if write:
                lib.model_dir.mkdir(exist_ok=True)
                shutil.copyfile(src, dst)
        m.set_value(0, prefix + target, string=True)
        changes.append(f"model -> {prefix}{target}")


def vendor_stock(lib: Library, share: Path, write: bool) -> tuple[Changes, list[str]]:
    """Copy stock footprints/3D models that the library links to into the library, and relink them."""
    changes: Changes = {}
    problems: list[str] = []
    planned_fps: dict[str, Path] = {}
    planned_models: set[str] = set()

    for s in lib.symbols.values():
        fp_id = s.field("Footprint") or ""
        nick, name = lib.split_lib_id(fp_id)
        if not fp_id or nick == lib.name:
            continue
        if not nick:
            if name in lib.footprints:
                set_field(lib, s, "Footprint", f"{lib.name}:{name}")
                changes.setdefault(s.path, []).append(f"Footprint {fp_id} -> {lib.name}:{name}")
                if write:
                    s.save()
            else:
                problems.append(f"{s.name}: footprint {fp_id!r} has no library nickname and is not in this library")
            continue
        house = house_footprint_name(name)
        if house not in lib.footprints and house not in planned_fps:
            src = share / "footprints" / f"{nick}.pretty" / f"{name}.kicad_mod"
            if not src.exists():
                problems.append(f"{s.name}: stock footprint {fp_id} not found under {share}")
                continue
            dst = lib.fp_dir / f"{house}.kicad_mod"
            doc = sexpr.load(src)
            doc.root.set_value(0, house, string=True)
            fp_changes = [f"copied stock footprint {fp_id}" + (f" as {house}" if house != name else "")]
            _vendor_models(lib, doc.root, house, share, fp_changes, problems, write, planned_models)
            changes[dst] = fp_changes
            planned_fps[house] = dst
            if write:
                sexpr.save(doc, dst)
        set_field(lib, s, "Footprint", f"{lib.name}:{house}")
        changes.setdefault(s.path, []).append(f"Footprint {fp_id} -> {lib.name}:{house}")
        if write:
            s.save()

    for fp in lib.footprints.values():
        fp_changes: list[str] = []
        _vendor_models(lib, fp.node, fp.name, share, fp_changes, problems, write, planned_models)
        if fp_changes:
            changes.setdefault(fp.path, []).extend(fp_changes)
            if write:
                fp.save()
    return changes, problems

