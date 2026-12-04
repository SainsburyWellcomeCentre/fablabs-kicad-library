"""The KiCad jobset that makes a fab's order files with one click.

Project manager -> the jobset (e.g. jlcpcb-order.kicad_jobset) -> Generate. It runs, in order:

1. DRC, with zones refilled (the report is read by step 4);
2. Gerbers, with the fab's settings;
3. drill files;
4. `python tools/fabstack order`, which turns the board into the fab's BOM and placement files,
   applies the rotation corrections, zips the Gerbers and drill files, and checks the order
   (DRC errors, missing part numbers, board size and finish). It fails on DRC errors, and then
   KiCad writes no files at all.

The jobset doesn't depend on the stackup: it names every copper layer KiCad has, and KiCad plots only
the ones the board uses. So it stays right when Import Settings changes the layer count.

The files land in <project>/<fab>-order/. The same jobset runs headless with
`kicad-cli jobset run -f <project>/<fab>-order.kicad_jobset <project>.kicad_pro`
(FABLABS_KICAD_LIBRARY must be set, and `python` must be on PATH).
"""

from __future__ import annotations

import json
import uuid

from .data import Data

RPT_SEVERITY_WARNING = 0x10          # KiCad 10 include/widgets/report_severity.h
RPT_SEVERITY_ERROR = 0x20
PATH_VAR = "FABLABS_KICAD_LIBRARY"
MAX_COPPER_LAYERS = 32                # KiCad's limit


def file_name(d: Data) -> str:
    return f"{d.cfg.get('template_prefix', d.fab)}-order.kicad_jobset"


def output_folder(d: Data) -> str:
    return f"{d.cfg.get('template_prefix', d.fab)}-order"


def copper_layer_names(n: int = MAX_COPPER_LAYERS) -> list[str]:
    return ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]


def jobset(d: Data) -> dict:
    g, dr = d.cfg["gerbers"], d.cfg["drill"]

    def uid(name: str) -> str:            # stable ids: regenerating a template changes nothing
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"fabstack:{d.fab}:{name}"))

    def job(name: str, typ: str, description: str, settings: dict) -> dict:
        return {"id": uid(name), "type": typ, "description": description,
                "settings": {"description": description, **settings}}

    jobs = [
        job("drc", "pcb_drc", f"DRC ({d.name} rules)", {
            "output_filename": "drc.json", "format": "json", "units": "mm",
            "severity": RPT_SEVERITY_ERROR | RPT_SEVERITY_WARNING, "fail_on_error": False,
            "parity": True, "refill_zones": True, "save_board": False, "report_all_track_errors": False,
        }),
        job("gerbers", "pcb_export_gerbers", f"Gerbers ({d.name})", {
            "output_filename": "gerbers",
            # every copper layer: KiCad skips the ones the board doesn't have
            "layers": copper_layer_names() + ["F.Paste", "B.Paste", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask",
                                                    "Edge.Cuts"],
            "layers_to_include_on_all_layers": [],
            "use_protel_file_extension": g["protel_extensions"],
            "subtract_solder_mask_from_silk": g["subtract_mask_from_silk"],
            "plot_ref_des": g["plot_reference_designators"],
            "plot_footprint_values": g["plot_footprint_values"],
            "check_zones": g["check_zones"],
            "create_gerber_job_file": False,
            "include_netlist_attributes": True,
            "use_x2_format": True,
            "disable_aperture_macros": False,
            "precision": 6,
            "plot_drawing_sheet": False,
            "use_drill_origin": False,
            "drill_shape": "none",
            "mirror": False, "negative": False, "black_and_white": False,
        }),
        job("drill", "pcb_export_drill", f"Drill files ({d.name})", {
            "output_dir": "gerbers",
            "format": "excellon",
            "drill_origin": dr["origin"],
            "units": dr["units"],
            "zero_format": dr["zeros"],
            "excellon.combine_pth_npth": dr["merge_pth_npth"],
            "excellon.oval_drill_route": dr["oval_holes"] == "route",
            "excellon.mirror_y": False,
            "excellon.minimal_header": False,
            "generate_map": bool(dr.get("map")),
            "map_format": dr.get("map") or "gerberx2",
            "gerber_precision": 6,
        }),
        job("order", "special_execute", f"{d.name} BOM, placement, zip and checks", {
            "command": f'python "${{{PATH_VAR}}}/tools/fabstack" order --fab {d.fab} --project "${{KIPRJMOD}}"',
            "ignore_exit_code": False,
            "record_output": True,
            "output_filename": "order-check.txt",
        }),
    ]
    outputs = [{
        "id": uid("output"), "type": "folder", "only": [], "description": f"{d.name} order files",
        # relative: KiCad resolves it against the project (10.0.1's kicad-cli doesn't expand ${KIPRJMOD} here)
        "settings": {"output_path": output_folder(d)},
    }]
    return {"meta": {"version": 1}, "jobs": jobs, "outputs": outputs}


def jobset_text(d: Data) -> str:
    return json.dumps(jobset(d), indent=2) + "\n"
