#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from typing import Dict, Any, List, Tuple, Optional, Set, DefaultDict
import xml.etree.ElementTree as ET
import argparse
import base64
import zlib
import urllib.parse
import re
import html
import json
import sys
from collections import defaultdict, deque


# =============================================================================
# 0) utils
# =============================================================================

def strip_html(s: Optional[str]) -> str:
    """drawio 里 value/label 往往带 html / 转义，这里清理成纯文本。"""
    if not s:
        return ""
    txt = html.unescape(s)
    txt = re.sub(r"(?i)<br\s*/?>", "\n", txt)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = txt.replace("\xa0", " ").replace("&nbsp;", " ")
    txt = re.sub(r"\r\n|\r", "\n", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt.strip()


def parse_style_kv(style: Optional[str]) -> Dict[str, str]:
    """
    drawio mxCell 的 style 是 k=v;k=v;...，这里解析成 dict。
    注意：有些 style 里会出现重复 key 或奇怪格式，这里只做最常见的处理。
    """
    if not style:
        return {}
    out: Dict[str, str] = {}
    for p in style.split(";"):
        p = p.strip()
        if not p or "=" not in p:
            continue
        k, v = p.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def dprint(enabled: bool, *a: Any) -> None:
    if enabled:
        print("[DP]", *a, file=sys.stderr)


# =============================================================================
# 1) robust drawio loader
# =============================================================================

def load_drawio_root(xml_path: str) -> ET.Element:
    """
    支持两类：
      - 直接是 mxGraphModel（未压缩）
      - mxfile/diagram（压缩或未压缩）
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()

    # 已经是 mxGraphModel
    if root.tag == "mxGraphModel":
        return root

    # 常见：<mxfile><diagram>...</diagram></mxfile>
    if root.tag == "mxfile":
        diag = root.find("diagram")
        if diag is None:
            return root  # 兜底
        txt = (diag.text or "").strip()
        if not txt:
            return root

        # 未压缩：diagram 里就是 xml 字符串
        if txt.lstrip().startswith("<"):
            return ET.fromstring(txt)

        # 压缩：通常是 urlencoded(base64(deflate(xml)))
        data = urllib.parse.unquote(txt)
        raw = base64.b64decode(data)

        # drawio 常用 raw deflate(-15)
        try:
            decomp = zlib.decompress(raw, -15)
        except zlib.error:
            decomp = zlib.decompress(raw)

        xml = decomp.decode("utf-8")
        return ET.fromstring(xml)

    return root


# =============================================================================
# 2) parse drawio -> ips / ports / wires
# =============================================================================

def build_indexes(root: ET.Element) -> Tuple[Dict[str, ET.Element], Dict[str, List[str]]]:
    """
    cells_by_id: id -> mxCell
    children_by_parent: parent_id -> [child_id...]
    """
    cells_by_id: Dict[str, ET.Element] = {}
    children_by_parent: Dict[str, List[str]] = defaultdict(list)

    for cell in root.iter("mxCell"):
        cid = cell.get("id")
        if not cid:
            continue
        cells_by_id[cid] = cell
        par = cell.get("parent")
        if par:
            children_by_parent[par].append(cid)

    return cells_by_id, children_by_parent


def parse_drawio(xml_path: str, debug: bool = False) -> Dict[str, Any]:
    """
    返回：
      ips[ip_id]   = {type,title,instance,ports:[pid...]}
      ports[pid]   = {ip_id,name,io,dir,pin_type}
      wires        = [{id, source_pin, target_pin}]
    """
    root = load_drawio_root(xml_path)
    cells_by_id, children_by_parent = build_indexes(root)

    ips: Dict[str, Dict[str, Any]] = {}
    ports: Dict[str, Dict[str, Any]] = {}
    wires: List[Dict[str, Any]] = []

    # 2.1 IP 主体：vertex=1 且不是 pin；类型来自 style dftsIP_type
    for cid, cell in cells_by_id.items():
        if cell.get("vertex") != "1":
            continue
        st = parse_style_kv(cell.get("style"))
        if st.get("dftsIP_pin") == "1":
            continue

        ip_type = (st.get("dftsIP_type") or "").strip().lower()
        if not ip_type:
            continue

        ips[cid] = {
            "type": ip_type,
            "title": strip_html(cell.get("value")),
            "instance": "",
            "ports": [],
        }

    # 2.2 instance label（子 label：dftsIP_instanceLabel=1）
    for ip_id in list(ips.keys()):
        for ch_id in children_by_parent.get(ip_id, []):
            ch = cells_by_id.get(ch_id)
            if ch is None:
                continue
            st = parse_style_kv(ch.get("style"))
            if st.get("dftsIP_instanceLabel") == "1" or st.get("instanceLabel") == "1":
                v = strip_html(ch.get("value"))
                if v:
                    ips[ip_id]["instance"] = v
                    break

    # 2.3 pins：vertex=1 且 style dftsIP_pin=1
    for pid, cell in cells_by_id.items():
        if cell.get("vertex") != "1":
            continue
        st = parse_style_kv(cell.get("style"))
        if st.get("dftsIP_pin") != "1":
            continue

        ip_id = cell.get("parent") or ""
        if not ip_id:
            continue
        if ip_id not in ips:
            ips[ip_id] = {"type": "", "title": "", "instance": "", "ports": []}

        # pin name 在 pin 的子 label：dftsIP_pin_label=1 或 label shape
        pin_name = ""
        for ch_id in children_by_parent.get(pid, []):
            ch = cells_by_id.get(ch_id)
            if ch is None:
                continue
            ch_st = parse_style_kv(ch.get("style"))
            if ch_st.get("dftsIP_pin_label") == "1" or ch_st.get("shape") == "label":
                v = strip_html(ch.get("value"))
                if v:
                    pin_name = v
                    break

        # input/output (可能有拼写错：ouput)
        pin_io = (st.get("dftsIP_pin_direction") or "").strip().lower()
        pin_dir = (st.get("dftsIP_pin_location")
                   or st.get("portDir") or "").strip().lower()
        pin_type = (st.get("dftsIP_pinType") or "").strip().lower()

        ports[pid] = {
            "ip_id": ip_id,
            "name": pin_name,
            "io": pin_io,
            "dir": pin_dir,
            "pin_type": pin_type,
        }
        ips[ip_id]["ports"].append(pid)

    # 2.4 wires（edge=1）
    edge_cells = [c for c in cells_by_id.values() if c.get("edge") == "1"]
    dprint(debug, f"FOUND raw edge cells: {len(edge_cells)}")

    for cell in edge_cells:
        eid = cell.get("id") or ""
        src = cell.get("source")
        tgt = cell.get("target")
        if not eid or not src or not tgt:
            continue
        wires.append({"id": eid, "source_pin": src, "target_pin": tgt})

    dprint(
        debug, f"IPS count={len(ips)} PORTS count={len(ports)} EDGES count={len(wires)}")
    return {"ips": ips, "ports": ports, "wires": wires}


# =============================================================================
# 3) Rules
# =============================================================================

def default_rules() -> Dict[str, Any]:
    """
    你只需要改这里扩展新 IP 类型的“虚拟直通”。
    """
    return {
        "debug": True,

        # entry/exit pin 名字（完全匹配，大小写不敏感）
        "entry_pin_names": ["ssn_bus_data_in[15:0]"],
        "exit_pin_names": ["ssn_bus_data_out[15:0]"],

        # 禁止某些类型生成 IP 内直通（避免“最短路”吞掉真实 datapath）
        "virtual_edge_disable_types": {
            "ssn_slave_interface",
        },

        # IP 内部虚拟连线：让 datapath 可以穿过模块（input pin -> output pin）
        "virtual_edges_by_type": {
            "ssn_receiver1xpipeline": [("bus_data_in", "bus_data_out")],
            "ssn_pipeline": [("bus_data_in", "bus_data_out")],
            "ssn_scanhost": [("bus_data_in", "bus_data_out")],
            "ssn_outputpipeline": [("bus_data_in", "bus_data_out")],
            "ssn_multiplexer": [
                ("master_bus_data_in", "bus_data_out"),
                ("secondary_bus_data_in", "bus_data_out"),
            ],

            # 未来扩展
            "ssn_fifo": [("bus_data_in", "bus_data_out")],
            "ssn_busfrequencydivider": [("bus_data_in", "bus_data_out")],
            "ssn_busfrequencymultiplier": [("bus_data_in", "bus_data_out")],
        },

        # sMux 定义
        "smux_type": "ssn_multiplexer",
        "smux_master_pin": "master_bus_data_in",
        "smux_secondary_pin": "secondary_bus_data_in",
        "smux_out_pin": "bus_data_out",

        # secondary / branch 回溯停止类型（遇到就停，且不把 stop 节点写进结果）
        "branch_stop_types": {
            "ssn_slave_interface",
        },

        # predecessor 选择优先级（越小越优先）
        "pred_priority": {
            "ssn_multiplexer": 0,
            "ssn_pipeline": 1,
            "ssn_busfrequencymultiplier": 2,
            "ssn_busfrequencydivider": 2,
            "ssn_fifo": 3,
            "ssn_receiver1xpipeline": 4,
            "sub_core": 9,
        },

        "max_hops": 1024,
        "max_branch_hops": 128,
    }


# =============================================================================
# 4) build graphs
# =============================================================================

def build_graphs(parsed: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    debug = bool(rules.get("debug", False))
    ips = parsed["ips"]
    ports = parsed["ports"]
    wires = parsed["wires"]

    pin_next: DefaultDict[str, List[str]] = defaultdict(list)
    pin_prev: DefaultDict[str, List[str]] = defaultdict(list)

    # wire edges：正常 output->input；若 input->output 则翻转
    # 注意：你图里可能有拼写错误 ouput，这里就不依赖严格等于 output
    def is_out(x: str) -> bool:
        return x == "output" or x == "ouput"  # 兼容你日志里的拼写

    def is_in(x: str) -> bool:
        return x == "input"

    wire_debug_rows: List[str] = []
    for w in wires:
        sp = w["source_pin"]
        tp = w["target_pin"]

        s_meta = ports.get(sp, {})
        t_meta = ports.get(tp, {})
        s_io = (s_meta.get("io") or "").lower()
        t_io = (t_meta.get("io") or "").lower()

        src_pin, tgt_pin = sp, tp
        flipped = False

        if is_out(s_io) and is_in(t_io):
            pass
        elif is_in(s_io) and is_out(t_io):
            flipped = True
            src_pin, tgt_pin = tp, sp
        else:
            # input->input / output->output / unknown：不翻转，但仍建边（方便 debug）
            pass

        pin_next[src_pin].append(tgt_pin)
        pin_prev[tgt_pin].append(src_pin)

        wire_debug_rows.append(
            f"{ips.get(s_meta.get('ip_id',''),{}).get('type','?')} "
            f"{ips.get(s_meta.get('ip_id',''),{}).get('instance',s_meta.get('ip_id',''))} "
            f"{s_meta.get('name','')}({s_io}) -> "
            f"{ips.get(t_meta.get('ip_id',''),{}).get('type','?')} "
            f"{ips.get(t_meta.get('ip_id',''),{}).get('instance',t_meta.get('ip_id',''))} "
            f"{t_meta.get('name','')}({t_io}) flipped={flipped}"
        )

    dprint(debug, f"PIN-WIRES count={len(wires)} (show up to 80)")
    for row in wire_debug_rows[:80]:
        dprint(debug, " ", row)

    # virtual edges
    disable_types: Set[str] = set(
        rules.get("virtual_edge_disable_types", set()))
    virt_by_type: Dict[str, List[Tuple[str, str]]] = dict(
        rules.get("virtual_edges_by_type", {}))

    virtual_edges: List[Tuple[str, str, str]] = []
    for ip_id, ip in ips.items():
        t = (ip.get("type") or "").lower()
        if not t or t in disable_types:
            continue
        pairs = virt_by_type.get(t, [])
        if not pairs:
            continue

        name2pid: Dict[str, str] = {}
        for pid in ip.get("ports", []):
            pname = ports.get(pid, {}).get("name", "")
            if pname:
                name2pid[pname] = pid

        for in_name, out_name in pairs:
            in_pid = name2pid.get(in_name, "")
            out_pid = name2pid.get(out_name, "")
            if not in_pid or not out_pid:
                continue
            pin_next[in_pid].append(out_pid)
            pin_prev[out_pid].append(in_pid)
            virtual_edges.append((in_pid, out_pid, ip_id))

    dprint(debug, f"VIRTUAL-EDGES count={len(virtual_edges)} (show up to 80)")
    for a, b, ip_id in virtual_edges[:80]:
        dprint(
            debug,
            f"  virt {ips.get(ip_id,{}).get('instance',ip_id)}({ips.get(ip_id,{}).get('type','')}): "
            f"{ports.get(a,{}).get('name','')} -> {ports.get(b,{}).get('name','')}"
        )

    # ip-level incoming map：target_ip -> [(source_ip, label(target_pin_name), target_pin_id)]
    ip_in_prev: DefaultDict[str,
                            List[Tuple[str, str, str]]] = defaultdict(list)
    # ip-level outgoing wires：source_ip -> [(source_pin_id, target_pin_id)]
    ip_out_wires: DefaultDict[str, List[Tuple[str, str]]] = defaultdict(list)

    for w in wires:
        sp, tp = w["source_pin"], w["target_pin"]
        sip = ports.get(sp, {}).get("ip_id")
        tip = ports.get(tp, {}).get("ip_id")
        if not sip or not tip:
            continue

        label = (ports.get(tp, {}).get("name") or "").strip()
        ip_in_prev[tip].append((sip, label, tp))
        ip_out_wires[sip].append((sp, tp))

    return {
        "pin_next": pin_next,
        "pin_prev": pin_prev,
        "ip_in_prev": ip_in_prev,
        "ip_out_wires": ip_out_wires,
    }


# =============================================================================
# 5) datapath builder (reverse traversal + smux_secondary + ExtraOutputPath)
# =============================================================================

def parse_datapath(parsed: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    debug = bool(rules.get("debug", False))
    max_hops = int(rules.get("max_hops", 1024))
    max_branch_hops = int(rules.get("max_branch_hops", 128))

    graphs = build_graphs(parsed, rules)
    ips = parsed["ips"]
    ports = parsed["ports"]
    pin_next = graphs["pin_next"]
    pin_prev = graphs["pin_prev"]
    ip_in_prev = graphs["ip_in_prev"]
    ip_out_wires = graphs["ip_out_wires"]

    entry_pin_names = [x.lower() for x in rules.get("entry_pin_names", [])]
    exit_pin_names = [x.lower() for x in rules.get("exit_pin_names", [])]

    smux_type = (rules.get("smux_type") or "").lower()
    smux_master_pin = (rules.get("smux_master_pin")
                       or "master_bus_data_in").lower()
    smux_secondary_pin = (rules.get("smux_secondary_pin")
                          or "secondary_bus_data_in").lower()
    smux_out_pin = (rules.get("smux_out_pin") or "bus_data_out").lower()

    branch_stop_types: Set[str] = set(rules.get("branch_stop_types", set()))
    prio: Dict[str, int] = dict(rules.get("pred_priority", {}))

    def ip_type(ip_id: str) -> str:
        return (ips.get(ip_id, {}).get("type") or "").lower()

    def ip_name(ip_id: str) -> str:
        return ips.get(ip_id, {}).get("instance") or ips.get(ip_id, {}).get("title") or ip_id

    def prio_of_pin(pid: str) -> int:
        ip_id = ports.get(pid, {}).get("ip_id", "")
        return prio.get(ip_type(ip_id), 999)

    # 找 entry/exit pins
    entry_pins: List[str] = []
    exit_pins: List[str] = []
    for pid, meta in ports.items():
        nm = (meta.get("name") or "").lower()
        if nm in entry_pin_names:
            entry_pins.append(pid)
        if nm in exit_pin_names:
            exit_pins.append(pid)

    dprint(debug, f"ENTRY_PIN_NAMES={entry_pin_names}")
    dprint(debug, f"EXIT_PIN_NAMES={exit_pin_names}")
    dprint(
        debug, f"FOUND entry_pins={len(entry_pins)} exit_pins={len(exit_pins)}")

    if not entry_pins or not exit_pins:
        dprint(debug, "ERROR: entry/exit pins not found.")
        return {"DATAPATH0": {}, "DATAPATH1": {}, "DATAPATH2": {}}

    # --------------------------
    # Reverse BFS：从 exit pin 回溯到 entry pin
    # 关键：如果遇到 smux_out_pin，优先走 master input
    # --------------------------
    start_exit = exit_pins[0]
    goals = set(entry_pins)

    q = deque([start_exit])
    parent: Dict[str, str] = {}
    seen: Set[str] = {start_exit}

    def ordered_preds(u: str, preds: List[str]) -> List[str]:
        # smux 输出 pin：优先 master input
        u_ip = ports.get(u, {}).get("ip_id", "")
        if u_ip and ip_type(u_ip) == smux_type:
            u_name = (ports.get(u, {}).get("name") or "").lower()
            if u_name == smux_out_pin:
                master_pid = None
                for p in preds:
                    if ports.get(p, {}).get("ip_id") == u_ip and (ports.get(p, {}).get("name") or "").lower() == smux_master_pin:
                        master_pid = p
                        break
                if master_pid:
                    preds = [master_pid] + \
                        [x for x in preds if x != master_pid]

        # 再按 ip 类型优先级排序
        return sorted(preds, key=lambda x: prio_of_pin(x))

    found_goal: Optional[str] = None
    steps = 0
    while q and steps < max_hops:
        u = q.popleft()
        if u in goals:
            found_goal = u
            break
        preds = ordered_preds(u, pin_prev.get(u, []))
        for v in preds:  # v 是 predecessor pin
            if v in seen:
                continue
            seen.add(v)
            parent[v] = u
            q.append(v)
        steps += 1

    if not found_goal:
        dprint(debug, "NO PATH found from exit to entry (reverse).")
        return {"DATAPATH0": {}, "DATAPATH1": {}, "DATAPATH2": {}}

    # 还原 pin_path：entry(goal) -> ... -> exit(start_exit)
    pin_path: List[str] = [found_goal]
    while pin_path[-1] != start_exit:
        pin_path.append(parent[pin_path[-1]])

    # ip_path（entry -> exit）
    ip_path: List[str] = []
    for pid in pin_path:
        ip_id = ports.get(pid, {}).get("ip_id", "")
        if not ip_id:
            continue
        if not ip_path or ip_path[-1] != ip_id:
            ip_path.append(ip_id)

    dprint(debug, "FOUND PATH!")
    dprint(debug, f"  pin_path_len={len(pin_path)} ip_path_len={len(ip_path)}")
    if debug:
        for i, ip_id in enumerate(ip_path):
            dprint(debug, f"    [{i}] {ip_type(ip_id)} : {ip_name(ip_id)}")

    # --------------------------
    # 帮助：拿到 smux 的 master source ip / secondary source ip
    # --------------------------
    def smux_sources(smux_ip: str) -> Tuple[Optional[str], Optional[str]]:
        incoming = ip_in_prev.get(smux_ip, [])

        master_srcs = [sip for (sip, lbl, _) in incoming if (
            lbl or "").lower() == smux_master_pin]
        sec_srcs = [sip for (sip, lbl, _) in incoming if (
            lbl or "").lower() == smux_secondary_pin]

        master_ip = master_srcs[0] if master_srcs else None
        sec_ip = sec_srcs[0] if sec_srcs else None
        return master_ip, sec_ip

    # --------------------------
    # upstream chain（ip-level）：从 start_ip 往上游走（靠近 smux -> 更上游）
    # stop_set：遇到集合里的 ip 就停止（不包含该节点）
    # stop_types：遇到类型就停止（不包含该节点）
    # --------------------------
    def collect_up_chain(start_ip: str,
                         stop_set: Set[str],
                         stop_types: Set[str],
                         limit: int) -> List[str]:
        chain: List[str] = []
        cur = start_ip
        hops = 0
        seen_local: Set[str] = set()

        while cur and hops < limit:
            if cur in stop_set:
                break
            t = ip_type(cur)
            if t in stop_types:
                break
            if cur in seen_local:
                break
            chain.append(cur)
            seen_local.add(cur)
            hops += 1

            preds = [p for (p, _, _) in ip_in_prev.get(cur, [])]
            if not preds:
                break
            cur = sorted(preds, key=lambda x: prio.get(ip_type(x), 999))[0]

        return chain

    # --------------------------
    # forward branch walker（pin-level）：用于 ExtraOutputPath
    # 从某个“分支进入的 input pin”沿 datapath 往前走，直到 stop_types
    # --------------------------
    def follow_forward_from_pin(start_pin: str,
                                stop_types: Set[str],
                                limit: int) -> List[str]:
        chain: List[str] = []
        cur_pin = start_pin
        hops = 0
        seen_pin: Set[str] = set()

        while cur_pin and hops < limit:
            if cur_pin in seen_pin:
                break
            seen_pin.add(cur_pin)

            ip_id = ports.get(cur_pin, {}).get("ip_id", "")
            if not ip_id:
                break

            t = ip_type(ip_id)
            if t in stop_types:
                break

            if not chain or chain[-1] != ip_id:
                chain.append(ip_id)

            nxts = pin_next.get(cur_pin, [])
            if not nxts:
                break

            # 分支走向如果有多个 next，按 target ip priority 选一个（足够满足你现在“抽一条代表路径”）
            cur_pin = sorted(nxts, key=lambda p: prio_of_pin(p))[0]
            hops += 1

        return chain

    # --------------------------
    # build order：按你要求，从 output 往前（exit side -> upstream）
    # - 普通 ip： "type": "instance"
    # - sMux：     "ssn_multiplexer": {name, smux_secondary:{...}}
    # - ExtraOutputPath：挂在主链 IP 的对象里
    # --------------------------
    # reverse list：exit->...->entry（用于 order 输出）
    ip_rev = list(reversed(ip_path))

    # forward next map：用于判断“哪个 wire 是主链”
    next_ip: Dict[str, str] = {}
    for i in range(len(ip_path) - 1):
        next_ip[ip_path[i]] = ip_path[i + 1]

    # 主链上每个 ip 的“上游集合”（从 entry 到该 ip）——用于 secondary 的 LCA stop
    # 这里用一个更直接的：对某个 smux，master upstream chain 用 collect_up_chain(master_src, stop_types)
    order: Dict[str, Any] = {}

    for ip_id in ip_rev:
        t = ip_type(ip_id)

        if t == smux_type:
            blk: Dict[str, Any] = {"name": ip_name(ip_id)}

            master_src, sec_src = smux_sources(ip_id)
            master_chain: List[str] = []
            if master_src:
                master_chain = collect_up_chain(
                    start_ip=master_src,
                    stop_set=set(),
                    stop_types=branch_stop_types,   # master 回溯也别穿过 slave（可按需改）
                    limit=max_branch_hops
                )
            master_set = set(master_chain) | {
                master_src} if master_src else set()

            if sec_src:
                sec_chain = collect_up_chain(
                    start_ip=sec_src,
                    stop_set=master_set,            # **关键：遇到 master 交点就停**
                    stop_types=branch_stop_types,   # **关键：遇到 slave 就停**
                    limit=max_branch_hops
                )
                if sec_chain:
                    sd: Dict[str, str] = {}
                    for sid in sec_chain:
                        sd[ip_type(sid)] = ip_name(sid)
                    blk["smux_secondary"] = sd

            order[t] = blk
        else:
            order[t] = ip_name(ip_id)

    # --------------------------
    # ExtraOutputPath：
    # 对主链（entry->exit）每个 ip，看它的 outgoing wires
    # 除了那条指向 next_ip 的，其余视为分支
    # 分支往前跟到 slave(stop_types) 就挂到该 ip 的 ExtraOutputPath
    # --------------------------
    for ip_id in ip_path:  # forward order
        out_wires = ip_out_wires.get(ip_id, [])
        main_next = next_ip.get(ip_id)

        for sp, tp in out_wires:
            tip = ports.get(tp, {}).get("ip_id", "")
            # 主链那条不算 ExtraOutputPath
            if main_next and tip == main_next:
                continue

            branch_chain = follow_forward_from_pin(
                start_pin=tp,
                stop_types=branch_stop_types,
                limit=max_branch_hops
            )
            if not branch_chain:
                continue

            key = ip_type(ip_id)
            if key not in order:
                continue

            # 把 string 变成 object，方便挂 ExtraOutputPath
            if isinstance(order[key], str):
                order[key] = {"name": ip_name(ip_id)}

            order[key].setdefault("ExtraOutputPath", [])
            ed: Dict[str, str] = {}
            for bid in branch_chain:
                ed[ip_type(bid)] = ip_name(bid)
            order[key]["ExtraOutputPath"].append(ed)

    # pin_path dump
    pin_path_dump: List[Dict[str, Any]] = []
    for pid in pin_path:
        ip_id = ports.get(pid, {}).get("ip_id", "")
        pin_path_dump.append({
            "pin_id": pid,
            "pin_name": ports.get(pid, {}).get("name", ""),
            "pin_io": ports.get(pid, {}).get("io", ""),
            "ip": ip_name(ip_id),
            "ip_type": ip_type(ip_id),
        })

    ip_path_dump = [{
        "ip_id": ip_id,
        "ip": ip_name(ip_id),
        "ip_type": ip_type(ip_id),
    } for ip_id in ip_path]

    return {
        "DATAPATH0": {
            "pin_path": pin_path_dump,
            "ip_path": ip_path_dump,
            "order": order,
            "connections": {
                "entry_pins": rules.get("entry_pin_names", []),
                "exit_pins": rules.get("exit_pin_names", []),
            }
        },
        "DATAPATH1": {},
        "DATAPATH2": {},
    }


# =============================================================================
# 6) CLI
# =============================================================================

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", help="drawio xml file path")
    ap.add_argument("--entry", action="append", default=None,
                    help="entry pin name (can repeat). if omitted, use default_rules().entry_pin_names")
    ap.add_argument("--exit", action="append", default=None,
                    help="exit pin name (can repeat). if omitted, use default_rules().exit_pin_names")
    ap.add_argument("--no-debug", action="store_true",
                    help="disable debug print")
    args = ap.parse_args()

    rules = default_rules()
    if args.entry:
        rules["entry_pin_names"] = args.entry
    if args.exit:
        rules["exit_pin_names"] = args.exit
    if args.no_debug:
        rules["debug"] = False

    parsed = parse_drawio(args.xml, debug=bool(rules.get("debug", False)))
    out = parse_datapath(parsed, rules)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
