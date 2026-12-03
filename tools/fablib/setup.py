"""Set KiCad up to use this library, and keep the clone up to date.

    python tools/fablib setup            # show what would change (dry run)
    python tools/fablib setup --write    # do it (close KiCad first)
    python tools/fablib update           # pull the library if that is safe
    python tools/fablib launch           # update, then start KiCad

`setup` changes KiCad's own settings, in its user configuration folder:

* kicad_common.json - the path variables FABLABS_KICAD_LIBRARY (this clone) and
  KICAD_USER_TEMPLATE_DIR (its templates/ folder);
* sym-lib-table, fp-lib-table, design-block-lib-table - one row each for this library.

On Windows it also adds two shortcuts: "KiCad 10 (FabLabs)" in the Start menu, which
updates the library and then starts KiCad, and an update at log-in. Each file it changes
is backed up first, next to the original, as <name>.fablabs-backup.

`update` never loses work. It only pulls when the clone is on `main`; it fast-forwards when
you have no commits of your own, rebases your unpushed commits when nothing is uncommitted,
and otherwise only tells you what to do.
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
BRANCH = "main"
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
    shortcuts: list[tuple[str, Path, str, str]] = field(default_factory=list)   # (label, .lnk, target, args)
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


def plan_shortcuts(repo: Path, bin_dir: Path | None) -> list[tuple[str, Path, str, str]]:
    if platform.system() != "Windows" or not bin_dir:
        return []
    pythonw = bin_dir / "pythonw.exe"
    if not pythonw.exists():
        return []
    appdata = Path(os.environ["APPDATA"])
    programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    tool = repo / "tools" / "fablib"
    return [
        (f"Start menu: KiCad {KICAD_VERSION} (FabLabs) - updates the library, then starts KiCad",
         programs / f"KiCad {KICAD_VERSION} (FabLabs).lnk", str(pythonw), f'"{tool}" launch'),
        ("Log-in: update the library",
         programs / "Startup" / "FabLabs KiCad library update.lnk", str(pythonw), f'"{tool}" update --notify'),
    ]


def plan(repo: Path = REPO_ROOT, config: Path | None = None, shortcuts: bool = True) -> Plan:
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
    if not git:
        pl.problems.append("Git is not on PATH. Install Git for Windows (https://git-scm.com/download/win); "
                           "GitHub Desktop alone is not enough for the automatic updates")
    else:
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
    if shortcuts:
        pl.shortcuts = [s for s in plan_shortcuts(repo, bin_dir) if not s[1].exists()]
    return pl


# --------------------------------------------------------------------------- applying

def _make_shortcut(lnk: Path, target: str, args: str, workdir: Path, icon: str | None) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)

    def ps_quote(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(" + ps_quote(str(lnk)) + ");"
        f"$s.TargetPath = {ps_quote(target)}; $s.Arguments = {ps_quote(args)};"
        f"$s.WorkingDirectory = {ps_quote(str(workdir))};"
        + (f"$s.IconLocation = {ps_quote(icon)};" if icon else "")
        + f"$s.Description = {ps_quote(TITLE)}; $s.Save()"
    )
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise SetupError(f"could not create {lnk}: {(p.stderr or p.stdout).strip()[:300]}")


def apply(pl: Plan, repo: Path = REPO_ROOT) -> list[str]:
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
    bin_dir = kicad_bin_dir()
    icon = str(bin_dir / "kicad.exe") if bin_dir and (bin_dir / "kicad.exe").exists() else None
    for label, lnk, target, args in pl.shortcuts:
        _make_shortcut(lnk, target, args, repo, icon)
        done.append(f"created {lnk}")
    return done


# --------------------------------------------------------------------------- update / launch

@dataclass
class UpdateResult:
    changed: bool = False
    message: str = ""          # something the user should know (empty = all fine)


def update(repo: Path = REPO_ROOT, timeout: int = 30) -> UpdateResult:
    git = git_exe()
    if not git:
        return UpdateResult(message="Git is not installed, so the library can't update itself. "
                                    "Install Git for Windows: https://git-scm.com/download/win")

    def g(*args: str, t: int = timeout) -> subprocess.CompletedProcess:
        return subprocess.run([git, "-C", str(repo), *args], capture_output=True, text=True, timeout=t,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    try:
        if g("fetch", "--quiet", "origin", BRANCH).returncode:
            return UpdateResult()                      # offline or GitHub unreachable: use what we have
        branch = g("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        counts = g("rev-list", "--left-right", "--count", f"origin/{BRANCH}...HEAD").stdout.split()
        behind, ahead = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
        dirty = [ln[3:] for ln in g("status", "--porcelain", "--untracked-files=no").stdout.splitlines()]
        if branch != BRANCH:
            if behind:
                return UpdateResult(message=f"The library is on branch '{branch}', so it was not updated. "
                                            f"'{BRANCH}' has {behind} new change(s): switch back to '{BRANCH}' to get them.")
            return UpdateResult()
        if not behind:
            if ahead:
                return UpdateResult(message=f"You have {ahead} library commit(s) that are not on GitHub yet. "
                                            "Push them so the others get them.")
            return UpdateResult()
        if not ahead:
            r = g("merge", "--ff-only", "--quiet", f"origin/{BRANCH}")
            if r.returncode:
                files = ", ".join(dirty[:5]) + (" ..." if len(dirty) > 5 else "")
                return UpdateResult(message=f"{behind} library change(s) on GitHub were not pulled: they touch files "
                                            f"you have changed ({files}). Commit or discard your changes, then pull.")
            return UpdateResult(changed=True)
        if dirty:
            return UpdateResult(message=f"{behind} library change(s) on GitHub were not pulled, because you have "
                                        f"{ahead} unpushed commit(s) and uncommitted changes. Commit, then pull and push.")
        r = g("rebase", "--quiet", f"origin/{BRANCH}")
        if r.returncode:
            g("rebase", "--abort")
            return UpdateResult(message=f"{behind} library change(s) on GitHub conflict with your {ahead} unpushed "
                                        "commit(s). Nothing was changed. Pull and resolve the conflict in GitHub Desktop.")
        return UpdateResult(changed=True, message=f"Updated the library. You still have {ahead} commit(s) to push.")
    except subprocess.TimeoutExpired:
        return UpdateResult()


def notify(message: str) -> None:
    """Show a message box on Windows (the update runs without a console); print elsewhere."""
    if platform.system() == "Windows":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x40 | 0x1000 | 0x10000)  # info, system-modal, foreground
            return
        except (AttributeError, OSError):
            pass
    print(message)


def launch(extra_args: list[str], repo: Path = REPO_ROOT, do_update: bool = True) -> int:
    if do_update:
        result = update(repo)
        if result.message:
            notify(result.message)
    bin_dir = kicad_bin_dir()
    exe = None
    if bin_dir:
        for name in ("kicad.exe", "kicad"):
            if (bin_dir / name).exists():
                exe = bin_dir / name
    if exe is None:
        notify(f"KiCad {KICAD_VERSION} was not found.")
        return 1
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(exe), *extra_args], cwd=str(Path.home()), creationflags=flags, close_fds=True)
    return 0
