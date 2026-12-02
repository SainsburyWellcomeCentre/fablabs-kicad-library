# Part Entry Standards

How every symbol, footprint, 3D model and design block in this library must be entered.

The checkable values (field names, widths, sizes, naming patterns) also live in [`tools/library_rules.toml`](../tools/library_rules.toml). That file is what the checker reads, so update it together with this document. To check your work before opening a pull request:

```powershell
python tools/fablib audit --only <your part name>
```

We order boards from JLCPCB, so every orderable part carries its JLCPCB/LCSC part number and the footprint origin/rotation must suit JLC's pick-and-place.

---

## 1. How the library is organised

| Folder | Contents |
|---|---|
| `!fablabs-kicad-library.kicad_symdir/` | One `.kicad_sym` file per symbol. The file name must equal the symbol name. |
| `!fablabs-kicad-library.pretty/` | Footprints (`.kicad_mod`) |
| `!fablabs-kicad-library.3dshapes/` | 3D models (`.step`) |
| `!fablabs-kicad-library.kicad_blocks/` | Design blocks |

The library is **self-contained**: symbols only use footprints from this library, and footprints only use 3D models from this library. Never link to KiCad's stock libraries. If you need a stock footprint, copy it in and bring it up to this standard.

### Base symbols and derived parts

- A **base symbol** has a name starting with `!` (e.g. `!R`, `!C`, `!PMOS`, `!OpAmp`). It holds the graphics, the pins and a `Description` template. It is never placed on a schematic.
- An **orderable part** is a *derived* symbol (Symbol Editor → *Derive Symbol from Existing*). It inherits the graphics and fills in the part data. Example: `R_0603_10k` derives from `!R`.
- A part with a unique pinout (an MCU, a regulator) can be a standalone symbol. If several orderable variants share a pinout, make a `!` base for the family and derive the variants from it (e.g. `!INA240` → `INA240A4PW`).

## 2. Naming

| What | Rule | Examples |
|---|---|---|
| Base symbol | `!` + generic name | `!R`, `!D_Schottky`, `!LDO_Fixed` |
| Resistor | `R_<pkg>_<value>[_<tol>]` | `R_0603_4k7`, `R_0603_10k_0.1%`, `R_2512_250m` |
| Ceramic cap | `C_<pkg>_<value>_<volts>V_<dielectric>` | `C_0402_100n_50V_X7R`, `C_0603_3p3_50V_C0G` |
| Polarised cap | `C_<AE\|TAN>_<SMD\|THT><size>_<value>_<volts>V` | `C_AE_SMD6.3x7.7_47u_50V` |
| Inductor | `L_<pkg>_<value>_<current>` | `L_SMD4x4_10u_1.5A` |
| Ferrite bead | `FB_<pkg>_<impedance>_<current>` | `FB_0603_1k_1A` |
| LED | `LED_<pkg>_<colour>` | `LED_0805_green` |
| Generic header/terminal | `J_<type>_<rows>x<pins>_<pitch>_<V\|RA>` | `J_PinHeader_01x03_2.54_V` |
| Everything else | Manufacturer part number | `TPS54302DDCR`, `AO3401A` |

- **Values use RKM notation**, so there is never a decimal point to lose: `4k7`, `54k9`, `49R9`, `2u2`, `100n`, `3p3`. The multiplier is lower case (`k`, not `K`); `M` means mega and `m` means milli. Volts and amps are upper case (`50V`, `1.5A`).
- Package codes are imperial (`0402`, `0603`).
- Use `C0G`, not `NP0` (they are the same dielectric).
- **Allowed characters:** `A–Z a–z 0–9 _ . % + - !`. If an MPN contains spaces, commas, brackets or slashes, replace them with `_` in the *name*. The exact MPN goes in the `MFR.Part #` field (e.g. `TB67H450FNG,EL` → name `TB67H450FNG_EL`).
- Packaging suffixes may be dropped from the name (`1N4148WS` for `1N4148WS-7-F`), but `MFR.Part #` must be the full orderable number.
- **Molex** numbers are written several ways (`53261-0671`, `532610671`, `0532610671`). Use the 10-digit form with the leading zero and no dash, `0532610671`, for the symbol, the footprint, the 3D model and `MFR.Part #`. JLC lists it without the zero, so search JLC for `532610671`. `[names.manufacturer_format]` in `tools/library_rules.toml` holds the format, and the audit checks it.
- Footprints: chip passives use `<type>_<imperial>_<metric>M` (`R_0603_1608M`). Generic IC packages use KiCad-library style names (`SOIC-8_3.9x4.9mm_P1.27mm`, `QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm`). Part-specific footprints (connectors, modules) use the MPN. Do not keep EasyEDA-style names such as `SO-8_L4.9-W3.9-P1.27-LS5.9-BL`.
- Renaming a symbol or footprint breaks the link from existing boards, so get the name right first time. If you must, use `python tools/fablib rename symbol|footprint|model OLD NEW --write`: it renames the file and updates every reference in the library and the design blocks. Projects that already use the part then need *Update Symbols/Footprints from Library* (or *Change Symbols* for a renamed symbol).

## 3. Symbol fields

Every symbol has exactly these fields, **in this order**:

| # | Field | Content | Example |
|---|---|---|---|
| 1 | `Reference` | Designator letter(s), see §5 | `R` |
| 2 | `Value` | Shown on the schematic: the value for passives, the MPN for everything else | `10k` |
| 3 | `Footprint` | `!fablabs-kicad-library:<footprint>`, hidden | `!fablabs-kicad-library:R_0603_1608M` |
| 4 | `Datasheet` | `https://` link to the manufacturer's datasheet (or the LCSC one), hidden | |
| 5 | `Description` | Filled-in copy of the base symbol's template, see below | `Resistor, 0603, 10kΩ, ±1%, ±100ppm/℃, Thick Film` |
| 6 | `Part Version` | `MAJOR.MINOR.PATCH`, see below | `1.0.0` |
| 7 | `Manufacturer` | The manufacturer's own name, spelled as in `[manufacturers]` in `tools/library_rules.toml` (add new makers there) | `UNI-ROYAL`, `Texas Instruments`, `Murata` |
| 8 | `MFR.Part #` | Exact, full orderable MPN | `0603WAF1002T5E` |
| 9 | `JLCPCB Part #` | LCSC/JLC number, `C` + digits | `C25804` |
| 10 | `JLCPCB Category` | JLC category path, written `Top / Sub` (one space either side of each `/`) | `Resistors / Chip Resistor - Surface Mount` |
| 11 | `JLCPCB PCBA Type` | `Basic`, `Preferred`, `Extended` or `Not stocked` | `Basic` |
| 12 | `ki_keywords` | Space-separated search words (set in *Symbol Properties → Keywords*) | `R res resistor` |
| 13 | `ki_fp_filters` | Footprint filters (optional) | `R_*` |

- Fields 3–12 must be filled in on every orderable part. Base (`!`) symbols need `Description` and `ki_keywords`; the other fields can stay empty.
- Power symbols (`+V`, `-V`, `GND`) are exempt.
- Do not add other fields. `LCSC Part` becomes `JLCPCB Part #`; `Symbol Version` is retired.
- If a part is not stocked at JLC, set `JLCPCB PCBA Type` to `Not stocked` and leave `JLCPCB Part #` empty.

### Description templates

Each base symbol's `Description` is a template, for example `!R`:

```
Resistor, {Package}, {Resistance Ω}, {±% Range}, {±ppm/℃}, {Film Type}
```

A derived part replaces every `{…}` with the real value: `Resistor, 0603, 10kΩ, ±1%, ±100ppm/℃, Thick Film`. **No braces may be left in an orderable part.** Take the values from the datasheet/LCSC page, not from memory, and check that they agree with the MPN (for example, a `…WAF…` UNI-ROYAL resistor is ±1%, not ±10%).

### Part Version

`Part Version` starts at `1.0.0` when a part is complete and checked. After that:
- **MAJOR**: the pinout or footprint changed (boards using the old version need checking)
- **MINOR**: part data changed (MPN, JLC number, datasheet…)
- **PATCH**: cosmetic only (graphics, text position)

`0.x.y` means "not yet reviewed".

## 4. Symbol drawing style

- Pin endpoints on the **1.27 mm (50 mil) grid**; use 2.54 mm where you can.
- All text is **1.27 mm**.
- **Box-style symbols (ICs, connectors, modules):** body rectangle stroke **0.254 mm**, fill **background**, pin length **2.54 mm** for every pin.
- **Discrete symbols** (R, C, L, D, Q…) take their graphics from the base symbol. Fill is `none`, or `outline` for solid arrowheads and triangles. Allowed stroke widths are 0 (default), 0.1524 and 0.254 mm, plus 0.508 mm for capacitor plates and emphasis bars.
- Pin-name offset is 0, 0.254, 0.508 or 1.016 mm.
- **Pin placement:** inputs on the left, outputs on the right, positive supplies at the top, ground at the bottom. Group pins by function (e.g. all SPI pins together), not by pin number.
- **Pin electrical types:** `power_in` for supply/ground pins; `passive` for passives and connectors; `input`/`output`/`bidirectional`/`open_collector` per the datasheet. Never use `unspecified`. Exposed pads are a separate pin with the same name as the pin they connect to (usually GND).
- Hide pin numbers on two-pin passives; show them on everything else.
- **Pins that are joined** (several GND or VBUS pins, an exposed pad and its GND pin) are **stacked**: drawn at the same position, one visible and the rest hidden, so a single wire connects them all. KiCad's own symbols do the same, for example USB-C's GND pins A1/A12/B1/B12.

## 5. Reference designators

| Designator | Use for |
|---|---|
| `R` / `RV` | Resistors / potentiometers and trimmers |
| `C` | Capacitors |
| `L` / `FB` / `FL` | Inductors / ferrite beads / common-mode chokes and filters |
| `D` | Diodes, LEDs, TVS/zener, photodiodes |
| `Q` | Transistors and MOSFETs |
| `U` | ICs, modules, ESD arrays |
| `J` | **All connectors** (not `CN`) |
| `Y` | **Crystals and oscillators** (not `U`) |
| `SW` | Switches |
| `F`, `TP`, `H`, `K`, `T`, `BT`, `M`, `JP`, `MK`, `LS` | Fuses, test points, mounting holes, relays, transformers, batteries, motors, jumpers, microphones, speakers |

## 6. Footprints

| Item | Standard |
|---|---|
| Format | KiCad 10 (re-save in the KiCad 10 Footprint Editor) |
| Silkscreen lines | 0.15 mm (JLCPCB's minimum), at least 0.15 mm from pads |
| Fab lines | 0.01 mm, outline of the component body. The Fab layers are documentation only (viewed on screen, never manufactured), so they are drawn fine |
| Courtyard | 0.05 mm lines; 0.25 mm clearance around body and pads (0.15 mm for 0402 and smaller) |
| `Reference` (REF**) | F.SilkS, 1.0 × 1.0 mm, 0.15 mm thick |
| `${REFERENCE}` | F.Fab, 0.1 × 0.1 mm, thickness 0.015 mm |
| `Value` | F.Fab, 0.1 × 0.1 mm, thickness 0.015 mm (hidden fields such as Datasheet keep KiCad's default size) |
| Any other text | At least 0.25 mm high; text on silkscreen at least 1.0 mm high and 0.15 mm thick (JLCPCB) |
| Attributes | `SMD` or `Through hole` set (exclude purely mechanical parts from the position files) |
| Description | Filled in (package, pitch, size) |
| **Origin** | At the centre of the component (the pick-and-place centroid), *not* pin 1 |
| **Rotation** | IPC-7351 zero orientation: pin 1 at top-left (chips: pin 1 on the left) |
| Pad numbers | The datasheet's pin numbers. Mechanical/mounting pads with no symbol pin are `MP`; shield pads take the shield pin's number (`S1`) |
| Two pins on one land | When the part has two pins on one physical pad (USB-C A1/B12, A4/B9), keep both numbers: draw two identical pads at the same position, and stack the two pins in the symbol. Don't merge them into one pad called `A1B12`. |

The origin and rotation matter because JLC's CPL (pick-and-place) file uses them directly. A wrong origin or rotation makes JLC place the part incorrectly, or makes you correct it by hand in their viewer.

## 7. 3D models

- Store models in `!fablabs-kicad-library.3dshapes/` as **`.step`**: lower-case extension, no `.wrl`, `.stp` or `.STEP`.
- Name the model after its footprint (`R_0603_1608M.step`).
- Reference it as `${FABLABS_KICAD_LIBRARY}/!fablabs-kicad-library.3dshapes/<name>.step`. Never use `${KICAD9_3DMODEL_DIR}`, `${KICAD10_3DMODEL_DIR}`, absolute paths or embedded models.
- Check the alignment in the 3D viewer: the body sits on the board and the pins land on the pads.

## 8. Design blocks

- Every block has a `description` and `keywords` in its `.json` file.
- Blocks only use symbols from this library, so `Update from library` keeps them current.
- Don't commit KiCad's `.history/` folders or backup files (`.gitignore` covers them).

## 9. Checklist for a new part

**Resistors and ceramic capacitors** are generated, not drawn. Pick the package and value; the tool chooses a JLCPCB Basic part where one exists and fills every field:

```powershell
python tools/fablib new-passive R 0603 4k7                         # 1 % unless --tolerance
python tools/fablib new-passive C 0402 100n --voltage 16 --dielectric X7R
python tools/fablib new-passive C1525                              # any R/C/L/FB/LED by JLCPCB number
```

**Everything else:**

1. Footprint exists in `!fablabs-kicad-library.pretty` and meets §6; the 3D model meets §7. If KiCad's stock library has it, link the stock footprint and run `python tools/fablib vendor-stock --write` to copy it (and its 3D model) in.
2. Symbol derived from the right base (or drawn to §4), named per §2.
3. Enter the `JLCPCB Part #` (or `MFR.Part #`), then let `python tools/fablib jlc-enrich --only <name> --write` fill in the manufacturer, MPN, datasheet, category, PCBA type and the templated Description. Check what it wrote.
4. `python tools/fablib audit --only <name>` reports no errors.
5. Place it in a scratch schematic, update the PCB, and check the footprint and 3D model.
6. Commit on a branch and open a pull request.
