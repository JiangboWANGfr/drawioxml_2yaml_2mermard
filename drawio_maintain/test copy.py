
def parse_datapathq(ctx, *, cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    import re
    import sys
    from typing import Dict, List, Tuple, Optional, Any, Set
    from collections import defaultdict, deque
    from functools import lru_cache

    # ---------- 配置 ----------
    cfg = cfg or {}
    DEBUG = bool(cfg.get("debug", False))
    LOOP_TYPES = set(
        cfg.get("loop_types", ["core", "sub_core", "pp", "ext_core"]))
    LOOP_STOPS = set(cfg.get("loop_stop_types", [
                     "smux", "rppl", "ssn_bus_data_in"]))
    MAX_BACK = int(cfg.get("loop_max_back_hops", 8))
    SORT_IN_LOOP = dict(
        cfg.get("loop_sort_pref", {"pp": 0, "core": 1, "sub_core": 1, "ext_core": 1}))
    STOP_NEST_TYPES = set(
        cfg.get("stop_nest_types", ["sh", "scanhost", "op", "ssn_bus_data_out"]))
    # 若希望主路径上连续出现的 sMux 变成“同级”而非嵌套，设 True
    SIBLING_SMUX = bool(cfg.get("sibling_smux_when_cascaded", False))

    # ---------- 便捷访问 ----------
    objects_by_id = ctx["objects_by_id"]
    edges = ctx["edges"]
    get_type = ctx["get_type"]
    get_label = ctx["get_label"]
    get_pretty_label = ctx["get_pretty_label"]
    get_node_attr = ctx["get_node_attr"]

    def dprint(*a, **k):
        if DEBUG:
            print("[DP]", *a, file=sys.stderr, **k)

    def ntype(nid: str) -> str:
        return (get_type(nid) or "").lower()

    def nname(nid: str) -> str:
        return get_pretty_label(nid) or get_label(nid) or nid

    # ---------- 邻接 ----------
    out_next: Dict[str, List[str]] = defaultdict(list)
    in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(
        list)  # target -> [(source, edge_label)]
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if s and t:
            out_next[s].append(t)
            in_prev[t].append((s, (e.get("label") or "").strip()))

    # ---------- 工具 ----------
    def width_from(lbl: str) -> Optional[int]:
        m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl or "")
        if not m:
            return None
        msb, lsb = int(m.group(1)), int(m.group(2))
        return abs(msb - lsb) + 1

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
        }.get(t, t or "node")

    def is_smux(nid: str) -> bool:
        return ntype(nid) == "smux"

    @lru_cache(maxsize=None)
    def reaches_smux(start: str, max_hops: int = 16) -> bool:
        q = deque([(start, 0)])
        seen = {start}
        while q:
            u, d = q.popleft()
            if d >= max_hops:
                continue
            for v in out_next.get(u, []):
                if v in seen:
                    continue
                if is_smux(v) and v != start:
                    return True
                seen.add(v)
                q.append((v, d + 1))
        return False

    def ordered_successors(u: str) -> List[str]:
        sucs = out_next.get(u, [])

        def key(v: str):
            return (
                0 if is_smux(v) else 1,          # sMux 优先
                0 if reaches_smux(v) else 1,     # 能到达下游 sMux 的更优
                nname(v)
            )
        ordered = sorted(sucs, key=key)
        if DEBUG and sucs:
            dprint(f"  ordered_successors of {u} [{ntype(u)} {nname(u)}]:")
            for v in ordered:
                dprint(
                    f"    -> {v} [{ntype(v)} {nname(v)}]  is_sMux={is_smux(v)}  can_reach_sMux={reaches_smux(v)}")
        return ordered

    def smux_inputs(smux_id: str) -> List[str]:
        master, secondary, others = [], [], []
        if DEBUG:
            dprint(
                f"  smux_inputs({smux_id} [{nname(smux_id)}]) in_prev edges:")
            for s, lbl in in_prev.get(smux_id, []):
                dprint(
                    f"    {s} [{ntype(s)} {nname(s)}]  --{lbl}--> {smux_id}")
        for s, lbl in in_prev.get(smux_id, []):
            ll = (lbl or "").lower()
            if "master_bus_data_in" in ll:
                master.append(s)
            elif "secondary_bus_data_in" in ll:
                secondary.append(s)
            else:
                others.append(s)
        srcs = master + secondary + others
        seen, uniq = set(), []
        for x in srcs:
            if x not in seen:
                seen.add(x)
                uniq.append(x)
        if DEBUG:
            dprint(
                f"    -> chosen starts (max 2): {[nname(x) for x in uniq[:2]]}")
        return uniq[:2]

    def collect_upstream_chain(start_id: str, barrier: set) -> List[str]:
        """
        从 start_id 反向收集一条（或若干条并行的）上游链，**保持就近优先的链式顺序**：
        1) 仅在 LOOP_TYPES 内回溯，遇到 LOOP_STOPS / barrier 停止
        2) 记录每个节点到 start 的反向 BFS 距离 dist（start 本身 dist=0）
        3) 返回时按 (dist == 0 ? +inf : dist) 升序；即：直接前驱(1) -> 其前驱(2) -> ... -> start(0 最后)
        这样可以保证同一条链的“pp → core → pp → core …”自然配对，不会被类型打散。
        """
        from collections import deque

        if DEBUG:
            dprint(f"  collect_upstream_chain start={start_id} [{ntype(start_id)} {nname(start_id)}], "
                   f"barrier={{{', '.join(nname(b) for b in barrier)}}}")

        # 反向 BFS（只走 LOOP_TYPES），统计最短 dist
        dist: Dict[str, int] = {}
        q = deque()
        # 起点也加入（dist=0），但最终输出时会放最后
        if start_id not in barrier:
            dist[start_id] = 0
            q.append(start_id)

        while q:
            nid = q.popleft()
            # 到达上限就不再继续
            if dist[nid] > MAX_BACK:
                continue

            # 向上只穿 LOOP_TYPES；遇到 barrier / LOOP_STOPS 就截断
            for p, _ in in_prev.get(nid, []):
                if p in barrier:
                    if DEBUG:
                        dprint(
                            f"    stop at barrier {p} [{ntype(p)} {nname(p)}]")
                    continue
                tt = ntype(p)
                if tt in LOOP_STOPS:
                    if DEBUG:
                        dprint(f"    stop at LOOP_STOP {p} [{tt} {nname(p)}]")
                    continue
                if tt not in LOOP_TYPES:
                    # 非环路元素不计入，也不再往上递归
                    continue
                # 记录最短距离
                if p not in dist or dist[p] > dist[nid] + 1:
                    dist[p] = dist[nid] + 1
                    q.append(p)

        # 只收集 LOOP_TYPES，保持“就近优先（dist升序）”，把 dist=0（start）放最后
        items = [n for n in dist if ntype(n) in LOOP_TYPES]

        def _key(n):
            d = dist[n]
            # 起点（d=0）推到最后；其它按距离从小到大（越近越靠前）
            return (10**9 if d == 0 else d, )  # 稳定排序，保持 BFS 发现顺序

        items_sorted = sorted(items, key=_key)

        if DEBUG:
            dprint("    result upstream chain:",
                   [f"{ntype(x)} {nname(x)} [dist={dist[x]}]" for x in items_sorted])
        return items_sorted

    # === 修复：回溯找“最近上游 sMux”，显式避开 avoid_smux ===
    def find_nearest_upstream_smux(start_ids: List[str], barrier: set, avoid_smux: Set[str], max_back: int = 12) -> Optional[str]:
        dq = deque()
        seen = set(barrier)
        for s in start_ids:
            if s not in seen:
                dq.append((s, 0))
                seen.add(s)
        while dq:
            nid, d = dq.popleft()
            if d > max_back:
                continue
            if is_smux(nid):
                if nid in avoid_smux:
                    # 避开当前/已处理的 sMux，略过
                    continue
                return nid
            t = ntype(nid)
            # 只穿 LOOP_TYPES 继续向上回溯
            if t in LOOP_TYPES:
                for p, _ in in_prev.get(nid, []):
                    if p not in seen:
                        seen.add(p)
                        dq.append((p, d + 1))
        return None

    def parent_smux_chain(smux_id: str, barrier: set) -> List[str]:
        chain: List[str] = []
        seen = {smux_id}
        cur = smux_id
        while True:
            starts = smux_inputs(cur)
            parent = find_nearest_upstream_smux(
                starts, barrier | seen, avoid_smux=seen)
            if parent and parent not in seen:
                chain.append(parent)
                seen.add(parent)
                cur = parent
            else:
                break
        chain = [p for p in chain if p != smux_id]  # 保险：永不包含自己
        chain.reverse()  # 最外层在前
        if DEBUG and chain:
            dprint(
                f"  parents for smux {smux_id} [{nname(smux_id)}]: {[nname(x) for x in chain]}")
        return chain

    # === 只构建“单个 sMux 自身块”（不上/下嵌套） ===
    def build_single_smux_block(smux_id: str, barrier: set) -> Dict[str, Any]:
        blk: Dict[str, Any] = {"name": nname(smux_id)}
        inner_lvl = 1
        for sid in smux_inputs(smux_id):
            for nid in collect_upstream_chain(sid, barrier | {smux_id}):
                t = ntype(nid)
                blk[f"{pref(t)}_lvl{inner_lvl}"] = nname(nid)
                inner_lvl += 1
        return blk

    # === 前向扫描找到下一个 sMux 的下标 ===
    def next_smux_index(path: List[str], start_idx: int) -> Optional[int]:
        j = start_idx + 1
        if DEBUG:
            dprint(
                f"  scan next sMux from path[{start_idx+1}..{len(path)-2}] (stop on {STOP_NEST_TYPES})")
        while j < len(path) - 1:
            tj = ntype(path[j])
            if tj in STOP_NEST_TYPES:
                if DEBUG:
                    dprint(
                        f"    stop_nest at path[{j}] = {path[j]} [{tj} {nname(path[j])}]")
                return None
            if tj == "smux":
                if DEBUG:
                    dprint(
                        f"    found next sMux at path[{j}] = {path[j]} [{nname(path[j])}]")
                return j
            j += 1
        if DEBUG:
            dprint("    no further sMux found before tail")
        return None

    # === 构造 sMux 链：当前块 + （可选）前向子 sMux；再包裹父级链 ===
    def build_smux_chain(path: List[str], i: int, barrier: set) -> Tuple[Dict[str, Any], int]:
        cur_smux = path[i]
        if DEBUG:
            dprint(
                f"build_smux_chain: i={i}, smux={cur_smux} [{nname(cur_smux)}], barrier size={len(barrier)}]")

        # 1) 当前 sMux 自身块
        cur_block = build_single_smux_block(cur_smux, barrier)

        # 2) 前向：跨节点寻找下一个 sMux 并作为子块（除非选择同级展示）
        j = next_smux_index(path, i)
        if j is not None and not SIBLING_SMUX:
            between = set(path[i + 1: j + 1])
            child_block, j2 = build_smux_chain(path, j, barrier | between)
            cur_block["smux_lvl2"] = child_block
            j = j2
        else:
            j = i

        # 3) 反向：寻找父级 sMux 链，并一路包裹（最外层在外）
        parents = parent_smux_chain(cur_smux, barrier)
        wrapped = cur_block
        for p in reversed(parents):  # 先包最近的，再往外包
            # 防御：父与子同名时跳过，避免“自套娃”
            if nname(p) == wrapped.get("name"):
                continue
            p_block = build_single_smux_block(p, barrier | {cur_smux})
            # 只包一层键 smux_lvl2
            p_block["smux_lvl2"] = wrapped
            wrapped = p_block

        return wrapped, j

    # ---------- 主流程 ----------
    entries = [oid for oid, at in objects_by_id.items() if ntype(oid)
               == "ssn_bus_data_in"]
    datapaths: Dict[str, Any] = {}
    dp_idx = 0
    dprint(f"FOUND {len(entries)} ssn_bus_data_in entries:",
           [nname(e) for e in entries])

    for ei, bus_in_id in enumerate(entries):
        dprint("=" * 70)
        dprint(f"[ENTRY {ei}] start from {bus_in_id} [{nname(bus_in_id)}]")

        # BFS 到第一个出口（使用 ordered_successors）
        seen = {bus_in_id}
        prev: Dict[str, str] = {}
        q = deque([bus_in_id])
        out_id = None

        while q:
            u = q.popleft()
            if ntype(u) == "ssn_bus_data_out":
                out_id = u
                dprint(f"  reached OUT at {u} [{nname(u)}]")
                break
            for v in ordered_successors(u):
                if v not in seen:
                    seen.add(v)
                    prev[v] = u
                    q.append(v)
                    dprint(
                        f"    enqueue {v} [{ntype(v)} {nname(v)}], prev[{v}]={u}")

        if not out_id:
            dprint("  no reachable ssn_bus_data_out, skip")
            continue

        # 回溯主路径
        path: List[str] = []
        cur = out_id
        while True:
            path.append(cur)
            if cur == bus_in_id:
                break
            cur = prev[cur]
        path.reverse()
        dprint("MAIN PATH:",
               " -> ".join(f"[{ntype(n)} {nname(n)}]" for n in path))

        # 连接信息
        bin_lbl = nname(bus_in_id)
        bout_lbl = nname(out_id)
        width = width_from(bin_lbl) or 0
        clk = get_node_attr(out_id).get("clock", "")

        # 构建 order
        order: Dict[str, Any] = {}
        lvl = 0
        barrier_seen = {bus_in_id}
        i = 1
        while i < len(path) - 1:
            nid = path[i]
            t = ntype(nid)
            dprint(
                f"ORDER STEP: path[{i}] = {nid} [{t} {nname(nid)}], lvl={lvl}")
            if t == "smux":
                block, j = build_smux_chain(path, i, barrier_seen.copy())
                order[f"sMux_lvl{lvl}"] = block
                dprint(f"  write order key sMux_lvl{lvl}, jump i {i} -> {j+1}")
                lvl += 1
                i = j + 1
                barrier_seen.update(path[1:i])
                continue
            key = f"{pref(t)}_lvl{lvl}"
            order[key] = nname(nid)
            dprint(f"  write order key {key} = {nname(nid)}")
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
        dprint(f"[ENTRY {ei}] DONE -> DATAPATH_{dp_idx}")
        dp_idx += 1

    return datapaths
