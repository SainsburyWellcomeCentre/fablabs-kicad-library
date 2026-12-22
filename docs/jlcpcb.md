# JLCPCB stackups, design rules and ordering

We order our boards from JLCPCB, so every board should use one of JLC's stackups, JLC's manufacturing limits as its design rules, and JLC's file formats when it is ordered. The library makes each of those one step:

| Path | What it is |
|---|---|
| [`fabs/jlcpcb/fab.toml`](../fabs/jlcpcb/fab.toml) | How we order from JLC: the part-number field, and the Gerber, drill, BOM and placement formats from JLC's KiCad guides |
| [`fabs/jlcpcb/capabilities.toml`](../fabs/jlcpcb/capabilities.toml) | JLC's manufacturing limits, copied from [jlcpcb.com/capabilities](https://jlcpcb.com/capabilities/pcb-capabilities) with the date they were checked |
| [`fabs/jlcpcb/stackups-impedance.toml`](../fabs/jlcpcb/stackups-impedance.toml) | All 577 of JLC's 4- to 32-layer stackups (layer thicknesses and glass styles), fetched from JLC: see [Keeping the data current](#keeping-the-data-current) |
| [`fabs/jlcpcb/stackups.toml`](../fabs/jlcpcb/stackups.toml) | What JLC's stackup data leaves out: the laminates' dielectric constants, and the 2-layer boards |
| [`fabs/jlcpcb/rotations.toml`](../fabs/jlcpcb/rotations.toml) | Pick-and-place rotation corrections for our footprints |
| [`templates/jlcpcb/`](../templates/jlcpcb) | The KiCad 10 project template every new board starts from |
| [`fabs/jlcpcb/stackups/`](../fabs/jlcpcb/stackups) | A board for each stackup up to 8 layers (415), to take its stackup and rules with *Board Setup → Import Settings* |
| `tools/fabstack` | Lists stackups, writes the template and the stackup boards, applies a stackup to an existing project, and makes the order files |

## What the template sets

- **Board stackup**: JLC04161H-7628 (4 layers, 1.6 mm, JLC's default and cheapest), with JLC's thicknesses, glass styles and dielectric constants, so board thickness, KiCad's impedance calculator and the 3D view are right. Every other stackup is one import away: see [Changing the stackup](#changing-the-stackup).
- **Design rules** (Board Setup → Constraints): minimum track/space, via size and drill, annular ring, hole-to-hole, copper-to-edge, silkscreen text, solder-mask expansion and minimum dam.
- **Custom rules** (`.kicad_dru`) for JLC limits KiCad has no setting for: see [What the rules check](#what-the-rules-check).
- **Track and via presets**, and netclasses: `Default` (0.2 mm track and clearance, 0.6 mm via), `Power` (0.5 mm / 0.8 mm, with `GND`, `+…`, `VBUS`, `VIN…`, `VCC…` and `VDD…` nets assigned automatically), and outer-layer controlled-impedance presets for the stackup (`50R_SE`, `50R_CPWG`, `75R_SE`, `85R_Diff`, `85R_Diff_CPWG`, `90R_Diff`, `90R_Diff_CPWG`, `100R_Diff`, `100R_Diff_CPWG`, `120R_Diff`, `120R_Diff_CPWG`; see [Impedance presets and calculator](#impedance-presets-and-calculator)).
- **Schematic bus aliases** for common interfaces: `CAN`, `I2C`, `I2S`, `JTAG`, `RS485`, `SPI`, `SWD`, `UART`, `UART_FC`, and `USB` (see [Schematic bus aliases](#schematic-bus-aliases)).
- The **order jobset** `jlcpcb-order.kicad_jobset` (see [Ordering](#ordering)). It works for any layer count.
- The text variable `${FAB}`, which the order step reads.
- The **drawing sheet** `swc.kicad_wks` for the schematic and the PCB: KiCad's default title block with the [SWC logo](images/SWC_logo.png) above it. The logo is embedded in the file, so the project doesn't depend on the library. `tools/fabstack` writes the sheet from `docs/images/SWC_logo.png`; to change the logo, replace that file and regenerate the template.

## Starting a new board

`setup.cmd` points KiCad at `templates/` (the `KICAD_USER_TEMPLATE_DIR` path). Use **File → New Project from Template…**, open the *User Templates* tab and pick **JLCPCB board**. It starts as a 4-layer JLC04161H-7628 board; if you want something else, change the stackup straight away (below).

## Changing the stackup

In the PCB editor: **File → Board Setup → Import Settings…**, choose `fabs/jlcpcb/stackups/<layers>-layer/<stackup ID>.kicad_pcb` in your clone of the library, tick

- Board layers and physical stackup
- Solder mask/paste defaults
- Design rule constraints
- Predefined track & via dimensions
- Net classes
- Custom rules
- Violation severities

and click **Import Settings**, then **OK**. This changes the layer count too. Each stackup board carries the calculated impedance netclasses for its own layers, so ticking *Net classes* updates them (note that KiCad's import replaces the netclass list, so re-add any custom netclasses or net assignments afterwards). *Custom rules* replaces the board's `.kicad_dru`, so copy back any rules you added yourself (such as the [high-voltage rule](#what-the-rules-check)).

Nothing else needs changing: the jobset works for any layer count, and the order step reads the stackup from the board.

Stackup IDs are JLC's: `JLC04161H-7628` is 4 layers, 1.6 mm, 1 oz outer, half-ounce (H) inner copper, with 7628 prepreg; the letter after the prepreg (A, B, …) is a variant.

| Stackup | Use it for |
|---|---|
| `2-layer/JLC-2L-1.6mm-1oz` | Most 2-layer boards (`-2oz` for heavy current) |
| `4-layer/JLC04161H-7628` | 4 layers: JLC's default stackup, the cheapest (the template's) |
| `4-layer/JLC04161H-3313`, `JLC04161H-2116` | 4 layers with thinner prepreg: narrower 50 Ω / 90 Ω tracks (USB, Ethernet) |
| `4-layer/JLC04161H-1080` | 4 layers with the thinnest prepreg: the narrowest impedance tracks |
| `6-layer/JLC06161H-NOREQ` | 6 layers: what JLC builds when you ask for no particular stackup |
| `8-layer/JLC08161H-2116` | 8 layers: JLC's default |

`-NOREQ` marks JLC's "No requirement" stackup where it differs from every named one. `python tools/fabstack list --layers 6 --thickness 1.6` lists the alternatives with their layers (and which are JLC's default), and `python tools/fabstack show <ID>` shows the rules a stackup gets.

Need 10 layers or more, or other options? `python tools/fabstack boards <ID> [--profile minimum] [--finish HASL] [--mask black]` writes `fabs/jlcpcb/stackups/<layers>-layer/<ID>[-options].kicad_pcb` to import.

## Moving an existing board onto a JLC stackup

Import Settings (above) works for any board. Then copy `templates/jlcpcb/jlcpcb-order.kicad_jobset` into the project folder for the one-click order files.

**From the command line (same number of copper layers)**, keeping your own custom rules: close the project in KiCad, then run

```powershell
python tools/fabstack apply C:\path\to\myboard.kicad_pro JLC04161H-7628           # dry run: shows what changes
python tools/fabstack apply C:\path\to\myboard.kicad_pro JLC04161H-7628 --write   # do it
```

It backs the files up to `myboard-backups\fabstack-<time>\`, then:
- replaces the board stackup and thickness;
- sets the DRC limits, and adds JLC's track and via sizes to your presets (your own presets stay);
- adds missing house/impedance netclasses and updates any existing preset impedance netclasses (`50R_SE`, `90R_Diff`, …) to match the new stackup, without moving any of your nets or replacing your own netclasses;
- adds any missing standard schematic bus aliases (`I2C`, `SPI`, `USB`, `RS485`, …), keeping any aliases you already defined;
- rewrites the `JLC…` rules in `myboard.kicad_dru`, keeping any rules of your own;
- adds (or replaces) `jlcpcb-order.kicad_jobset`, and sets `${FAB}`.

Run DRC afterwards.

## Ordering

Open `jlcpcb-order.kicad_jobset` from the project (KiCad's project manager lists it) and click **Generate**. KiCad:

1. runs DRC with zones refilled;
2. plots the Gerbers and drill files with the settings from JLC's KiCad guide;
3. runs `python tools/fabstack order`, which checks the board and writes the order files.

Everything lands in `jlcpcb-order/` next to the project:

| File | Where it goes |
|---|---|
| `<board>-gerbers.zip` | JLC's quote page: *Add Gerber file* |
| `<board>-bom.csv`, `<board>-cpl.csv` | The assembly step: *BOM* and *CPL* |
| `order-check.txt` | For you: what to pick on the order form (layers, size, thickness, finish, copper, stackup ID, castellated holes), warnings, and what to check in JLC's preview |
| `drc.json` | The DRC report |

**If the board can't be ordered as it is** — DRC errors, unrouted nets, a board larger or smaller than JLC makes, HASL on 6 or more layers, castellated holes on too small a board — KiCad marks the jobset as failed and `jlcpcb-order/` holds only `order-check.txt` and `drc.json`, so a bad board can't be uploaded by mistake. DRC violations you have checked and accept can be excluded in the DRC dialog; excluded ones don't count.

Things to know:

- **KiCad 10.0.5 or later** is needed: earlier 10.0 versions mangle the jobset's command. `setup.cmd` warns if yours is older. `setup.cmd` also sets `FABLABS_KICAD_LIBRARY`, which the jobset uses to find the tool.
- **Stackup:** the order step recognises the board's stackup from its layers (Board Setup → Board Stackup). For 4 or more layers, choose the stackup ID from `order-check.txt` on the order form (*Impedance control → specified stackup*), or *No requirement* for a `-NOREQ` board. If you edit the stackup by hand it no longer matches one of JLC's, and `order-check.txt` warns.
- **Gerbers:** if they miss one of the board's copper layers (an edited jobset), the order stops: replace the project's `jlcpcb-order.kicad_jobset` with the one in `templates/jlcpcb/`.
- **Part numbers** come from each footprint's `JLCPCB Part #` field (our symbols carry it). Parts without one are left out of the BOM's assembly and listed as a warning. *Extended* parts are counted, since each adds a loading fee. Parts marked *Do not populate* or *Exclude from BOM* are left out; *Exclude from position files* keeps them out of the CPL only.
- **Rotations:** JLC's part models are not always turned the way our footprints are, so `rotations.toml` corrects some packages (SOT-23, SOIC, QFN …). These values come from community data and are **not yet confirmed on one of our orders**, so `order-check.txt` lists every part they touch. Check each part's orientation and pin 1 in JLC's placement preview; when one is right (or you fix it there), record the value in `rotations.toml` with `verified = true`. A footprint's own `JLCPCB Rotation Offset` field overrides the table for that part. Footprints converted from JLC's library (easyeda2kicad) are already in JLC's orientation and are not corrected.
- **Placement** uses each footprint's origin, which our library puts at the part's centre. Footprints from elsewhere (often through-hole connectors, with the origin on pin 1) may need moving in JLC's preview.
- The same jobset runs without the GUI: `kicad-cli jobset run -f jlcpcb-order.kicad_jobset myboard.kicad_pro` (with `FABLABS_KICAD_LIBRARY` set).

## Rule profiles and options

`standard` (the default) uses JLC's recommended values and avoids their small-via surcharge. Use it unless a design really needs smaller features. `minimum` uses JLC's absolute limits, which cost more and give lower yield; on boards up to 1.0 mm with ENIG or OSP it also allows JLC's 0.1 mm holes and 0.2 mm vias.

```powershell
python tools/fabstack boards JLC04161H-1080 --profile minimum     # writes fabs/jlcpcb/stackups/4-layer/JLC04161H-1080-minimum.kicad_pcb to import
python tools/fabstack apply myboard.kicad_pro JLC04161H-1080 --profile minimum --write
```

- `--finish` (ENIG by default; HASL, LeadFree-HASL, OSP) sets the board's surface finish, which the order step checks and reports.
- `--mask black` or `white` widens the minimum solder-mask dam to 0.13 mm (JLC can't make the 0.1 mm green-mask dam in those colours).
- 2 oz copper comes with its own stackups (`JLC-2L-1.6mm-2oz`, and JLC's 2 oz multilayer stackups such as `JLC04162H-7628`) and JLC's 2 oz limits.

## What the rules check

| Where | What |
|---|---|
| Board Setup → Constraints | track width and clearance, via drill and diameter, via annular ring, hole to hole (vias), copper to board edge, silkscreen text size, solder-mask expansion and minimum dam |
| Custom rules | pad hole to pad hole; pad to pad; pad to track (BGA pads 0.09 mm on multilayer boards); PTH hole to copper (and inner-layer copper); PTH annular ring; PTH, NPTH and slot widths; castellated hole size and spacing; SMD and BGA pad size; silkscreen to pads; the vias that avoid the small-hole surcharge (`standard` profile) |
| The order step | board size, thickness, finish against layer count and thickness, castellated holes against board size and thickness, BGA pads that need ENIG, holes below JLC's drilling limit, part numbers |

KiCad lets a custom clearance rule override the netclass clearance, so the pad rules set pads to JLC's minimum clearances whatever their netclass; the netclass still sets track-to-track spacing. For **high-voltage nets**, add a rule below the JLC ones in your `.kicad_dru` (later rules win, and `apply` keeps your rules):

```
(rule "HV" (constraint clearance (min 1.5mm)) (condition "A.NetClass == 'HV' || B.NetClass == 'HV'"))
```

The SMD pad size rule is a warning, not an error: JLC lists 0.25 × 0.25 mm as its smallest SMD pad, but 0.4 mm-pitch parts (0.2 mm pads) are routinely made.

## Impedance presets and calculator

Every stackup board (and the template) includes outer-layer (`L1` ref `L2`) controlled-impedance netclasses calculated by `tools/fabstack/impedance.py`, a zero-dependency 2D BEM field solver modeled on the same Polar Si9000 cross-sections, etch deltas, and conformal solder-mask thicknesses as [JLC's impedance calculator](https://jlcpcb.com/pcb-impedance-calculator) (config values in `fabs/jlcpcb/stackups.toml` `[impedance]`):

| Netclass | Target | Geometry | Typical use |
|---|---|---|---|
| `50R_SE` | 50 Ω single-ended | microstrip | RF, clocks, coax, fast digital |
| `50R_CPWG` | 50 Ω single-ended | CPWG (0.20 mm gap) | RF with adjacent GND pour (much narrower than microstrip on 2-layer boards) |
| `75R_SE` | 75 Ω single-ended | microstrip | video, analog coax |
| `85R_Diff` | 85 Ω differential | edge-coupled microstrip | e.g. PCIe |
| `85R_Diff_CPWG` | 85 Ω differential | edge-coupled CPWG (0.20 mm gap) | e.g. PCIe with adjacent GND pour |
| `90R_Diff` | 90 Ω differential | edge-coupled microstrip | e.g. USB 2.0 / 3.x |
| `90R_Diff_CPWG` | 90 Ω differential | edge-coupled CPWG (0.20 mm gap) | e.g. USB 2.0 / 3.x with adjacent GND pour |
| `100R_Diff` | 100 Ω differential | edge-coupled microstrip | e.g. Ethernet, HDMI, LVDS, MIPI, SATA |
| `100R_Diff_CPWG` | 100 Ω differential | edge-coupled CPWG (0.20 mm gap) | e.g. Ethernet, HDMI, LVDS, MIPI, SATA with adjacent GND pour |
| `120R_Diff` | 120 Ω differential | edge-coupled microstrip | e.g. RS-485, CAN bus, DMX |
| `120R_Diff_CPWG` | 120 Ω differential | edge-coupled CPWG (0.20 mm gap) | e.g. RS-485, CAN bus, DMX with adjacent GND pour |

- **Naming:** presets are named by impedance and geometry (not protocol) so the same netclass applies to any interface using that impedance.
- **Clearance:** non-coplanar presets set netclass clearance to roughly `3 × H` (capped at 1.0 mm, rounded up to 0.05 mm) so nearby pours do not pull the impedance. For `*_CPWG` presets, clearance **is** the coplanar gap `D1` to the surrounding GND pour.
- **Unmanufacturable presets are omitted:** if a target cannot be reached at or above the board's minimum track width (for example `75R_SE`, `120R_Diff`, or `120R_Diff_CPWG` on `JLC04161H-1080`), it is left out of that stackup's netclasses.
- **Nets are not auto-assigned:** assign controlled-impedance nets and differential pairs to the matching netclass in *Board Setup → Net Classes*.
- **Inner layers or custom targets:** run `python tools/fabstack impedance`:

```powershell
python tools/fabstack impedance JLC04161H-7628                                           # list presets for L1 ref L2
python tools/fabstack impedance JLC04161H-3313 --diff 90 --gap 0.15                      # differential microstrip
python tools/fabstack impedance JLC04161H-7628 --diff 90 --gap 0.15 --clearance 0.20     # differential CPWG
python tools/fabstack impedance JLC06161H-3313 --layer 3 --up 2 --down 4 --single 50 --diff 100 --gap 0.15
python tools/fabstack impedance JLC04161H-7628 --width 0.35 --gap 0.15                   # check Z of an existing trace
```

The solver agrees with JLC's live Si9000 calculator to within 0.75% impedance (~0.25% mean, typically 0.001–0.004 mm width difference on 4-layer stackups) — well inside JLC's ±10% controlled-impedance tolerance. Always verify critical boards on JLC's order form and select *Impedance control → specified stackup*.

## Schematic bus aliases

New projects from the template include these KiCad bus aliases under *Schematic Setup → Bus Alias Definitions* (use them on bus labels as `{I2C}`, `PORT1{USB}`, etc.):

| Alias | Members |
|---|---|
| `{CAN}` | `CAN_H CAN_L` |
| `{I2C}` | `SCL SDA` |
| `{I2S}` | `BCLK LRCLK DIN DOUT` |
| `{JTAG}` | `TCK TMS TDI TDO NRST` |
| `{RS485}` | `A B` |
| `{SPI}` | `SCK MOSI MISO CS` |
| `{SWD}` | `SWCLK SWDIO NRST` |
| `{UART}` | `TX RX` |
| `{UART_FC}` | `TX RX RTS CTS` |
| `{USB}` | `D+ D-` |

## What the rules do not cover

- **V-cut panels**: keep copper 0.4 mm from V-cut edges (KiCad can't tell a V-cut edge from a routed one).
- **Slot length** (at least twice the width) and **same-net spacing**: KiCad has no rule for them.
- **Via-in-pad and blind/buried vias**: see `capabilities.toml` and JLC's page.

## Checking the library's footprints

```powershell
python tools/fabstack footprints                    # every footprint against JLC's absolute limits (2-layer)
python tools/fabstack footprints --profile standard # ... and JLC's recommended values
python tools/fabstack footprints --only 'SOT-23*' --type silk annular
```

This places every footprint on a JLC board, gives each pad its own net, and runs KiCad's DRC. The exception is pads that the part's symbol wires together by stacking their pins, such as USB-C's A1/B12 or an exposed pad and its GND pin: those share a net, as they would on a real board. It reports silkscreen closer than 0.15 mm to pads, small annular rings, pads too close together, pads below JLC's minimum size, solder-mask bridges and drills out of range.

Overlapping pads whose pins the symbol does *not* stack show up as "shorting items": either the footprint is wrong, or the symbol needs those pins stacked. Silkscreen on pads is clipped in the Gerbers anyway (the templates turn on *Subtract soldermask from silkscreen*), but footprints should keep it clear.

## Keeping the data current

**Stackups** come from the data behind JLC's [impedance page](https://jlcpcb.com/impedance), through the API its order page uses. The public page shows only the 38 stackups for 1.6 mm, 4 and 6 layers, 1 oz / 0.5 oz, and the fetched data matches all of them. To refresh them:

```powershell
python tools/fabstack fetch            # asks JLC about each layer count, thickness and copper weight, one request a second (5-10 minutes); shows what changed
python tools/fabstack fetch --write    # writes fabs/jlcpcb/stackups-impedance.toml
```

Stackups whose layers are incomplete or don't add up to the board thickness are skipped and listed in the file's header, never guessed. `--raw DIR` keeps JLC's answers for checking, and `--from-raw DIR` re-reads them without asking JLC again.

**Capabilities** have no API, so they are maintained by hand: compare `capabilities.toml` with JLC's page and update the values and `verified_on`.

Then:

1. `python tools/fabstack boards --all` regenerates `fabs/jlcpcb/stackups/` (and removes the boards of stackups JLC no longer lists); `python tools/fabstack template` regenerates `templates/jlcpcb/`. The template's stackup is set in `fab.toml` (`[template] stackup`).
2. `python tools/fabstack check` builds boards full of deliberate violations and runs KiCad's DRC on them, so every rule is proven to fire (and the near-misses to pass).
3. `python -m unittest discover -s tools/tests` (fails if the template or the stackup boards are out of date).

## Adding another fab

Each fab is a folder under `fabs/` with the same files as `fabs/jlcpcb/`: `fab.toml` (names, part-number field, order-file formats), `capabilities.toml`, `stackups.toml` and, optionally, a fetched `stackups-*.toml` and `rotations.toml`. Every tool takes `--fab <folder>`; the fab's template is `templates/<template_prefix>/`, its stackup boards are in `fabs/<fab>/stackups/`, and its rules are named `<rule_prefix>: …`, so fabs don't collide. A fab whose stackups can be downloaded gets a `tools/fabstack/fetch_<fab>.py` like `fetch_jlcpcb.py`.
