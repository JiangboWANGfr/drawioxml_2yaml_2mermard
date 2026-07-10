from __future__ import annotations

from typing import Dict, Any, List, Tuple, Optional, Set
import xml.etree.ElementTree as ET
import re
import html
from collections import defaultdict, deque
import sys

# =============================================================================
# 0) 通用工具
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


def width_from(lbl: str) -> Optional[int]:
    """从 'SSN_BUS_DATA_OUT[31:0]' 解析位宽。"""
    m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl or "")
    if not m:
        return None
    msb, lsb = int(m.group(1)), int(m.group(2))
    return abs(msb - lsb) + 1


def infer_kind(pin_name: str, pin_type: str) -> str:
    """
    端口类别推断：data/clock/enable/scan...
    主要为了调试输出更清楚；datapath 里我们一般只关心 data path。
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

    if "clock" in name or "clk" in name:
        return "clock"
    if "scan" in name:
        return "scan"
    if name == "en" or name.endswith("_en") or "enable" in name:
        return "enable"
    return "data"

# =============================================================================
# 1) 解析 drawio XML：建立 IP/PORT/WIRE 三张表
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


def parse_drawio(xml_path: str, debug: bool = True) -> Dict[str, Any]:
    """
    返回：
      ips[ip_id] = {type,title,instance,ports:[pid...]}
      ports[pid] = {ip_id,name,io,dir,pin_type,kind}
      wires = [{id, source_pin, target_pin, ...}]
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()
    cells_by_id, children_by_parent = build_indexes(root)

    def dprint(*a):
        if debug:
            print("[DP]", *a, file=sys.stderr)

    ips: Dict[str, Dict[str, Any]] = {}
    ports: Dict[str, Dict[str, Any]] = {}
    wires: List[Dict[str, Any]] = []

    # -------------------------------------------------------------------------
    # 1.1 收集所有“IP主体”mxCell：vertex=1 且不是 pin
    #     IP 的类型在 style 里：dftsIP_type=xxxx
    # -------------------------------------------------------------------------
    for cid, cell in cells_by_id.items():
        if cell.get("vertex") != "1":
            continue
        st = parse_style_kv(cell.get("style"))
        if st.get("dftsIP_pin") == "1":
            continue  # pin 不是 IP

        ip_type = (st.get("dftsIP_type") or "").strip().lower()
        if not ip_type:
            continue

        ips[cid] = {
            "type": ip_type,
            "title": strip_html(cell.get("value")),
            "instance": "",
            "ports": [],
        }

    # -------------------------------------------------------------------------
    # 1.2 从子 label 上补 instance（style: dftsIP_instanceLabel=1）
    # -------------------------------------------------------------------------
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

    # -------------------------------------------------------------------------
    # 1.3 收集 pin：vertex=1 且 style 里 dftsIP_pin=1
    #     pin 的名字在 pin 的子 label 上：dftsIP_pin_label=1
    #     pin 的逻辑方向在 dftsIP_pin_direction: input/output
    # -------------------------------------------------------------------------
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
            # 万一 parent 没被识别成 IP，建个 placeholder，防止崩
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
                  or "").strip().lower()   # input/output
        # west/east/...
        pin_dir = (st.get("dftsIP_pin_location")
                   or st.get("portDir") or "").strip().lower()

        pin_type = (st.get("dftsIP_pinType") or "").strip().lower()
        kind = infer_kind(pin_name, pin_type)

        ports[pid] = {
            "ip_id": ip_id,
            "name": pin_name,
            "io": pin_io,     # 逻辑方向 input/output
            "dir": pin_dir,   # 物理位置 west/east/...
            "pin_type": pin_type,
            "kind": kind,
        }
        ips[ip_id]["ports"].append(pid)

    # -------------------------------------------------------------------------
    # 1.4 收集 wire（mxCell edge=1）
    #     注意：drawio edge 的 label 常常是空的，所以不要依赖 edge label。
    # -------------------------------------------------------------------------
    edge_cells = [c for c in cells_by_id.values() if c.get("edge") == "1"]
    dprint(f"FOUND raw edge cells: {len(edge_cells)}")

    for cell in edge_cells:
        eid = cell.get("id") or ""
        src = cell.get("source")
        tgt = cell.get("target")
        if not eid or not src or not tgt:
            continue

        wires.append({
            "id": eid,
            "source_pin": src,
            "target_pin": tgt,
        })

    dprint(
        f"IPS count={len(ips)} PORTS count={len(ports)} EDGES count={len(wires)}")
    return {"ips": ips, "ports": ports, "wires": wires}

# =============================================================================
# 2) Rules：所有“从哪里开始/结束/虚拟连线/展开 sMux/优先级/前缀”等都在这里
# =============================================================================


def default_rules() -> Dict[str, Any]:
    """
    你未来要加 ssn_fifo / ssn_bfd / ssn_bfm，只需要改这里，不用动算法。
    """
    return {
        "debug": True,

        # ------------------------------------------------------------
        # datapath 的入口/出口：用 pin 名字匹配（比 type 匹配更稳定）
        #
        # 你的图里：interface 上有
        #   ssn_to_bus_data_in   (input)
        #   ssn_from_bus_data_out(output)
        # 你想找的 datapath 就是 “to -> ... -> from”
        # ------------------------------------------------------------
        "entry_pin_names": ["ssn_to_bus_data_in"],
        "exit_pin_names": ["ssn_from_bus_data_out"],

        # ------------------------------------------------------------
        # 哪些 IP 类型不要生成“内部直通”的 virtual edge
        #
        # 关键点：如果 ssn_slave_interface 里生成了 to->from 的直通，
        # BFS 会永远选最短路（只在一个 IP 内），导致 order 里没有 sMux。
        # ------------------------------------------------------------
        "virtual_edge_disable_types": {
            "ssn_slave_interface",
        },

        # ------------------------------------------------------------
        # virtual edges（IP 内部的“数据从哪个 input pin 到哪个 output pin”）
        #
        # 这是“datapath 能穿过一个模块”的核心。
        # 以后加 ssn_fifo/ssn_bfd/ssn_bfm：就在这里加它们的 pin 对即可。
        #
        # 说明：
        #  - 对大多数 pipeline/fifo 这类模块：bus_data_in -> bus_data_out
        #  - sMux：master_bus_data_in/secondary_bus_data_in -> bus_data_out
        #  - scanhost：通常 bus_data_in -> bus_data_out；如果你想支持 scan 分支，
        #             可以额外加 to_scan_in -> from_scan_out 等（可选）
        # ------------------------------------------------------------
        "virtual_edges_by_type": {
            "sub_core": [
                ("edt_channel_in", "edt_channel_out"),
            ],
            "ssn_receiver1xpipeline": [
                ("bus_data_in", "bus_data_out"),
            ],
            "ssn_pipeline": [
                ("bus_data_in", "bus_data_out"),
            ],
            "ssn_scanhost": [
                ("bus_data_in", "bus_data_out"),
                # 下面是可选：如果你希望 scanhost 还能把 scan 路也打通
                ("bus_data_in", "from_scan_out"),
                ("to_scan_in", "bus_data_out"),
                ("to_scan_in", "from_scan_out"),
            ],
            "ssn_outputpipeline": [
                ("bus_data_in", "bus_data_out"),
            ],
            "ssn_multiplexer": [
                ("master_bus_data_in", "bus_data_out"),
                ("secondary_bus_data_in", "bus_data_out"),
            ],

            # 未来扩展示例（你后面问的 ssn_fifo / ssn_bfd / ssn_bfm）
            "ssn_fifo": [("bus_data_in", "bus_data_out")],
            "ssn_busfrequencydivider": [("bus_data_in", "bus_data_out")],
            "ssn_busfrequencymultiplier": [("bus_data_in", "bus_data_out")],
        },

        # ------------------------------------------------------------
        # sMux 展开规则：识别哪个类型是 sMux，以及它的两个输入 pin 名字
        # ------------------------------------------------------------
        "smux_type": "ssn_multiplexer",
        "smux_master_pin": "master_bus_data_in",
        "smux_secondary_pin": "secondary_bus_data_in",
        "smux_out_pin": "bus_data_out",

        # ------------------------------------------------------------
        # upstream 回溯的 stop types：展开 secondary/master 时遇到这些就停
        # （按你的业务需要调）
        # ------------------------------------------------------------
        "branch_stop_types": {
            "ssn_slave_interface",
        },

        # ------------------------------------------------------------
        # predecessor 选择优先级：当一个节点有多个上游时选哪个
        # 数字越小优先级越高
        # ------------------------------------------------------------
        "pred_priority": {
            "ssn_multiplexer": 0,
            "ssn_pipeline": 1,
            "ssn_busfrequencymultiplier": 2,
            "ssn_busfrequencydivider": 2,
            "ssn_fifo": 3,
            "sub_core": 9,
        },

        # ------------------------------------------------------------
        # 输出 order key 的前缀映射（只是让输出更像你原来的格式）
        # ------------------------------------------------------------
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

        # 防止死循环
        "max_hops": 256,
        "max_branch_hops": 64,
    }

# =============================================================================
# 3) 建图：pin-level directed graph + ip-level helper graph（用于 sMux 展开）
# =============================================================================


def build_graphs(parsed: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    debug = bool(rules.get("debug", True))

    ips = parsed["ips"]
    ports = parsed["ports"]
    wires = parsed["wires"]

    def dprint(*a):
        if debug:
            print("[DP]", *a, file=sys.stderr)

    # -------------------------------------------------------------------------
    # 3.1 pin-wire edges：方向是 “output pin -> input pin”
    #     但你 xml 里偶尔会出现 input->input 这种不合规的连接（比如你 log 里 wire[10]）
    #     我们：
    #       - 正常情况：output -> input
    #       - 异常情况：如果两边都是 input 或都是 output，我们仍然建一条边，但打上 flipped=True
    #         仅用于调试定位（因为图画错了/方向标注错了/你想当作无向）
    # -------------------------------------------------------------------------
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

        # 理想情况：output -> input
        if s_io == "output" and t_io == "input":
            pass
        # 如果反过来了：input -> output，我们翻转一下，仍按 output->input 建边
        elif s_io == "input" and t_io == "output":
            flipped = True
            src_pin, tgt_pin = tp, sp
        else:
            # input->input 或 output->output：不确定你的意图
            # 这里不翻转，但仍然建边，方便你从 debug 里看出来哪里画得不合规
            flipped = False

        pin_next[src_pin].append(tgt_pin)
        pin_prev[tgt_pin].append(src_pin)

        # 调试打印行：显示 ip + pin name + io
        sp_ip = ips.get(ports.get(sp, {}).get("ip_id", ""), {}).get(
            "instance") or ports.get(sp, {}).get("ip_id", "")
        tp_ip = ips.get(ports.get(tp, {}).get("ip_id", ""), {}).get(
            "instance") or ports.get(tp, {}).get("ip_id", "")
        sname = ports.get(sp, {}).get("name", "")
        tname = ports.get(tp, {}).get("name", "")
        wire_debug_rows.append(
            f"wire {eid} {ports.get(sp, {}).get('ip_id','')}:{sname}({s_io}) -> {ports.get(tp, {}).get('ip_id','')}:{tname}({t_io}) flipped={flipped}"
        )

    dprint(f"PIN-WIRES count={len(wires)} (show up to 80)")
    for row in wire_debug_rows[:80]:
        dprint(" ", row)

    # -------------------------------------------------------------------------
    # 3.2 virtual edges：IP 内部 pin -> pin
    #     作用：让 BFS 可以穿过一个模块（比如 pipeline 的 data_in 到 data_out）
    #
    #     注意：对某些类型（比如 ssn_slave_interface）我们禁用直通，避免最短路吞掉整条路径。
    # -------------------------------------------------------------------------
    disable_types: Set[str] = set(
        rules.get("virtual_edge_disable_types", set()))
    virt_by_type: Dict[str, List[Tuple[str, str]]] = dict(
        rules.get("virtual_edges_by_type", {}))

    virtual_edges: List[Tuple[str, str, str]] = []  # (pin_in, pin_out, ip_id)

    for ip_id, ip in ips.items():
        t = (ip.get("type") or "").lower()
        if not t or t in disable_types:
            continue
        pairs = virt_by_type.get(t, [])
        if not pairs:
            continue

        # 建立 name->pin_id 映射（同名 pin 理论上不会重复）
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

    # -------------------------------------------------------------------------
    # 3.3 为 sMux 展开准备 ip-level incoming map
    #
    # 关键：不要依赖 edge label（经常为空）。
    # 我们用 “target pin 的名字”作为这条 ip-edge 的 label：
    #   upstream_ip  -->  smux_ip   label = "secondary_bus_data_in"
    # -------------------------------------------------------------------------
    ip_in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(
        list)  # target_ip -> [(source_ip, label), ...]

    for w in wires:
        sp = w["source_pin"]
        tp = w["target_pin"]
        sip = ports.get(sp, {}).get("ip_id")
        tip = ports.get(tp, {}).get("ip_id")
        if not sip or not tip:
            continue

        # label 取 target pin name（这就是区分 master/secondary 的关键）
        label = (ports.get(tp, {}).get("name") or "").strip()
        if not label:
            label = ""  # 允许为空，但 sMux 分支识别依赖它，所以 sMux 的输入 pin 必须命名对

        ip_in_prev[tip].append((sip, label))

    return {
        "ips": ips,
        "ports": ports,
        "pin_next": pin_next,
        "pin_prev": pin_prev,
        "ip_in_prev": ip_in_prev,
    }

# =============================================================================
# 4) Datapath：先找一条“entry pin -> exit pin”的主路径，再在主路径上展开 sMux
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
    pin_prev = graphs["pin_prev"]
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

    # -------------------------------------------------------------------------
    # 4.1 辅助：ip/pin 的取名
    # -------------------------------------------------------------------------
    def ip_type(ip_id: str) -> str:
        return (ips.get(ip_id, {}).get("type") or "").lower()

    def ip_name(ip_id: str) -> str:
        return ips.get(ip_id, {}).get("instance") or ips.get(ip_id, {}).get("title") or ip_id

    def pref(t: str) -> str:
        return prefix.get(t, t or "node")

    # -------------------------------------------------------------------------
    # 4.2 收集 entry pins / exit pins
    # -------------------------------------------------------------------------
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
    if debug:
        dprint("  entry pins sample:", [(ports[p]["name"], ports[p]["ip_id"], ip_name(
            ports[p]["ip_id"])) for p in entry_pins[:5]])
        dprint("  exit  pins sample:", [(ports[p]["name"], ports[p]["ip_id"], ip_name(
            ports[p]["ip_id"])) for p in exit_pins[:5]])

    if not entry_pins or not exit_pins:
        dprint("ERROR: entry/exit pins not found. Check pin names in XML.")
        return {"DATAPATH": {}}

    # -------------------------------------------------------------------------
    # 4.3 BFS 找主路径：entry_pin -> any exit_pin
    #     注意：图是 pin-level directed graph（wire + virtual）
    # -------------------------------------------------------------------------
    def bfs_pin_path(starts: List[str], goals: Set[str]) -> Optional[List[str]]:
        q = deque()
        prev: Dict[str, str] = {}
        seen: Set[str] = set()

        for s in starts:
            q.append(s)
            seen.add(s)

        steps = 0
        while q and steps < max_hops:
            u = q.popleft()
            if u in goals:
                # reconstruct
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
        dprint("Most likely reasons:")
        dprint("  (1) virtual edges accidentally disabled / missing for some IP type")
        dprint("  (2) wire direction wrong (input->input), or pin io not set correctly")
        dprint("  (3) missing wire in xml")
        return {"DATAPATH": {}}

    # -------------------------------------------------------------------------
    # 4.4 pin_path -> ip_path（压缩连续相同 ip）
    # -------------------------------------------------------------------------
    ip_path: List[str] = []
    for pid in pin_path:
        ip_id = ports.get(pid, {}).get("ip_id")
        if not ip_id:
            continue
        if not ip_path or ip_path[-1] != ip_id:
            ip_path.append(ip_id)

    # 位宽：通常从 exit pin 或 entry pin 的 label 解析；这里先用 pin 名称所在 IP instance（你可按需增强）
    width = 0
    # 尝试从 exit pin 所在 ip instance 里解析 [msb:lsb]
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

    # -------------------------------------------------------------------------
    # 4.5 sMux 展开：对主路径上的每个 smux，生成 {name, master, secondary}
    #
    # 思路：
    #   - smux 的 two inputs 不需要从 edge label 推断，直接看“进入 smux 的 ip-edge label”
    #     （我们构建 ip_in_prev 时 label = target pin name）
    #   - master branch：从 master upstream ip 开始一路往上走
    #   - secondary branch：从 secondary upstream ip 开始一路往上走
    #   - LCA（可选）：如果两条线能在某个 ip 汇合，就在那里停止（避免重复）
    #
    # 注意：
    #   - 这是一种“结构抽取”，不要求 master/secondary 必须都在主路径上。
    #   - 即使 BFS 主路径走的是 master，也应该把 secondary 分支抽出来输出。
    # -------------------------------------------------------------------------
    def choose_pred_ip(preds: List[str]) -> Optional[str]:
        if not preds:
            return None
        if len(preds) == 1:
            return preds[0]
        return sorted(preds, key=lambda x: prio.get(ip_type(x), 999))[0]

    def collect_up_chain(start_ip: str, stop_set: Set[str]) -> List[str]:
        """
        从 start_ip 往上游走（近->远），直到：
          - 走到 stop_set 里的节点
          - 或遇到 branch_stop_types
          - 或没上游
          - 或超过 max_branch_hops
        """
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

        # 兜底：如果 label 为空或没匹配上，就把剩余 incoming 当 others
        others = [p for (p, lbl) in incoming if p not in set(
            master_srcs + sec_srcs)]

        master_start = master_srcs[0] if master_srcs else (
            others[0] if others else None)
        sec_start = sec_srcs[0] if sec_srcs else (
            others[1] if len(others) > 1 else None)

        # LCA：用“ip id”找交点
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

        # master branch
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

        # secondary branch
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
            dprint(f"  [sMux-expand] {ip_name(smux_ip)} master_start={ip_name(master_start) if master_start else None} sec_start={ip_name(sec_start) if sec_start else None} lca={ip_name(lca) if lca else None}")

        return blk

    # -------------------------------------------------------------------------
    # 4.6 生成 order：
    #     - 普通 ip：prefix_lvlN: instance
    #     - sMux：sMux_lvlN: {name, master, secondary}
    # -------------------------------------------------------------------------
    order: Dict[str, Any] = {}
    lvl = 0
    for ip_id in ip_path:
        t = ip_type(ip_id)
        if t == smux_type:
            order[f"sMux_lvl{lvl}"] = build_smux_block(ip_id)
        else:
            order[f"{pref(t)}_lvl{lvl}"] = ip_name(ip_id)
        lvl += 1

    # pin_path 输出（调试用，方便你确认到底走了哪些 pin）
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

    ip_path_dump = [{
        "ip_id": ip_id,
        "ip": ip_name(ip_id),
        "ip_type": ip_type(ip_id),
    } for ip_id in ip_path]

    return {
        "DATAPATH": {
            "pin_path": pin_path_dump,
            "ip_path": ip_path_dump,
            "order": order,
            "output_bus_width": width,
            "connections": {
                "entry_pins": rules.get("entry_pin_names", []),
                "exit_pins": rules.get("exit_pin_names", []),
            }
        }
    }

# =============================================================================
# 5) main
# =============================================================================


if __name__ == "__main__":
    import json

    if len(sys.argv) < 2:
        print("Usage: python new_main_debug_full.py <drawio.xml> [--json]")
        sys.exit(1)

    xml_path = sys.argv[1]
    rules = default_rules()

    parsed = parse_drawio(xml_path, debug=bool(rules.get("debug", True)))
    out = parse_datapath(parsed, rules)

    print(json.dumps(out, ensure_ascii=False, indent=2))
