
def parse_datapath(ctx, *, cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    目标：
      - 从每个 ssn_bus_data_in 出发，找到第一个 ssn_bus_data_out 的主路径；
      - 在主路径上遇到 sMux 时，分别沿 secondary/master 两路做“就近向上”的线性回溯；
      - **不排序**，保持回溯时遇到的自然顺序；
      - 最终用“**成对交错**（pairwise interleave）”的方式合并两路（secondary 优先，再 master），
        这样可以得到你示例里期望的：secondary 的 (node, 其上游) 两个一组，与 master 的两项交错呈现；
      - 如有多级连续 sMux，仍按主路径出现顺序逐个处理（不再套娃重复）。
    """
    import re
    from collections import defaultdict, deque
    from typing import Optional, Tuple, List, Dict, Any

    # ---------- 配置 ----------
    cfg = cfg or {}
    DEBUG = bool(cfg.get("debug", True))
    MAX_BACK = int(cfg.get("loop_max_back_hops", 32))

    # 遇到这些类型就停止回溯（不把它们计入 sMux 内部块）
    # 说明：你要求“路径上可能有其他模块，不排序”，为避免把下游/跨块内容吸进来，
    #       仍然把明显的边界拦住：再次遇到 smux、自身、以及顶层入口/出口类。
    LOOP_STOPS = set(cfg.get("loop_stop_types", [
        "smux", "rppl", "ssn_bus_data_in", "op", "sh", "scanhost"
    ]))

    # ---------- 取上下文工具 ----------
    objects_by_id = ctx["objects_by_id"]
    edges = ctx["edges"]
    get_type = ctx["get_type"]
    get_label = ctx["get_label"]
    get_pretty_label = ctx["get_pretty_label"]
    get_node_attr = ctx["get_node_attr"]

    # ---------- 邻接 ----------
    out_next: Dict[str, List[str]] = defaultdict(list)
    in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(
        list)  # target -> [(source, edge_label)]
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if s and t:
            out_next[s].append(t)
            in_prev[t].append((s, (e.get("label") or "").strip()))

    # ---------- 调试工具 ----------
    def ntype(nid: str) -> str:
        return (get_type(nid) or "").lower() or "node"

    def nname(nid: str) -> str:
        return get_pretty_label(nid) or get_label(nid) or nid

    def dprint(*args, **kwargs):
        if DEBUG:
            print("[DP]", *args, **kwargs)

    # ---------- 主路径：从 IN 到 OUT ----------
    def ordered_successors(nid: str) -> List[str]:
        """
        为了尽快命中第一个 ssn_bus_data_out，这里只做轻度排序：
          1) 直接把 sMux、sh/op 等维持自然顺序，不强行置顶
          2) 其它保持原顺序
        """
        succ = out_next.get(nid, [])
        return list(succ)

    # ---------- sMux 入端定位：secondary 优先 ----------
    def smux_inputs(smux_id: str) -> List[str]:
        """
        返回贴近 sMux 的两个上游起点，**secondary 在前，master 在后**；
        如缺项，用其它无标签入边兜底（仍然 secondary 优先的槽位）。
        """
        secondary, master, others = [], [], []
        for s, lbl in in_prev.get(smux_id, []):
            ll = (lbl or "").lower()
            if "secondary_bus_data_in" in ll:
                secondary.append(s)
            elif "master_bus_data_in" in ll:
                master.append(s)
            else:
                others.append(s)

        starts = []
        if secondary:
            starts.append(secondary[0])
        elif others:
            starts.append(others[0])
        if master:
            starts.append(master[0])
        elif len(others) > (1 if secondary else 0):
            # 给 master 槽位一个兜底
            idx = 1 if secondary else 0
            starts.append(others[idx])

        # 去重
        seen, uniq = set(), []
        for x in starts:
            if x and x not in seen:
                uniq.append(x)
                seen.add(x)
        return uniq[:2]

    # ---------- 线性回溯（不排序） ----------
    def follow_upstream_line(start_id: str, barrier: set) -> List[str]:
        """
        只沿单条入边线性回溯，**保持自然顺序**：
          out = [start(离 sMux 最近), start 的上游, 上游的上游, ...]
        遇到以下情况停止：
          - 已到达 barrier（含本 sMux、自身、主路径已过节点等）
          - 超过 MAX_BACK
          - 节点类型在 LOOP_STOPS
          - 出现多前驱分叉（为稳妥起见打印调试并停止；如需更激进，可在此处自定义选边）
        """
        out: List[str] = []
        cur = start_id
        steps = 0
        seen_local = set()

        while cur and cur not in barrier and steps < MAX_BACK:
            t = ntype(cur)
            if t in LOOP_STOPS:
                dprint(
                    f"    stop follow at {cur} [{t} {nname(cur)}] (LOOP_STOP)")
                break
            if cur in seen_local:
                dprint(f"    stop follow at {cur} (local cycle)")
                break

            out.append(cur)
            seen_local.add(cur)
            steps += 1

            preds = [p for (p, _) in in_prev.get(cur, []) if p not in barrier]
            if not preds:
                break
            if len(preds) > 1:
                # 你也可以在这里实现“按名字/类型的启发式选择一个”，为避免误判，这里先停止
                dprint(
                    f"    multiple predecessors for {cur} -> {[nname(p) for p in preds]}, stop here")
                break
            cur = preds[0]

        return out

    # ---------- 把两路按“成对交错”方式合并 ----------
    def interleave_in_pairs(sec_seq: List[str], mst_seq: List[str]) -> List[str]:
        """
        把两路序列（近→远）按 pairwise 交错合并：
          A0,A1,  B0,B1,  A2,A3,  B2,B3, ...
        不足两项的就按有多少放多少。
        """
        out: List[str] = []
        i = j = 0
        while i < len(sec_seq) or j < len(mst_seq):
            # 先 secondary 两个
            if i < len(sec_seq):
                out.append(sec_seq[i])
                i += 1
            if i < len(sec_seq):
                out.append(sec_seq[i])
                i += 1
            # 再 master 两个
            if j < len(mst_seq):
                out.append(mst_seq[j])
                j += 1
            if j < len(mst_seq):
                out.append(mst_seq[j])
                j += 1
        return out

    # ---------- 主流程 ----------
    # 找到所有入口
    entries = [oid for oid, at in objects_by_id.items()
               if (at.get("type") or "").lower() == "ssn_bus_data_in"]
    dprint(
        f"FOUND {len(entries)} ssn_bus_data_in entries: {[nname(x) for x in entries]}")

    datapaths: Dict[str, Any] = {}
    dp_idx = 0

    for idx_entry, bus_in_id in enumerate(entries):
        dprint("=" * 70)
        dprint(
            f"[ENTRY {idx_entry}] start from {bus_in_id} [{nname(bus_in_id)}]")

        # BFS 到首个出口
        seen = {bus_in_id}
        prev: Dict[str, str] = {}
        q = deque([bus_in_id])
        out_id: Optional[str] = None

        while q:
            u = q.popleft()
            if (objects_by_id.get(u) or {}).get("type", "").lower() == "ssn_bus_data_out":
                out_id = u
                break
            for v in ordered_successors(u):
                if v not in seen:
                    seen.add(v)
                    prev[v] = u
                    q.append(v)

        if not out_id:
            dprint("  !!! no ssn_bus_data_out reachable, skip this entry")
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

        dprint("  MAIN PATH:",
               " -> ".join(f"[{ntype(n)} {nname(n)}]" for n in path))

        # 连接信息
        bin_lbl = nname(bus_in_id)
        bout_lbl = nname(out_id)
        # 宽度
        m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", bin_lbl or "")
        width = (abs(int(m.group(1)) - int(m.group(2))) + 1) if m else 0
        clk = get_node_attr(out_id).get("clock", "")

        # 填 order（遇到 sMux 时：按“成对交错”的两路回溯）
        order: Dict[str, Any] = {}
        lvl = 0
        barrier_seen = {bus_in_id}  # 已经过的主路径节点作为“边界”，避免把下游吸入上游回溯

        i = 1
        while i < len(path) - 1:
            nid = path[i]
            t = ntype(nid)

            dprint(
                f"  ORDER STEP: path[{i}] = {nid} [{t} {nname(nid)}], lvl={lvl}")

            if t == "smux":
                # 记录一个块
                blk: Dict[str, Any] = {"name": nname(nid)}
                # 两路起点（secondary 优先）
                starts = smux_inputs(nid)
                dprint(
                    f"    sMux inputs (secondary, master): {[nname(x) for x in starts]}")

                # 回溯两路（不排序，保持自然顺序）
                sec_seq = follow_upstream_line(starts[0], barrier_seen | {nid}) if len(
                    starts) >= 1 and starts[0] else []
                mst_seq = follow_upstream_line(starts[1], barrier_seen | {nid}) if len(
                    starts) >= 2 and starts[1] else []

                dprint(
                    f"    seq.secondary (near->far): {[nname(x) for x in sec_seq]}")
                dprint(
                    f"    seq.master    (near->far): {[nname(x) for x in mst_seq]}")

                merged = interleave_in_pairs(sec_seq, mst_seq)
                dprint(f"    merged pairwise: {[nname(x) for x in merged]}")

                # 写入块内容（按出现顺序编号）
                inner_lvl = 1
                for uid in merged:
                    tt = ntype(uid)
                    blk[f"{tt}_lvl{inner_lvl}"] = nname(uid)
                    inner_lvl += 1

                order[f"sMux_lvl{lvl}"] = blk
                lvl += 1

                # 继续主路径
                barrier_seen.update(path[1:i+1])
                i += 1
                continue

            # 非 sMux：直接记名
            order[f"{t}_lvl{lvl}"] = nname(nid)
            lvl += 1
            barrier_seen.add(nid)
            i += 1

        datapaths[f"DATAPATH_{dp_idx}"] = {
            "output_bus_width": width,
            "connections": {
                "bus_clock_in": clk,
                "bus_data_in": bin_lbl,
                "bus_data_out": bout_lbl,
            },
            "order": order,
        }
        dp_idx += 1

    return datapaths
