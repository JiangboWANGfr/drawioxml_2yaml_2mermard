import xml.etree.ElementTree as ET
import re
from collections import defaultdict
from typing import Optional, Dict, List

# Supported JTAG signals
SIGS_PRIMARY = ["TDI", "TMS", "TCK", "TRST", "TDO"]
SIGS_WITH_EN = SIGS_PRIMARY + ["TDO_EN"]


def strip_html(s: Optional[str]) -> str:
    if not s:
        return ""
    return re.sub(r"<[^>]+>", "", s).strip()


def parse_drawio(xml_path: str) -> Dict:
    tree = ET.parse(xml_path)
    root = tree.getroot()

    # --- Index objects and cells ---
    objects_by_id: Dict[str, Dict] = {}
    cells_by_id: Dict[str, Dict] = {}
    children_by_parent: Dict[str, List[Dict]] = defaultdict(list)

    for obj in root.iter("object"):
        objects_by_id[obj.get("id")] = obj.attrib

    for cell in root.iter("mxCell"):
        cells_by_id[cell.get("id")] = cell.attrib
        par = cell.get("parent")
        if par:
            children_by_parent[par].append(cell.attrib)

    # --- Collect edges (with edgeLabel text if present) ---
    edges = []
    for cell_id, c in cells_by_id.items():
        if c.get("edge") == "1":
            lbl = None
            for ch in children_by_parent.get(cell_id, []):
                if ch.get("vertex") == "1":  # edgeLabel cells
                    v = strip_html(ch.get("value"))
                    if v:
                        lbl = v
                        break
            edges.append({
                "id": cell_id,
                "source": c.get("source"),
                "target": c.get("target"),
                "label": lbl,
            })

    # --- Helpers ---
    def get_vertex_name(node_id: str) -> str:
        obj = objects_by_id.get(node_id)
        if obj is not None:
            return strip_html(obj.get("label")) or node_id
        cell = cells_by_id.get(node_id)
        if cell is not None:
            v = strip_html(cell.get("value"))
            return v or node_id
        return node_id

    def is_triangle(node_id: str) -> bool:
        # either a triangle mxCell itself, or an <object> containing a triangle mxCell child
        c = cells_by_id.get(node_id)
        if c and "triangle" in (c.get("style") or ""):
            return True
        # check children of object
        for ch in children_by_parent.get(node_id, []):
            if "triangle" in (ch.get("style") or ""):
                return True
        return False

    def neighbor_edges(node_id: str):
        for e in edges:
            if e["source"] == node_id or e["target"] == node_id:
                yield e

    # --- Find all TAP objects ---
    taps = []  # list of dicts: {id, name, polarity}
    for obj_id, attrib in objects_by_id.items():
        if attrib.get("type", "").upper() == "TAP":
            taps.append({
                "id": obj_id,
                "name": attrib.get("label", "TAP1"),
                "polarity": attrib.get("tdo_en_polarity", "active_high"),
            })

    # Fallback: if none marked as TAP, try any object whose label looks like TAP*
    if not taps:
        for obj_id, attrib in objects_by_id.items():
            lbl = (attrib.get("label") or "").strip()
            if lbl.upper().startswith("TAP"):
                taps.append({"id": obj_id, "name": lbl, "polarity": attrib.get(
                    "tdo_en_polarity", "active_high")})

    # --- Build per-TAP outputs ---
    out_per_tap: Dict[str, Dict] = {}

    # Pre-index "GPIO"-like source objects for each signal by attribute VALUE (not key)
    # Because user要求：通过属性值固定(TDI/TMS/...)识别，名称(label)可变
    signal_sources: Dict[str, List[str]] = {s: [] for s in SIGS_PRIMARY}
    for obj_id, attrib in objects_by_id.items():
        lbl = attrib.get("label")
        if not lbl:
            continue
        for k, v in attrib.items():
            if v in SIGS_PRIMARY:
                # store node id; we'll resolve name later
                signal_sources[v].append(obj_id)
                break

    for tap in taps:
        tap_id = tap["id"]
        tap_name = tap["name"] or "TAP"
        polarity = tap["polarity"] or "active_high"

        # 1) Resolve interface triangles per signal via edge labels from/to this TAP
        iface_ids: Dict[str, Optional[str]] = {s: None for s in SIGS_WITH_EN}
        iface_names: Dict[str, str] = {}

        for e in neighbor_edges(tap_id):
            lbl = (e.get("label") or "").strip()
            if not lbl:
                continue
            lbl_up = lbl.upper()
            if lbl_up in (s.upper() for s in SIGS_WITH_EN):
                other = e["target"] if e["source"] == tap_id else e["source"]
                if other:
                    iface_ids[lbl_up] = other
                    iface_names[lbl_up] = get_vertex_name(other)

        # 1b) Heuristic fill for any missing (TCK/TMS/TDI/TRST) if edge label absent: pick triangle neighbor whose name contains keyword
        for sig in ["TCK", "TMS", "TDI", "TRST", "TDO", "TDO_EN"]:
            if not iface_ids.get(sig):
                # find triangle neighbors of TAP whose name suggests the signal
                for e in neighbor_edges(tap_id):
                    other = e["target"] if e["source"] == tap_id else e["source"]
                    if other and is_triangle(other):
                        name = get_vertex_name(other)
                        ln = name.lower()
                        if (sig == "TDO_EN" and "tdo_en" in ln) or (sig != "TDO_EN" and sig.lower() in ln):
                            iface_ids[sig] = other
                            iface_names[sig] = name
                            break

        # 2) Resolve TAP_PORTS per signal by walking from triangle to GPIO(object with attribute value == SIG)
        ports_names: Dict[str, str] = {s: "" for s in SIGS_PRIMARY}
        for sig in SIGS_PRIMARY:
            tri = iface_ids.get(sig)
            chosen_obj = None
            if tri:
                # prefer a directly connected object whose attrib value equals SIG
                for e in neighbor_edges(tri):
                    other = e["target"] if e["source"] == tri else e["source"]
                    if not other:
                        continue
                    attrib = objects_by_id.get(other)
                    if attrib:
                        for k, v in attrib.items():
                            if v == sig:
                                chosen_obj = other
                                break
                    if chosen_obj:
                        break
            # Fallback: if not found via connectivity, choose the first declared source for this signal
            if not chosen_obj and signal_sources[sig]:
                chosen_obj = signal_sources[sig][0]
            if chosen_obj:
                ports_names[sig] = get_vertex_name(chosen_obj)

        # 3) Compose per-TAP dicts
        out_per_tap[tap_name] = {
            "TAP_PORTS_ATTRIBUTE": {
                "MBIST_CHIP_IJTAG_TDI": ports_names["TDI"],
                "MBIST_CHIP_IJTAG_TMS": ports_names["TMS"],
                "MBIST_CHIP_IJTAG_TCK": ports_names["TCK"],
                "MBIST_CHIP_IJTAG_TRST": ports_names["TRST"],
                "MBIST_CHIP_IJTAG_TDO": ports_names["TDO"],
            },
            "TAP_PORTS": {
                "MBIST_CHIP_IJTAG_TDI": ports_names["TDI"],
                "MBIST_CHIP_IJTAG_TMS": ports_names["TMS"],
                "MBIST_CHIP_IJTAG_TCK": ports_names["TCK"],
                "MBIST_CHIP_IJTAG_TRST": ports_names["TRST"],
                "MBIST_CHIP_IJTAG_TDO": ports_names["TDO"],
            },
            "TAP_INTERFACE": {
                "MBIST_CHIP_IJTAG_TCK": iface_names.get("TCK", ""),
                "MBIST_CHIP_IJTAG_TMS": iface_names.get("TMS", ""),
                "MBIST_CHIP_IJTAG_TDI": iface_names.get("TDI", ""),
                "MBIST_CHIP_IJTAG_TRST": iface_names.get("TRST", ""),
                "MBIST_CHIP_IJTAG_TDO": iface_names.get("TDO", ""),
                "MBIST_CHIP_IJTAG_TDO_EN": iface_names.get("TDO_EN", ""),
                "MBIST_CHIP_IJTAG_TDO_EN_POLARITY": polarity,
            },
        }

    return {"MGC_IJTAG_INS_SPEC": out_per_tap}


def to_yaml(data: Dict) -> str:
    # Minimal YAML emitter for the target shape
    def emit(d, indent=0):
        sp = " " * indent
        lines = []
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(v, dict):
                    lines.append(f"{sp}{k}:")
                    lines.extend(emit(v, indent+2))
                else:
                    if isinstance(v, str) and v != "":
                        lines.append(f"{sp}{k}:  {v}")
                    else:
                        lines.append(f"{sp}{k}:")
        else:
            lines.append(f"{sp}{d}")
        return lines
    return "\n".join(emit(data)) + "\n"


if __name__ == "__main__":
    import sys
    import json
    if len(sys.argv) < 2:
        print(
            "Usage: python drawio_ijtag_parser_with_edge_labels.py <drawio.xml> [--json]")
        sys.exit(1)
    res = parse_drawio(sys.argv[1])
    if len(sys.argv) > 2 and sys.argv[2] == "--json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(to_yaml(res), end="")
