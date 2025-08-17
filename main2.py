import xml.etree.ElementTree as ET
import re
from collections import defaultdict
from typing import Optional, Dict, List
from html import unescape

# -------------------- Utilities --------------------


def strip_html(s: Optional[str]) -> str:
    if not s:
        return ""
    s = unescape(s)
    # Normalize NBSP and curly quotes
    s = s.replace("\xa0", " ").replace("“", '"').replace(
        "”", '"').replace("‘", "'").replace("’", "'")
    # Preserve some structure for titles
    s = re.sub(r"<\s*/p\s*>", "\n", s, flags=re.I)
    s = re.sub(r"<\s*br\s*/?\s*>", "\n", s, flags=re.I)
    s = re.sub(r"<\s*hr\b[^>]*>", "\n", s, flags=re.I)
    # Strip other tags
    txt = re.sub(r"<[^>]+>", "", s)
    # Normalize whitespace
    txt = re.sub(r"\r", "\n", txt)
    txt = re.sub(r"[\t ]+", " ", txt)
    txt = re.sub(r"\n+", "\n", txt)
    return txt.strip()


# Detect keys of the form KEY=
KEY_TOKEN = re.compile(r"([A-Za-z_][A-Za-z0-9_\.]{0,100})\s*=\s*")


def extract_kv_pairs_robust(text: str) -> Dict[str, str]:
    """
    Generic K=V extractor that respects quoted regions. No hard-coded keys.
    Examples it supports:
      - FOO = 1
      - BAR = "a b c FUSEBOXADDRESSBITS=10 ..."   # '=' inside quotes stays inside the value
    """
    out: Dict[str, str] = {}
    if not text:
        return out
    t = re.sub(r"\s*\n\s*", " ", text.strip())

    def is_outside_quotes(pos: int) -> bool:
        # Count preceding unescaped '"' to know if we're inside quotes
        cnt = 0
        i = 0
        while True:
            j = t.find('"', i, pos)
            if j == -1:
                break
            if j == 0 or t[j-1] != '\\':
                cnt += 1
            i = j + 1
        return (cnt % 2) == 0

    matches = [m for m in KEY_TOKEN.finditer(
        t) if is_outside_quotes(m.start())]
    for i, m in enumerate(matches):
        k = m.group(1).strip()
        v_start = m.end()
        v_end = matches[i + 1].start() if i + 1 < len(matches) else len(t)
        raw_v = t[v_start:v_end].strip().strip(" ,;\t")
        if len(raw_v) >= 2 and raw_v[0] == '"' and raw_v[-1] == '"':
            v = raw_v[1:-1]
        else:
            v = raw_v
        out[k] = v
    return out

# -------------------- Common graph indexing --------------------


def index_graph(root):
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

    # Collect edges (with edgeLabel text if present)
    edges = []
    for cell_id, c in cells_by_id.items():
        if c.get("edge") == "1":
            lbl = None
            for ch in children_by_parent.get(cell_id, []):
                if ch.get("vertex") == "1":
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

    def get_vertex_name(node_id: str) -> str:
        obj = objects_by_id.get(node_id)
        if obj is not None:
            return strip_html(obj.get("label")) or node_id
        cell = cells_by_id.get(node_id)
        if cell is not None:
            v = strip_html(cell.get("value"))
            return v or node_id
        return node_id

    def neighbor_edges(node_id: str):
        for e in edges:
            if e["source"] == node_id or e["target"] == node_id:
                yield e

    def is_triangle(node_id: str) -> bool:
        c = cells_by_id.get(node_id)
        if c and "triangle" in (c.get("style") or ""):
            return True
        for ch in children_by_parent.get(node_id, []):
            if "triangle" in (ch.get("style") or ""):
                return True
        return False

    return objects_by_id, cells_by_id, children_by_parent, edges, get_vertex_name, neighbor_edges, is_triangle


# -------------------- TAP (IJTAG) parsing --------------------
SIGS_PRIMARY = ["TDI", "TMS", "TCK", "TRST", "TDO"]
SIGS_WITH_EN = SIGS_PRIMARY + ["TDO_EN"]


def parse_all_taps(root) -> Dict[str, Dict]:
    (objects_by_id, cells_by_id, children_by_parent, edges,
     get_vertex_name, neighbor_edges, is_triangle) = index_graph(root)

    taps = []
    for obj_id, attrib in objects_by_id.items():
        if attrib.get("type", "").upper() == "TAP":
            taps.append({
                "id": obj_id,
                "name": attrib.get("label", "TAP1"),
                "polarity": attrib.get("tdo_en_polarity", "active_high"),
            })
    if not taps:
        for obj_id, attrib in objects_by_id.items():
            lbl = (attrib.get("label") or "").strip()
            if lbl.upper().startswith("TAP"):
                taps.append({"id": obj_id, "name": lbl, "polarity": attrib.get(
                    "tdo_en_polarity", "active_high")})

    signal_sources: Dict[str, List[str]] = {s: [] for s in SIGS_PRIMARY}
    for obj_id, attrib in objects_by_id.items():
        lbl = attrib.get("label")
        if not lbl:
            continue
        for k, v in attrib.items():
            if v in SIGS_PRIMARY:
                signal_sources[v].append(obj_id)
                break

    out: Dict[str, Dict] = {}

    for tap in taps:
        tap_id = tap["id"]
        tap_name = tap["name"] or "TAP"
        polarity = tap["polarity"] or "active_high"

        iface_ids: Dict[str, Optional[str]] = {s: None for s in SIGS_WITH_EN}
        iface_names: Dict[str, str] = {}
        for e in neighbor_edges(tap_id):
            lbl = (e.get("label") or "").strip()
            if not lbl:
                continue
            u = lbl.upper()
            if u in (s.upper() for s in SIGS_WITH_EN):
                other = e["target"] if e["source"] == tap_id else e["source"]
                if other:
                    iface_ids[u] = other
                    iface_names[u] = get_vertex_name(other)

        for sig in ["TCK", "TMS", "TDI", "TRST", "TDO", "TDO_EN"]:
            if not iface_ids.get(sig):
                for e in neighbor_edges(tap_id):
                    other = e["target"] if e["source"] == tap_id else e["source"]
                    if other and is_triangle(other):
                        name = get_vertex_name(other)
                        ln = name.lower()
                        if (sig == "TDO_EN" and "tdo_en" in ln) or (sig != "TDO_EN" and sig.lower() in ln):
                            iface_ids[sig] = other
                            iface_names[sig] = name
                            break

        ports_names: Dict[str, str] = {s: "" for s in SIGS_PRIMARY}
        for sig in SIGS_PRIMARY:
            tri = iface_ids.get(sig)
            chosen_obj = None
            if tri:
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
            if not chosen_obj and signal_sources[sig]:
                chosen_obj = signal_sources[sig][0]
            if chosen_obj:
                ports_names[sig] = get_vertex_name(chosen_obj)

        out[tap_name] = {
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

    return out


# -------------------- BISR parsing --------------------
BISR_EDGE_MAP = {
    "MBIST_REPAIR_CLK": "repair_clock",
    "MBIST_REPAIR_TRIGER_SOURCE": "repair_trigger",
    "MBIST_REPAIR_BISR_DONE": "bisr_done",
    "MBIST_REPAIR_BISR_PASS": "bisr_go",
}


def get_section_name_from_html(raw_html: str) -> Optional[str]:
    if not raw_html:
        return None
    idx = re.search(r"<\s*hr\b", raw_html, flags=re.I)
    head = raw_html[: idx.start()] if idx else raw_html[:200]
    m = re.search(r"<(?:b|u)\b[^>]*>([^<]{1,64})</(?:b|u)>", head, flags=re.I)
    if m:
        return strip_html(m.group(1)).strip().upper()
    txt = strip_html(head)
    if txt:
        token = txt.split("\n", 1)[0].strip()
        if token:
            return token.upper()
    return None


def parse_all_bisr(root) -> Dict[str, Dict]:
    (objects_by_id, cells_by_id, children_by_parent, edges,
     get_vertex_name, neighbor_edges, is_triangle) = index_graph(root)

    bisrs = []
    for obj_id, attrib in objects_by_id.items():
        if attrib.get("type", "").upper() == "BISR_CONTROLLER":
            name = strip_html(attrib.get("label")) if attrib.get(
                "label") else None
            for ch in children_by_parent.get(obj_id, []):
                val = strip_html(ch.get("value"))
                if val and re.match(r"^[A-Za-z0-9_]+$", val) and "BISR" in val.upper():
                    name = val
                    break
            bisrs.append({"id": obj_id, "name": name or "BISR_CONTROLLER"})

    out: Dict[str, Dict] = {}

    for bisr in bisrs:
        bid = bisr["id"]
        bname = bisr["name"]

        # Signals via edge labels
        sigs: Dict[str, str] = {}
        for want_key, edge_label in BISR_EDGE_MAP.items():
            found = None
            for e in neighbor_edges(bid):
                if (e.get("label") or "").strip() == edge_label:
                    other = e["target"] if e["source"] == bid else e["source"]
                    if other:
                        found = get_vertex_name(other)
                        break
            sigs[want_key] = found or ""

        # Dynamic sections (no hard-coded keys)
        sections: Dict[str, Dict[str, str]] = {}
        for ch in children_by_parent.get(bid, []):
            raw = ch.get("value")
            if not raw:
                continue
            sec_name = (get_section_name_from_html(raw) or "SECTION").upper()
            text = strip_html(raw)
            kvs = extract_kv_pairs_robust(text)
            if not kvs:
                continue
            if sec_name not in sections:
                sections[sec_name] = {}
            sections[sec_name].update(kvs)

        # POWER_DOMAIN_LIST from edges -> attach to the section that holds priority order if present
        labels_to_vertex: Dict[str, str] = {}
        for e in neighbor_edges(bid):
            lbl = (e.get("label") or "").strip()
            if not lbl:
                continue
            other = e["target"] if e["source"] == bid else e["source"]
            if other:
                labels_to_vertex[lbl] = get_vertex_name(other)

        pd_sec_key = None
        for k in sections.keys():
            if "POWER_DOMAIN_PRIORITY_ORDER" in (" ".join(sections[k].keys())).upper() or "BISR_CONTROLLER_POWER_DOMAIN_OPTIONS" in k:
                pd_sec_key = k
                break
        if pd_sec_key:
            kvs = sections[pd_sec_key]
            pd_priority = (
                kvs.get("POWER_DOMAIN_PRIORITY_ORDER", "").strip().strip('"'))
            names_from_text = [n.strip()
                               for n in re.split(r",", pd_priority) if n.strip()]
            pd_list: Dict[str, Dict] = {}
            seen = set()
            for nm in names_from_text:
                if nm in labels_to_vertex:
                    pd_list[nm] = {
                        "enable_from_pmu_connection": labels_to_vertex[nm]}
                    seen.add(nm)
            for lbl, vname in labels_to_vertex.items():
                if lbl in seen:
                    continue
                if re.search(r"pdg_en\b", lbl) or re.search(r"pd_.*_en\b", lbl):
                    pd_list[lbl] = {"enable_from_pmu_connection": vname}
            if pd_list:
                kvs["POWER_DOMAIN_LIST"] = pd_list

        out[bname] = {**sigs, **sections}

    return out

# -------------------- Top-level glue --------------------


def parse_drawio(xml_path: str) -> Dict:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    mgc: Dict[str, Dict] = {}

    taps = parse_all_taps(root)
    if taps:
        mgc["MGC_IJTAG_INS_SPEC"] = taps

    bisr = parse_all_bisr(root)
    if bisr:
        mgc["MGC_REPAIR_INS_SPEC"] = bisr

    return mgc


def yaml_quote(v: str) -> str:
    # Quote when it contains quotes, commas, colons, or leading/trailing spaces
    if v is None:
        return ""
    if ('"' in v) or (',' in v) or (':' in v) or (v != v.strip()):
        return '"' + v.replace('"', '\\"') + '"'
    return v


def to_yaml(data: Dict) -> str:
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
                        lines.append(f"{sp}{k}:  {yaml_quote(v)}")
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
            "Usage: python drawio_tap_and_bisr_parser_v4_generic.py <drawio.xml> [--json]")
        sys.exit(1)
    res = parse_drawio(sys.argv[1])
    if len(sys.argv) > 2 and sys.argv[2] == "--json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(to_yaml(res), end="")
