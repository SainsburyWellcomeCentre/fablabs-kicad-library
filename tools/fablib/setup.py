"""Set KiCad up to use this library.

    python tools/fablib setup            # show what would change (dry run)
    python tools/fablib setup --write    # do it (close KiCad first)

`setup` changes KiCad's own settings, in its user configuration folder:

* kicad_common.json - the path variables FABLABS_KICAD_LIBRARY (this clone) and
  KICAD_USER_TEMPLATE_DIR (its templates/ folder);
* sym-lib-table, fp-lib-table, design-block-lib-table - one row each for this library.

Each file it changes is backed up first, next to the original, as <name>.fablabs-backup.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .rules import REPO_ROOT

KICAD_VERSION = "10.0"
# The order jobsets run `python "<path>"`: KiCad before 10.0.5 mangles quoted paths in jobset
# commands and doesn't put its own Python first on PATH (fixed in 10.0.5).
KICAD_MIN_FOR_JOBSETS = (10, 0, 5)
LIB_NAME = "!fablabs-kicad-library"
PATH_VAR = "FABLABS_KICAD_LIBRARY"
TEMPLATE_VAR = "KICAD_USER_TEMPLATE_DIR"
TITLE = "FabLabs KiCad library"
TABLES = [  # (file, root node, library folder)
    ("sym-lib-table", "sym_lib_table", f"{LIB_NAME}.kicad_symdir"),
    ("fp-lib-table", "fp_lib_table", f"{LIB_NAME}.pretty"),
    ("design-block-lib-table", "design_block_lib_table", f"{LIB_NAME}.kicad_blocks"),
]
KICAD_PROCESSES = {"kicad", "eeschema", "pcbnew", "gerbview", "pl_editor", "pcb_calculator", "bitmap2component"}


class SetupError(Exception):
    pass


# --------------------------------------------------------------------------- locating things

def kicad_config_dir(version: str = KICAD_VERSION) -> Path:
    """KiCad's per-user settings folder (where kicad_common.json and the global library tables live)."""
    env = os.environ.get("KICAD_CONFIG_HOME")
    if env:
        return Path(env) / version
    system = platform.system()
    if system == "Windows":
        return Path(os.environ["APPDATA"]) / "kicad" / version
    if system == "Darwin":
        return Path.home() / "Library" / "Preferences" / "kicad" / version
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kicad" / version


def kicad_bin_dir() -> Path | None:
    """The folder holding kicad(.exe): the running Python's folder if it is KiCad's, else the default install."""
    here = Path(sys.executable).resolve().parent
    exe = "kicad.exe" if platform.system() == "Windows" else "kicad"
    if (here / exe).exists():
        return here
    if platform.system() == "Windows":
        for root in filter(None, (os.environ.get("ProgramFiles"), "C:/Program Files")):
            cand = Path(root) / "KiCad" / KICAD_VERSION / "bin"
            if (cand / exe).exists():
                return cand
    elif platform.system() == "Darwin":
        cand = Path("/Applications/KiCad/KiCad.app/Contents/MacOS")
        if cand.exists():
            return cand
    found = shutil.which("kicad")
    return Path(found).parent if found else None


def kicad_version(bin_dir: Path | None) -> str | None:
    cli = None
    if bin_dir:
        for name in ("kicad-cli.exe", "kicad-cli"):
            if (bin_dir / name).exists():
                cli = bin_dir / name
    cli = cli or shutil.which("kicad-cli")
    if not cli:
        return None
    try:
        p = subprocess.run([str(cli), "version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() or None


def version_tuple(version: str) -> tuple[int, ...]:
    """'10.0.1' -> (10, 0, 1); anything after the numbers (-rc1, build info) is ignored."""
    nums = []
    for part in version.strip().split(".")[:3]:
        m = re.match(r"\d+", part)
        if not m:
            break
        nums.append(int(m.group()))
        if m.end() != len(part):        # "8-rc1": the rest is not a version number
            break
    return tuple(nums)


def running_kicad() -> list[str]:
    """Names of KiCad programs that are running (they rewrite their settings when they close)."""
    try:
        if platform.system() == "Windows":
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=30).stdout
            names = {line.split('","')[0].strip('"').lower().removesuffix(".exe") for line in out.splitlines() if line}
        else:
            out = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True, timeout=30).stdout
            names = {Path(line.strip()).name.lower() for line in out.splitlines()}
    except (OSError, subprocess.TimeoutExpired):
        return []
    return sorted(names & KICAD_PROCESSES)


def git_exe() -> str | None:
    return shutil.which("git")


# --------------------------------------------------------------------------- planning changes

@dataclass
class Change:
    path: Path
    summary: list[str]
    new_text: str | None = None          # file content to write (None = nothing to write)


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _native(p: Path) -> str:
    return str(p)


def plan_common_json(config: Path, repo: Path) -> Change | None:
    path = config / "kicad_common.json"
    if not path.exists():
        raise SetupError(f"{path} does not exist yet. Start KiCad {KICAD_VERSION} once, close it, then run setup again.")
    data = json.loads(path.read_text(encoding="utf-8"))
    env = data.setdefault("environment", {})
    variables = env.get("vars") or {}
    want = {PATH_VAR: _native(repo), TEMPLATE_VAR: _native(repo / "templates")}
    summary = []
    for name, value in want.items():
        old = variables.get(name)
        if old is None:
            summary.append(f"add path variable {name} = {value}")
        elif os.path.normcase(os.path.normpath(old)) != os.path.normcase(os.path.normpath(value)):
            summary.append(f"change path variable {name}: {old} -> {value}")
        variables[name] = value
    if not summary:
        return None
    env["vars"] = variables
    return Change(path, summary, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


_ROW_RE = re.compile(r'^(\s*)\(lib \(name "(?P<name>(?:[^"\\]|\\.)*)"\).*$', re.M)


def plan_table(config: Path, file: str, root: str, folder: str) -> Change | None:
    path = config / file
    uri = f"${{{PATH_VAR}}}/{folder}"
    row = f'(lib (name "{LIB_NAME}") (type "KiCad") (uri "{uri}") (options "") (descr "{TITLE}"))'
    if not path.exists():
        # KiCad 10's global tables start with KiCad's own libraries as a nested table; keep them.
        bin_dir = kicad_bin_dir()
        stock = None
        for share in ([bin_dir.parent / "share" / "kicad", bin_dir.parent / "SharedSupport"] if bin_dir else []):
            if (share / "template" / file).exists():
                stock = (share / "template" / file).as_posix()
        if stock is None and file != "design-block-lib-table":    # KiCad ships no stock design blocks table
            raise SetupError(f"{path} does not exist yet. Start KiCad {KICAD_VERSION} once (accept the default "
                             "libraries), close it, then run setup again.")
        stock_row = (f'\t(lib (name "KiCad") (type "Table") (uri "{stock}") (options "") (descr "KiCad Default Libraries"))\n'
                     if stock else "")
        text = f"({root}\n\t(version 7)\n{stock_row}\t{row}\n)\n"
        return Change(path, [f"create the table with {LIB_NAME}" + (" (and KiCad's own libraries)" if stock else "")], text)
    text = path.read_text(encoding="utf-8")
    try:
        doc = sexpr.parse(text)
    except ValueError as e:
        raise SetupError(f"{path} could not be read ({e}); fix it in KiCad first") from e
    for lib in doc.root.lists("lib"):
        if lib.get("name") == LIB_NAME:
            if lib.get("uri") == uri and lib.get("type") == "KiCad":
                if "disabled" in [n.head for n in lib.lists()]:
                    break     # present but disabled: rewrite the row below
                return None
            break
    lines = [m for m in _ROW_RE.finditer(text) if sexpr.unquote('"' + m.group("name") + '"') == LIB_NAME]
    if lines:
        m = lines[0]
        new = text[: m.start()] + m.group(1) + row + text[m.end():]
        return Change(path, [f"fix the {LIB_NAME} row (uri {uri})"], new)
    end = text.rstrip().rfind(")")
    new = text[:end].rstrip("\n") + f"\n\t{row}\n" + text[end:]
    return Change(path, [f"add {LIB_NAME} -> {uri}"], new)


def plan(repo: Path = REPO_ROOT, config: Path | None = None) -> Plan:
    config = config or kicad_config_dir()
    pl = Plan()
    bin_dir = kicad_bin_dir()
    version = kicad_version(bin_dir)
    if version:
        pl.notes.append(f"KiCad {version}" + (f" in {bin_dir}" if bin_dir else ""))
        if not version.startswith(KICAD_VERSION.split(".")[0] + "."):
            pl.problems.append(f"this library needs KiCad {KICAD_VERSION}; found {version}")
        elif version_tuple(version) < KICAD_MIN_FOR_JOBSETS:
            pl.notes.append(f"KiCad {version} is older than {'.'.join(map(str, KICAD_MIN_FOR_JOBSETS))}: the library "
                            "works, but the one-click order jobsets need an update "
                            "(https://www.kicad.org/download/)")
    else:
        pl.problems.append(f"KiCad {KICAD_VERSION} was not found (install it from https://www.kicad.org/download/)")
    git = git_exe()
    if git:
        name = subprocess.run([git, "config", "user.name"], capture_output=True, text=True).stdout.strip()
        if not name:
            pl.notes.append('Git has no user name yet: run  git config --global user.name "Your Name"  '
                            'and  git config --global user.email you@example.com  before your first commit')
    pl.notes.append(f"library: {repo}")
    pl.notes.append(f"KiCad settings: {config}")
    common = plan_common_json(config, repo)
    if common:
        pl.changes.append(common)
    for file, root, folder in TABLES:
        if not (repo / folder).exists():
            pl.problems.append(f"{folder} is missing from {repo}")
            continue
        c = plan_table(config, file, root, folder)
        if c:
            pl.changes.append(c)
    return pl


# --------------------------------------------------------------------------- applying

def apply(pl: Plan) -> list[str]:
    running = running_kicad()
    if running:
        raise SetupError(f"KiCad is running ({', '.join(running)}). Close every KiCad window, then run setup again: "
                         "KiCad saves its settings when it closes and would undo these changes.")
    done = []
    for c in pl.changes:
        if c.new_text is None:
            continue
        if c.path.exists():
            shutil.copy2(c.path, c.path.with_name(c.path.name + ".fablabs-backup"))
        c.path.parent.mkdir(parents=True, exist_ok=True)
        c.path.write_text(c.new_text, encoding="utf-8", newline="\n")
        done.append(f"updated {c.path}")
    return done
