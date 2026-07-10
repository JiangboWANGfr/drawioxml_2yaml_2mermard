#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import base64
import json
import html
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


def clean_cell_value(val: str) -> str:
    """
    drawio value 可能包含 html entity / <div>..</div>，做一个轻量清洗：
      - html.unescape
      - 去掉简单标签
      - strip
    """
    if val is None:
        return ""
    v = val.replace("&#xa;", "\n")
    v = html.unescape(v)
    # 去标签（轻量，不做完整 HTML 解析）
    import re
    v = re.sub(r"<[^>]+>", "", v)
    return (v or "").strip()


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

    修复：有些文件有多个 <diagram>，第一个可能是空的，改为挑第一个可用的。
    """
    tree = ET.parse(xml_path)
    mxfile = tree.getroot()

    diagrams = list(mxfile.findall("diagram"))
    if not diagrams:
        raise ValueError("No <diagram> found")

    # 找第一个可用 diagram
    for diagram in diagrams:
        # Case A: uncompressed
        mxgm = diagram.find("mxGraphModel")
        if mxgm is not None:
            root = mxgm.find("root")
            if root is not None:
                return root
            continue

        # Case B: compressed
        txt = safe_get_text(diagram).strip()
        if not txt:
            continue
        decoded = decode_diagram_text(txt)
        gm = ET.fromstring(decoded)
        root = gm.find("root")
        if root is not None:
            return root

    raise ValueError("所有 <diagram> 都为空或无法解析")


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
    __slots__ = ("id", "ip_type", "inst", "params")

    def __init__(self, id_, ip_type, inst, params=None):
        self.id = id_
        self.ip_type = ip_type
        self.inst = inst
        self.params = params or {}


def extract_userobject_params(root: ET.Element):
    """
    解析 <UserObject ...> 上的参数，并映射到其内部 mxCell 的 id。
    返回：
      - cellid_to_params: {mxCell_id: {k:v,...}}
    """
    cellid_to_params = {}
    for u in root.iter("UserObject"):
        attrs = dict(u.attrib or {})
        u_id = attrs.get("id")
        # 去掉不应进入 params 的字段
        params = {k: v for k, v in attrs.items()
                  if k not in ("id", "label", "dftsIP_type")}
        if not params:
            continue

        # 一般 UserObject 内会有一个 mxCell
        cell_id = None
        for c in u.iter("mxCell"):
            cell_id = c.get("id") or u_id
            if cell_id:
                break
        if cell_id:
            # 合并（同 id 多次出现时后者覆盖前者）
            if cell_id not in cellid_to_params:
                cellid_to_params[cell_id] = dict(params)
            else:
                cellid_to_params[cell_id].update(params)
    return cellid_to_params


def build_parent_map(root: ET.Element):
    parent = {}
    for c in root.iter("mxCell"):
        cid = c.get("id")
        pid = c.get("parent")
        if cid:
            parent[cid] = pid
    return parent


def extract_instance_label(root: ET.Element) -> dict:
    """
    instance labels are typically:
      mxCell style contains 'dftsIP_instanceLabel=1'
      parent is IP cell
      value is instance name
    """
    inst_map = {}
    for c in root.iter("mxCell"):
        style = c.get("style", "")
        st = parse_style(style)
        if is_truthy(st.get("dftsIP_instanceLabel", "0")):
            parent = c.get("parent")
            val = clean_cell_value(c.get("value", "") or "")
            if parent and val:
                inst_map[parent] = val
    return inst_map


def find_owner_ip_id(cell_id: str, ips: dict, parent_map: dict):
    """
    pin cell 有时 parent 不是 chipBody，而是中间 group。
    向上爬 parent 链，直到找到 ip_id in ips。
    """
    cur = parent_map.get(cell_id)
    hops = 0
    while cur and hops < 30:
        if cur in ips:
            return cur
        cur = parent_map.get(cur)
        hops += 1
    return None


def extract_ips_pins_edges(root: ET.Element):
    inst_map = extract_instance_label(root)
    user_params_map = extract_userobject_params(root)
    parent_map = build_parent_map(root)

    ips = {}          # ip_id -> IPBlock
    pins = {}         # pin_id -> Pin
    edges = []        # (edge_id, source_pin_id, target_pin_id)

    # 1) IP blocks (chip body)
    for c in root.iter("mxCell"):
        if c.get("vertex") != "1":
            continue
        style = c.get("style", "")
        st = parse_style(style)
        if not is_truthy(st.get("dftsIP_chipBody", "0")):
            continue

        ip_id = c.get("id")
        if not ip_id:
            continue

        ip_type = (st.get("dftsIP_type", "") or "").strip()
        inst = inst_map.get(ip_id, clean_cell_value(c.get("value", "") or ""))

        params = user_params_map.get(ip_id, {})
        ips[ip_id] = IPBlock(ip_id, ip_type, inst, params=params)

    # 2) Pins
    # pin label cell: dftsIP_pin_label=1, parent is pin_id
    pin_label_map = {}
    for c in root.iter("mxCell"):
        if c.get("vertex") != "1":
            continue
        style = c.get("style", "")
        st = parse_style(style)
        if is_truthy(st.get("dftsIP_pin_label", "0")):
            parent = c.get("parent")
            name = clean_cell_value(c.get("value", "") or "")
            if parent:
                pin_label_map[parent] = name

    # pin cell: dftsIP_pin=1
    for c in root.iter("mxCell"):
        if c.get("vertex") != "1":
            continue
        style = c.get("style", "")
        st = parse_style(style)
        if not is_truthy(st.get("dftsIP_pin", "0")):
            continue

        pin_id = c.get("id")
        if not pin_id:
            continue

        # owner ip id: parent might not be chipBody
        ip_id = c.get("parent")
        if ip_id not in ips:
            ip_id = find_owner_ip_id(pin_id, ips, parent_map)
        if not ip_id or ip_id not in ips:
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
    for c in root.iter("mxCell"):
        if c.get("edge") != "1":
            continue
        eid = c.get("id")
        src = c.get("source")
        tgt = c.get("target")
        if not src or not tgt:
            continue
        if src in pins and tgt in pins:
            edges.append((eid, src, tgt))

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

    # virtual edges inside IP:
    virt = []
    by_ip = defaultdict(list)
    for pid, p in pins.items():
        by_ip[p.ip_id].append(pid)

    for ip_id, plist in by_ip.items():
        in_pins = [pid for pid in plist
                   if pins[pid].direction == "input" and is_data_pin_type(pins[pid].pin_type)]
        out_pins = [pid for pid in plist
                    if pins[pid].direction == "output" and is_data_pin_type(pins[pid].pin_type)]
        for i in in_pins:
            for o in out_pins:
                add_edge(i, o)
                virt.append((i, o))

    return adj, radj, pin_wires, virt


# ----------------------------
# Path helpers
# ----------------------------

def pins_to_ip_path(pin_path, pins):
    ip_path = []
    last_ip = None
    for pid in pin_path:
        ip_id = pins[pid].ip_id
        if last_ip != ip_id:
            ip_path.append((ip_id, pins[pid].ip_inst, pins[pid].ip_type))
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


def make_ip_obj(ip_id: str, ips: dict):
    ip = ips[ip_id]
    return {
        "type": ip.ip_type,
        "instance_name": ip.inst,
        "params": dict(ip.params or {}),
    }


def make_ip_obj_by_inst(inst: str, inst2id: dict, ips: dict, fallback_type: str = ""):
    ip_id = inst2id.get(inst)
    if ip_id and ip_id in ips:
        return make_ip_obj(ip_id, ips)
    return {
        "type": fallback_type,
        "instance_name": inst,
        "params": {},
    }


def gather_upstream_ip_chain_from_input_pin(radj, pins, start_input_pin,
                                            stop_ip_types=None, max_steps=80):
    """
    从 INPUT pin 向上游找：返回上游 ip_id 链（closest first）
    """
    stop_ip_types = set(stop_ip_types or [])
    chain = []
    cur = start_input_pin
    visited = {cur}
    steps = 0

    while steps < max_steps:
        steps += 1
        preds = radj.get(cur, [])
        if not preds:
            break
        pre = preds[0]
        if pre in visited:
            break
        visited.add(pre)

        ip_id = pins[pre].ip_id
        ip_type = pins[pre].ip_type
        if ip_type in stop_ip_types:
            break

        if not chain or chain[-1] != ip_id:
            chain.append(ip_id)
        cur = pre

    return chain


def follow_downstream_ip_chain_from_pin(adj, pins, start_pin,
                                        stop_ip_types=None, max_steps=120):
    """
    从某个 pin 向下游走，返回 ip_id 链（不包含 stop_ip_types）
    """
    stop_ip_types = set(stop_ip_types or [])
    chain = []
    cur = start_pin
    visited = {cur}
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

        ip_id = pins[nxt].ip_id
        ip_type = pins[nxt].ip_type
        if ip_type in stop_ip_types:
            break

        if not chain or chain[-1] != ip_id:
            chain.append(ip_id)
        cur = nxt

    return chain


# ----------------------------
# Datapath search
# ----------------------------

def list_entry_exit_pins(pins):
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


def find_shortest_path_blocking_ip_types(adj, start, goal, pins, blocked_ip_types=None):
    """
    BFS: 找 start->goal 的最短 pin path，并且禁止穿过 blocked_ip_types（除非是 goal）
    """
    blocked_ip_types = set(blocked_ip_types or [])
    q = deque([start])
    prev = {start: None}
    while q:
        u = q.popleft()
        if u == goal:
            break
        for v in adj.get(u, []):
            if v in prev:
                continue
            if v != goal and pins[v].ip_type in blocked_ip_types:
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


def make_datapath_object(pin_path, pins, ips, adj, radj, order_mode="auto"):
    ip_path = pins_to_ip_path(pin_path, pins)

    dp = OrderedDict()
    dp["pin_path"] = [pin_info(pid, pins) for pid in pin_path]
    dp["ip_path"] = [ip_info(ip_id, ips) for ip_id, _, _ in ip_path]
    dp["order"] = build_order_structure(
        ip_path, pins, ips, adj, radj, pin_path, mode=order_mode)
    dp["connections"] = OrderedDict()
    return dp


# ----------------------------
# Order construction (instance-object format)
# ----------------------------

def build_order_structure(main_ip_path, pins, ips, adj, radj, main_pin_path, mode="auto"):
    """
    输出格式统一为：
      "inst_name": { "type": "...", "instance_name": "...", "params": {...}, ... }

    DATAPATH0（含 host/receiver/mux/scanhost/outputpipeline）使用用户想要的 preferred 顺序；
    其他 datapath 默认按 ip_path 出现顺序。
    """
    inst2id = {ip.inst: ip_id for ip_id, ip in ips.items()}

    # 用于识别主路径边，给 ExtraOutputPath 排除主干
    used_edges = set()
    for i in range(len(main_pin_path) - 1):
        used_edges.add((main_pin_path[i], main_pin_path[i + 1]))

    # 判断是否像 DATAPATH0
    ip_types_in_path = [t for _, _, t in main_ip_path]
    is_main_like = ("ssn_host_interface" in ip_types_in_path and
                    "ssn_receiver1xpipeline" in ip_types_in_path and
                    "ssn_multiplexer" in ip_types_in_path and
                    "ssn_scanhost" in ip_types_in_path and
                    "ssn_outputpipeline" in ip_types_in_path)

    if mode == "auto":
        mode = "main" if is_main_like else "linear"

    order = OrderedDict()

    def put_ip(ip_id):
        obj = make_ip_obj(ip_id, ips)
        order[obj["instance_name"]] = obj
        return obj

    def add_smux_secondary(mux_obj):
        mux_inst = mux_obj["instance_name"]
        # 找 mux 的 secondary_bus_data_in pin
        sec_pin = None
        for pid, p in pins.items():
            if p.ip_inst == mux_inst and p.ip_type == "ssn_multiplexer" and p.direction == "input" and p.name == "secondary_bus_data_in":
                sec_pin = pid
                break
        if not sec_pin:
            return

        chain_ip_ids = gather_upstream_ip_chain_from_input_pin(
            radj, pins, sec_pin,
            stop_ip_types={"ssn_slave_interface"},
            max_steps=80,
        )
        if not chain_ip_ids:
            return

        # 你示例里只需要最靠近的那一级（通常是 ssn_pipeline_inst_1）
        first_ip_id = chain_ip_ids[0]
        child_obj = make_ip_obj(first_ip_id, ips)
        mux_obj["smux_secondary"] = OrderedDict([
            (child_obj["instance_name"], child_obj)
        ])

    def add_extra_output_path(rx_obj):
        rx_inst = rx_obj["instance_name"]
        rx_type = rx_obj["type"]

        # 收集 receiver 的所有 data output pins
        out_pins = [pid for pid, p in pins.items()
                    if p.ip_inst == rx_inst and p.ip_type == rx_type and
                    p.direction == "output" and is_data_pin_type(p.pin_type)]
        branches = []

        for op in out_pins:
            for v in adj.get(op, []):
                # 跳过主路径上的那条边
                if (op, v) in used_edges:
                    continue

                # 从 v 开始下游走，直到遇到 slave_interface 停止
                chain_ip_ids = []
                # 先把 v 对应 ip 放进去（如果不是 slave）
                if pins[v].ip_type != "ssn_slave_interface":
                    chain_ip_ids.append(pins[v].ip_id)

                # 然后继续走
                cur = v
                visited = {op, v}
                steps = 0
                while steps < 120:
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
                    if not chain_ip_ids or chain_ip_ids[-1] != ip_id:
                        chain_ip_ids.append(ip_id)
                    cur = nxt

                if not chain_ip_ids:
                    continue

                # 分支 dict：全部用 “instance -> object”
                b = OrderedDict()
                for ip_id in chain_ip_ids:
                    child = make_ip_obj(ip_id, ips)
                    b[child["instance_name"]] = child
                branches.append(b)

        if branches:
            rx_obj["ExtraOutputPath"] = branches

    if mode == "main":
        # 先把 main_ip_path 去重（按 ip_id）
        uniq = []
        seen = set()
        for ip_id, inst, typ in main_ip_path:
            if ip_id in seen:
                continue
            seen.add(ip_id)
            uniq.append((ip_id, inst, typ))

        # preferred 顺序（按你之前的期望）
        preferred_types = [
            "ssn_host_interface",
            "ssn_outputpipeline",
            "ssn_scanhost",
            "ssn_multiplexer",
            "ssn_receiver1xpipeline",
        ]

        # type -> first ip_id
        first_by_type = {}
        for ip_id, inst, typ in uniq:
            if typ and typ not in first_by_type:
                first_by_type[typ] = ip_id

        # 按 preferred 放
        for typ in preferred_types:
            ip_id = first_by_type.get(typ)
            if not ip_id:
                continue
            obj = put_ip(ip_id)
            if obj["type"] == "ssn_multiplexer":
                add_smux_secondary(obj)
            if obj["type"] == "ssn_receiver1xpipeline":
                add_extra_output_path(obj)

        # 再补充其它（如果有）
        for ip_id, inst, typ in uniq:
            if typ in preferred_types:
                continue
            obj = make_ip_obj(ip_id, ips)
            if obj["instance_name"] not in order:
                order[obj["instance_name"]] = obj

    else:
        # linear：按 ip_path 出现顺序输出（instance 为 key，天然支持重复 type）
        seen_inst = set()
        for ip_id, inst, typ in main_ip_path:
            obj = make_ip_obj(ip_id, ips)
            if obj["instance_name"] in seen_inst:
                continue
            seen_inst.add(obj["instance_name"])
            order[obj["instance_name"]] = obj

        # 如果里面恰好也有 mux/receiver，也补一下（不会伤害）
        for k, v in list(order.items()):
            if v["type"] == "ssn_multiplexer":
                add_smux_secondary(v)
            if v["type"] == "ssn_receiver1xpipeline":
                add_extra_output_path(v)

    return order


# ----------------------------
# Main parse
# ----------------------------

def parse_drawio(xml_path: str):
    root = load_drawio_root(xml_path)
    ips, pins, edges = extract_ips_pins_edges(root)
    adj, radj, pin_wires, virt = build_pin_graph(ips, pins, edges)

    dprint(
        f"[DP] IPS count={len(ips)} PORTS count={len(pins)} EDGES count={len(edges)}")

    # 1) DATAPATH0: host entry -> host exit
    entry_pins, exit_pins = list_entry_exit_pins(pins)
    dprint(f"[DP] ENTRY_PIN_IDS={entry_pins}")
    dprint(f"[DP] EXIT_PIN_IDS={exit_pins}")
    if not entry_pins or not exit_pins:
        raise ValueError("No host entry/exit pins found")

    ep = entry_pins[0]
    xp = exit_pins[0]

    # 主路径允许穿过所有（除了 slave 作为中间点）
    main_pin_path = find_shortest_path_blocking_ip_types(
        adj, ep, xp, pins,
        blocked_ip_types={"ssn_slave_interface"}  # 不让 slave 当中间点
    )
    if not main_pin_path:
        raise ValueError("No main datapath found from host in -> host out")

    out = OrderedDict()
    out["DATAPATH0"] = make_datapath_object(
        main_pin_path, pins, ips, adj, radj, order_mode="main")
    out["DATAPATH0"]["connections"]["entry_pins"] = [pins[ep].name]
    out["DATAPATH0"]["connections"]["exit_pins"] = [pins[xp].name]

    # 2) Slave-to-slave segments: 过滤掉你说不需要的那种“绕回主链”的长路径
    slave_in, slave_out = list_slave_boundary_pins(pins)

    # 阻止 segment 穿过主链模块（这样 DATAPATH2 那种包含 host/mux/receiver 的就不会出现）
    blocked_for_segments = {
        "ssn_host_interface",
        "ssn_receiver1xpipeline",
        "ssn_multiplexer",
        "ssn_scanhost",
        "ssn_outputpipeline",
        # 同时也不允许 slave 当中间点
        "ssn_slave_interface",
    }

    segs = []
    for so in slave_out:
        best = None
        best_len = 10**9
        for si in slave_in:
            if pins[so].ip_id == pins[si].ip_id:
                continue
            path = find_shortest_path_blocking_ip_types(
                adj, so, si, pins,
                blocked_ip_types=blocked_for_segments
            )
            if path and len(path) < best_len:
                best = (so, si, path)
                best_len = len(path)
        if best:
            segs.append(best)

    # Deduplicate by (start_inst, end_inst)
    seen_seg = set()
    seg_paths = []
    for so, si, path in segs:
        key = (pins[so].ip_inst, pins[si].ip_inst)
        if key in seen_seg:
            continue
        seen_seg.add(key)
        seg_paths.append((so, si, path))

    # sort stable
    seg_paths.sort(key=lambda x: (pins[x[0]].ip_inst, pins[x[1]].ip_inst))

    idx = 1
    for so, si, path in seg_paths:
        name = f"DATAPATH{idx}"
        dpobj = make_datapath_object(
            path, pins, ips, adj, radj, order_mode="linear")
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
