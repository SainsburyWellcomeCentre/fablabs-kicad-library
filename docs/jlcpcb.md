# JLCPCB stackups and design rules

We order every board from JLCPCB, so every board should use one of JLC's stackups and JLC's manufacturing limits as its design rules. This folder structure makes that a one-step job:

| Path | What it is |
|---|---|
| [`jlcpcb/capabilities.toml`](../jlcpcb/capabilities.toml) | JLC's manufacturing limits (track/space, vias, annular rings, hole spacing, silkscreen, solder mask), copied from [jlcpcb.com/capabilities](https://jlcpcb.com/capabilities/pcb-capabilities) with the date they were checked |
| [`jlcpcb/stackups.toml`](../jlcpcb/stackups.toml) | JLC's 4- and 6-layer stackups (layer thicknesses, prepreg types, dielectric constants) from [jlcpcb.com/impedance](https://jlcpcb.com/impedance), plus simple 2-layer boards |
| [`templates/`](../templates) | Ready-made KiCad 10 project templates, one per stackup |
| `tools/jlcstack` | Lists stackups, generates templates, and applies a stackup + rules to an existing project |

Each template sets:

- **Board stackup**: layer count, copper and dielectric thicknesses, materials and dielectric constants, so the board thickness, impedance calculations and 3D view are right.
- **Design rules** (Board Setup → Constraints): minimum track/space, via size and drill, annular ring, hole-to-hole, copper-to-edge, silkscreen text and solder-mask settings.
- **Custom rules** (`.kicad_dru`): the JLC limits KiCad has no setting for, such as through-hole annular ring, pad hole to pad hole, PTH hole to copper, NPTH size, and the via sizes that avoid JLC's small-hole surcharge.
- **Track and via presets** and two netclasses: `Default` (0.2 mm track / 0.6 mm via) and `Power` (0.5 mm / 0.8 mm), assigned to `GND`, `+…`, `VBUS`, `VIN…`, `VCC…`, `VDD…` nets.
- The stackup ID in the title block and in the `${JLC_STACKUP}` text variable.

## Starting a new board

One-time setup: in KiCad, go to **Preferences → Configure Paths** and set `KICAD_USER_TEMPLATE_DIR` to the `templates` folder of your clone (for example `C:\git\SainsburyWellcomeCentre\fablabs-kicad-library\templates`).

Then use **File → New Project from Template…**, open the *User Templates* tab and pick the stackup:

| Template | Use it for |
|---|---|
| `JLC-2L-1.6mm` | Most 2-layer boards |
| `JLC-2L-1.0mm` | Thin 2-layer boards |
| `JLC04161H-7628` | 4-layer, JLC's default stackup (thick prepreg; cheapest) |
| `JLC04161H-3313` | 4-layer with thinner prepreg: narrower 50 Ω / 90 Ω traces (USB, Ethernet) |
| `JLC04161H-1080` | 4-layer with the thinnest prepreg: the narrowest impedance traces |
| `JLC06161H-3313` | 6-layer, close to JLC's default 6-layer stackup |
| `JLC06161H-1080` | 6-layer with thin outer prepreg |

To see what any stackup sets, run `python tools/jlcstack show JLC04161H-7628`, and use `python tools/jlcstack list` for every stackup we have data for.

## Moving an existing board onto a JLC stackup

**Same number of copper layers:** close the project in KiCad, then run

```powershell
python tools/jlcstack apply C:\path\to\myboard.kicad_pro JLC04161H-7628           # dry run: shows what changes
python tools/jlcstack apply C:\path\to\myboard.kicad_pro JLC04161H-7628 --write   # do it
```

It backs the three files up to `myboard-backups\jlcstack-<time>\`, then:
- replaces the board stackup and thickness;
- sets the DRC limits;
- adds the JLC track and via sizes to your presets (your own presets stay);
- adds the `Default`/`Power` netclasses only if they are missing;
- rewrites the `JLC…` rules in `myboard.kicad_dru`, keeping any rules of your own.

Run DRC afterwards.

**Different number of layers, or if you prefer the GUI:** in the PCB editor use **File → Board Setup → Import Settings…**, choose `templates/<ID>/<ID>.kicad_pcb`, and tick the layers/stackup, constraints, track & via sizes and netclasses. Then copy `templates/<ID>/<ID>.kicad_dru` next to your board as `myboard.kicad_dru` (or paste its rules into Board Setup → Custom Rules).

## Ordering

- For 4- and 6-layer boards, choose the **same stackup ID** on JLC's order form (impedance control / specified stackup). Otherwise JLC uses its default, which matches only `JLC04161H-7628`.
- Choose the same thickness, copper weights and surface finish as the template. The templates assume ENIG; set the finish with `--finish`.

## Rule profiles

`standard` (the default) uses JLC's recommended values and avoids their small-via surcharge. Use it unless a design really needs smaller features. `minimum` uses JLC's absolute limits, which cost more and give lower yield:

```powershell
python tools/jlcstack template JLC04161H-1080 --profile minimum     # writes templates/JLC04161H-1080-minimum-1oz/
python tools/jlcstack apply myboard.kicad_pro JLC04161H-1080 --profile minimum --write
```

`--outer-oz 2` switches to JLC's 2 oz copper limits (wider tracks/spacing, larger annular rings). JLC's published stackup thicknesses are for 1 oz outer / 0.5 oz inner copper.

## What the rules do not cover

- **Impedance-controlled track widths.** Use [JLC's impedance calculator](https://jlcpcb.com/pcb-impedance-calculator) with the same stackup ID and put the width/gap into a netclass (for example `USB_90R`). The stackup's dielectric constants are already in the board, so KiCad's own calculator gives similar numbers.
- **V-cut panels**: keep copper 0.4 mm from V-cut edges (KiCad can't tell a V-cut edge from a routed one).
- **Castellated holes, plated slots, via-in-pad and blind/buried vias**: see `jlcpcb/capabilities.toml` and JLC's page.
- **Assembly (BOM / pick-and-place):** keep using the [kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools) plugin. Our symbols carry the LCSC number in `JLCPCB Part #`.

## Checking the library's footprints

```powershell
python tools/jlcstack footprints                    # every footprint against JLC's absolute limits (2-layer)
python tools/jlcstack footprints --profile standard # ... and JLC's recommended values
python tools/jlcstack footprints --only 'SOT-23*' --type silk annular
```

This places every footprint on a JLC board, gives each pad its own net, and runs KiCad's DRC. The exception is pads that the part's symbol wires together by stacking their pins, such as USB-C's A1/B12 or an exposed pad and its GND pin: those share a net, as they would on a real board. It reports:
- silkscreen closer than 0.15 mm to pads;
- through-hole annular rings below JLC's limit;
- pads closer than 0.15 mm;
- solder-mask bridges and drills out of range.

Overlapping pads whose pins the symbol does *not* stack show up as "shorting items": either the footprint is wrong, or the symbol needs those pins stacked. Silkscreen on pads is clipped in the Gerbers anyway (the templates turn on *Subtract soldermask from silkscreen*), but footprints should keep it clear.

## Keeping the data current

JLC changes its capabilities from time to time and has no API, so the numbers are maintained by hand:

1. Compare `jlcpcb/capabilities.toml` / `stackups.toml` with JLC's pages and update the values and `verified_on`.
2. `python tools/jlcstack template --all` regenerates `templates/` (KiCad re-saves the files if kicad-cli is installed).
3. `python tools/jlcstack check` builds a board full of deliberate violations and runs KiCad's DRC on it, so every rule is proven to fire (and the near-misses to pass).
4. `python -m unittest discover -s tools/tests` (fails if the templates are out of date).
