import xml.etree.ElementTree as ET
import re
import html
from collections import defaultdict, deque
from typing import Optional, Dict, List, Tuple, Any

# -----------------------------
# Utils
# -----------------------------


def strip_html(s: Optional[str]) -> str:
    if not s:
        return ""
    # unescape entities first so &quot; becomes quotes
    txt = html.unescape(s)
    # remove tags
    txt = re.sub(r"<[^>]+>", "\n", txt)
    # collapse nbsp/non‑breaking spaces
    txt = txt.replace("\xa0", " ").replace("&nbsp;", " ")
    # squeeze whitespace
    txt = re.sub(r"\r\n|\r|\n", "\n", txt)
    txt = re.sub(r"\n+", "\n", txt)
    return txt.strip()


def to_int_if_possible(v: str) -> Any:
    vv = v.strip()
    # try [msb:lsb] width
    m = re.match(r"^(\d+)\s*:\s*(\d+)$", vv)
    if m:
        msb, lsb = int(m.group(1)), int(m.group(2))
        return abs(msb - lsb) + 1
    # plain int
    m = re.match(r"^[+-]?\d+$", vv)
    if m:
        try:
            return int(vv)
        except Exception:
            pass
    return vv


def _trim_unmatched_quotes(v: str) -> str:
    v = v.strip()
    # remove a single leading or trailing solitary quote
    if len(v) >= 1 and v[0] in ('"', "'") and (len(v) == 1 or v.count(v[0]) % 2 == 1):
        v = v[1:]
    if len(v) >= 1 and v[-1] in ('"', "'") and (len(v) == 1 or v.count(v[-1]) % 2 == 1):
        v = v[:-1]
    return v.strip()


def parse_kv_lines(lines: List[str]) -> Dict[str, Any]:
    """Parse lines like 'key = value' or 'key: value'.
    Keep quoted chunks intact, strip surrounding quotes, convert ints when safe.
    Ignore empty lines. Robust against stray unmatched quotes and trailing semicolons."""
    out: Dict[str, Any] = {}
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9_]+)\s*(?:=|:)\s*(.*?)\s*$", line)
        if not m:
            continue
        k, v = m.group(1), m.group(2)
        v = re.sub(r";\s*$", "", v)  # drop trailing semicolons
        # remove one outer pair of quotes if present
        if (len(v) >= 2) and ((v[0] == v[-1]) and v[0] in ('"', "'")):
            v = v[1:-1]
        else:
            v = _trim_unmatched_quotes(v)
        out[k] = to_int_if_possible(v)
    return out


def split_panel(text: str) -> Tuple[str, List[str]]:
    """Return (title, kv_lines). Title is the first non-empty line after stripping HTML."""
    t = strip_html(text)
    parts = [ln.strip() for ln in t.splitlines()]
    parts = [p for p in parts if p]
    if not parts:
        return "", []
    return parts[0], parts[1:]


# -----------------------------
# Graph build
# -----------------------------

def parse_graph(xml_path: str):
    tree = ET.parse(xml_path)
    root = tree.getroot()

    objects_by_id: Dict[str, Dict[str, str]] = {}
    cells_by_id: Dict[str, Dict[str, str]] = {}
    children_by_parent: Dict[str, List[Dict[str, str]]] = defaultdict(list)

    for obj in root.iter("object"):
        objects_by_id[obj.get("id")] = obj.attrib

    for cell in root.iter("mxCell"):
        cells_by_id[cell.get("id")] = cell.attrib
        par = cell.get("parent")
        if par:
            children_by_parent[par].append(cell.attrib)

    # collect edges with edgeLabel text (child vertex=1)
    edges: List[Dict[str, Optional[str]]] = []
    for cid, c in cells_by_id.items():
        if c.get("edge") == "1":
            lbl = None
            for ch in children_by_parent.get(cid, []):
                if ch.get("vertex") == "1":
                    v = strip_html(ch.get("value"))
                    if v:
                        lbl = v
                        break
            edges.append({
                "id": cid,
                "source": c.get("source"),
                "target": c.get("target"),
                "label": lbl,
            })

    def get_node_attr(node_id: str) -> Dict[str, str]:
        return objects_by_id.get(node_id) or cells_by_id.get(node_id) or {}

    def get_type(node_id: str) -> str:
        return (get_node_attr(node_id).get("type") or "").strip()

    def get_label(node_id: str) -> str:
        obj = objects_by_id.get(node_id)
        if obj is not None:
            return strip_html(obj.get("label"))
        cell = cells_by_id.get(node_id)
        if cell is not None:
            return strip_html(cell.get("value"))
        return node_id

    def get_pretty_label(node_id: str) -> str:
        """Prefer the inner anchor title like 'ScanHost(type1)' or 'OutputPipeline(id)'"""
        # anchor under object
        for ch in children_by_parent.get(node_id, []):
            st = ch.get("style") or ""
            if "shape=mxgraph.er.anchor" in st:
                val = ch.get("value")
                if val:
                    t = strip_html(val)
                    if t:
                        return t
        # fallback to any child with a short value that isn't a parameter panel
        for ch in children_by_parent.get(node_id, []):
            val = strip_html(ch.get("value"))
            if not val:
                continue
            if any(val.lower().startswith(x) for x in [
                "controller", "connection", "compactor", "shiftpoweroptions",
                "edt_channels_in", "edt_channels_out", "chaingroup"
            ]):
                continue
            if len(val) < 200:
                return val
        # fallback to object label
        v = get_label(node_id)
        return v or node_id

    # adjacency
    neigh: Dict[str, List[str]] = defaultdict(list)
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if not s or not t:
            continue
        neigh[s].append(t)
        neigh[t].append(s)

    return {
        "objects_by_id": objects_by_id,
        "cells_by_id": cells_by_id,
        "children_by_parent": children_by_parent,
        "edges": edges,
        "neigh": neigh,
        "get_type": get_type,
        "get_label": get_label,
        "get_pretty_label": get_pretty_label,
        "get_node_attr": get_node_attr,
    }


# -----------------------------
# TAP (kept from earlier version)
# -----------------------------
SIGS_PRIMARY = ["TDI", "TMS", "TCK", "TRST", "TDO"]
SIGS_WITH_EN = SIGS_PRIMARY + ["TDO_EN"]


def parse_taps(ctx) -> Dict[str, Dict]:
    objects_by_id = ctx["objects_by_id"]
    cells_by_id = ctx["cells_by_id"]
    children_by_parent = ctx["children_by_parent"]
    edges = ctx["edges"]
    get_pretty_label = ctx["get_pretty_label"]

    def is_triangle(node_id: str) -> bool:
        c = cells_by_id.get(node_id)
        if c and "triangle" in (c.get("style") or ""):
            return True
        for ch in children_by_parent.get(node_id, []):
            if "triangle" in (ch.get("style") or ""):
                return True
        return False

    def neighbor_edges(node_id: str):
        for e in edges:
            if e["source"] == node_id or e["target"] == node_id:
                yield e

    # find TAP objects
    taps = []
    for oid, at in objects_by_id.items():
        if (at.get("type") or "").upper() == "TAP":
            taps.append({"id": oid, "name": at.get("label", "TAP1"), "polarity": at.get("tdo_en_polarity", "active_high")})
    if not taps:
        for oid, at in objects_by_id.items():
            lbl = (at.get("label") or "").strip()
            if lbl.upper().startswith("TAP"):
                taps.append({"id": oid, "name": lbl, "polarity": at.get("tdo_en_polarity", "active_high")})

    # pre-index signal source nodes by attribute value == SIG
    signal_sources: Dict[str, List[str]] = {s: [] for s in SIGS_PRIMARY}
    for oid, at in objects_by_id.items():
        lbl = at.get("label")
        if not lbl:
            continue
        for k, v in at.items():
            if v in SIGS_PRIMARY:
                signal_sources[v].append(oid)
                break

    out_per_tap: Dict[str, Dict] = {}

    for tap in taps:
        tap_id, tap_name, polarity = tap["id"], tap["name"] or "TAP", tap["polarity"] or "active_high"
        iface_ids: Dict[str, Optional[str]] = {s: None for s in SIGS_WITH_EN}
        iface_names: Dict[str, str] = {}

        # match by edge labels first
        for e in neighbor_edges(tap_id):
            lbl = (e.get("label") or "").strip()
            if not lbl:
                continue
            key = lbl.upper()
            if key in (s.upper() for s in SIGS_WITH_EN):
                other = e["target"] if e["source"] == tap_id else e["source"]
                if other:
                    iface_ids[key] = other
                    iface_names[key] = get_pretty_label(other)
        # heuristic fill
        for sig in ["TCK", "TMS", "TDI", "TRST", "TDO", "TDO_EN"]:
            if not iface_ids.get(sig):
                for e in neighbor_edges(tap_id):
                    other = e["target"] if e["source"] == tap_id else e["source"]
                    if other and is_triangle(other):
                        name = get_pretty_label(other).lower()
                        if (sig == "TDO_EN" and "tdo_en" in name) or (sig != "TDO_EN" and sig.lower() in name):
                            iface_ids[sig] = other
                            iface_names[sig] = get_pretty_label(other)
                            break

        # resolve TAP_PORTS
        ports_names: Dict[str, str] = {s: "" for s in SIGS_PRIMARY}
        for sig in SIGS_PRIMARY:
            tri = iface_ids.get(sig)
            chosen = None
            if tri:
                for e in neighbor_edges(tri):
                    other = e["target"] if e["source"] == tri else e["source"]
                    if not other:
                        continue
                    at = objects_by_id.get(other)
                    if at:
                        for k, v in at.items():
                            if v == sig:
                                chosen = other
                                break
                    if chosen:
                        break
            if not chosen and signal_sources[sig]:
                chosen = signal_sources[sig][0]
            if chosen:
                ports_names[sig] = get_pretty_label(chosen)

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
    return out_per_tap


# -----------------------------
# EDT / ScanHost (INSTRUMENTS)
# -----------------------------

def parse_edt_and_scanhost(ctx) -> Dict[str, Dict]:
    objects_by_id = ctx["objects_by_id"]
    children_by_parent = ctx["children_by_parent"]
    get_pretty_label = ctx["get_pretty_label"]

    res = {"EDT": {}, "SCAN_HOST": {}}

    # ---- EDT blocks ----
    for oid, at in objects_by_id.items():
        if (at.get("type") or "").lower() == "edt":
            name_raw = at.get("label") or "EDT"
            key = name_raw.lower()
            edt_entry: Dict[str, Any] = {}
            compactor, shift_power, connection = {}, {}, {}
            edt_chan_in, edt_chan_out = {}, {}

            for ch in children_by_parent.get(oid, []):
                if "value" not in ch:
                    continue
                title, kv_lines = split_panel(ch.get("value"))
                tnorm = title.strip()
                kv = parse_kv_lines(kv_lines)
                if tnorm.lower().startswith("controller"):
                    for k, v in kv.items():
                        edt_entry[k] = v
                elif tnorm.lower().startswith("compactor"):
                    compactor.update(kv)
                elif tnorm.lower().startswith("shiftpoweroptions"):
                    shift_power.update(kv)
                elif tnorm.lower().startswith("connection"):
                    connection.update(kv)
                elif tnorm.lower().startswith("edt_channels_in"):
                    edt_chan_in.update(kv)
                elif tnorm.lower().startswith("edt_channels_out"):
                    edt_chan_out.update(kv)

            if compactor:
                edt_entry["compactor"] = compactor
            if shift_power:
                edt_entry["shift_power_options"] = shift_power
            if connection:
                edt_entry["connection"] = connection
            if edt_chan_in:
                edt_entry["edt_channels_in"] = edt_chan_in
            if edt_chan_out:
                edt_entry["edt_channels_out"] = edt_chan_out

            res["EDT"][key] = edt_entry

    # ---- ScanHost blocks ----
    for oid, at in objects_by_id.items():
        if (at.get("type") or "").lower() in ("sh", "scanhost"):
            host_name = None
            controller = {}
            chain_groups_counts: Dict[str, Dict[str, Any]] = {}
            connection_groups: Dict[str, Dict[str, Any]] = {}

            # prefer pretty title (e.g., ScanHost(type1))
            host_name = get_pretty_label(oid) or at.get("label") or "ScanHost"

            for ch in children_by_parent.get(oid, []):
                if "value" not in ch:
                    continue
                title, kv_lines = split_panel(ch.get("value"))
                if not title:
                    continue
                tnorm = title.strip()
                kv = parse_kv_lines(kv_lines)

                # Controller
                if tnorm.lower().startswith("controller"):
                    controller.update(kv)
                    continue

                # Aggregated ChainGroup(G1,G2,...) with counts
                magg = re.match(r"^ChainGroup\(([^)]*)\)$", tnorm, flags=re.I)
                if magg and kv:
                    groups = [g.strip() for g in magg.group(1).split(',') if g.strip()]
                    for g in groups:
                        chain_groups_counts[g] = dict(kv)  # copy
                    continue

                # Detailed panel: ChainGroup (G1,G2,...) with instance / channels mapping
                mdet = re.match(r"^ChainGroup\s*\(([^)]*)\)$", tnorm, flags=re.I)
                if mdet and kv:
                    groups = [g.strip() for g in mdet.group(1).split(',') if g.strip()]
                    # instance keys may be instance1, instance2 ... or single 'instance'
                    inst_map: Dict[str, str] = {}
                    if len(groups) == 1 and "instance" in kv:
                        inst_map[groups[0]] = str(kv.get("instance"))
                    else:
                        for idx, g in enumerate(groups, start=1):
                            iv = kv.get(f"instance{idx}")
                            if iv is not None:
                                inst_map[g] = str(iv)
                    # channels (apply same to all listed groups if present)
                    ch_in = kv.get("to_scan_in") or kv.get("edt_channel_in")
                    ch_out = kv.get("from_scan_out") or kv.get("edt_channel_out")
                    for g in groups:
                        d = connection_groups.setdefault(g, {})
                        if g in inst_map:
                            d["instance"] = inst_map[g]
                        if ch_in is not None:
                            d["edt_channel_in"] = ch_in
                        if ch_out is not None:
                            d["edt_channel_out"] = ch_out
                    continue

                # Ignore others (OnChipCompareMode, ChainGroup(edt), ...)

            # Assemble host entry
            host_entry: Dict[str, Any] = {}
            if controller:
                host_entry["controller"] = controller
            # Emit per-group counts as chain_groups(GROUP)
            for g, kv in chain_groups_counts.items():
                host_entry[f"chain_groups({g})"] = kv
            # Connection structure
            if connection_groups:
                host_entry.setdefault("connection", {})
                host_entry["connection"]["chain_groups"] = {g: connection_groups[g] for g in connection_groups}

            res["SCAN_HOST"][host_name] = host_entry

    return res


# -----------------------------
# SSN stream datapath
# -----------------------------

def parse_datapath(ctx) -> Dict[str, Any]:
    objects_by_id = ctx["objects_by_id"]
    neigh = ctx["neigh"]
    get_type = ctx["get_type"]
    get_label = ctx["get_label"]
    get_pretty_label = ctx["get_pretty_label"]
    get_node_attr = ctx["get_node_attr"]
    edges = ctx["edges"]

    # Helper: width from label like NAME[31:0]
    def bus_width_from_label(lbl: str) -> Optional[int]:
        m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl)
        if not m:
            return None
        msb, lsb = int(m.group(1)), int(m.group(2))
        return abs(msb - lsb) + 1

    # find an edge label touching a node that matches token (e.g., secondary_bus_data_in)
    def edge_label_touching(node_id: str, token: str) -> Optional[str]:
        token_l = token.lower()
        for e in edges:
            if e.get("source") == node_id or e.get("target") == node_id:
                lbl = (e.get("label") or "").strip()
                if lbl and token_l in lbl.lower():
                    return lbl
        return None

    datapaths: List[Dict[str, Any]] = []

    # index nodes by type
    by_type: Dict[str, List[str]] = defaultdict(list)
    for oid, at in objects_by_id.items():
        t = (at.get("type") or "").lower()
        if t:
            by_type[t].append(oid)

    for bus_in_id in by_type.get("ssn_bus_data_in", []):
        # rppl neighbor (must exist)
        rppl_id = None
        for nb in neigh.get(bus_in_id, []):
            if get_type(nb).lower() == "rppl":
                rppl_id = nb
                break
        if not rppl_id:
            continue

        # try to find sMux then ScanHost; if no sMux, try rppl -> ScanHost directly
        sMux_id = None
        sh_id = None
        for nb in neigh.get(rppl_id, []):
            tp = get_type(nb).lower()
            if tp == "smux":
                sMux_id = nb
            if tp in ("sh", "scanhost"):
                sh_id = nb
        if not sh_id and sMux_id:
            for nb in neigh.get(sMux_id, []):
                if get_type(nb).lower() in ("sh", "scanhost"):
                    sh_id = nb
                    break
        if not sh_id:
            # unable to build datapath
            continue

        # OutputPipeline neighbor from ScanHost
        op_id = None
        for nb in neigh.get(sh_id, []):
            if get_type(nb).lower() == "op":
                op_id = nb
                break
        if not op_id:
            continue

        # output bus neighbor from op
        bus_out_id = None
        for nb in neigh.get(op_id, []):
            if get_type(nb).lower() == "ssn_bus_data_out":
                bus_out_id = nb
                break
        if not bus_out_id:
            continue

        # connections and width
        bus_in_lbl = get_pretty_label(bus_in_id) or get_label(bus_in_id)
        bus_out_lbl = get_pretty_label(bus_out_id) or get_label(bus_out_id)
        width = bus_width_from_label(bus_in_lbl) or 0
        bus_out_clock = get_node_attr(bus_out_id).get("clock", "")

        # Build sMux sub-sequence only if sMux exists
        smux_block: Dict[str, str] = {}
        if sMux_id:
            # capture secondary_bus_data_in edge label if present
            sec_lbl = edge_label_touching(sMux_id, "secondary_bus_data_in")
            if sec_lbl:
                smux_block["secondary_bus_data_in"] = sec_lbl

            # collect cores/pp around sMux & rppl (BFS limited depth)
            def collect_core_pp(start_ids: List[str]) -> List[str]:
                seen = set()
                out = []
                dq = deque([(sid, 0) for sid in start_ids])
                while dq:
                    nid, d = dq.popleft()
                    if nid in seen:
                        continue
                    seen.add(nid)
                    if d > 4:
                        continue
                    for nb in neigh.get(nid, []):
                        if nb in seen:
                            continue
                        t = get_type(nb).lower()
                        if t in ("core", "pp"):
                            out.append(nb)
                        dq.append((nb, d + 1))
                # unique keeping order
                uniq = []
                seen2 = set()
                for n in out:
                    if n not in seen2:
                        uniq.append(n)
                        seen2.add(n)
                return uniq

            core_pp_nodes = collect_core_pp([sMux_id, rppl_id])

            # interpret labels -> (kind, index, direction)
            cores: Dict[int, str] = {}
            pp_to: Dict[int, str] = {}
            pp_from: Dict[int, str] = {}
            for nid in core_pp_nodes:
                lbl = get_pretty_label(nid)
                t = get_type(nid).lower()
                if t == "core":
                    m = re.search(r"core\s*(\d+)", lbl, flags=re.I)
                    if m:
                        cores[int(m.group(1))] = lbl
                elif t == "pp":
                    m = re.search(r"to_core\s*(\d+)", lbl, flags=re.I)
                    if m:
                        pp_to[int(m.group(1))] = lbl
                        continue
                    m = re.search(r"from_core\s*(\d+)", lbl, flags=re.I)
                    if m:
                        pp_from[int(m.group(1))] = lbl
                        continue

            lvl = 1
            for idx in sorted(set(list(cores.keys()) + list(pp_to.keys()) + list(pp_from.keys()))):
                # place from->core->to for each index where present
                if idx in pp_from:
                    smux_block[f"pp_lvl{lvl}"] = pp_from[idx]; lvl += 1
                if idx in cores:
                    smux_block[f"core_lvl{lvl}"] = cores[idx]; lvl += 1
                if idx in pp_to:
                    smux_block[f"pp_lvl{lvl}"] = pp_to[idx]; lvl += 1

        # Build order with dynamic levels (rppl level depends on presence of sMux)
        order: Dict[str, Any] = {
            "op_lvl0": get_pretty_label(op_id),
            "sh_lvl1": get_pretty_label(sh_id),
        }
        if sMux_id and smux_block:
            order["sMux_lvl2"] = smux_block
            order["rppl_lvl3"] = get_pretty_label(rppl_id)
        else:
            order["rppl_lvl2"] = get_pretty_label(rppl_id)

        datapaths.append({
            "output_bus_width": width,
            "connections": {
                "bus_clock_in": bus_out_clock,
                "bus_data_in": bus_in_lbl,
                "bus_data_out": bus_out_lbl,
            },
            "order": order,
        })

    out_dp: Dict[str, Any] = {}
    for i, d in enumerate(datapaths):
        out_dp[f"DATAPATH_{i}"] = d
    return out_dp


# -----------------------------
# YAML printer
# -----------------------------

def to_yaml(data: Dict) -> str:
    def emit(obj, indent=0) -> List[str]:
        sp = " " * indent
        lines: List[str] = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, dict):
                    lines.append(f"{sp}{k}:")
                    lines.extend(emit(v, indent + 2))
                else:
                    if isinstance(v, str):
                        lines.append(f"{sp}{k}:  {v}")
                    else:
                        lines.append(f"{sp}{k}:  {v}")
        elif isinstance(obj, list):
            for it in obj:
                if isinstance(it, (dict, list)):
                    lines.append(f"{sp}-")
                    lines.extend(emit(it, indent + 2))
                else:
                    lines.append(f"{sp}- {it}")
        else:
            lines.append(f"{sp}{obj}")
        return lines
    return "\n".join(emit(data)) + "\n"


# -----------------------------
# Main entry
# -----------------------------

def parse_drawio(xml_path: str) -> Dict[str, Any]:
    ctx = parse_graph(xml_path)

    out: Dict[str, Any] = {}

    # TAP
    taps = parse_taps(ctx)
    if taps:
        out["MGC_IJTAG_INS_SPEC"] = taps

    # SSN stream
    ssn_stream: Dict[str, Any] = {}

    dp = parse_datapath(ctx)
    if dp:
        ssn_stream["DATAPATH"] = dp

    instr = parse_edt_and_scanhost(ctx)
    if instr.get("EDT") or instr.get("SCAN_HOST"):
        ssn_stream["INSTRUMENTS"] = {}
        if instr.get("EDT"):
            ssn_stream["INSTRUMENTS"]["EDT"] = instr["EDT"]
        if instr.get("SCAN_HOST"):
            ssn_stream["INSTRUMENTS"]["SCAN_HOST"] = instr["SCAN_HOST"]

    if ssn_stream:
        out["ssn_stream"] = ssn_stream

    return out


if __name__ == "__main__":
    import sys, json
    if len(sys.argv) < 2:
        print("Usage: python parser_v3.py <drawio.xml> [--json]")
        sys.exit(1)
    res = parse_drawio(sys.argv[1])
    if len(sys.argv) > 2 and sys.argv[2] == "--json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(to_yaml(res), end="")