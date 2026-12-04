# FabLabs Global KiCAD Library

Shared KiCAD symbol, footprint and design-block libraries used by FabLabs for PCB projects.

This is written for Windows users (PowerShell), but the Git and KiCAD steps are the same on macOS or Linux except where noted.


## Included in this repo

- `!fablabs-kicad-library.kicad_symdir` — symbol library directory (one `.kicad_sym` file per symbol)
- `!fablabs-kicad-library.pretty` — footprint library directory
- `!fablabs-kicad-library.3dshapes` — 3D models used by the footprints
- `!fablabs-kicad-library.kicad_blocks` — design blocks directory
- `docs/` — supporting documentation, including the [part entry standards](docs/part_entry_standards.md) and the images used in this README
- `templates/` — the KiCAD project template for new boards (see [JLCPCB stackups, design rules and ordering](#jlcpcb-stackups-design-rules-and-ordering))
- `fabs/` — what we know about each PCB fab (capabilities, stackups, order-file formats), and a board per stackup to import settings from; only JLCPCB so far
- `setup.cmd` — sets KiCAD up to use this library (see below)
- `tools/` — library audit/fix tooling (see [Library tools](#library-tools))

## Add Library to KiCAD

1. Install the latest version of KiCAD
2. Close all instances of KiCAD
3. Clone this repository
4. Double-click `setup.cmd` in this repository

If step 4 fails, perform the following:
1. Open KiCAD
2. Preferences → Configure Paths...
2. Click the `+` button.
3. Set `Name` to `FABLABS_KICAD_LIBRARY` and `Path` to the folder where you cloned this repository. (example: `C:\path-to-library\fablabs-kicad-library\`)
4. Set the Path of `KICAD_USER_TEMPLATE_DIR` (example: `C:\path-to-library\fablabs-kicad-library\templates\`)
5. Click OK.
6. Preferences → Manage Symbol Libraries → "+" to add an empty row → Nickname = `!fablabs-kicad-library` → Library Path = `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.kicad_symdir`
7. Preferences → Manage Footprint Libraries → "+" to add an empty row → Nickname = `!fablabs-kicad-library` → Library Path = `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.pretty`
8. Preferences → Manage Design Blocks Libraries → "+" to add an empty row → Nickname = `!fablabs-kicad-library` → Library Path = `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.kicad_blocks`


### The quick way: setup.cmd

Close KiCAD, then double-click `setup.cmd` in your clone. It lists what it will change and asks before changing anything. It:

- sets the `FABLABS_KICAD_LIBRARY` path to your clone and `KICAD_USER_TEMPLATE_DIR` to its `templates/` folder;
- adds the symbol, footprint and design-block libraries (the steps below), keeping a backup of each settings file it changes.

Run it again whenever you like; it changes nothing that is already right. You need KiCAD 10; the one-click order files need KiCAD 10.0.5 or later.

Everyone works on `main`: pull before you start, then commit and push your library changes as usual (GitHub Desktop, VS Code or the command line).

To do the same by hand:

### Configure KiCAD library path

This allows your KiCAD installation to find the libraries inside your clone regardless of where other people place their clones.

1. In KiCAD, go to Preferences → Configure Paths...
2. Click the `+` button.
3. Set `Name` to `FABLABS_KICAD_LIBRARY` and `Path` to the folder where you cloned this repository.
4. Click OK.

Example screenshot: `docs/images/configure-paths.png`.


### Add the symbol, footprint and design-block libraries

Open the following dialogs in KiCAD and add the corresponding files from the repository using the folder button, the Nickname field for all of these :

- Preferences → Manage Symbol Libraries → "+" to add an empty row → Nickname = `!fablabs-kicad-library` → Library Path = `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.kicad_symdir`
- Preferences → Manage Footprint Libraries → "+" to add an empty row → Nickname = `!fablabs-kicad-library` → Library Path = `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.pretty`
- Preferences → Manage Design Blocks Libraries → "+" to add an empty row → Nickname = `!fablabs-kicad-library` → Library Path = `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.kicad_blocks`


## Library tools

The `tools/` folder contains `fablib`, a zero-dependency Python 3.11+ tool that checks every part against the [part entry standards](docs/part_entry_standards.md). Run it from the repository root:

```powershell
# Checking
python tools/fablib audit                          # every problem, grouped by rule
python tools/fablib audit --summary                # one line per rule with counts
python tools/fablib audit --only R_0603_10k        # just your part (globs work: 'R_0603_*')
python tools/fablib audit --format csv -o audit.csv   # to-do list for Excel
python tools/fablib audit --baseline tools/audit_baseline.json   # only problems that are new (what CI runs)
python tools/fablib rules                          # list every rule

# Fixing
python tools/fablib fix                            # preview the automatic fixes (dry run)
python tools/fablib fix --write                    # apply them, then review with `git diff`
python tools/fablib canonicalize                   # let kicad-cli re-save everything in KiCad 10 format

# Part data
python tools/fablib new-passive R 0603 4k7         # new resistor/capacitor from a JLCPCB Basic part
python tools/fablib jlc-enrich                     # fill empty fields from JLCPCB/LCSC, cross-check the rest
python tools/fablib jlc-enrich --only R_0603_* --overwrite description --write
python tools/fablib export-csv -o parts.csv        # every symbol's fields in a spreadsheet ...
python tools/fablib import-csv parts.csv           # ... and back again (dry run, then --write)

# Renaming and footprints
python tools/fablib rename footprint OLD NEW       # rename + update every symbol/design block (dry run)
python tools/fablib rename auto                    # every rename the standard asks for
python tools/fablib vendor-stock                   # copy linked KiCad stock footprints/3D models into the library
python tools/fabstack footprints                   # KiCad DRC of every footprint against JLCPCB's rules

python -m unittest discover -s tools/tests         # self-tests for the tools
```

Every command that changes files is a **dry run unless you add `--write`**, so you can see what it would do first.

- `fix` only makes mechanical changes (field names/order, empty placeholder fields, category spacing, designator remaps, line widths, text sizes, body stroke/fill, model paths). It never invents part data, so the fields it adds are empty and still show up in `audit` until someone fills them in.
- `jlc-enrich` looks each `JLCPCB Part #` up at JLCPCB/LCSC. It fills **empty** fields, keeps `JLCPCB PCBA Type` in sync with JLC, builds derived Descriptions from the base symbol's `{template}`, and reports anything that disagrees (a wrong MPN, a name that doesn't match the part, a discontinued part). Existing values are only replaced with `--overwrite <field>`. Lookups are cached in `.cache/` for two weeks; `--offline` uses only the cache.
- `export-csv`/`import-csv` are the quickest way to fill in lots of fields by hand. In Excel, open the CSV with *Data → From Text/CSV* and save it as *CSV UTF-8*, so Excel doesn't turn values into numbers or dates.

The part data comes from two public, unofficial sources: [jlcsearch](https://jlcsearch.tscircuit.com) (JLCPCB categories and Basic/Preferred flags, built from the [jlcparts](https://github.com/yaqwsx/jlcparts) database) and LCSC's product pages (manufacturer, datasheet, parameters). Only part numbers are sent. If either changes its format, `jlc-enrich` reports lookup failures instead of writing bad data.

The rule values (field names, line widths, designators, and so on) live in [tools/library_rules.toml](tools/library_rules.toml), so the standard and the checker stay in sync.

## JLCPCB stackups, design rules and ordering

New boards start from the **JLCPCB board** template (*File → New Project from Template*, *User Templates*; `setup.cmd` points KiCAD at `templates/`). It has JLC's manufacturing limits as the design rules, our netclasses, and JLC's default 4-layer stackup, `JLC04161H-7628`.

For another stackup or layer count, use *File → Board Setup → Import Settings…* in the PCB editor and pick a board from `fabs/jlcpcb/stackups/<layers>-layer/`. There is one for every JLCPCB stackup up to 8 layers, named by JLC's stackup ID, plus the 2-layer boards. [docs/jlcpcb.md](docs/jlcpcb.md#changing-the-stackup) says which boxes to tick and which stackup to choose.

```powershell
python tools/fabstack list --layers 4 --thickness 1.6                   # stackups we have data for
python tools/fabstack apply C:\path\to\board.kicad_pro JLC04161H-7628   # the same from the command line (dry run, then --write)
```

The template, and every board `apply` touches, has a `jlcpcb-order.kicad_jobset`: open it from the project and click *Generate*. KiCAD runs DRC, makes the Gerbers and drill files, and `tools/fabstack order` turns them into what JLC asks for (zipped Gerbers, BOM, placement) in `jlcpcb-order/`, with `order-check.txt` saying what to pick on the order form. If DRC finds errors you get only the report, so a bad board can't be uploaded by mistake.

Details, including what the rules don't cover and how to refresh JLC's data, are in [docs/jlcpcb.md](docs/jlcpcb.md).
