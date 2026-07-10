from __future__ import annotations

from typing import Dict, Any, List, Tuple, Optional, Set
import argparse
import base64
import html
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from collections import defaultdict, deque

# =============================================================================
# 0) 通用工具
# =============================================================================


def strip_html(s: Optional[str]) -> str:
    """drawio 的 value/label 往往带 html / 转义，这里清理成纯文本。"""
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
    """drawio mxCell 的 style 是 k=v;k=v;...，这里解析成 dict。"""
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
    """从 'SSN_BUS_DATA_OUT[31:0]' 解析位宽。"""
    m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl or "")
    if not m:
        return None
    msb, lsb = int(m.group(1)), int(m.group(2))
    return abs(msb - lsb) + 1


def infer_kind(pin_name: str, pin_type: str) -> str:
    """端口类别推断：data/clock/enable/scan...（主要用于调试输出）"""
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

    if "clock" in name or "clk" in name:
        return "clock"
    if "scan" in name:
        return "scan"
    if name == "en" or name.endswith("_en") or "enable" in name:
        return "enable"
    return "data"


# =============================================================================
# 1) 兼容各种 draw.io 存储格式：拿到 mxGraphModel 根节点
# =============================================================================

def _try_parse_xml_fragment(s: str) -> Optional[ET.Element]:
    s = s.strip()
    if not s:
        return None
    try:
        return ET.fromstring(s)
    except Exception:
        return None


def _try_decode_diagram_payload(payload: str) -> Optional[ET.Element]:
    """
    尝试把 <diagram> 的 text 解码成 <mxGraphModel> 元素。
    兼容：
      - 直接就是 xml
      - urlencoded(xml)
      - base64 + zlib(raw deflate)
      - base64 + zlib wrapper / gzip wrapper
    """
    if not payload:
        return None

    # 1) 先做一次 html unescape（有时会有 &lt; 之类）
    payload0 = html.unescape(payload).strip()

    # 2) 如果本来就是 xml
    el = _try_parse_xml_fragment(payload0)
    if el is not None:
        return el

    # 3) url-decode 后再试 xml
    payload1 = urllib.parse.unquote(payload0)
    el = _try_parse_xml_fragment(payload1)
    if el is not None:
        return el

    # 4) base64 decode（有些文件里会有换行/空白）
    b64 = re.sub(r"\s+", "", payload0)
    # 有时 b64 末尾 padding 被省略，补齐
    if len(b64) % 4 != 0:
        b64 = b64 + ("=" * (4 - (len(b64) % 4)))

    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception:
        return None

    # 5) 尝试多种 zlib 解压方式
    #    draw.io 常见：raw deflate -> wbits=-15
    candidates: List[bytes] = []
    for wbits in (-15, 15, 15 + 32):
        try:
            candidates.append(zlib.decompress(raw, wbits))
        except Exception:
            pass

    # 6) 每种解压结果都试：可能还是 urlencoded，也可能直接 xml
    for data in candidates:
        try:
            text = data.decode("utf-8", errors="replace").strip()
        except Exception:
            continue

        # 6.1 直接 xml
        el = _try_parse_xml_fragment(text)
        if el is not None:
            return el

        # 6.2 urlencoded(xml)
        text2 = urllib.parse.unquote(text)
        el = _try_parse_xml_fragment(text2)
        if el is not None:
            return el

    return None


def load_drawio_root(xml_path: str) -> ET.Element:
    """
    返回 mxGraphModel 根节点。
    支持：
      - 文件根就是 mxGraphModel
      - <mxfile><diagram>... 各种编码 ...
      - <diagram> 里直接嵌 mxGraphModel
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()

    # 情况 A：根节点就是 mxGraphModel
    if root.tag == "mxGraphModel":
        return root

    # 情况 B：diagram 内直接嵌 mxGraphModel（作为 child）
    for diagram in root.iter("diagram"):
        for child in list(diagram):
            if child.tag == "mxGraphModel":
                return child

    # 情况 C：diagram.text 需要解码
    diagrams = list(root.iter("diagram"))
    if not diagrams:
        raise ValueError("找不到 <diagram> 节点，可能不是 draw.io 导出的文件。")

    # 一般只用第一页 diagram；你也可以改成遍历所有 diagram
    payload = diagrams[0].text or ""
    decoded = _try_decode_diagram_payload(payload)
    if decoded is None:
        head = (payload or "")[:80].replace("\n", "\\n")
        raise ValueError(
            "无法解码 <diagram>（可能不是标准压缩格式 / 或 diagram 内容为空）。"
            f" diagram.text 前 80 字符: {head!r}"
        )

    # decoded 可能是 <mxGraphModel> 或外层包了 <root>，尽量取 mxGraphModel
    if decoded.tag == "mxGraphModel":
        return decoded
    # 有些解出来是 <mxGraphModel ...>，也可能包了一层
    mgm = decoded.find(".//mxGraphModel")
    if mgm is not None:
        return mgm

    # 再兜底：如果解出来就是 mxGraphModel 的内部 <root>，那也不行
    raise ValueError("解码成功但没有找到 <mxGraphModel> 节点。")


# =============================================================================
# 2) 解析 drawio XML：建立 IP/PORT/WIRE 三张表
# =============================================================================

def build_indexes(mx_root: ET.Element) -> Tuple[Dict[str, ET.Element], Dict[str, List[str]]]:
    """
    cells_by_id: id -> mxCell
    children_by_parent: parent_id -> [child_id...]
    """
    cells_by_id: Dict[str, ET.Element] = {}
    children_by_parent: Dict[str, List[str]] = defaultdict(list)

    for cell in mx_root.iter("mxCell"):
        cid = cell.get("id")
        if not cid:
            continue
        cells_by_id[cid] = cell
        par = cell.get("parent")
        if par:
            children_by_parent[par].append(cid)

    return cells_by_id, children_by_parent


def parse_drawio(xml_path: str, rules: Dict[str, Any]) -> Dict[str, Any]:
    """
    返回：
      ips[ip_id]   = {type,title,instance,ports:[pid...]}
      ports[pid]   = {ip_id,name,io,dir,pin_type,kind}
      wires        = [{id, source_pin, target_pin}]
    """
    debug = bool(rules.get("debug", True))

    def dprint(*a):
        if debug:
            print("[DP]", *a, file=sys.stderr)

    mx_root = load_drawio_root(xml_path)
    cells_by_id, children_by_parent = build_indexes(mx_root)

    ips: Dict[str, Dict[str, Any]] = {}
    ports: Dict[str, Dict[str, Any]] = {}
    wires: List[Dict[str, Any]] = []

    # 2.1 收集 IP 主体：vertex=1 且不是 pin；type 在 style: dftsIP_type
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

    # 2.2 从子 label 上补 instance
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

    # 2.3 收集 pin：vertex=1 且 style: dftsIP_pin=1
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

        # pin name：在 pin 的子 label 上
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
        pin_dir = (st.get("dftsIP_pin_location")
                   or st.get("portDir") or "").strip().lower()
        pin_type = (st.get("dftsIP_pinType") or "").strip().lower()
        kind = infer_kind(pin_name, pin_type)

        ports[pid] = {
            "ip_id": ip_id,
            "name": pin_name,
            "io": pin_io,
            "dir": pin_dir,
            "pin_type": pin_type,
            "kind": kind,
        }
        ips[ip_id]["ports"].append(pid)

    # 2.4 收集 wire（edge=1）
    edge_cells = [c for c in cells_by_id.values() if c.get("edge") == "1"]
    dprint(f"FOUND raw edge cells: {len(edge_cells)}")

    for cell in edge_cells:
        eid = cell.get("id") or ""
        src = cell.get("source")
        tgt = cell.get("target")
        if not eid or not src or not tgt:
            continue
        wires.append({"id": eid, "source_pin": src, "target_pin": tgt})

    dprint(
        f"IPS count={len(ips)} PORTS count={len(ports)} EDGES count={len(wires)}")
    return {"ips": ips, "ports": ports, "wires": wires}


# =============================================================================
# 3) Rules
# =============================================================================

def default_rules() -> Dict[str, Any]:
    return {
        "debug": True,

        "entry_pin_names": ["ssn_bus_data_in[15:0]"],
        "exit_pin_names": ["ssn_bus_data_out[15:0]"],

        # 禁止某些类型生成内部直通，避免 BFS 最短路“吞掉”sMux
        "virtual_edge_disable_types": {
            "ssn_slave_interface",
        },

        "virtual_edges_by_type": {
            "sub_core": [("edt_channel_in", "edt_channel_out")],
            "ssn_receiver1xpipeline": [("bus_data_in", "bus_data_out")],
            "ssn_pipeline": [("bus_data_in", "bus_data_out")],
            "ssn_scanhost": [
                ("bus_data_in", "bus_data_out"),
                ("bus_data_in", "from_scan_out"),
                ("to_scan_in", "bus_data_out"),
                ("to_scan_in", "from_scan_out"),
            ],
            "ssn_outputpipeline": [("bus_data_in", "bus_data_out")],
            "ssn_multiplexer": [
                ("master_bus_data_in", "bus_data_out"),
                ("secondary_bus_data_in", "bus_data_out"),
            ],
            "ssn_fifo": [("bus_data_in", "bus_data_out")],
            "ssn_busfrequencydivider": [("bus_data_in", "bus_data_out")],
            "ssn_busfrequencymultiplier": [("bus_data_in", "bus_data_out")],
        },

        "smux_type": "ssn_multiplexer",
        "smux_master_pin": "master_bus_data_in",
        "smux_secondary_pin": "secondary_bus_data_in",
        "smux_out_pin": "bus_data_out",

        "branch_stop_types": {"ssn_slave_interface"},

        "pred_priority": {
            "ssn_multiplexer": 0,
            "ssn_pipeline": 1,
            "ssn_busfrequencymultiplier": 2,
            "ssn_busfrequencydivider": 2,
            "ssn_fifo": 3,
            "sub_core": 9,
        },

        "prefix_map": {
            "ssn_slave_interface": "if",
            "ssn_receiver1xpipeline": "rppl",
            "ssn_scanhost": "sh",
            "ssn_outputpipeline": "op",
            "ssn_multiplexer": "sMux",
            "ssn_pipeline": "pp",
            "sub_core": "sub_core",
            "ssn_fifo": "fifo",
            "ssn_busfrequencydivider": "bfd",
            "ssn_busfrequencymultiplier": "bfm",
        },

        "max_hops": 256,
        "max_branch_hops": 64,
    }


# =============================================================================
# 4) 建图：pin-level directed graph + ip-level helper graph（用于 sMux 展开）
# =============================================================================

def build_graphs(parsed: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    debug = bool(rules.get("debug", True))
    ips = parsed["ips"]
    ports = parsed["ports"]
    wires = parsed["wires"]

    def dprint(*a):
        if debug:
            print("[DP]", *a, file=sys.stderr)

    pin_next: Dict[str, List[str]] = defaultdict(list)
    pin_prev: Dict[str, List[str]] = defaultdict(list)

    wire_debug_rows: List[str] = []
    for w in wires:
        eid = w["id"]
        sp = w["source_pin"]
        tp = w["target_pin"]
        s_meta = ports.get(sp, {})
        t_meta = ports.get(tp, {})
        s_io = (s_meta.get("io") or "").lower()
        t_io = (t_meta.get("io") or "").lower()

        flipped = False
        src_pin = sp
        tgt_pin = tp

        if s_io == "output" and t_io == "input":
            pass
        elif s_io == "input" and t_io == "output":
            flipped = True
            src_pin, tgt_pin = tp, sp
        else:
            flipped = False

        pin_next[src_pin].append(tgt_pin)
        pin_prev[tgt_pin].append(src_pin)

        sname = ports.get(sp, {}).get("name", "")
        tname = ports.get(tp, {}).get("name", "")

        # ========== 关键修改部分开始 ==========
        # 获取源引脚的IP信息
        s_ip_id = s_meta.get("ip_id", "")
        s_ip = ips.get(s_ip_id, {})
        s_ip_type = s_ip.get("type", "unknown_type")  # IP类型
        # IP名称（优先用instance，没有则用ip_id）
        s_ip_name = s_ip.get("instance", s_ip_id)

        # 获取目标引脚的IP信息
        t_ip_id = t_meta.get("ip_id", "")
        t_ip = ips.get(t_ip_id, {})
        t_ip_type = t_ip.get("type", "unknown_type")  # IP类型
        # IP名称（优先用instance，没有则用ip_id）
        t_ip_name = t_ip.get("instance", t_ip_id)

        sname = s_meta.get("name", "")
        tname = t_meta.get("name", "")

        # 拼接调试日志行，替换硬编码的ip.type/ip.name为实际值
        
        wire_debug_rows.append(
            f"{s_ip_type} {s_ip_name} {sname}({s_io}) -> {t_ip_type} {t_ip_name} {tname}({t_io})"
        )
        # ========== 关键修改部分结束 ==========

    dprint(f"PIN-WIRES count={len(wires)} (show up to 80)")
    for row in wire_debug_rows[:80]:
        dprint(" ", row)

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

        for (in_name, out_name) in pairs:
            in_pid = name2pid.get(in_name, "")
            out_pid = name2pid.get(out_name, "")
            if not in_pid or not out_pid:
                continue
            pin_next[in_pid].append(out_pid)
            pin_prev[out_pid].append(in_pid)
            virtual_edges.append((in_pid, out_pid, ip_id))

    dprint(f"VIRTUAL-EDGES count={len(virtual_edges)} (show up to 80)")
    for (a, b, ip_id) in virtual_edges[:80]:
        ip_inst = ips.get(ip_id, {}).get("instance") or ip_id
        ip_type = ips.get(ip_id, {}).get("type") or ""
        dprint(
            f"  virt {ip_inst}({ip_type}): {ports[a]['name']} -> {ports[b]['name']}")

    # ip-level incoming map（label = target pin name）
    ip_in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for w in wires:
        sp = w["source_pin"]
        tp = w["target_pin"]
        sip = ports.get(sp, {}).get("ip_id")
        tip = ports.get(tp, {}).get("ip_id")
        if not sip or not tip:
            continue
        label = (ports.get(tp, {}).get("name") or "").strip()
        ip_in_prev[tip].append((sip, label))

    return {"ips": ips, "ports": ports, "pin_next": pin_next, "pin_prev": pin_prev, "ip_in_prev": ip_in_prev}


# =============================================================================
# 5) Datapath：先找 entry->exit 主路径，再在主路径上展开 sMux
# =============================================================================

def parse_datapath(parsed: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    debug = bool(rules.get("debug", True))
    max_hops = int(rules.get("max_hops", 256))
    max_branch_hops = int(rules.get("max_branch_hops", 64))

    def dprint(*a):
        if debug:
            print("[DP]", *a, file=sys.stderr)

    graphs = build_graphs(parsed, rules)

    ips = graphs["ips"]
    ports = graphs["ports"]
    pin_next = graphs["pin_next"]
    ip_in_prev = graphs["ip_in_prev"]

    entry_pin_names = [x.lower() for x in rules.get("entry_pin_names", [])]
    exit_pin_names = [x.lower() for x in rules.get("exit_pin_names", [])]

    smux_type = (rules.get("smux_type") or "").lower()
    smux_master_pin = (rules.get("smux_master_pin")
                       or "master_bus_data_in").lower()
    smux_secondary_pin = (rules.get("smux_secondary_pin")
                          or "secondary_bus_data_in").lower()

    branch_stop_types: Set[str] = set(rules.get("branch_stop_types", set()))
    prio: Dict[str, int] = dict(rules.get("pred_priority", {}))
    prefix: Dict[str, str] = dict(rules.get("prefix_map", {}))

    def ip_type(ip_id: str) -> str:
        return (ips.get(ip_id, {}).get("type") or "").lower()

    def ip_name(ip_id: str) -> str:
        return ips.get(ip_id, {}).get("instance") or ips.get(ip_id, {}).get("title") or ip_id

    def pref(t: str) -> str:
        return prefix.get(t, t or "node")

    # 找 entry/exit pins
    entry_pins: List[str] = []
    exit_pins: List[str] = []
    for pid, meta in ports.items():
        nm = (meta.get("name") or "").lower()
        if nm in entry_pin_names:
            entry_pins.append(pid)
        if nm in exit_pin_names:
            exit_pins.append(pid)

    dprint(f"ENTRY_PIN_NAMES={entry_pin_names}")
    dprint(f"EXIT_PIN_NAMES={exit_pin_names}")
    dprint(f"FOUND entry_pins={len(entry_pins)} exit_pins={len(exit_pins)}")
    if not entry_pins or not exit_pins:
        dprint("ERROR: entry/exit pins not found. Check pin names in XML.")
        return {"DATAPATH": {}}

    # BFS：pin-level
    def bfs_pin_path(starts: List[str], goals: Set[str]) -> Optional[List[str]]:
        q = deque()
        prev: Dict[str, str] = {}
        seen: Set[str] = set(starts)
        for s in starts:
            q.append(s)

        steps = 0
        while q and steps < max_hops:
            u = q.popleft()
            if u in goals:
                path = [u]
                while path[-1] in prev:
                    path.append(prev[path[-1]])
                path.reverse()
                return path

            for v in pin_next.get(u, []):
                if v not in seen:
                    seen.add(v)
                    prev[v] = u
                    q.append(v)
            steps += 1
        return None

    pin_path = bfs_pin_path(entry_pins, set(exit_pins))
    if not pin_path:
        dprint("NO PATH found from entry pins to exit pins.")
        return {"DATAPATH": {}}

    # pin_path -> ip_path（压缩连续相同 ip）
    ip_path: List[str] = []
    for pid in pin_path:
        ip_id = ports.get(pid, {}).get("ip_id")
        if not ip_id:
            continue
        if not ip_path or ip_path[-1] != ip_id:
            ip_path.append(ip_id)

    # 位宽（简单兜底：从 ip instance/title 里找 [msb:lsb]）
    width = 0
    for ep in exit_pins:
        w = width_from(ip_name(ports[ep]["ip_id"]))
        if w:
            width = w
            break

    dprint("FOUND PATH!")
    dprint(
        f"  pin_path_len={len(pin_path)} ip_path_len={len(ip_path)} width={width}")
    dprint("  IP PATH:")
    for i, ip_id in enumerate(ip_path):
        dprint(f"    [{i}] {ip_type(ip_id)} : {ip_name(ip_id)}")

    def choose_pred_ip(preds: List[str]) -> Optional[str]:
        if not preds:
            return None
        if len(preds) == 1:
            return preds[0]
        return sorted(preds, key=lambda x: prio.get(ip_type(x), 999))[0]

    def collect_up_chain(start_ip: str, stop_set: Set[str]) -> List[str]:
        chain: List[str] = []
        cur = start_ip
        seen_local: Set[str] = set()
        hops = 0
        while cur and hops < max_branch_hops:
            if cur in stop_set:
                break
            t = ip_type(cur)
            if t in branch_stop_types:
                break
            if cur in seen_local:
                break
            chain.append(cur)
            seen_local.add(cur)
            hops += 1
            preds = [p for (p, _) in ip_in_prev.get(cur, [])]
            cur = choose_pred_ip(preds) if preds else None
        return chain

    def build_smux_block(smux_ip: str) -> Dict[str, Any]:
        blk: Dict[str, Any] = {"name": ip_name(smux_ip)}
        incoming = ip_in_prev.get(smux_ip, [])

        master_srcs = [p for (p, lbl) in incoming if (
            lbl or "").lower() == smux_master_pin]
        sec_srcs = [p for (p, lbl) in incoming if (
            lbl or "").lower() == smux_secondary_pin]
        others = [p for (p, lbl) in incoming if p not in set(
            master_srcs + sec_srcs)]

        master_start = master_srcs[0] if master_srcs else (
            others[0] if others else None)
        sec_start = sec_srcs[0] if sec_srcs else (
            others[1] if len(others) > 1 else None)

        lca: Optional[str] = None
        if master_start and sec_start:
            master_chain = collect_up_chain(master_start, stop_set=set())
            master_set = set(master_chain)
            cur = sec_start
            hops = 0
            while cur and hops < max_branch_hops:
                if cur in master_set:
                    lca = cur
                    break
                preds = [p for (p, _) in ip_in_prev.get(cur, [])]
                cur = choose_pred_ip(preds) if preds else None
                hops += 1

        if master_start:
            stop = {lca} if lca else set()
            chain = collect_up_chain(master_start, stop_set=stop)
            md: Dict[str, Any] = {}
            lvl = 1
            for ip_id in chain:
                md[f"{pref(ip_type(ip_id))}_lvl{lvl}"] = ip_name(ip_id)
                lvl += 1
            if md:
                blk["master"] = md

        if sec_start:
            stop = {lca} if lca else set()
            chain = collect_up_chain(sec_start, stop_set=stop)
            sd: Dict[str, Any] = {}
            lvl = 1
            for ip_id in chain:
                sd[f"{pref(ip_type(ip_id))}_lvl{lvl}"] = ip_name(ip_id)
                lvl += 1
            if sd:
                blk["secondary"] = sd

        if debug:
            dprint(
                f"  [sMux-expand] {ip_name(smux_ip)} "
                f"master_start={ip_name(master_start) if master_start else None} "
                f"sec_start={ip_name(sec_start) if sec_start else None} "
                f"lca={ip_name(lca) if lca else None}"
            )
        return blk

    order: Dict[str, Any] = {}
    lvl = 0
    for ip_id in ip_path:
        t = ip_type(ip_id)
        if t == smux_type:
            order[f"sMux_lvl{lvl}"] = build_smux_block(ip_id)
        else:
            order[f"{pref(t)}_lvl{lvl}"] = ip_name(ip_id)
        lvl += 1

    pin_path_dump: List[Dict[str, Any]] = []
    for pid in pin_path:
        ip_id = ports[pid]["ip_id"]
        pin_path_dump.append({
            "pin_id": pid,
            "pin_name": ports[pid]["name"],
            "pin_io": ports[pid]["io"],
            "ip": ip_name(ip_id),
            "ip_type": ip_type(ip_id),
        })

    ip_path_dump = [{"ip_id": ip_id, "ip": ip_name(
        ip_id), "ip_type": ip_type(ip_id)} for ip_id in ip_path]

    return {
        "DATAPATH": {
            "pin_path": pin_path_dump,
            "ip_path": ip_path_dump,
            "order": order,
            "output_bus_width": width,
            "connections": {"entry_pins": rules.get("entry_pin_names", []), "exit_pins": rules.get("exit_pin_names", [])},
        }
    }


# =============================================================================
# 6) main
# =============================================================================

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", help="draw.io exported .drawio/.xml file")
    ap.add_argument("--no-debug", action="store_true",
                    help="disable debug prints")
    args = ap.parse_args()

    rules = default_rules()
    if args.no_debug:
        rules["debug"] = False

    if rules.get("debug", True):
        print("DEBUG =", rules["debug"], file=sys.stderr)
        print("xml path =", args.xml, file=sys.stderr)

    parsed = parse_drawio(args.xml, rules)
    out = parse_datapath(parsed, rules)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
