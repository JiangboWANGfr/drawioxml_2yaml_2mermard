
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import base64
import html
import json
import sys
import urllib.parse
import zlib
import xml.etree.ElementTree as ET
from collections import defaultdict, deque, OrderedDict
from typing import Dict, List, Tuple, Optional, Set

DEBUG = True

# ----------------------------
# Utilities
# ----------------------------

def dprint(*args):
    if DEBUG:
        print(*args, file=sys.stderr)

def parse_style(style: str) -> dict:
    out = {}
    if not style:
        return out
    for part in style.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
        else:
            out[part] = ""
    return out

def is_truthy(v: str) -> bool:
    return str(v).strip() in ("1", "true", "True", "yes", "YES")

def norm_dir(v: str) -> str:
    if not v:
        return ""
    vv = v.strip().lower()
    if vv in ("input", "in"):
        return "input"
    if vv in ("output", "out", "ouput", "oput"):
        return "output"
    if "out" in vv:
        return "output"
    if "in" in vv:
        return "input"
    return vv

def norm_pin_name(name: str) -> str:
    return html.unescape((name or "").replace("&#xa;", "\n")).strip()

def is_data_pin_type(pin_type: str) -> bool:
    pt = (pin_type or "").lower()
    return pt in ("data_in", "data_out") or "data" in pt

def safe_get_text(e):
    if e is None:
        return ""
    return e.text or ""

def width_from_name(name: str) -> int:
    import re
    m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", name or "")
    if not m:
        return 0
    a, b = int(m.group(1)), int(m.group(2))
    return abs(a - b) + 1

# ----------------------------
# Diagram decoding
# ----------------------------

def decode_diagram_text(diagram_text: str) -> str:
    if diagram_text is None:
        raise ValueError("diagram_text is None")
    t = diagram_text.strip()
    if not t:
        raise ValueError("Empty <diagram> text")
    try:
        t2 = urllib.parse.unquote(t)
    except Exception:
        t2 = t
    try:
        raw = base64.b64decode(t2)
    except Exception as e:
        raise ValueError(f"base64 decode failed: {e}")
    for wbits in (-15, zlib.MAX_WBITS):
        try:
            xml_bytes = zlib.decompress(raw, wbits)
            return xml_bytes.decode("utf-8", errors="replace")
        except Exception:
            continue
    raise ValueError("无法解码 <diagram>（可能不是标准压缩格式）")

def load_drawio_root(xml_path: str) -> ET.Element:
    tree = ET.parse(xml_path)
    top = tree.getroot()

    if top.tag == "mxGraphModel":
        root = top.find("root")
        if root is None:
            raise ValueError("mxGraphModel has no <root>")
        return root
    if top.tag == "root":
        return top

    diagram = top.find("diagram")
    if diagram is None:
        raise ValueError("No <diagram> found")

    mxgm = diagram.find("mxGraphModel")
    if mxgm is not None:
        root = mxgm.find("root")
        if root is None:
            raise ValueError("Uncompressed diagram: <mxGraphModel> has no <root>")
        return root

    diagram_text = safe_get_text(diagram)
    decoded = decode_diagram_text(diagram_text)
    gm = ET.fromstring(decoded)
    if gm.tag != "mxGraphModel":
        gm = gm.find("mxGraphModel") or gm
    root = gm.find("root")
    if root is None:
        raise ValueError("Decoded diagram xml has no <root>")
    return root

# ----------------------------
# Data models
# ----------------------------

class Pin:
    __slots__ = ("id", "name", "direction", "pin_type", "ip_id", "ip_inst", "ip_type")

    def __init__(self, id_, name, direction, pin_type, ip_id, ip_inst, ip_type):
        self.id = id_
        self.name = name
        self.direction = direction
        self.pin_type = pin_type
        self.ip_id = ip_id
        self.ip_inst = ip_inst
        self.ip_type = ip_type

class IPBlock:
    __slots__ = ("id", "ip_type", "inst", "params")

    def __init__(self, id_, ip_type, inst, params=None):
        self.id = id_
        self.ip_type = ip_type
        self.inst = inst
        self.params = params or {}

# ----------------------------
# Extract IPs / Pins / Edges
# ----------------------------

def extract_instance_label(root: ET.Element) -> Dict[str, str]:
    inst_map: Dict[str, str] = {}
    for c in root.iter("mxCell"):
        style = c.get("style", "")
        st = parse_style(style)
        if is_truthy(st.get("dftsIP_instanceLabel", "0")):
            parent = c.get("parent")
            val = norm_pin_name(c.get("value", "") or "")
            if parent and val:
                inst_map[parent] = val
    return inst_map

def extract_ips_pins_edges(root: ET.Element):
    inst_map = extract_instance_label(root)

    ips: Dict[str, IPBlock] = {}
    pins: Dict[str, Pin] = {}
    edges: List[Tuple[str, str, str]] = []

    # 1) UserObject-wrapped IP blocks (contains params)
    for obj in root.iter("UserObject"):
        obj_id = obj.get("id")
        if not obj_id:
            continue
        child = obj.find("mxCell")
        if child is None:
            continue
        if child.get("vertex") != "1":
            continue

        st = parse_style(child.get("style", ""))
        if not (is_truthy(st.get("dftsIP_chipBody", "0")) or obj.get("dftsIP_type") or st.get("dftsIP_type")):
            continue

        ip_type = (obj.get("dftsIP_type") or st.get("dftsIP_type") or "").strip()
        if not ip_type:
            continue

        label = norm_pin_name(obj.get("label", "") or child.get("value", "") or "")
        inst = inst_map.get(obj_id, label)
        params = {}
        for k, v in obj.attrib.items():
            if k in {"id", "label", "dftsIP_type"}:
                continue
            params[k] = v

        ips[obj_id] = IPBlock(obj_id, ip_type, inst, params)

    # 2) Plain mxCell IP blocks
    for c in root.iter("mxCell"):
        cid = c.get("id")
        if not cid or cid in ips:
            continue
        if c.get("vertex") != "1":
            continue
        st = parse_style(c.get("style", ""))
        if not is_truthy(st.get("dftsIP_chipBody", "0")):
            continue
        ip_type = (st.get("dftsIP_type") or "").strip()
        if not ip_type:
            continue
        inst = inst_map.get(cid, norm_pin_name(c.get("value", "") or ""))
        ips[cid] = IPBlock(cid, ip_type, inst, {})

    # 3) Pin labels (pin cell child label)
    pin_label_map: Dict[str, str] = {}
    for c in root.iter("mxCell"):
        if c.get("vertex") != "1":
            continue
        st = parse_style(c.get("style", ""))
        if is_truthy(st.get("dftsIP_pin_label", "0")):
            parent = c.get("parent")
            name = norm_pin_name(c.get("value", "") or "")
            if parent:
                pin_label_map[parent] = name

    # 4) Pins
    for c in root.iter("mxCell"):
        cid = c.get("id")
        if not cid:
            continue
        if c.get("vertex") != "1":
            continue
        st = parse_style(c.get("style", ""))
        if not is_truthy(st.get("dftsIP_pin", "0")):
            continue

        ip_id = c.get("parent")
        if ip_id not in ips:
            continue

        ip = ips[ip_id]
        pin_type = st.get("dftsIP_pinType", "")
        direction = norm_dir(st.get("dftsIP_pin_direction", ""))
        name = norm_pin_name(pin_label_map.get(cid, ""))

        pins[cid] = Pin(
            id_=cid,
            name=name,
            direction=direction,
            pin_type=pin_type,
            ip_id=ip_id,
            ip_inst=ip.inst,
            ip_type=ip.ip_type,
        )

    # 5) Edges
    for c in root.iter("mxCell"):
        if c.get("edge") != "1":
            continue
        eid = c.get("id")
        src = c.get("source")
        tgt = c.get("target")
        if not eid or not src or not tgt:
            continue
        if src in pins and tgt in pins:
            edges.append((eid, src, tgt))

    return ips, pins, edges

# ----------------------------
# Build pin graph
# ----------------------------

DIRECT_PASS_TYPES = {
    "ssn_pipeline",
    "ssn_fifo",
    "ssn_busfrequencydivider",
    "ssn_busfrequencymultiplier",
    "ssn_busfrequencymultiplier",
}

def build_virtual_edges_for_ip(ip_type: str, in_pins: List[str], out_pins: List[str], pins: Dict[str, Pin]):
    """
    More conservative virtual edges:
      - generic IPs: input data pins -> output data pins
      - scanhost: only bus_data_in -> bus_data_out
      - multiplexer: master/secondary -> bus_data_out
      - slave_interface: no virtual pass-through
      - host_interface: no virtual pass-through
    """
    ipt = (ip_type or "").lower()
    out = []

    def find_by_name(cands, name):
        for pid in cands:
            if pins[pid].name == name:
                return pid
        return None

    if ipt in {"ssn_slave_interface", "ssn_host_interface"}:
        return out

    if ipt == "ssn_scanhost":
        a = find_by_name(in_pins, "bus_data_in")
        b = find_by_name(out_pins, "bus_data_out")
        if a and b:
            out.append((a, b))
        return out

    if ipt == "ssn_multiplexer":
        for in_name in ("master_bus_data_in", "secondary_bus_data_in"):
            a = find_by_name(in_pins, in_name)
            b = find_by_name(out_pins, "bus_data_out")
            if a and b:
                out.append((a, b))
        return out

    # default: every data input -> every data output
    for i in in_pins:
        for o in out_pins:
            out.append((i, o))
    return out

def build_pin_graph(ips, pins, edges):
    adj = defaultdict(list)
    radj = defaultdict(list)

    def add_edge(a, b):
        adj[a].append(b)
        radj[b].append(a)

    pin_wires = []
    for eid, a, b in edges:
        pa, pb = pins[a], pins[b]
        flipped = False
        if pa.direction == "output" and pb.direction == "input":
            src, dst = a, b
        elif pb.direction == "output" and pa.direction == "input":
            src, dst = b, a
            flipped = True
        else:
            src, dst = a, b
        add_edge(src, dst)
        pin_wires.append((src, dst, flipped))

    virt = []
    by_ip = defaultdict(list)
    for pid, p in pins.items():
        by_ip[p.ip_id].append(pid)

    for ip_id, plist in by_ip.items():
        in_pins = [pid for pid in plist if pins[pid].direction == "input" and is_data_pin_type(pins[pid].pin_type)]
        out_pins = [pid for pid in plist if pins[pid].direction == "output" and is_data_pin_type(pins[pid].pin_type)]
        for i, o in build_virtual_edges_for_ip(ips[ip_id].ip_type, in_pins, out_pins, pins):
            add_edge(i, o)
            virt.append((i, o))

    return adj, radj, pin_wires, virt

# ----------------------------
# Path helpers
# ----------------------------

def pin_info(pid, pins):
    p = pins[pid]
    return {
        "pin_id": p.id,
        "pin_name": p.name,
        "pin_io": p.direction,
        "ip": p.ip_inst,
        "ip_type": p.ip_type,
    }

def ip_info(ip_id, ips):
    ip = ips[ip_id]
    return {
        "ip_id": ip.id,
        "ip": ip.inst,
        "ip_type": ip.ip_type,
    }

def pins_to_ip_path(pin_path, pins):
    out = []
    last_ip = None
    for pid in pin_path:
        ip_id = pins[pid].ip_id
        if ip_id != last_ip:
            out.append((ip_id, pins[pid].ip_inst, pins[pid].ip_type))
            last_ip = ip_id
    return out

def find_shortest_path_blocking_slaves(adj, start, goal, pins):
    q = deque([start])
    prev = {start: None}
    while q:
        u = q.popleft()
        if u == goal:
            break
        for v in adj.get(u, []):
            if v in prev:
                continue
            if v != goal and pins[v].ip_type == "ssn_slave_interface":
                continue
            prev[v] = u
            q.append(v)
    if goal not in prev:
        return None
    path = []
    cur = goal
    while cur is not None:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return path

def find_shortest_path_between_slaves(adj, start, goal, pins, allowed_mid_types=None):
    allowed_mid_types = set(allowed_mid_types or DIRECT_PASS_TYPES)
    q = deque([start])
    prev = {start: None}
    while q:
        u = q.popleft()
        if u == goal:
            break
        for v in adj.get(u, []):
            if v in prev:
                continue
            if v != goal and pins[v].ip_type not in allowed_mid_types:
                continue
            prev[v] = u
            q.append(v)
    if goal not in prev:
        return None
    path = []
    cur = goal
    while cur is not None:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return path

# ----------------------------
# Entry / exit pin discovery
# ----------------------------

def list_entry_exit_pins(pins):
    entry = []
    exit_ = []
    for pid, p in pins.items():
        if p.ip_type != "ssn_host_interface":
            continue
        nm = p.name or ""
        if "ssn_bus_data_in" in nm and p.direction == "output":
            entry.append(pid)
        if "ssn_bus_data_out" in nm and p.direction == "input":
            exit_.append(pid)
    return entry, exit_

def list_slave_boundary_pins(pins):
    slave_in = []
    slave_out = []
    for pid, p in pins.items():
        if p.ip_type != "ssn_slave_interface":
            continue
        nm = p.name or ""
        if "ssn_to_bus_data_in" in nm and p.direction == "input":
            slave_in.append(pid)
        if "ssn_from_bus_data_out" in nm and p.direction == "output":
            slave_out.append(pid)
    return slave_in, slave_out

# ----------------------------
# Order node builders
# ----------------------------

def make_node(ip_id: str, ips: Dict[str, IPBlock]) -> OrderedDict:
    ip = ips[ip_id]
    od = OrderedDict()
    od["type"] = ip.ip_type
    od["instance_name"] = ip.inst
    od["params"] = dict(ip.params)
    return od

def ordered_unique_reversed_ip_ids(ip_path: List[Tuple[str, str, str]]) -> List[str]:
    seen = set()
    out = []
    for ip_id, _, _ in reversed(ip_path):
        if ip_id in seen:
            continue
        seen.add(ip_id)
        out.append(ip_id)
    return out

def chain_ip_ids_from_input_pin_backward(radj, pins, start_input_pin, stop_ip_types=None, max_steps=64) -> List[str]:
    stop_ip_types = set(stop_ip_types or [])
    out = []
    cur = start_input_pin
    visited = {cur}
    steps = 0
    while steps < max_steps:
        steps += 1
        preds = radj.get(cur, [])
        if not preds:
            break
        nxt = preds[0]
        if nxt in visited:
            break
        visited.add(nxt)
        if pins[nxt].ip_type in stop_ip_types:
            break
        ip_id = pins[nxt].ip_id
        if not out or out[-1] != ip_id:
            out.append(ip_id)
        cur = nxt
    return out

def follow_branch_from_output_edge(adj, pins, start_output_pin, first_node, max_steps=128) -> List[str]:
    """
    start_output_pin -> first_node (already chosen as a non-main outgoing edge)
    Return downstream ip_id chain excluding slave_interface endpoint.
    """
    chain = []
    cur = first_node
    visited = {start_output_pin, first_node}
    if pins[cur].ip_type != "ssn_slave_interface":
        chain.append(pins[cur].ip_id)

    steps = 0
    while steps < max_steps:
        steps += 1
        nxts = adj.get(cur, [])
        if not nxts:
            break
        nxt = nxts[0]
        if nxt in visited:
            break
        visited.add(nxt)
        if pins[nxt].ip_type == "ssn_slave_interface":
            break
        ip_id = pins[nxt].ip_id
        if not chain or chain[-1] != ip_id:
            chain.append(ip_id)
        cur = nxt
    return chain

def build_smux_secondary(ip_id, ips, pins, radj):
    ip = ips[ip_id]
    if ip.ip_type != "ssn_multiplexer":
        return None

    sec_pin = None
    for pid, p in pins.items():
        if p.ip_id == ip_id and p.name == "secondary_bus_data_in":
            sec_pin = pid
            break
    if not sec_pin:
        return None

    chain = chain_ip_ids_from_input_pin_backward(
        radj, pins, sec_pin,
        stop_ip_types={"ssn_slave_interface"},
        max_steps=128
    )
    if not chain:
        return None

    od = OrderedDict()
    for cid in chain:
        od[ips[cid].inst] = make_node(cid, ips)
    return od or None

def build_extra_output_paths(ip_id, ips, pins, adj, main_pin_path):
    """
    For any IP on the main path, detect extra output branches not used by main path.
    """
    used_edges = set((main_pin_path[i], main_pin_path[i + 1]) for i in range(len(main_pin_path) - 1))
    extra_list = []

    output_pins = [
        pid for pid, p in pins.items()
        if p.ip_id == ip_id and p.direction == "output" and is_data_pin_type(p.pin_type)
    ]
    for op in output_pins:
        for v in adj.get(op, []):
            if (op, v) in used_edges:
                continue
            branch = follow_branch_from_output_edge(adj, pins, op, v, max_steps=256)
            if not branch:
                continue

            # keep only branches that eventually look like direct pipeline-style outputs,
            # and do not re-enter the main decorated chain
            branch_obj = OrderedDict()
            for cid in branch:
                inst = ips[cid].inst
                if inst not in branch_obj:
                    branch_obj[inst] = make_node(cid, ips)
            if branch_obj:
                extra_list.append(branch_obj)

    return extra_list or None

def build_main_order(ip_path, ips, pins, adj, radj, main_pin_path):
    order = OrderedDict()
    for ip_id in ordered_unique_reversed_ip_ids(ip_path):
        node = make_node(ip_id, ips)
        ip_type = ips[ip_id].ip_type

        if ip_type == "ssn_multiplexer":
            smux_secondary = build_smux_secondary(ip_id, ips, pins, radj)
            if smux_secondary:
                node["smux_secondary"] = smux_secondary

        extra = build_extra_output_paths(ip_id, ips, pins, adj, main_pin_path)
        if extra:
            node["ExtraOutputPath"] = extra

        order[ips[ip_id].inst] = node
    return order

def build_simple_reversed_order(ip_path, ips):
    order = OrderedDict()
    for ip_id in ordered_unique_reversed_ip_ids(ip_path):
        order[ips[ip_id].inst] = make_node(ip_id, ips)
    return order

# ----------------------------
# Datapath object builders
# ----------------------------

def make_datapath_object(pin_path, pins, ips, adj, radj, main=False):
    ip_path = pins_to_ip_path(pin_path, pins)
    dp = OrderedDict()
    dp["pin_path"] = [pin_info(pid, pins) for pid in pin_path]
    dp["ip_path"] = [ip_info(ip_id, ips) for ip_id, _, _ in ip_path]
    if main:
        dp["order"] = build_main_order(ip_path, ips, pins, adj, radj, pin_path)
    else:
        dp["order"] = build_simple_reversed_order(ip_path, ips)
    dp["connections"] = OrderedDict()
    return dp

# ----------------------------
# Main parse
# ----------------------------

def parse_drawio(xml_path: str):
    root = load_drawio_root(xml_path)
    ips, pins, edges = extract_ips_pins_edges(root)
    adj, radj, pin_wires, virt = build_pin_graph(ips, pins, edges)

    dprint(f"[DP] FOUND raw edge cells: {len(edges)}")
    dprint(f"[DP] IPS count={len(ips)} PORTS count={len(pins)} EDGES count={len(edges)}")
    dprint(f"[DP] PIN-WIRES count={len(pin_wires)} (show up to 80)")
    for s, t, flipped in pin_wires[:80]:
        ps, pt = pins[s], pins[t]
        dprint(f"[DP]   {ps.ip_type} {ps.ip_inst} {ps.name}({ps.direction}) -> {pt.ip_type} {pt.ip_inst} {pt.name}({pt.direction}) flipped={flipped}")
    dprint(f"[DP] VIRTUAL-EDGES count={len(virt)} (show up to 80)")
    for s, t in virt[:80]:
        ps, pt = pins[s], pins[t]
        dprint(f"[DP]   virt {ps.ip_inst}({ps.ip_type}): {ps.name} -> {pt.name}")

    # MAIN DATAPATH
    entry_pins, exit_pins = list_entry_exit_pins(pins)
    dprint(f"[DP] ENTRY_PIN_NAMES={[pins[x].name for x in entry_pins]}")
    dprint(f"[DP] EXIT_PIN_NAMES={[pins[x].name for x in exit_pins]}")
    dprint(f"[DP] FOUND entry_pins={len(entry_pins)} exit_pins={len(exit_pins)}")

    if not entry_pins or not exit_pins:
        raise ValueError("No host entry/exit pins found")

    ep = entry_pins[0]
    xp = exit_pins[0]
    main_pin_path = find_shortest_path_blocking_slaves(adj, ep, xp, pins)
    if not main_pin_path:
        raise ValueError("No main datapath found from host in -> host out")

    main_ip_path = pins_to_ip_path(main_pin_path, pins)
    dprint("[DP] FOUND MAIN PATH!")
    dprint(f"[DP]   pin_path_len={len(main_pin_path)} ip_path_len={len(main_ip_path)}")
    for i, (ip_id, inst, typ) in enumerate(main_ip_path):
        dprint(f"[DP]     [{i}] {typ} : {inst}")

    out = OrderedDict()
    out["DATAPATH0"] = make_datapath_object(main_pin_path, pins, ips, adj, radj, main=True)
    out["DATAPATH0"]["connections"]["entry_pins"] = [pins[ep].name]
    out["DATAPATH0"]["connections"]["exit_pins"] = [pins[xp].name]
    out["DATAPATH0"]["output_bus_width"] = width_from_name(pins[xp].name)

    # DIRECT slave-to-slave datapaths (only through direct-pass IPs)
    slave_in, slave_out = list_slave_boundary_pins(pins)
    seg_candidates = []
    for so in slave_out:
        best = None
        best_len = 10**9
        for si in slave_in:
            if pins[so].ip_id == pins[si].ip_id:
                continue
            path = find_shortest_path_between_slaves(adj, so, si, pins, allowed_mid_types=DIRECT_PASS_TYPES)
            if path and len(path) < best_len:
                best = (so, si, path)
                best_len = len(path)
        if best:
            seg_candidates.append(best)

    seen_seg = set()
    seg_paths = []
    for so, si, path in seg_candidates:
        key = (pins[so].ip_id, pins[si].ip_id)
        if key in seen_seg:
            continue
        seen_seg.add(key)
        seg_paths.append((so, si, path))

    # stable sort by start/end instance
    seg_paths.sort(key=lambda x: (pins[x[0]].ip_inst, pins[x[1]].ip_inst))

    for idx, (so, si, path) in enumerate(seg_paths, start=1):
        key = f"DATAPATH{idx}"
        dpobj = make_datapath_object(path, pins, ips, adj, radj, main=False)
        dpobj["connections"]["entry_pins"] = [pins[so].name]
        dpobj["connections"]["exit_pins"] = [pins[si].name]
        dpobj["output_bus_width"] = width_from_name(pins[si].name)
        out[key] = dpobj

    return out

# ----------------------------
# CLI
# ----------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", help="draw.io xml path")
    ap.add_argument("--debug", action="store_true", help="enable debug prints")
    args = ap.parse_args()

    global DEBUG
    DEBUG = bool(args.debug) or DEBUG

    parsed = parse_drawio(args.xml)
    print(json.dumps(parsed, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
