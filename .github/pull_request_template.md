## What this changes

<!-- e.g. "Add TPS62133 buck converter (symbol, footprint, 3D model)" -->

## Checklist

See [docs/part_entry_standards.md](../docs/part_entry_standards.md) §9.

- [ ] Named per §2 (resistors/capacitors made with `python tools/fablib new-passive`)
- [ ] `JLCPCB Part #` entered and `python tools/fablib jlc-enrich --only <name> --write` run; I checked what it filled in
- [ ] Footprint and 3D model are in this library (no KiCad stock links; `vendor-stock` copies them in)
- [ ] Footprint origin is the part centroid, pin 1 per IPC-7351 (JLC's pick-and-place uses both)
- [ ] `python tools/fablib audit --only <name>` shows no errors
- [ ] Placed in a scratch schematic + PCB; footprint and 3D model look right
- [ ] Renamed something? Listed it below, because projects that use it need *Update from Library*

## Renames (if any)

<!-- old name -> new name -->

The **Library check** workflow attaches SVG previews of every symbol and footprint (`library-previews` artifact) so reviewers can see new parts without opening KiCad.
