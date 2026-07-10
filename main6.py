from typing import Dict, Any, List, Tuple, Optional, Set
import sys
import xml.etree.ElementTree as ET
import re
import html
from collections import defaultdict, deque
from typing import Optional, Dict, List, Tuple, Any

# --------------------------------------------------------------------------------------
# Utils
# --------------------------------------------------------------------------------------
def strip_html(s: Optional[str]) -> str:
    if not s:
        return ""
    txt = html.unescape(s)

    # 1) 先把容易影响结构的块级标签转换为换行
    # <br> / <br/> -> 换行
    txt = re.sub(r"(?i)<br\s*/?>", "\n", txt)
    # <hr> -> 换行
    txt = re.sub(r"(?i)<hr[^>]*>", "\n", txt)
    # </p>、</div>、</li> 这些块结束也加换行
    txt = re.sub(r"(?i)</\s*(p|div|li|h[1-6]|table|tr|td|th)\s*>", "\n", txt)
    # 块起始标签直接去掉（不加换行，避免多余空行）
    txt = re.sub(r"(?i)<\s*(p|div|li|h[1-6]|table|tr|td|th)[^>]*>", "", txt)

    # 2) 内联标签（span/b/u/i/strong/em/small 等）直接删除而不换行
    txt = re.sub(
        r"(?i)</?\s*(span|b|u|i|strong|em|small|sup|sub|font)[^>]*>", "", txt)

    # 3) 兜底：任何剩余标签去掉（不换行，防止把一行拆断）
    txt = re.sub(r"<[^>]+>", "", txt)

    # 4) 空白清理
    txt = txt.replace("\xa0", " ").replace("&nbsp;", " ")
    # 把 Windows/Mac 的换行统一
    txt = re.sub(r"\r\n|\r", "\n", txt)
    # 连续多行空行压缩为一行
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt.strip()

# --------------------------------------------------------------------------------------
# Graph build
# --------------------------------------------------------------------------------------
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

# --------------------------------------------------------------------------------------
# SSN stream datapath
# --------------------------------------------------------------------------------------
def parse_datapath(ctx, *, cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    cfg = cfg or {}
    DEBUG: bool = bool(cfg.get("debug", True))
    MAX_BACK: int = int(cfg.get("loop_max_back_hops", 64))

    BRANCH_TYPES: Set[str] = set(cfg.get("branch_types", [
        "pp", "core", "sub_core", "ext_core", "fifo", "bfd", "bfm", "smux"
    ]))
    BRANCH_STOPS: Set[str] = set(cfg.get("branch_stop_types", [
        "op", "sh", "scanhost", "rppl", "ssn_bus_data_in", "ssn_bus_data_out"
    ]))
    STOP_NEST_TYPES: Set[str] = set(cfg.get("stop_nest_types", [
        "op", "sh", "scanhost", "ssn_bus_data_out"
    ]))

    objects_by_id: Dict[str, Dict[str, Any]] = ctx["objects_by_id"]
    edges: List[Dict[str, Any]] = ctx["edges"]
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
        t = (t or "").lower()
        return {
            "scanhost": "sh", "sh": "sh",
            "op": "op",
            "rppl": "rppl",
            "smux": "sMux",
            "pp": "pp",
            "core": "core",
            "sub_core": "sub_core",
            "ext_core": "ext_core",
            "fifo": "fifo",
            "bfd": "bfd",
            "bfm": "bfm",
        }.get(t, t or "node")

    def width_from(lbl: str) -> Optional[int]:
        m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl or "")
        if not m:
            return None
        msb, lsb = int(m.group(1)), int(m.group(2))
        return abs(msb - lsb) + 1

    def is_smux(nid: str) -> bool:
        return ntype(nid) == "smux"

    # 邻接
    out_next: Dict[str, List[str]] = defaultdict(list)
    in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if s and t:
            out_next[s].append(t)
            in_prev[t].append((s, (e.get("label") or "").strip()))

    # 反向遍历（OUT -> 上游）
    def ordered_predecessors(nid: str) -> List[str]:
        return [s for (s, _) in in_prev.get(nid, [])]

    # sMux 入端（master 优先，再 secondary；不足用 others 兜底）
    def smux_inputs_master_first(smux_id: str) -> List[str]:
        master, secondary, others = [], [], []
        for s, lbl in in_prev.get(smux_id, []):
            ll = (lbl or "").lower()
            if "master_bus_data_in" in ll:
                master.append(s)
            elif "secondary_bus_data_in" in ll:
                secondary.append(s)
            else:
                others.append(s)

        starts: List[str] = []
        starts.append(master[0] if master else (others[0] if others else None))
        if secondary:
            starts.append(secondary[0])
        elif len(others) > 1:
            starts.append(others[1])

        seen, uniq = set(), []
        for x in starts:
            if x and x not in seen:
                uniq.append(x)
                seen.add(x)
        return uniq[:2]

    def choose_pred(preds: List[str]) -> Optional[str]:
        if not preds:
            return None
        if len(preds) == 1:
            return preds[0]
        prio = {"smux": 0, "pp": 1, "ext_core": 2, "core": 3, "sub_core": 4}
        return sorted(preds, key=lambda p: prio.get(ntype(p), 9))[0]

    # 直线上游（近->远），用于 LCA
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

    # 分支线性回溯（支持分支内嵌套 sMux；到 extra_stop/LCA 即止）
    # 返回 (items, consumed_nodes)
    # items: [("node", node_id) | ("smux", smux_block)] 近->远
    # consumed_nodes: 仅包含“node”的集合（被 sMux 吃掉、需要在主路径上跳过）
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
                # 嵌套 smux 里面吃掉的节点，也计入（以便后面统一跳过）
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

    # === sMux 块（分 secondary/master，两路各自编号；返回 consumed_on_main 供主循环跳过）===
    def build_smux_block_recursive(smux_id: str, barrier: set) -> Tuple[Dict[str, Any], Set[str], Set[str]]:
        blk: Dict[str, Any] = {"name": nname(smux_id)}
        starts = smux_inputs_master_first(smux_id)

        # LCA：若两路都能上探到同一节点（可能是普通节点或 sMux），以此为止
        lca: Optional[str] = None
        avoid_children: Set[str] = set()  # 若 LCA 是 sMux，就避免把它当作“紧邻子 sMux”嵌套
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

        # 两个子字典，各自从 lvl1 编号
        sec_dict: Dict[str, Any] = {}
        mst_dict: Dict[str, Any] = {}
        sec_lvl = 1
        mst_lvl = 1
        consumed_on_main: Set[str] = set()

        # master 分支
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

        # secondary 分支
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

    # 紧邻才嵌套子 sMux；返回 (block, j, consumed_on_main)
    def build_smux_chain_on_main(path: List[str], i: int, barrier: set) -> Tuple[Dict[str, Any], int, Set[str]]:
        cur_smux = path[i]
        cur_block, avoid_children, consumed = build_smux_block_recursive(
            cur_smux, barrier)
        j = i + 1
        if j < len(path) - 1 and ntype(path[j]) == "smux" and path[j] not in avoid_children:
            child_block, j2, child_consumed = build_smux_chain_on_main(
                path, j, barrier | set(path[i+1:j+1]))
            cur_block["smux_lvl2"] = child_block
            consumed |= child_consumed
            j = j2
        else:
            j = i
        return cur_block, j, consumed

    # 主流程：按 OUT→…→IN 的顺序输出
    entries = [oid for oid, at in objects_by_id.items() if ntype(oid)
               == "ssn_bus_data_out"]
    dprint(
        f"FOUND {len(entries)} ssn_bus_data_out entries: {[nname(x) for x in entries]}")
    datapaths: Dict[str, Any] = {}
    dp_idx = 0

    for ei, bus_out_id in enumerate(entries):
        dprint("=" * 70)
        dprint(f"[ENTRY {ei}] start from OUT {nname(bus_out_id)}")

        seen = {bus_out_id}
        prev: Dict[str, str] = {}
        q = deque([bus_out_id])
        in_id: Optional[str] = None

        while q:
            u = q.popleft()
            if ntype(u) == "ssn_bus_data_in":
                in_id = u
                break
            for p in ordered_predecessors(u):
                if p not in seen:
                    seen.add(p)
                    prev[p] = u
                    q.append(p)
        if not in_id:
            continue

        # OUT->…->IN 主路径
        path_in_to_out: List[str] = []
        cur = in_id
        while True:
            path_in_to_out.append(cur)
            if cur == bus_out_id:
                break
            cur = prev[cur]
        path: List[str] = list(reversed(path_in_to_out))

        bin_lbl = nname(in_id)
        bout_lbl = nname(bus_out_id)
        width = width_from(bin_lbl) or 0
        clk = get_node_attr(bus_out_id).get("clock", "")

        order: Dict[str, Any] = {}
        lvl = 0
        barrier_seen = {bus_out_id}
        i = 1
        # 记录已被 sMux 消耗的主路径节点，供跳过
        consumed_on_main_all: Set[str] = set()

        while i < len(path) - 1:
            nid = path[i]
            t = ntype(nid)

            # 若该节点被上一个 sMux 吃掉，直接跳过
            if nid in consumed_on_main_all:
                i += 1
                continue

            if t == "smux":
                block, j, consumed = build_smux_chain_on_main(
                    path, i, barrier_seen.copy())
                order[f"sMux_lvl{lvl}"] = block
                lvl += 1

                # === 关键：把 sMux 吃掉的主路径节点加入跳过集 ===
                consumed_on_main_all |= consumed
                barrier_seen.update(consumed)
                # 前进到下一个未被吃掉的主路径节点
                i = i + 1
                while i < len(path) - 1 and path[i] in consumed_on_main_all:
                    i += 1
                barrier_seen.update(path[:i])
                continue

            key = f"{pref(t)}_lvl{lvl}"
            order[key] = nname(nid)
            lvl += 1
            barrier_seen.add(nid)
            i += 1

        datapaths[f"DATAPATH_{dp_idx}"] = {
            "output_bus_width": width,
            "connections": {
                "bus_clock_in":  clk,
                "bus_data_in":   bin_lbl,
                "bus_data_out":  bout_lbl,
            },
            "order": order,
        }
        dp_idx += 1

    return datapaths

# --------------------------------------------------------------------------------------
# YAML printer
# --------------------------------------------------------------------------------------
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

def debug_dump_ctx(ctx, limit=10):
    objects_by_id = ctx["objects_by_id"]
    cells_by_id = ctx["cells_by_id"]
    children_by_parent = ctx["children_by_parent"]
    get_type = ctx["get_type"]
    get_label = ctx["get_label"]

    print("\n==== [OBJECTS] sample ====")
    for i, (oid, at) in enumerate(list(objects_by_id.items())[:limit]):
        print(
            f"- object id={oid} type={at.get('type')} label={strip_html(at.get('label'))} clock={at.get('clock')}")

    print("\n==== [CELLS] sample ====")
    for i, (cid, at) in enumerate(list(cells_by_id.items())[:limit]):
        kind = "edge" if at.get("edge") == "1" else (
            "vertex" if at.get("vertex") == "1" else "cell")
        print(
            f"- mxCell id={cid} kind={kind} parent={at.get('parent')} source={at.get('source')} target={at.get('target')} value={strip_html(at.get('value'))[:80]}")

    print("\n==== [CHILDREN_BY_PARENT] sample ====")
    # 打印前几个 parent 以及它的孩子数量
    for i, (pid, kids) in enumerate(list(children_by_parent.items())[:limit]):
        print(f"- parent={pid} has {len(kids)} children")
        # 展开看前几个孩子
        for ch in kids[:3]:
            ck = "edge" if ch.get("edge") == "1" else (
                "vertex" if ch.get("vertex") == "1" else "cell")
            print(
                f"    * child id={ch.get('id')} kind={ck} value={strip_html(ch.get('value'))[:80]} style={(ch.get('style') or '')[:60]}")
        if len(kids) > 3:
            print("    * ...")

    print("\n==== [EDGE LABEL CHECK] ====")
    # 专门找 edge，并看看它们下面有没有子 vertex 当 label
    count = 0
    for cid, at in cells_by_id.items():
        if at.get("edge") != "1":
            continue
        kids = children_by_parent.get(cid, [])
        labels = []
        for ch in kids:
            if ch.get("vertex") == "1":
                v = strip_html(ch.get("value"))
                if v:
                    labels.append(v)
        if labels:
            print(f"- edge {cid} label(s): {labels}")
            count += 1
        if count >= limit:
            break

# --------------------------------------------------------------------------------------
# Main entry
# --------------------------------------------------------------------------------------
def parse_drawio(xml_path: str) -> Dict[str, Any]:
    ctx = parse_graph(xml_path)
    # debug_dump_ctx(ctx, limit=20)
    
    out: Dict[str, Any] = {}
    out["#yaml"] = 'DFT_SPEC'

    # SSN stream
    ssn_stream: Dict[str, Any] = {}

    dp = parse_datapath(ctx, cfg={"debug": True, "sibling_smux_when_cascaded": True})
    if dp:
        ssn_stream["DATAPATH"] = dp

    if ssn_stream:
        out["ssn_stream"] = ssn_stream

    return out


if __name__ == "__main__":
    import sys
    import json
    if len(sys.argv) < 2:
        print("Usage: python parser_v3.py <drawio.xml> [--json]")
        sys.exit(1)
    res = parse_drawio(sys.argv[1])
    if len(sys.argv) > 2 and sys.argv[2] == "--json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(to_yaml(res), end="")
