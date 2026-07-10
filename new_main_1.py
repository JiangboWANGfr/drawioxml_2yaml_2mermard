from __future__ import annotations
from typing import Dict, Any, List, Tuple, Optional, Set
import xml.etree.ElementTree as ET
import re
import html
from collections import defaultdict, deque
import sys

# -----------------------------------------------------------------------------
# Utils
# -----------------------------------------------------------------------------

def strip_html(s: Optional[str]) -> str:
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
    m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl or "")
    if not m:
        return None
    msb, lsb = int(m.group(1)), int(m.group(2))
    return abs(msb - lsb) + 1


def infer_kind(pin_name: str, pin_type: str) -> str:
    """
    pin_type 优先，其次用名字兜底。
    """
    pt = (pin_type or "").lower()
    name = (pin_name or "").lower()

    if "clock" in pt or pt.endswith("_clk") or "clk" in pt:
        return "clock"
    if "enable" in pt or "en" == pt:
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
    if "en" == name or name.endswith("_en") or "enable" in name:
        return "enable"
    return "data"

# -----------------------------------------------------------------------------
# 1) Parse XML -> three tables (ips / ports / edges_pin)
# -----------------------------------------------------------------------------
# ----------------------------
# Core parser
# ----------------------------
def build_indexes(root: ET.Element) -> Tuple[Dict[str, ET.Element], Dict[str, List[str]], Dict[str, str]]:
    """
    cells_by_id: id -> mxCell element
    children_by_parent: parent_id -> [child_id...]
    parent_of: child_id -> parent_id
    """
    cells_by_id: Dict[str, ET.Element] = {}
    children_by_parent: Dict[str, List[str]] = {}
    parent_of: Dict[str, str] = {}

    for cell in root.iter("mxCell"):
        cid = cell.get("id")
        if not cid:
            # 有些 mxCell（尤其嵌在 UserObject 里的那个主体）可能没有 id
            continue
        cells_by_id[cid] = cell
        par = cell.get("parent")
        if par:
            children_by_parent.setdefault(par, []).append(cid)
            parent_of[cid] = par

    return cells_by_id, children_by_parent, parent_of
# ----------------------------
# Collect UserObjects
# parse id, label, dftsIP_type, ...
# ----------------------------
def collect_userobjects(root: ET.Element) -> Dict[str, Dict[str, Any]]:
    """
    收集 <UserObject ...> 的属性：id、label、dftsIP_type 等。
    """
    uos: Dict[str, Dict[str, Any]] = {}

    # 你的 XML 用的是 <UserObject>，也有人用 <object>，这里一起兼容
    for tag in ("UserObject", "object"):
        for uo in root.iter(tag):
            uid = uo.get("id")
            if not uid:
                continue
            uos[uid] = {
                "id": uid,
                "label": strip_html(uo.get("label")),
                "type": (uo.get("dftsIP_type") or uo.get("type") or "").strip(),
                # 你可能还有 ssh_id / 其它字段，可以顺手保留
                "raw_attrib": dict(uo.attrib),
            }
    return uos

# ----------------------------
# Main function
# parse three tables: IP, PORT, EDGE
# ----------------------------
def parse_three_tables(xml_path: str) -> Dict[str, Any]:
    tree = ET.parse(xml_path)
    root = tree.getroot()

    cells_by_id, children_by_parent, parent_of = build_indexes(root)
    userobjs = collect_userobjects(root)

    ips: Dict[str, Dict[str, Any]] = {}
    ports: Dict[str, Dict[str, Any]] = {}
    edges: Dict[str, Dict[str, Any]] = {}

    # ----------------------------
    # 1) Build IP table
    # ----------------------------
    # 1.1 先用 UserObject 建 IP（最可靠）
    for ip_id, info in userobjs.items():
        ip_type = info.get("type") or ""
        title = info.get("label") or ""
        ips[ip_id] = {
            "type": ip_type,
            "title": title,
            "instance": "",
            "ports": [],
            "raw": info.get("raw_attrib", {}),
        }

    # 1.2 再从 mxCell 里兜底建 IP（没有 UserObject 时）
    for cid, cell in cells_by_id.items():
        if cell.get("vertex") != "1":
            continue
        st = parse_style_kv(cell.get("style"))
        # pin 不是 IP
        if st.get("dftsIP_pin") == "1":
            continue

        t = st.get("dftsIP_type") or st.get("dfts_type") or ""
        if not t:
            continue

        if cid not in ips:
            ips[cid] = {
                "type": t,
                "title": strip_html(cell.get("value")),
                "instance": "",
                "ports": [],
                "raw": {},
            }
        else:
            # 若 UserObject 里没 type/title，这里补上
            if not ips[cid].get("type"):
                ips[cid]["type"] = t
            if not ips[cid].get("title"):
                ips[cid]["title"] = strip_html(cell.get("value"))

    # ----------------------------
    # 2) Fill IP instance name
    # ----------------------------
    # instanceLabel 在子 mxCell 上：style 里有 dftsIP_instanceLabel=1
    for ip_id in list(ips.keys()):
        for ch_id in children_by_parent.get(ip_id, []):
            ch = cells_by_id.get(ch_id)
            if ch is None:
                continue
            st = parse_style_kv(ch.get("style"))
            if st.get("dftsIP_instanceLabel") == "1" or st.get("instanceLabel") == "1":
                val = strip_html(ch.get("value"))
                if val:
                    ips[ip_id]["instance"] = val
                    break

    # ----------------------------
    # 3) Build PORT table
    # ----------------------------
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
            # 端口指向的 parent 没有被识别为 IP，就建个 placeholder
            ips[ip_id] = {"type": "", "title": "",
                          "instance": "", "ports": [], "raw": {}}

        # pin name：一般在子 label 上（dftsIP_pin_label=1）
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

        # 方向/位置
        pin_dir = (st.get("dftsIP_pin_direction")
                   or "").strip()  # input/output
        # west/east/...
        pin_loc = (st.get("dftsIP_pin_location")
                   or st.get("portDir") or "").strip()

        pin_type = (st.get("dftsIP_pinType") or "").strip()
        kind = infer_kind(pin_name, pin_type)

        ports[pid] = {
            "ip_id": ip_id,
            "name": pin_name,
            "dir": pin_loc,                 # 物理位置：west/east/north/south
            "io": pin_dir,                  # 逻辑方向：input/output（你新加的，非常好用）
            "pin_type": pin_type,           # data_in / clock_in / data_out ...
            "kind": kind,                   # data/clock/scan/enable...
        }
        ips[ip_id]["ports"].append(pid)

    # ----------------------------
    # 4) Build EDGE table
    # ----------------------------
    for eid, cell in cells_by_id.items():
        if cell.get("edge") != "1":
            continue
        src = cell.get("source")
        tgt = cell.get("target")
        if not src or not tgt:
            continue

        # edge label：通常是 edge 的子 mxCell（edgeLabel）或者其它子 vertex
        edge_label = ""
        for ch_id in children_by_parent.get(eid, []):
            ch = cells_by_id.get(ch_id)
            if ch is None:
                continue
            v = strip_html(ch.get("value"))
            if v:
                edge_label = v
                break

        src_ip = ports.get(src, {}).get("ip_id", "")
        tgt_ip = ports.get(tgt, {}).get("ip_id", "")

        edges[eid] = {
            "id": eid,
            "source_pin": src,
            "target_pin": tgt,
            "source_ip": src_ip,
            "target_ip": tgt_ip,
            "label": edge_label,
        }

    return {"ips": ips, "ports": ports, "edges": edges}

# -----------------------------------------------------------------------------
# 2) Build ctx for datapath (IP-level graph)
# -----------------------------------------------------------------------------
def build_ctx_from_three_tables(tables: Dict[str, Any]) -> Dict[str, Any]:
    ips: Dict[str, Dict[str, Any]] = tables["ips"]
    ports: Dict[str, Dict[str, Any]] = tables["ports"]
    edges_pin = tables["edges"]
    if isinstance(edges_pin, dict):
        edge_iter = edges_pin.values()
    else:
        edge_iter = edges_pin

    # convert pin-edge -> ip-edge, keep label + pins
    edges_ip: List[Dict[str, Any]] = []
    for e in edge_iter:
        sp = e["source_pin"]
        tp = e["target_pin"]
        sip = e.get("source_ip") or ports.get(sp, {}).get("ip_id")
        tip = e.get("target_ip") or ports.get(tp, {}).get("ip_id")
        if not sip or not tip:
            continue
        edges_ip.append({
            "id": e.get("id") or "",   # 你的 edges dict key 是 eid，里面没存 id 也行
            "source": sip,
            "target": tip,
            "label": e.get("label") or "",
            "source_pin": sp,
            "target_pin": tp,
        })


    def get_type(nid: str) -> str:
        return (ips.get(nid, {}).get("type") or "").strip().lower()

    def get_label(nid: str) -> str:
        return (ips.get(nid, {}).get("title") or nid).strip()

    def get_pretty_label(nid: str) -> str:
        # prefer instance name if present, else title
        inst = (ips.get(nid, {}).get("instance") or "").strip()
        if inst:
            return inst
        return get_label(nid)

    def get_node_attr(nid: str) -> Dict[str, Any]:
        return ips.get(nid, {}).get("raw", {}) or {}

    return {
        "ips": ips,
        "ports": ports,
        "edges": edges_ip,            # IP-level edges
        "get_type": get_type,
        "get_label": get_label,
        "get_pretty_label": get_pretty_label,
        "get_node_attr": get_node_attr,
    }

# -----------------------------------------------------------------------------
# 3) Rules (NO alias layer; directly use new dftsIP_type values)
# -----------------------------------------------------------------------------
def default_ssn_rules() -> Dict[str, Any]:
    """
    把“从哪里开始/结束、哪些类型 stop、哪个是 smux”等都放这里。
    以后加其他规则，就再写一个 new_rules()。
    """
    return {
        "debug": True,
        "loop_max_back_hops": 64,

        # entry/exit: 你可以改成你真正的 ssn_bus_data_out / ssn_bus_data_in
        # 如果你现在的 OUT/IN 也是一种 IP（UserObject），就填它的 dftsIP_type
        "entry_types": {"ssn_slave_interface"},
        "exit_types": {"ssn_slave_interface"},

        # 主路径里遇到哪个类型要展开成 sMux block
        "smux_type": "ssn_multiplexer",

        # sMux 的两路识别依赖 edge label（你 JS 里 pin 名也是这个）
        "smux_master_edge_label": "master_bus_data_in",
        "smux_secondary_edge_label": "secondary_bus_data_in",

        # 分支回溯停止类型：遇到这些就不再往上找
        # 注意：这里写的都是新类型 (dftsIP_type)
        "branch_stop_types": {
            "ssn_outputpipeline",
            "ssn_scanhost",
            "ssn_receiver1xpipeline",
            "ssn_bus_data_in",
            "ssn_bus_data_out",
        },

        # 选择 predecessor 时的优先级（也是新类型）
        # 数字越小越优先
        "pred_priority": {
            "ssn_multiplexer": 0,
            "ssn_pipeline": 1,
            "ssn_busfrequencymultiplier": 2,
            "ssn_busfrequencydivider": 2,
            "ssn_fifo": 3,
        },

        # 输出 key 前缀映射（只是让 YAML 更好看；也全部用新类型）
        "prefix_map": {
            "ssn_scanhost": "sh",
            "ssn_outputpipeline": "op",
            "ssn_receiver1xpipeline": "rppl",
            "ssn_multiplexer": "sMux",
            "ssn_pipeline": "pp",
            "ssn_fifo": "fifo",
            "ssn_busfrequencydivider": "bfd",
            "ssn_busfrequencymultiplier": "bfm",
        },
    }

# -----------------------------------------------------------------------------
# 4) Datapath parser (same idea, new types + rules)
# -----------------------------------------------------------------------------
def parse_datapath(ctx: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    DEBUG: bool = bool(rules.get("debug", True))
    MAX_BACK: int = int(rules.get("loop_max_back_hops", 64))

    ENTRY_TYPES: Set[str] = set(rules.get("entry_types", set()))
    EXIT_TYPES: Set[str] = set(rules.get("exit_types", set()))
    BRANCH_STOPS: Set[str] = set(rules.get("branch_stop_types", set()))

    SMUX_TYPE: str = (rules.get("smux_type") or "").lower()
    MASTER_LBL: str = (rules.get("smux_master_edge_label")
                       or "master_bus_data_in").lower()
    SECOND_LBL: str = (rules.get("smux_secondary_edge_label")
                       or "secondary_bus_data_in").lower()

    PRIO: Dict[str, int] = dict(rules.get("pred_priority", {}))
    PREFIX: Dict[str, str] = dict(rules.get("prefix_map", {}))

    edges: List[Dict[str, Any]] = ctx["edges"]
    ips: Dict[str, Dict[str, Any]] = ctx["ips"]
    ports: Dict[str, Dict[str, Any]] = ctx["ports"]

    get_type = ctx["get_type"]
    get_label = ctx["get_label"]
    get_pretty_label = ctx["get_pretty_label"]
    get_node_attr = ctx["get_node_attr"]

    def dprint(*a, **k):
        if DEBUG:
            print("[DP]", *a, file=sys.stderr, **k)

    def ntype(nid: str) -> str:
        return (get_type(nid) or "").lower() or "node"

    def nname(nid: str) -> str:
        return get_pretty_label(nid) or get_label(nid) or nid

    def pref(t: str) -> str:
        return PREFIX.get(t, t or "node")

    def is_smux(nid: str) -> bool:
        return ntype(nid) == SMUX_TYPE

    # adjacency (IP-level)
    in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if s and t:
            in_prev[t].append((s, (e.get("label") or "").strip()))

    def ordered_predecessors(nid: str) -> List[str]:
        return [s for (s, _) in in_prev.get(nid, [])]

    def choose_pred(preds: List[str]) -> Optional[str]:
        if not preds:
            return None
        if len(preds) == 1:
            return preds[0]
        return sorted(preds, key=lambda p: PRIO.get(ntype(p), 999))[0]

    # sMux inputs based on incoming edge labels
    def smux_inputs_master_first(smux_id: str) -> List[str]:
        master, secondary, others = [], [], []
        for s, lbl in in_prev.get(smux_id, []):
            ll = (lbl or "").lower()
            if MASTER_LBL in ll:
                master.append(s)
            elif SECOND_LBL in ll:
                secondary.append(s)
            else:
                others.append(s)

        starts: List[Optional[str]] = []
        starts.append(master[0] if master else (others[0] if others else None))
        if secondary:
            starts.append(secondary[0])
        elif len(others) > 1:
            starts.append(others[1])

        uniq, seen = [], set()
        for x in starts:
            if x and x not in seen:
                uniq.append(x)
                seen.add(x)
        return uniq[:2]

    # near->far chain for LCA
    def collect_up_line_nodes(start_id: str, barrier: set) -> List[str]:
        seq: List[str] = []
        cur, steps, seen_local = start_id, 0, set()
        while cur and cur not in barrier and steps < MAX_BACK:
            if ntype(cur) in BRANCH_STOPS or cur in seen_local:
                break
            seq.append(cur)
            seen_local.add(cur)
            steps += 1
            preds = [p for (p, _) in in_prev.get(cur, []) if p not in barrier]
            if not preds:
                break
            cur = choose_pred(preds)
        return seq

    def walk_branch_with_nested_smux(start_id: str, barrier: set, extra_stop: Set[str]):
        res: List[Tuple[str, Any]] = []
        consumed: Set[str] = set()
        cur, steps, local_seen = start_id, 0, set()

        while cur and cur not in barrier and steps < MAX_BACK:
            if cur in extra_stop:
                break

            t = ntype(cur)
            if t in BRANCH_STOPS or cur in local_seen:
                break

            if is_smux(cur):
                nested_block, _, nested_consumed = build_smux_block_recursive(
                    cur, barrier | local_seen | {cur})
                res.append(("smux", nested_block))
                consumed |= set(nested_consumed)
                break
            else:
                res.append(("node", cur))
                consumed.add(cur)

            local_seen.add(cur)
            steps += 1

            preds = [p for (p, _) in in_prev.get(cur, []) if p not in barrier]
            if not preds:
                break
            cur = choose_pred(preds)

        return res, consumed

    def build_smux_block_recursive(smux_id: str, barrier: set):
        blk: Dict[str, Any] = {"name": nname(smux_id)}
        starts = smux_inputs_master_first(smux_id)

        # LCA between master & secondary
        lca: Optional[str] = None
        avoid_children: Set[str] = set()
        if len(starts) == 2 and starts[0] and starts[1]:
            master_chain = collect_up_line_nodes(
                starts[0], barrier | {smux_id})
            master_set = set(master_chain)

            sec_cur, steps = starts[1], 0
            while sec_cur and sec_cur not in (barrier | {smux_id}) and steps < MAX_BACK:
                if sec_cur in master_set:
                    lca = sec_cur
                    break
                if ntype(sec_cur) in BRANCH_STOPS:
                    break
                preds = [p for (p, _) in in_prev.get(
                    sec_cur, []) if p not in barrier]
                if not preds:
                    break
                sec_cur = choose_pred(preds)
                steps += 1

        if lca and is_smux(lca):
            avoid_children.add(lca)

        sec_dict: Dict[str, Any] = {}
        mst_dict: Dict[str, Any] = {}
        sec_lvl = mst_lvl = 1
        consumed_on_main: Set[str] = set()

        # master
        if len(starts) >= 1 and starts[0]:
            stop_set = {lca} if lca else set()
            items, consumed = walk_branch_with_nested_smux(
                starts[0], barrier | {smux_id}, stop_set)
            consumed_on_main |= consumed
            for kind, payload in items:
                if kind == "node":
                    uid = payload
                    mst_dict[f"{pref(ntype(uid))}_lvl{mst_lvl}"] = nname(uid)
                    mst_lvl += 1
                else:
                    mst_dict[f"smux_lvl{mst_lvl}"] = payload
                    mst_lvl += 1

        # secondary
        if len(starts) >= 2 and starts[1]:
            stop_set = {lca} if lca else set()
            items, consumed = walk_branch_with_nested_smux(
                starts[1], barrier | {smux_id}, stop_set)
            consumed_on_main |= consumed
            for kind, payload in items:
                if kind == "node":
                    uid = payload
                    sec_dict[f"{pref(ntype(uid))}_lvl{sec_lvl}"] = nname(uid)
                    sec_lvl += 1
                else:
                    sec_dict[f"smux_lvl{sec_lvl}"] = payload
                    sec_lvl += 1

        if sec_dict:
            blk["secondary"] = sec_dict
        if mst_dict:
            blk["master"] = mst_dict
        return blk, avoid_children, consumed_on_main

    def build_smux_chain_on_main(path: List[str], i: int, barrier: set):
        cur_smux = path[i]
        cur_block, avoid_children, consumed = build_smux_block_recursive(
            cur_smux, barrier)

        j = i + 1
        # only nest if next on main path is also smux
        if j < len(path) - 1 and ntype(path[j]) == SMUX_TYPE and path[j] not in avoid_children:
            child_block, j2, child_consumed = build_smux_chain_on_main(
                path, j, barrier | set(path[i+1:j+1]))
            cur_block["smux_lvl2"] = child_block
            consumed |= child_consumed
            j = j2
        else:
            j = i
        return cur_block, j, consumed
# -----------------------------------------------------------------------------
    # ---- DEBUG: node summary ----
    if DEBUG:
        type_cnt = defaultdict(int)
        example_by_type = defaultdict(list)
        for ip_id in ips.keys():
            t = ntype(ip_id)
            type_cnt[t] += 1
            if len(example_by_type[t]) < 5:
                example_by_type[t].append(nname(ip_id))
        dprint("NODE TYPES SUMMARY:")
        for t, c in sorted(type_cnt.items(), key=lambda x: (-x[1], x[0])):
            dprint(f"  - {t}: {c}  ex={example_by_type[t]}")

        dprint(
            f"ENTRY_TYPES={sorted(ENTRY_TYPES)} EXIT_TYPES={sorted(EXIT_TYPES)} SMUX_TYPE={SMUX_TYPE}")
        exits = [ip_id for ip_id in ips.keys() if ntype(ip_id) in EXIT_TYPES]
        dprint(f"FOUND {len(exits)} exit nodes: {[nname(x) for x in exits]}")

    # ---- DEBUG: edge summary ----
    if DEBUG:
        dprint(f"IP-EDGES count={len(edges)} (show up to 30)")
        for i, e in enumerate(edges[:30]):
            s, t = e.get("source"), e.get("target")
            dprint(
                f"  edge[{i}] {s}({ntype(s)}:{nname(s)}) -> {t}({ntype(t)}:{nname(t)}) label='{e.get('label','')}'")
# -----------------------------------------------------------------------------


    # ---- entries (directly by new types) ----
    entries = [ip_id for ip_id, meta in ips.items() if ntype(ip_id)
               in ENTRY_TYPES]
    dprint(f"FOUND {len(entries)} entry nodes: {[nname(x) for x in entries]}")

    datapaths: Dict[str, Any] = {}
    dp_idx = 0

    for ei, out_id in enumerate(entries):
        dprint("=" * 70)
        dprint(f"[ENTRY {ei}] start from OUT {nname(out_id)}")

        # reverse BFS: from OUT upstream until find any EXIT_TYPES
        seen = {out_id}
        prev: Dict[str, str] = {}
        q = deque([out_id])
        in_id: Optional[str] = None

        while q:
            u = q.popleft()
            if ntype(u) in EXIT_TYPES:
                in_id = u
                break
            for p in ordered_predecessors(u):
                if p not in seen:
                    seen.add(p)
                    prev[p] = u
                    q.append(p)

        if not in_id:
            continue

        # OUT -> ... -> IN path
        path_in_to_out: List[str] = []
        cur = in_id
        while True:
            path_in_to_out.append(cur)
            if cur == out_id:
                break
            cur = prev[cur]
        path = list(reversed(path_in_to_out))

        # connections info (if you want width/clock，建议从端口名或 raw 属性提取)
        bin_lbl = nname(in_id)
        bout_lbl = nname(out_id)
        width = width_from(bin_lbl) or 0

        order: Dict[str, Any] = {}
        lvl = 0
        barrier_seen = {out_id}
        i = 1
        consumed_on_main_all: Set[str] = set()

        while i < len(path) - 1:
            nid = path[i]
            t = ntype(nid)

            if nid in consumed_on_main_all:
                i += 1
                continue

            if t == SMUX_TYPE:
                block, j, consumed = build_smux_chain_on_main(
                    path, i, barrier_seen.copy())
                order[f"sMux_lvl{lvl}"] = block
                lvl += 1

                consumed_on_main_all |= consumed
                barrier_seen.update(consumed)

                i = i + 1
                while i < len(path) - 1 and path[i] in consumed_on_main_all:
                    i += 1
                barrier_seen.update(path[:i])
                continue

            order[f"{pref(t)}_lvl{lvl}"] = nname(nid)
            lvl += 1
            barrier_seen.add(nid)
            i += 1

        datapaths[f"DATAPATH_{dp_idx}"] = {
            "output_bus_width": width,
            "connections": {
                "bus_data_in": bin_lbl,
                "bus_data_out": bout_lbl,
            },
            "order": order,
        }
        dp_idx += 1

    return datapaths


# -----------------------------------------------------------------------------
# Example main
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    import json
    if len(sys.argv) < 2:
        print("Usage: python parser_new.py <drawio.xml> [--json]")
        sys.exit(1)

    xml_path = sys.argv[1]
    rules = default_ssn_rules()

    tables = parse_three_tables(xml_path)
    # print(json.dumps(tables, ensure_ascii=False, indent=2 ))
    ctx = build_ctx_from_three_tables(tables)

    dp = parse_datapath(ctx, rules)

    if len(sys.argv) > 2 and sys.argv[2] == "--json":
        print(json.dumps({"DATAPATH": dp}, ensure_ascii=False, indent=2))
    else:
        # 简单打印
        print(json.dumps({"DATAPATH": dp}, ensure_ascii=False, indent=2))
