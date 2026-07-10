#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import base64
import json
import re
import sys
import urllib.parse
import zlib
import xml.etree.ElementTree as ET
from collections import defaultdict, deque, OrderedDict

DEBUG = True


# ----------------------------
# Utilities
# ----------------------------

def dprint(*args):
    if DEBUG:
        print(*args)


def parse_style(style: str) -> dict:
    """drawio style: 'k=v;k2=v2;...' """
    out = {}
    if not style:
        return out
    for part in style.split(";"):
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
        else:
            out[part.strip()] = ""
    return out


def is_truthy(v: str) -> bool:
    return str(v).strip() in ("1", "true", "True", "yes", "YES")


def norm_dir(v: str) -> str:
    """Fix typos: 'ouput' etc."""
    if not v:
        return ""
    vv = v.strip().lower()
    if vv in ("input", "in"):
        return "input"
    if vv in ("output", "out", "ouput", "oput"):
        return "output"
    # fallback heuristic
    if "in" in vv and "out" not in vv:
        return "input"
    if "out" in vv:
        return "output"
    return vv


def norm_pin_name(name: str) -> str:
    return (name or "").strip()


def is_data_pin_type(pin_type: str) -> bool:
    """We only care data pins for datapath search."""
    pt = (pin_type or "").lower()
    return pt in ("data_in", "data_out") or "data" in pt


def safe_get_text(e):
    if e is None:
        return ""
    return e.text or ""


# ----------------------------
# Diagram decoding
# ----------------------------

def decode_diagram_text(diagram_text: str) -> str:
    """
    draw.io compressed diagram text is usually:
      urlencoded(base64(deflate(xml)))
    """
    if diagram_text is None:
        raise ValueError("diagram_text is None")
    t = diagram_text.strip()
    if not t:
        raise ValueError("Empty <diagram> text")
    # 1) url-decode
    try:
        t2 = urllib.parse.unquote(t)
    except Exception:
        t2 = t
    # 2) base64 decode
    try:
        raw = base64.b64decode(t2)
    except Exception as e:
        raise ValueError(f"base64 decode failed: {e}")
    # 3) zlib inflate raw DEFLATE stream (wbits=-15) is common
    for wbits in (-15, zlib.MAX_WBITS):
        try:
            xml_bytes = zlib.decompress(raw, wbits)
            return xml_bytes.decode("utf-8", errors="replace")
        except Exception:
            continue
    raise ValueError("无法解码 <diagram>（可能不是标准压缩格式）")


def load_drawio_root(xml_path: str) -> ET.Element:
    """
    Supports:
      - <diagram>TEXT...</diagram> (compressed)
      - <diagram><mxGraphModel>...</mxGraphModel></diagram> (uncompressed)
    Return: <root> element under mxGraphModel.
    """
    tree = ET.parse(xml_path)
    mxfile = tree.getroot()
    diagram = mxfile.find("diagram")
    if diagram is None:
        raise ValueError("No <diagram> found")

    # Case A: uncompressed: diagram contains mxGraphModel element
    mxgm = diagram.find("mxGraphModel")
    if mxgm is not None:
        root = mxgm.find("root")
        if root is None:
            raise ValueError(
                "Uncompressed diagram: <mxGraphModel> has no <root>")
        return root

    # Case B: compressed text
    diagram_text = safe_get_text(diagram)
    decoded = decode_diagram_text(diagram_text)
    # decoded is XML string containing <mxGraphModel>...
    gm = ET.fromstring(decoded)
    root = gm.find("root")
    if root is None:
        raise ValueError("Decoded diagram xml has no <root>")
    return root


# ----------------------------
# Extract IPs / Pins / Edges
# ----------------------------

class Pin:
    __slots__ = ("id", "name", "direction", "pin_type",
                 "ip_id", "ip_inst", "ip_type")

    def __init__(self, id_, name, direction, pin_type, ip_id, ip_inst, ip_type):
        self.id = id_
        self.name = name
        self.direction = direction  # input/output
        self.pin_type = pin_type
        self.ip_id = ip_id
        self.ip_inst = ip_inst
        self.ip_type = ip_type


class IPBlock:
    __slots__ = ("id", "ip_type", "inst")

    def __init__(self, id_, ip_type, inst):
        self.id = id_
        self.ip_type = ip_type
        self.inst = inst


def extract_instance_label(root: ET.Element) -> dict:
    """
    instance labels are typically:
      mxCell style contains 'dftsIP_instanceLabel=1'
      parent is IP cell
      value is instance name
    """
    inst_map = {}
    for c in root.findall("mxCell"):
        style = c.get("style", "")
        st = parse_style(style)
        if is_truthy(st.get("dftsIP_instanceLabel", "0")):
            parent = c.get("parent")
            val = c.get("value", "") or ""
            val = ET.fromstring(
                f"<x>{val}</x>").text if ("&" in val or "&#" in val) else val
            val = (val or "").strip()
            if parent and val:
                inst_map[parent] = val
    return inst_map


def extract_ips_pins_edges(root: ET.Element):
    inst_map = extract_instance_label(root)

    ips = {}          # ip_id -> IPBlock
    pins = {}         # pin_id -> Pin
    edges = []        # (edge_id, source_pin_id, target_pin_id)

    # 1) IP blocks (chip body)
    for c in root.findall("mxCell"):
        if c.get("vertex") != "1":
            continue
        style = c.get("style", "")
        st = parse_style(style)
        if not is_truthy(st.get("dftsIP_chipBody", "0")):
            continue
        ip_id = c.get("id")
        ip_type = st.get("dftsIP_type", "").strip()
        inst = inst_map.get(ip_id, (c.get("value") or "").strip())
        ips[ip_id] = IPBlock(ip_id, ip_type, inst)

    # 2) Pins (port lines)
    # pin cell is vertex=1 and style has dftsIP_pin=1; parent is ip_id
    # pin label is usually its child with dftsIP_pin_label=1
    pin_label_map = {}
    for c in root.findall("mxCell"):
        if c.get("vertex") != "1":
            continue
        style = c.get("style", "")
        st = parse_style(style)
        if is_truthy(st.get("dftsIP_pin_label", "0")):
            parent = c.get("parent")
            name = c.get("value", "") or ""
            # decode entities (cheap)
            name = name.replace("&#xa;", "\n")
            name = name.strip()
            if parent:
                pin_label_map[parent] = name

    for c in root.findall("mxCell"):
        if c.get("vertex") != "1":
            continue
        style = c.get("style", "")
        st = parse_style(style)
        if not is_truthy(st.get("dftsIP_pin", "0")):
            continue
        pin_id = c.get("id")
        ip_id = c.get("parent")
        if ip_id not in ips:
            # sometimes pins nested deeper; try walk parent chain
            # but we only have direct in this design
            continue
        ip = ips[ip_id]
        pin_type = st.get("dftsIP_pinType", "")
        direction = norm_dir(st.get("dftsIP_pin_direction", ""))
        name = norm_pin_name(pin_label_map.get(pin_id, ""))

        pins[pin_id] = Pin(
            id_=pin_id,
            name=name,
            direction=direction,
            pin_type=pin_type,
            ip_id=ip_id,
            ip_inst=ip.inst,
            ip_type=ip.ip_type,
        )

    # 3) Edges
    for c in root.findall("mxCell"):
        if c.get("edge") != "1":
            continue
        eid = c.get("id")
        src = c.get("source")
        tgt = c.get("target")
        if not src or not tgt:
            continue
        # we only accept edges whose endpoints are pins we recognized
        if src in pins and tgt in pins:
            edges.append((eid, src, tgt))
        # sometimes endpoints are not pin line, but label; ignore for now

    return ips, pins, edges


# ----------------------------
# Build directed graph (pin-level)
# ----------------------------

def build_pin_graph(ips, pins, edges):
    """
    Create directed edges based on endpoint pin direction:
      output_pin -> input_pin
    Also add virtual edges inside each IP to allow traversal through IP.
    """
    adj = defaultdict(list)   # pin_id -> list[pin_id]
    radj = defaultdict(list)  # reverse

    def add_edge(a, b):
        adj[a].append(b)
        radj[b].append(a)

    # physical wires
    pin_wires = []
    for eid, a, b in edges:
        pa, pb = pins[a], pins[b]
        # Determine flow direction (heuristic):
        # If one is output and other is input -> output->input
        # else keep a->b as-is.
        flipped = False
        if pa.direction == "output" and pb.direction == "input":
            src, dst = a, b
        elif pb.direction == "output" and pa.direction == "input":
            src, dst = b, a
            flipped = True
        else:
            # fallback: keep as described
            src, dst = a, b
        add_edge(src, dst)
        pin_wires.append((src, dst, flipped))

    # virtual edges inside IP:
    # for each IP, connect every data_in pin to every data_out pin
    virt = []
    by_ip = defaultdict(list)
    for pid, p in pins.items():
        by_ip[p.ip_id].append(pid)

    for ip_id, plist in by_ip.items():
        in_pins = [pid for pid in plist if pins[pid].direction ==
                   "input" and is_data_pin_type(pins[pid].pin_type)]
        out_pins = [pid for pid in plist if pins[pid].direction ==
                    "output" and is_data_pin_type(pins[pid].pin_type)]
        # For multiplexer: allow master/secondary inputs to output
        # For others: generic in->out
        for i in in_pins:
            for o in out_pins:
                add_edge(i, o)
                virt.append((i, o))

    return adj, radj, pin_wires, virt


# ----------------------------
# Path search helpers
# ----------------------------

def bfs_find_path(adj, start, goal, stop_ip_types=None, stop_at_goal_ip_types=None):
    """
    BFS shortest path on pin graph.
    stop_ip_types: do not expand nodes whose owning ip_type in this set (except start/goal)
    stop_at_goal_ip_types: allow goal to be inside these types but stop.
    """
    stop_ip_types = set(stop_ip_types or [])
    q = deque([start])
    prev = {start: None}
    while q:
        u = q.popleft()
        if u == goal:
            break
        for v in adj.get(u, []):
            if v in prev:
                continue
            # stop expansion through certain ip types
            if stop_ip_types:
                # don't block start
                pass
            prev[v] = u
            q.append(v)
    if goal not in prev:
        return None
    # reconstruct
    path = []
    cur = goal
    while cur is not None:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return path


def pins_to_ip_path(pin_path, pins):
    ip_path = []
    last_ip = None
    for pid in pin_path:
        ip_inst = pins[pid].ip_inst
        ip_type = pins[pid].ip_type
        ip_id = pins[pid].ip_id
        if last_ip != ip_id:
            ip_path.append((ip_id, ip_inst, ip_type))
            last_ip = ip_id
    return ip_path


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


# ----------------------------
# Order construction rules
# ----------------------------

def find_pin_by_name_and_dir(pins, ip_inst, pin_name, direction=None):
    for pid, p in pins.items():
        if p.ip_inst == ip_inst and p.name == pin_name:
            if direction is None or p.direction == direction:
                return pid
    return None


def gather_upstream_chain_from_input_pin(radj, pins, start_input_pin, stop_ip_types=None, max_steps=50):
    """
    From an INPUT pin, go upstream:
      input_pin <- (wire) <- upstream_output_pin <- (virt) <- upstream_input_pin ...
    We track IPs encountered in reverse direction, stop when owning ip_type in stop_ip_types encountered.
    We return list of (ip_type, ip_inst) in upstream order (closest first).
    Excludes stop ip itself if stop encountered immediately.
    """
    stop_ip_types = set(stop_ip_types or [])
    out = []
    cur = start_input_pin
    steps = 0
    visited = set([cur])
    while steps < max_steps:
        steps += 1
        preds = radj.get(cur, [])
        if not preds:
            break
        # choose first predecessor (graph is mostly single-source)
        pre = preds[0]
        if pre in visited:
            break
        visited.add(pre)
        ip_type = pins[pre].ip_type
        ip_inst = pins[pre].ip_inst
        if ip_type in stop_ip_types:
            break
        # record this upstream ip (but avoid duplicates in sequence)
        if not out or out[-1] != (ip_type, ip_inst):
            out.append((ip_type, ip_inst))
        cur = pre
    return out


def gather_downstream_chain_from_output_pin(adj, pins, start_output_pin, stop_ip_types=None, max_steps=80):
    """
    From an OUTPUT pin, go downstream following directed graph:
      output_pin -> next_input_pin -> virt -> output_pin -> ...
    Stop when next node's ip_type in stop_ip_types (do not include stop ip).
    Return list of (ip_type, ip_inst) in downstream order (closest first).
    """
    stop_ip_types = set(stop_ip_types or [])
    out = []
    cur = start_output_pin
    steps = 0
    visited = set([cur])
    while steps < max_steps:
        steps += 1
        nxts = adj.get(cur, [])
        if not nxts:
            break
        # choose the first; to support multiple branches caller should call per-branch
        v = nxts[0]
        if v in visited:
            break
        visited.add(v)
        ip_type = pins[v].ip_type
        ip_inst = pins[v].ip_inst
        if ip_type in stop_ip_types:
            break
        if not out or out[-1] != (ip_type, ip_inst):
            out.append((ip_type, ip_inst))
        cur = v
    return out


def build_order_structure(main_ip_path, pins, adj, radj, main_pin_path):
    """
    main_ip_path: [(ip_id, ip_inst, ip_type), ...] in appearance order along pin path
    requirement: order表示需要从output往前回溯，但最终呈现为用户想要的 key->value
    We'll output:
      ssn_host_interface, ssn_outputpipeline, ssn_scanhost, ssn_multiplexer{...}, ssn_receiver1xpipeline{...}
    Plus:
      - smux_secondary: trace upstream from mux.secondary_bus_data_in
      - ExtraOutputPath: for each IP on master path, find other output branches that go to slave (or terminate at slave)
    """
    # Identify main step edges (pin-level) used in main path to avoid counting as branch
    used_edges = set()
    for i in range(len(main_pin_path) - 1):
        used_edges.add((main_pin_path[i], main_pin_path[i+1]))

    # Create reversed list for "from output back" selection, but final dict doesn't need numeric levels
    # We'll build ordered dict in the "user expected ordering"
    # They showed: host_interface, outputpipeline, scanhost, multiplexer, receiver1xpipeline
    # That's basically main path reversed excluding duplicates and with host kept once.
    seen = set()
    rev = list(reversed(main_ip_path))
    cleaned = []
    for ip_id, inst, typ in rev:
        key = (typ, inst, ip_id)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append((ip_id, inst, typ))

    # Force host_interface first if present
    # but keep relative order among others as in cleaned
    order = OrderedDict()

    # helper to insert simple
    def put_simple(typ, inst):
        if typ not in order:
            order[typ] = inst

    # We'll first push host_interface (any)
    for ip_id, inst, typ in cleaned:
        if typ == "ssn_host_interface":
            put_simple(typ, inst)
            break

    # Then outputpipeline, scanhost, multiplexer, receiver1xpipeline, and any remaining
    preferred = ["ssn_outputpipeline", "ssn_scanhost",
                 "ssn_multiplexer", "ssn_receiver1xpipeline"]
    remaining = []
    for ip_id, inst, typ in cleaned:
        if typ == "ssn_host_interface":
            continue
        remaining.append((ip_id, inst, typ))

    # index for quick lookup
    rem_by_type = defaultdict(list)
    for ip_id, inst, typ in remaining:
        rem_by_type[typ].append((ip_id, inst, typ))

    # add preferred types in order (first occurrence)
    for typ in preferred:
        if typ in rem_by_type and rem_by_type[typ]:
            ip_id, inst, typ2 = rem_by_type[typ][0]
            if typ2 == "ssn_multiplexer":
                # multiplexer object with secondary
                mux_obj = OrderedDict()
                mux_obj["name"] = inst
                # find secondary pin id for this mux instance
                sec_pin = None
                for pid, p in pins.items():
                    if p.ip_inst == inst and p.ip_type == "ssn_multiplexer" and p.name == "secondary_bus_data_in":
                        sec_pin = pid
                        break
                if sec_pin:
                    chain = gather_upstream_chain_from_input_pin(
                        radj, pins, sec_pin,
                        stop_ip_types={"ssn_slave_interface"},
                        max_steps=80
                    )
                    # chain is closest-first upstream (pipeline_inst_1, ...)
                    # We want mapping with only first meaningful stage(s)
                    sec_map = OrderedDict()
                    if chain:
                        # take first element; if you want full chain, loop all
                        # user example: only ssn_pipeline_inst_1 is included
                        t0, i0 = chain[0]
                        sec_map[t0] = i0
                    if sec_map:
                        mux_obj["smux_secondary"] = sec_map
                order[typ2] = mux_obj
            elif typ2 == "ssn_receiver1xpipeline":
                rx_obj = OrderedDict()
                rx_obj["name"] = inst

                # ExtraOutputPath: find output pins of this IP, any outgoing edge not in used_edges,
                # traverse downstream until slave, record first few IPs in chain.
                extra_branches = []
                # collect output pins
                out_pins = [pid for pid, p in pins.items()
                            if p.ip_inst == inst and p.ip_type == typ2 and p.direction == "output" and is_data_pin_type(p.pin_type)]
                for op in out_pins:
                    for v in adj.get(op, []):
                        if (op, v) in used_edges:
                            continue
                        # start from that branch node v (likely input pin of next IP)
                        # We build chain by stepping forward using adj from v (including v's ip)
                        # stop at slave_interface
                        chain = []
                        # include v's ip
                        if pins[v].ip_type != "ssn_slave_interface":
                            chain.append((pins[v].ip_type, pins[v].ip_inst))
                        # continue from v forward (use deterministic walk)
                        cur = v
                        step = 0
                        visited = {op, v}
                        while step < 100:
                            step += 1
                            nxts = adj.get(cur, [])
                            if not nxts:
                                break
                            nxt = nxts[0]
                            if nxt in visited:
                                break
                            visited.add(nxt)
                            if pins[nxt].ip_type == "ssn_slave_interface":
                                break
                            pair = (pins[nxt].ip_type, pins[nxt].ip_inst)
                            if not chain or chain[-1] != pair:
                                chain.append(pair)
                            cur = nxt
                        if chain:
                            extra_branches.append(chain)

                if extra_branches:
                    # user wants object, but multiple branches may exist
                    # We'll output list of OrderedDict chains
                    out_list = []
                    for chain in extra_branches:
                        od = OrderedDict()
                        for t, i in chain:
                            # if same type repeats, turn value into list
                            if t not in od:
                                od[t] = i
                            else:
                                if isinstance(od[t], list):
                                    od[t].append(i)
                                else:
                                    od[t] = [od[t], i]
                        out_list.append(od)
                    rx_obj["ExtraOutputPath"] = out_list
                order[typ2] = rx_obj
            else:
                put_simple(typ2, inst)

    # add any remaining non-preferred IP types (simple)
    for ip_id, inst, typ in remaining:
        if typ in preferred:
            continue
        put_simple(typ, inst)

    return order


# ----------------------------
# Datapath segmentation
# ----------------------------

def list_entry_exit_pins(pins):
    # heuristic: host_interface pins with names containing ssn_bus_data_in/out
    entry = []
    exit_ = []
    for pid, p in pins.items():
        if p.ip_type == "ssn_host_interface" and p.name:
            if "ssn_bus_data_in" in p.name:
                entry.append(pid)
            if "ssn_bus_data_out" in p.name:
                exit_.append(pid)
    return entry, exit_


def list_slave_boundary_pins(pins):
    """
    Slave boundary:
      - input: U0_ssn_to_bus_data_in[...]
      - output: U0_ssn_from_bus_data_out[...]
    """
    slave_in = []
    slave_out = []
    for pid, p in pins.items():
        if p.ip_type != "ssn_slave_interface":
            continue
        if "U0_ssn_to_bus_data_in" in (p.name or "") and p.direction == "input":
            slave_in.append(pid)
        if "U0_ssn_from_bus_data_out" in (p.name or "") and p.direction == "output":
            slave_out.append(pid)
    return slave_in, slave_out


def find_shortest_path_no_through_slaves(adj, start, goal, pins):
    """
    Find path from start to goal but do NOT traverse through a slave_interface
    except if it's the start or goal.
    """
    q = deque([start])
    prev = {start: None}
    while q:
        u = q.popleft()
        if u == goal:
            break
        for v in adj.get(u, []):
            if v in prev:
                continue
            # block traversing into/through slave unless v is goal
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


def make_datapath_object(pin_path, pins, ips, adj, radj):
    ip_path = pins_to_ip_path(pin_path, pins)
    dp = OrderedDict()
    dp["pin_path"] = [pin_info(pid, pins) for pid in pin_path]
    dp["ip_path"] = [ip_info(ip_id, ips) for ip_id, _, _ in ip_path]
    dp["order"] = build_order_structure(ip_path, pins, adj, radj, pin_path)
    dp["connections"] = OrderedDict()
    return dp


def parse_drawio(xml_path: str):
    root = load_drawio_root(xml_path)
    ips, pins, edges = extract_ips_pins_edges(root)
    adj, radj, pin_wires, virt = build_pin_graph(ips, pins, edges)

    dprint(
        f"[DP] IPS count={len(ips)} PORTS count={len(pins)} EDGES count={len(edges)}")
    dprint(f"[DP] PIN-WIRES count={len(pin_wires)} (show up to 80)")
    for i, (s, t, flipped) in enumerate(pin_wires[:80]):
        ps, pt = pins[s], pins[t]
        dprint(f"[DP]   {ps.ip_type} {ps.ip_inst} {ps.name}({ps.direction}) -> {pt.ip_type} {pt.ip_inst} {pt.name}({pt.direction}) flipped={flipped}")
    dprint(f"[DP] VIRTUAL-EDGES count={len(virt)} (show up to 80)")
    for i, (s, t) in enumerate(virt[:80]):
        ps, pt = pins[s], pins[t]
        dprint(
            f"[DP]   virt {ps.ip_inst}({ps.ip_type}): {ps.name} -> {pt.name}")

    # 1) DATAPATH0: host entry -> host exit
    entry_pins, exit_pins = list_entry_exit_pins(pins)
    dprint(f"[DP] ENTRY_PIN_IDS={entry_pins}")
    dprint(f"[DP] EXIT_PIN_IDS={exit_pins}")
    if not entry_pins or not exit_pins:
        raise ValueError("No host entry/exit pins found")

    # choose first (you can extend for multiple)
    ep = entry_pins[0]
    xp = exit_pins[0]
    main_pin_path = find_shortest_path_no_through_slaves(adj, ep, xp, pins)
    if not main_pin_path:
        raise ValueError("No main datapath found from host in -> host out")

    dprint("[DP] FOUND MAIN PATH!")
    dprint(
        f"[DP]   pin_path_len={len(main_pin_path)} ip_path_len={len(pins_to_ip_path(main_pin_path, pins))}")
    for k, (ip_id, inst, typ) in enumerate(pins_to_ip_path(main_pin_path, pins)):
        dprint(f"[DP]     [{k}] {typ} : {inst}")

    out = OrderedDict()
    out["DATAPATH0"] = make_datapath_object(
        main_pin_path, pins, ips, adj, radj)
    out["DATAPATH0"]["connections"]["entry_pins"] = [pins[ep].name]
    out["DATAPATH0"]["connections"]["exit_pins"] = [pins[xp].name]

    # 2) Additional datapaths between slaves:
    slave_in, slave_out = list_slave_boundary_pins(pins)

    # Build mapping from a slave_out pin to the next slave_in pin it reaches
    # We'll search from each slave_out to any slave_in (excluding itself) and take the nearest.
    segs = []
    for so in slave_out:
        best = None
        best_len = 10**9
        for si in slave_in:
            if pins[so].ip_id == pins[si].ip_id:
                continue
            path = find_shortest_path_no_through_slaves(adj, so, si, pins)
            if path and len(path) < best_len:
                best = (so, si, path)
                best_len = len(path)
        if best:
            segs.append(best)

    # Deduplicate by (start_ip_inst, end_ip_inst)
    seen_seg = set()
    seg_paths = []
    for so, si, path in segs:
        key = (pins[so].ip_inst, pins[si].ip_inst)
        if key in seen_seg:
            continue
        seen_seg.add(key)
        seg_paths.append((so, si, path))

    # Sort segments in a stable order: by start slave instance name
    seg_paths.sort(key=lambda x: (x[0], x[1]))

    idx = 1
    for so, si, path in seg_paths:
        name = f"DATAPATH{idx}"
        dpobj = make_datapath_object(path, pins, ips, adj, radj)
        dpobj["connections"]["entry_pins"] = [pins[so].name]
        dpobj["connections"]["exit_pins"] = [pins[si].name]
        out[name] = dpobj
        idx += 1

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
