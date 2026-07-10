#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations
from typing import Dict, Any, List, Tuple, Optional, Set
import xml.etree.ElementTree as ET
import re
import html
from collections import defaultdict, deque
import sys
import json

# =============================================================================
# Utils
# =============================================================================


def strip_html(s: Optional[str]) -> str:
    """
    draw.io 的 label/value 可能带 html 或 &#xa; 换行。
    这里统一清洗成纯文本（保留 \n）。
    """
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
    drawio style 字符串形如：k=v;k=v;...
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


def width_from(lbl: str) -> Optional[int]:
    """
    从类似 "SSN_BUS_DATA_OUT[31:0]" 提取 bus width
    """
    m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl or "")
    if not m:
        return None
    msb, lsb = int(m.group(1)), int(m.group(2))
    return abs(msb - lsb) + 1


def infer_kind(pin_name: str, pin_type: str) -> str:
    """
    只是给 pin 做粗分类，方便后续扩展规则。
    """
    pt = (pin_type or "").lower()
    name = (pin_name or "").lower()

    if "clock" in pt or pt.endswith("_clk") or "clk" in pt:
        return "clock"
    if "enable" in pt or pt == "en":
        return "enable"
    if "scan" in pt:
        return "scan"
    if "data" in pt:
        return "data"

    # fallback by name
    if "clock" in name or "clk" in name:
        return "clock"
    if "scan" in name:
        return "scan"
    if name == "en" or name.endswith("_en") or "enable" in name:
        return "enable"
    return "data"

# =============================================================================
# 1) Parse XML -> ips / ports / edges_pin
# =============================================================================


def build_indexes(root: ET.Element) -> Tuple[Dict[str, ET.Element], Dict[str, List[str]], Dict[str, str]]:
    """
    建立三个索引，后续查子节点/父节点很方便。

    cells_by_id: id -> mxCell
    children_by_parent: parent_id -> [child_id...]
    parent_of: child_id -> parent_id
    """
    cells_by_id: Dict[str, ET.Element] = {}
    children_by_parent: Dict[str, List[str]] = {}
    parent_of: Dict[str, str] = {}

    for cell in root.iter("mxCell"):
        cid = cell.get("id")
        if not cid:
            continue
        cells_by_id[cid] = cell
        par = cell.get("parent")
        if par:
            children_by_parent.setdefault(par, []).append(cid)
            parent_of[cid] = par

    return cells_by_id, children_by_parent, parent_of


def collect_userobjects(root: ET.Element) -> Dict[str, Dict[str, Any]]:
    """
    如果你用 <UserObject ...>（或者 <object ...>）包住 IP，
    它通常带 label / dftsIP_type 等属性，这比 mxCell.value 更可靠。
    """
    uos: Dict[str, Dict[str, Any]] = {}
    for tag in ("UserObject", "object"):
        for uo in root.iter(tag):
            uid = uo.get("id")
            if not uid:
                continue
            uos[uid] = {
                "id": uid,
                "label": strip_html(uo.get("label")),
                "type": (uo.get("dftsIP_type") or uo.get("type") or "").strip(),
                "raw_attrib": dict(uo.attrib),
            }
    return uos


def parse_three_tables(xml_path: str, debug: bool = True) -> Dict[str, Any]:
    """
    输出三张表：
      - ips:   ip_id -> {type,title,instance,ports:[pin_ids...],raw...}
      - ports: pin_id -> {ip_id,name,io,pin_type,dir(kind),...}
      - edges: list[ {id, source_pin, target_pin, label, source_ip, target_ip, ...} ]

    注意：
      - edge label 我这里优先用 “target pin name”，因为你 debug 中看到的 label 正是这样来的。
        同时也会把 source/target pin name 都存起来，后续你可以按需要改。
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()

    cells_by_id, children_by_parent, parent_of = build_indexes(root)
    userobjs = collect_userobjects(root)

    ips: Dict[str, Dict[str, Any]] = {}
    ports: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []

    # ----------------------------
    # 1) Build IP table
    # ----------------------------
    # 1.1 优先用 UserObject
    for ip_id, info in userobjs.items():
        ips[ip_id] = {
            "id": ip_id,
            "type": (info.get("type") or "").strip().lower(),
            "title": info.get("label") or "",
            "instance": "",
            "ports": [],
            "raw": info.get("raw_attrib", {}),
        }

    # 1.2 再用 mxCell (vertex=1 且 style 有 dftsIP_type)
    for cid, cell in cells_by_id.items():
        if cell.get("vertex") != "1":
            continue
        st = parse_style_kv(cell.get("style"))
        if st.get("dftsIP_pin") == "1":
            continue  # pin 不是 IP

        t = (st.get("dftsIP_type") or "").strip().lower()
        if not t:
            continue

        if cid not in ips:
            ips[cid] = {
                "id": cid,
                "type": t,
                "title": strip_html(cell.get("value")),
                "instance": "",
                "ports": [],
                "raw": {},
            }
        else:
            if not ips[cid].get("type"):
                ips[cid]["type"] = t
            if not ips[cid].get("title"):
                ips[cid]["title"] = strip_html(cell.get("value"))

    # ----------------------------
    # 2) Fill IP instance label (child mxCell style has dftsIP_instanceLabel=1)
    # ----------------------------
    for ip_id in list(ips.keys()):
        for ch_id in children_by_parent.get(ip_id, []):
            ch = cells_by_id.get(ch_id)
            if ch is None:
                continue
            st = parse_style_kv(ch.get("style"))
            if st.get("dftsIP_instanceLabel") == "1":
                val = strip_html(ch.get("value"))
                if val:
                    ips[ip_id]["instance"] = val
                    break

    # ----------------------------
    # 3) Build PORT table
    # ----------------------------
    # pin: mxCell vertex=1 AND style contains dftsIP_pin=1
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
            # 端口的 parent 没识别到 IP（极少数情况），做 placeholder
            ips[ip_id] = {"id": ip_id, "type": "", "title": "",
                          "instance": "", "ports": [], "raw": {}}

        # pin name 在它的子 label 上：style 有 dftsIP_pin_label=1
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

        pin_io = (st.get("dftsIP_pin_direction")
                  or "").strip().lower()  # input/output
        # west/east/...
        pin_loc = (st.get("dftsIP_pin_location") or "").strip().lower()
        # data_in/data_out/...
        pin_type = (st.get("dftsIP_pinType") or "").strip().lower()

        ports[pid] = {
            "id": pid,
            "ip_id": ip_id,
            "name": pin_name,
            "io": pin_io,            # input/output
            "loc": pin_loc,          # west/east/north/south
            "pin_type": pin_type,    # data_in/clock_in/...
            "kind": infer_kind(pin_name, pin_type),
        }
        ips[ip_id]["ports"].append(pid)

    # ----------------------------
    # 4) Build EDGE table (pin-to-pin wires)
    # ----------------------------
    for eid, cell in cells_by_id.items():
        if cell.get("edge") != "1":
            continue
        src_pin = cell.get("source")
        tgt_pin = cell.get("target")
        if not src_pin or not tgt_pin:
            continue

        # edge label：
        # drawio 里经常没有 edgeLabel cell，但你这个图里“效果上”就是 target pin 的名字。
        # 所以我们同时记录 source_pin_name/target_pin_name，方便你后续按需改策略。
        spn = ports.get(src_pin, {}).get("name", "")
        tpn = ports.get(tgt_pin, {}).get("name", "")

        # 也尝试从 edge 的子节点里读 label（如果存在）
        edge_label = ""
        for ch_id in children_by_parent.get(eid, []):
            ch = cells_by_id.get(ch_id)
            if ch is None:
                continue
            v = strip_html(ch.get("value"))
            if v:
                edge_label = v
                break

        # 如果 xml 没有显式 edge label，就用 target pin name（符合你当前 debug 输出）
        if not edge_label:
            edge_label = tpn or spn or ""

        src_ip = ports.get(src_pin, {}).get("ip_id", "")
        tgt_ip = ports.get(tgt_pin, {}).get("ip_id", "")

        edges.append({
            "id": eid,
            "source_pin": src_pin,
            "target_pin": tgt_pin,
            "source_ip": src_ip,
            "target_ip": tgt_ip,
            "label": edge_label,
            "source_pin_name": spn,
            "target_pin_name": tpn,
        })

    if debug:
        print(f"[DP] FOUND raw edge cells: {len(edges)}", file=sys.stderr)
        print(
            f"[DP] IPS count={len(ips)} PORTS count={len(ports)} EDGES count={len(edges)}", file=sys.stderr)

    return {"ips": ips, "ports": ports, "edges": edges}

# =============================================================================
# 2) Rules: entry/exit by PIN NAME + internal virtual edges by IP type
# =============================================================================


def default_ssn_rules() -> Dict[str, Any]:
    """
    这里把“规则”集中管理，之后你加其他协议/其他 datapath，
    就复制一份 new_rules_xxx()，不用动解析主逻辑。

    你现在的关键点：
      - entry/exit 不是按 IP type，而是按 interface 上特定 pin 名
      - datapath 要走外部连线 + 模块内部虚拟连通
    """
    return {
        "debug": True,
        "max_hops": 256,

        # 你的 interface 上两个关键 pin（都在 ssn_slave_interface 同一个 IP 上）
        "entry_pin_names": {"ssn_to_bus_data_in"},
        "exit_pin_names": {"ssn_from_bus_data_out"},

        # 如果你之后要找 clock path，可以再加 clock 的 entry/exit
        # "entry_clock_pins": {...}
        # "exit_clock_pins": {...}

        # IP 内部虚拟连边规则：ip_type -> list[(from_pin, to_pin)]
        # 这些虚拟边是“模块内部连通”，drawio 不会画出来，但 datapath 必须靠它走通。
        "internal_edges": {
            # pipeline: bus_data_in -> bus_data_out
            "ssn_pipeline": [
                ("bus_data_in", "bus_data_out"),
            ],
            "ssn_receiver1xpipeline": [
                ("bus_data_in", "bus_data_out"),
            ],
            "ssn_outputpipeline": [
                ("bus_data_in", "bus_data_out"),
            ],
            "ssn_scanhost": [
                ("bus_data_in", "bus_data_out"),
                # 如果你还想建 scan 链：("to_scan_in","from_scan_out") 也可以加
            ],
            # sub_core: edt_channel_in -> edt_channel_out
            "sub_core": [
                ("edt_channel_in", "edt_channel_out"),
            ],
            # mux: 两路输入 -> bus_data_out
            "ssn_multiplexer": [
                ("master_bus_data_in", "bus_data_out"),
                ("secondary_bus_data_in", "bus_data_out"),
            ],
        },

        # predecessor 选择优先级（用于后续如果你要做 IP-level order 的特殊选择）
        "ip_priority": {
            "ssn_multiplexer": 0,
            "ssn_pipeline": 1,
            "sub_core": 2,
            "ssn_scanhost": 3,
            "ssn_outputpipeline": 4,
            "ssn_receiver1xpipeline": 5,
            "ssn_slave_interface": 99,
        },

        # 输出 order key 的前缀映射（只是让结果更可读）
        "prefix_map": {
            "ssn_slave_interface": "if",
            "ssn_receiver1xpipeline": "rppl",
            "sub_core": "sub_core",
            "ssn_pipeline": "pp",
            "ssn_multiplexer": "sMux",
            "ssn_scanhost": "sh",
            "ssn_outputpipeline": "op",
        },
    }

# =============================================================================
# 3) Build PIN-level directed graph (wires + internal edges)
# =============================================================================


def build_pin_graph(tables: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    """
    生成 pin-level 有向图：

      节点：pin_id
      边：
        - 外部真实线：source_pin -> target_pin
          如果发现 source_pin io != output 或 target_pin io != input，就尝试自动纠正方向
        - 内部虚拟线：按 rules["internal_edges"] 给每个 ip 增加 pin->pin

    返回：
      {
        "adj": {pin_id: [pin_id...]},
        "wire_edges": [...],        # 真实线（可能被纠正过方向）
        "virtual_edges": [...],     # 虚拟内部边
      }
    """
    DEBUG = bool(rules.get("debug", True))
    ips = tables["ips"]
    ports = tables["ports"]
    edges = tables["edges"]

    def dprint(*a):
        if DEBUG:
            print("[DP]", *a, file=sys.stderr)

    adj: Dict[str, List[str]] = defaultdict(list)
    wire_edges: List[Dict[str, Any]] = []
    virtual_edges: List[Dict[str, Any]] = []

    # ----------------------------
    # A) 外部真实连线（pin-to-pin）
    # ----------------------------
    for e in edges:
        sp = e["source_pin"]
        tp = e["target_pin"]

        sp_io = (ports.get(sp, {}).get("io") or "").lower()
        tp_io = (ports.get(tp, {}).get("io") or "").lower()

        # drawio 的 edge source/target 未必符合逻辑方向（尤其你拖线的时候）
        # 我们用 pin 的 io 来纠正：
        #   若 sp 是 input 且 tp 是 output，则交换
        flipped = False
        if sp_io == "input" and tp_io == "output":
            sp, tp = tp, sp
            sp_io, tp_io = tp_io, sp_io
            flipped = True

        # 如果仍然不是 output->input，我们也允许它存在（因为有些线可能是 clock 或特殊）
        adj[sp].append(tp)
        wire_edges.append({
            "id": e["id"],
            "u": sp,
            "v": tp,
            "label": e.get("label", ""),
            "flipped": flipped,
            "orig_source": e["source_pin"],
            "orig_target": e["target_pin"],
            "u_name": ports.get(sp, {}).get("name", ""),
            "v_name": ports.get(tp, {}).get("name", ""),
            "u_ip": ports.get(sp, {}).get("ip_id", ""),
            "v_ip": ports.get(tp, {}).get("ip_id", ""),
        })

    dprint(f"PIN-WIRES count={len(wire_edges)} (show up to 80)")
    for i, we in enumerate(wire_edges[:80]):
        dprint(
            f"  wire[{i}] {we['id']} "
            f"{we['u_ip']}:{we['u_name']}({ports.get(we['u'],{}).get('io','')})"
            f" -> {we['v_ip']}:{we['v_name']}({ports.get(we['v'],{}).get('io','')}) "
            f"label='{we['label']}' flipped={we['flipped']}"
        )

    # ----------------------------
    # B) 内部虚拟连线（按 rules['internal_edges']）
    # ----------------------------
    internal = rules.get("internal_edges", {}) or {}

    # 为了方便按 pin name 找 pin_id，我们先建每个 ip 的 pin_name->pin_id 映射
    ip_pin_by_name: Dict[str, Dict[str, str]] = defaultdict(dict)
    for pid, pm in ports.items():
        ip_id = pm["ip_id"]
        nm = (pm.get("name") or "").strip()
        if nm:
            ip_pin_by_name[ip_id][nm] = pid

    for ip_id, ipm in ips.items():
        ip_type = (ipm.get("type") or "").lower()
        if ip_type not in internal:
            continue

        name2pid = ip_pin_by_name.get(ip_id, {})
        for (src_name, dst_name) in internal[ip_type]:
            sp = name2pid.get(src_name)
            tp = name2pid.get(dst_name)
            if not sp or not tp:
                # 规则写了，但图里没这个 pin（或拼写不一致）
                dprint(
                    f"VIRTUAL-SKIP ip={ipm.get('instance') or ip_id} type={ip_type}: "
                    f"missing pin '{src_name}' or '{dst_name}'"
                )
                continue

            # 这里我们默认内部连通是“数据方向”（src_name -> dst_name）
            adj[sp].append(tp)
            virtual_edges.append({
                "ip_id": ip_id,
                "ip_type": ip_type,
                "u": sp,
                "v": tp,
                "u_name": src_name,
                "v_name": dst_name,
            })

    dprint(f"VIRTUAL-EDGES count={len(virtual_edges)} (show up to 80)")
    for i, ve in enumerate(virtual_edges[:80]):
        ip_inst = ips.get(ve["ip_id"], {}).get("instance") or ve["ip_id"]
        dprint(
            f"  virt[{i}] {ip_inst}({ve['ip_type']}): {ve['u_name']} -> {ve['v_name']}"
        )

    return {
        "adj": adj,
        "wire_edges": wire_edges,
        "virtual_edges": virtual_edges,
        "ip_pin_by_name": ip_pin_by_name,
    }

# =============================================================================
# 4) Datapath: BFS on PIN graph, then compress to IP order
# =============================================================================


def parse_datapath_pinlevel(tables: Dict[str, Any], pin_graph: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    DEBUG = bool(rules.get("debug", True))
    MAX_HOPS = int(rules.get("max_hops", 256))

    ips = tables["ips"]
    ports = tables["ports"]

    ENTRY_PIN_NAMES: Set[str] = set(x.lower() for x in (
        rules.get("entry_pin_names") or set()))
    EXIT_PIN_NAMES: Set[str] = set(x.lower()
                                   for x in (rules.get("exit_pin_names") or set()))

    PREFIX = rules.get("prefix_map", {}) or {}

    def dprint(*a):
        if DEBUG:
            print("[DP]", *a, file=sys.stderr)

    def ip_type(ip_id: str) -> str:
        return (ips.get(ip_id, {}).get("type") or "").lower()

    def ip_name(ip_id: str) -> str:
        m = ips.get(ip_id, {}) or {}
        return (m.get("instance") or m.get("title") or ip_id)

    def pref(t: str) -> str:
        return PREFIX.get(t, t or "node")

    # 1) 找 entry pins / exit pins
    entry_pins: List[str] = []
    exit_pins: List[str] = []
    for pid, pm in ports.items():
        nm = (pm.get("name") or "").lower()
        if nm in ENTRY_PIN_NAMES:
            entry_pins.append(pid)
        if nm in EXIT_PIN_NAMES:
            exit_pins.append(pid)

    dprint(f"ENTRY_PIN_NAMES={sorted(list(ENTRY_PIN_NAMES))}")
    dprint(f"EXIT_PIN_NAMES={sorted(list(EXIT_PIN_NAMES))}")
    dprint(f"FOUND entry_pins={len(entry_pins)} exit_pins={len(exit_pins)}")
    dprint(
        f"  entry pins sample: {[(ports[p]['name'], ports[p]['ip_id'], ip_name(ports[p]['ip_id'])) for p in entry_pins[:5]]}")
    dprint(
        f"  exit  pins sample: {[(ports[p]['name'], ports[p]['ip_id'], ip_name(ports[p]['ip_id'])) for p in exit_pins[:5]]}")

    if not entry_pins or not exit_pins:
        dprint("ERROR: entry or exit pins not found. Check pin names in rules.")
        return {}

    adj: Dict[str, List[str]] = pin_graph["adj"]

    # 2) 多源 BFS：从所有 entry_pins 同时出发，找到任意一个 exit_pin
    q = deque()
    prev: Dict[str, str] = {}
    prev_edge_kind: Dict[str, str] = {}  # "wire" or "virt" (仅用于 debug)
    dist: Dict[str, int] = {}
    seen: Set[str] = set()

    for sp in entry_pins:
        q.append(sp)
        seen.add(sp)
        dist[sp] = 0

    target: Optional[str] = None
    steps = 0

    while q:
        u = q.popleft()
        if u in set(exit_pins):
            target = u
            break

        du = dist.get(u, 0)
        if du >= MAX_HOPS:
            continue

        for v in adj.get(u, []):
            if v in seen:
                continue
            seen.add(v)
            prev[v] = u
            dist[v] = du + 1
            q.append(v)

        steps += 1
        if steps % 2000 == 0:
            dprint(f"BFS progress: visited={len(seen)} queue={len(q)}")

    if not target:
        # 打印一点“可达集合”的信息，帮助你定位断点
        dprint(f"NO PATH from entry pins to exit pins. visited={len(seen)}")
        # 输出若干可达节点的 pin/ip 信息
        sample = list(seen)[:30]
        dprint("REACHABLE sample pins:")
        for pid in sample:
            dprint(
                f"  pin={ports.get(pid,{}).get('name','')} ip={ip_name(ports.get(pid,{}).get('ip_id',''))}")
        dprint("RESULT: datapaths empty. Usually means:")
        dprint("  (1) internal_edges rules missing for some IP types (can't go input->output inside a block)")
        dprint("  (2) wire direction wrong (pin io not set correctly)")
        dprint("  (3) pin name mismatch in rules")
        return {}

    # 3) 回溯 pin path
    pin_path: List[str] = []
    cur = target
    while True:
        pin_path.append(cur)
        if cur in entry_pins:
            break
        cur = prev[cur]
    pin_path.reverse()

    # 4) 压缩成 IP path（相邻 pin 可能在同一个 ip 内）
    ip_path: List[str] = []
    for pid in pin_path:
        ip_id = ports.get(pid, {}).get("ip_id", "")
        if not ip_id:
            continue
        if not ip_path or ip_path[-1] != ip_id:
            ip_path.append(ip_id)

    # 5) 生成 order（跳过 interface 自己通常更符合你原来 order 的风格）
    #    这里简单策略：去掉开头那个 interface（entry 所在 ip），也去掉最后那个 interface（exit 所在 ip）
    #    但你如果想保留 interface，也可以改。
    order: Dict[str, Any] = {}
    lvl = 0
    for ip_id in ip_path:
        t = ip_type(ip_id)
        k = f"{pref(t)}_lvl{lvl}"
        order[k] = ip_name(ip_id)
        lvl += 1

    # 连接信息（width：从 exit pin 的 ip 的 title/instance 上解析也行，这里简单从 pin name 相关 ip label 解析）
    # 你图里没有 SSN_BUS_DATA_[31:0] 这种 label 也没关系，width 就是 0
    width = 0
    for ip_id in ip_path:
        width = width_from(ip_name(ip_id)) or width
        width = width_from((ips.get(ip_id, {}).get("title") or "")) or width

    res = {
        "pin_path": [
            {
                "pin_id": pid,
                "pin_name": ports.get(pid, {}).get("name", ""),
                "pin_io": ports.get(pid, {}).get("io", ""),
                "ip": ip_name(ports.get(pid, {}).get("ip_id", "")),
                "ip_type": ip_type(ports.get(pid, {}).get("ip_id", "")),
            }
            for pid in pin_path
        ],
        "ip_path": [
            {"ip_id": ip_id, "ip": ip_name(ip_id), "ip_type": ip_type(ip_id)}
            for ip_id in ip_path
        ],
        "order": order,
        "output_bus_width": width,
        "connections": {
            "entry_pins": [ports[p]["name"] for p in entry_pins],
            "exit_pins": [ports[p]["name"] for p in exit_pins],
        },
    }

    dprint("FOUND PATH!")
    dprint(
        f"  pin_path_len={len(pin_path)} ip_path_len={len(ip_path)} width={width}")
    dprint("  IP PATH:")
    for i, ip_id in enumerate(ip_path):
        dprint(f"    [{i}] {ip_type(ip_id)} : {ip_name(ip_id)}")

    return res

# =============================================================================
# main
# =============================================================================


def main():
    if len(sys.argv) < 2:
        print(
            "Usage: python new_main_debug.py <drawio.xml> [--json]", file=sys.stderr)
        sys.exit(1)

    xml_path = sys.argv[1]
    rules = default_ssn_rules()
    DEBUG = bool(rules.get("debug", True))

    tables = parse_three_tables(xml_path, debug=DEBUG)
    pin_graph = build_pin_graph(tables, rules)
    dp = parse_datapath_pinlevel(tables, pin_graph, rules)

    out = {"DATAPATH": dp}

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
