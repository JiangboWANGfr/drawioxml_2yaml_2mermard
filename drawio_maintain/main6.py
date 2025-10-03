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

def to_int_if_possible(v: str) -> Any:
    vv = v.strip()
    # try [msb:lsb] width
    m = re.match(r"^(\d+)\s*:\s*(\d+)$", vv)
    if m:
        msb, lsb = int(m.group(1)), int(m.group(2))
        return abs(msb - lsb) + 1
    # plain int
    m = re.match(r"^[+-]?\d+$", vv)
    if m:
        try:
            return int(vv)
        except Exception:
            pass
    return vv

def _trim_unmatched_quotes(v: str) -> str:
    v = v.strip()
    # remove a single leading or trailing solitary quote
    if len(v) >= 1 and v[0] in ('"', "'") and (len(v) == 1 or v.count(v[0]) % 2 == 1):
        v = v[1:]
    if len(v) >= 1 and v[-1] in ('"', "'") and (len(v) == 1 or v.count(v[-1]) % 2 == 1):
        v = v[:-1]
    return v.strip()

def _sanitize_value_quotes(v: str) -> str:
    """去外层成对引号，再清开/闭的孤儿引号；兼容弯引号。"""
    v = v.strip()
    v = (v.replace("“", '"').replace("”", '"')
         .replace("‘", "'").replace("’", "'"))

    # 先剥一层成对外引号
    if len(v) >= 2 and v[0] in ('"', "'") and v[-1] == v[0]:
        v = v[1:-1].strip()

    # 再清孤儿引号
    if v.startswith(("'", '"')) and v.count(v[0]) % 2 == 1:
        v = v[1:].strip()
    if v.endswith(("'", '"')):
        q = v[-1]
        if v.count(q) % 2 == 1:
            v = v[:-1].strip()

    if v in ('"', "'"):
        v = ""
    return v

def parse_kv_lines(lines: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9_]+)\s*(?:=|:)\s*(.*?)\s*$", line)
        if not m:
            continue
        k, v = m.group(1), m.group(2)
        v = re.sub(r";\s*$", "", v)          # 去尾分号
        v = _sanitize_value_quotes(v)        # ★ 修复引号/HTML 残留造成的空值
        out[k] = to_int_if_possible(v)
    return out

def split_panel(text: str) -> Tuple[str, List[str]]:
    """Return (title, kv_lines). Title is the first non-empty line after stripping HTML."""
    t = strip_html(text)
    parts = [ln.strip() for ln in t.splitlines()]
    parts = [p for p in parts if p]
    if not parts:
        return "", []
    return parts[0], parts[1:]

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
# TAP (kept from earlier version)
# --------------------------------------------------------------------------------------
SIGS_PRIMARY = ["TDI", "TMS", "TCK", "TRST", "TDO"]
SIGS_WITH_EN = SIGS_PRIMARY + ["TDO_EN"]
def parse_taps(ctx) -> Dict[str, Dict]:
    objects_by_id = ctx["objects_by_id"]
    cells_by_id = ctx["cells_by_id"]
    children_by_parent = ctx["children_by_parent"]
    edges = ctx["edges"]
    get_pretty_label = ctx["get_pretty_label"]

    def is_triangle(node_id: str) -> bool:
        c = cells_by_id.get(node_id)
        if c and "triangle" in (c.get("style") or ""):
            return True
        for ch in children_by_parent.get(node_id, []):
            if "triangle" in (ch.get("style") or ""):
                return True
        return False

    def neighbor_edges(node_id: str):
        for e in edges:
            if e["source"] == node_id or e["target"] == node_id:
                yield e

    # find TAP objects
    taps = []
    for oid, at in objects_by_id.items():
        if (at.get("type") or "").upper() == "TAP":
            taps.append({"id": oid, "name": at.get("label", "TAP1"),
                        "polarity": at.get("tdo_en_polarity", "active_high")})
    if not taps:
        for oid, at in objects_by_id.items():
            lbl = (at.get("label") or "").strip()
            if lbl.upper().startswith("TAP"):
                taps.append({"id": oid, "name": lbl, "polarity": at.get(
                    "tdo_en_polarity", "active_high")})

    # pre-index signal source nodes by attribute value == SIG
    signal_sources: Dict[str, List[str]] = {s: [] for s in SIGS_PRIMARY}
    for oid, at in objects_by_id.items():
        lbl = at.get("label")
        if not lbl:
            continue
        for k, v in at.items():
            if v in SIGS_PRIMARY:
                signal_sources[v].append(oid)
                break

    out_per_tap: Dict[str, Dict] = {}

    for tap in taps:
        tap_id, tap_name, polarity = tap["id"], tap["name"] or "TAP", tap["polarity"] or "active_high"
        iface_ids: Dict[str, Optional[str]] = {s: None for s in SIGS_WITH_EN}
        iface_names: Dict[str, str] = {}

        # match by edge labels first
        for e in neighbor_edges(tap_id):
            lbl = (e.get("label") or "").strip()
            if not lbl:
                continue
            key = lbl.upper()
            if key in (s.upper() for s in SIGS_WITH_EN):
                other = e["target"] if e["source"] == tap_id else e["source"]
                if other:
                    iface_ids[key] = other
                    iface_names[key] = get_pretty_label(other)
        # heuristic fill
        for sig in ["TCK", "TMS", "TDI", "TRST", "TDO", "TDO_EN"]:
            if not iface_ids.get(sig):
                for e in neighbor_edges(tap_id):
                    other = e["target"] if e["source"] == tap_id else e["source"]
                    if other and is_triangle(other):
                        name = get_pretty_label(other).lower()
                        if (sig == "TDO_EN" and "tdo_en" in name) or (sig != "TDO_EN" and sig.lower() in name):
                            iface_ids[sig] = other
                            iface_names[sig] = get_pretty_label(other)
                            break

        # resolve TAP_PORTS
        ports_names: Dict[str, str] = {s: "" for s in SIGS_PRIMARY}
        for sig in SIGS_PRIMARY:
            tri = iface_ids.get(sig)
            chosen = None
            if tri:
                for e in neighbor_edges(tri):
                    other = e["target"] if e["source"] == tri else e["source"]
                    if not other:
                        continue
                    at = objects_by_id.get(other)
                    if at:
                        for k, v in at.items():
                            if v == sig:
                                chosen = other
                                break
                    if chosen:
                        break
            if not chosen and signal_sources[sig]:
                chosen = signal_sources[sig][0]
            if chosen:
                ports_names[sig] = get_pretty_label(chosen)

        out_per_tap[tap_name] = {
            "TAP_PORTS_ATTRIBUTE": {
                "MBIST_CHIP_IJTAG_TDI": ports_names["TDI"],
                "MBIST_CHIP_IJTAG_TMS": ports_names["TMS"],
                "MBIST_CHIP_IJTAG_TCK": ports_names["TCK"],
                "MBIST_CHIP_IJTAG_TRST": ports_names["TRST"],
                "MBIST_CHIP_IJTAG_TDO": ports_names["TDO"],
            },
            "TAP_PORTS": {
                "MBIST_CHIP_IJTAG_TDI": ports_names["TDI"],
                "MBIST_CHIP_IJTAG_TMS": ports_names["TMS"],
                "MBIST_CHIP_IJTAG_TCK": ports_names["TCK"],
                "MBIST_CHIP_IJTAG_TRST": ports_names["TRST"],
                "MBIST_CHIP_IJTAG_TDO": ports_names["TDO"],
            },
            "TAP_INTERFACE": {
                "MBIST_CHIP_IJTAG_TCK": iface_names.get("TCK", ""),
                "MBIST_CHIP_IJTAG_TMS": iface_names.get("TMS", ""),
                "MBIST_CHIP_IJTAG_TDI": iface_names.get("TDI", ""),
                "MBIST_CHIP_IJTAG_TRST": iface_names.get("TRST", ""),
                "MBIST_CHIP_IJTAG_TDO": iface_names.get("TDO", ""),
                "MBIST_CHIP_IJTAG_TDO_EN": iface_names.get("TDO_EN", ""),
                "MBIST_CHIP_IJTAG_TDO_EN_POLARITY": polarity,
            },
        }
    return out_per_tap


# --------------------------------------------------------------------------------------
# EDT / ScanHost (INSTRUMENTS)
# helpers for dynamic panels
# --------------------------------------------------------------------------------------
def _panel_title(cell_value: Optional[str]) -> str:
    """HTML -> title (第一行非空文本)；保留原字面（区分大小写），用于当作 key。"""
    title, _ = split_panel(cell_value or "")
    return title.strip()


def _panel_kv(cell_value: Optional[str]) -> Dict[str, Any]:
    """HTML -> {k:v}，保留原字段名；不重命名键。"""
    _, kv_lines = split_panel(cell_value or "")
    return parse_kv_lines(kv_lines)

# --------------------------------------------------------------------------------------
# EDT / ScanHost (INSTRUMENTS)  — DYNAMIC
# 公共：收集一个父对象下的“面板” 
# --------------------------------------------------------------------------------------
def _collect_panels(children_by_parent, oid: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """返回 (panels, id2title)。
    panels: {title -> {k:v}}  只保留存在 k=v 的面板
    id2title: {cell_id -> title}  用于和边建立关系
    """
    panels: Dict[str, Dict[str, Any]] = {}
    id2title: Dict[str, str] = {}
    for ch in children_by_parent.get(oid, []):
        if ch.get("vertex") == "1" and "value" in ch:
            title, kv_lines = split_panel(ch.get("value"))
            title = (title or "").strip()
            if not title:
                continue
            payload = parse_kv_lines(kv_lines)
            if not payload:                 # 没有任何 k=v 的当“锚点”，不参与层级
                continue
            pid = ch.get("id")
            if pid:
                id2title[pid] = title
            panels.setdefault(title, {})
            for k, v in payload.items():
                panels[title].setdefault(k, v)
    return panels, id2title

def _build_hierarchy_by_edges(panels: Dict[str, Dict[str, Any]],
                              id2title: Dict[str, str],
                              edges: List[Dict[str, Optional[str]]]) -> Dict[str, Any]:
    """把同一对象内的面板按箭头做多级嵌套（完全通用，不看标题含义）。
       规则：source → target => 在 source 的字典里加一个键名为 target 标题的子字典。
       若一个 target 被多个父指向，取第一个（去重），避免重复挂载；自动防环。
    """
    title2payload = {t: dict(panels[t]) for t in panels}
    local_ids = set(id2title.keys())

    parent2children_ids: Dict[str, List[str]] = defaultdict(list)
    child_title_has_parent: Dict[str, str] = {}

    # 建立“父标题 → 子标题”列表
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if not s or not t:
            continue
        if s not in local_ids or t not in local_ids:
            continue
        p_title = id2title[s]
        c_title = id2title[t]
        if c_title in child_title_has_parent:
            continue   # 已经有父亲了，保持稳定性
        parent2children_ids[p_title].append(c_title)
        child_title_has_parent[c_title] = p_title

    # 递归构建（防环）
    def build_node(title: str, seen: set) -> Dict[str, Any]:
        if title in seen:
            return dict(title2payload.get(title, {}))
        seen.add(title)
        node = dict(title2payload.get(title, {}))
        for child_title in parent2children_ids.get(title, []):
            node[child_title] = build_node(child_title, seen)
        return node

    # 根：没有父指向它的面板
    roots = [t for t in title2payload if t not in child_title_has_parent]

    nested: Dict[str, Any] = {}
    for r in roots:
        nested[r] = build_node(r, set())
    return nested

# --------------------------------------------------------------------------------------
# BISR: helpers 
# --------------------------------------------------------------------------------------
def _norm_list_from_value(v: str):
    # 拆逗号/空白，去掉包裹引号
    s = _sanitize_value_quotes(str(v))
    parts = [p.strip() for p in re.split(r"[,\s]+", s) if p.strip()]
    return parts

# --------------------------------------------------------------------------------------
# BISR: main 
# --------------------------------------------------------------------------------------
def parse_all_bisr(ctx) -> Dict[str, Dict[str, Any]]:
    objects_by_id = ctx["objects_by_id"]
    children_by_parent = ctx["children_by_parent"]
    edges = ctx["edges"]
    get_pretty_label = ctx["get_pretty_label"]

    # 方便：给定对象 id，从与它相连的边中找“标签=token”的对端节点名
    def _find_signal(obj_id: str, token: str) -> Optional[str]:
        tok = token.lower()
        for e in edges:
            if e.get("source") == obj_id or e.get("target") == obj_id:
                lbl = (e.get("label") or "").strip()
                if lbl and lbl.lower() == tok:
                    other = e["target"] if e["source"] == obj_id else e["source"]
                    if other:
                        return get_pretty_label(other)
        return None

    out: Dict[str, Dict[str, Any]] = {}

    for oid, at in objects_by_id.items():
        if (at.get("type") or "").upper() != "BISR_CONTROLLER":
            continue

        name = get_pretty_label(oid) or (
            at.get("label") or "BISR_CONTROLLER").strip()

        # 1) 面板层级（纯箭头驱动）
        panels, id2title = _collect_panels(children_by_parent, oid)
        nested = _build_hierarchy_by_edges(panels, id2title, edges)

        # 2) 四个修复相关信号（边标签）
        bisr = {}
        clk = _find_signal(oid, "repair_clock")
        trig = _find_signal(oid, "repair_trigger")
        done = _find_signal(oid, "bisr_done")
        go = _find_signal(oid, "bisr_go")
        if clk:
            bisr["MBIST_REPAIR_CLK"] = clk
        if trig:
            bisr["MBIST_REPAIR_TRIGER_SOURCE"] = trig
        if done:
            bisr["MBIST_REPAIR_BISR_DONE"] = done
        if go:
            bisr["MBIST_REPAIR_BISR_PASS"] = go

        # 3) 把层级化面板并入（不改名，不写死）
        for k, v in nested.items():
            # EFUSE 面板内的 FUSEBOX_DEFINES 原文包含一串键值对式的字符串；
            # 你的 parse_kv_lines 已经把外引号处理掉了，这里仅保持原样。
            bisr.setdefault(k, v)

        # 4) 电源域选项：规范顺序 & 列表（不写死面板名以外的结构）
        #   面板标题是 BISR_CONTROLLER_POWER_DOMAIN_OPTIONS（区分大小写与否都可）
        #   a) 读取 POWER_DOMAIN_PRIORITY_ORDER，补全 _pdg_en 后缀
        #   b) 根据“连到 BISR 控制器的边标签”构建 POWER_DOMAIN_LIST
        #      标签如 pd_block_inst1_pdg_en；值为三角形对端节点名（enable_from_pmu_connection）
        pdo_key = None
        for t in list(bisr.keys()):
            if t.strip().upper() == "BISR_CONTROLLER_POWER_DOMAIN_OPTIONS":
                pdo_key = t
                break
        if pdo_key:
            pdo = bisr.setdefault(pdo_key, {})
            # a) priority order 规范化
            raw = pdo.get("POWER_DOMAIN_PRIORITY_ORDER")
            if raw is not None:
                names = _norm_list_from_value(str(raw))
                names = [n if n.endswith(
                    "_pdg_en") else f"{n}_pdg_en" for n in names]
                pdo["POWER_DOMAIN_PRIORITY_ORDER"] = ", ".join(names)

            # b) POWER_DOMAIN_LIST
            pd_list: Dict[str, Dict[str, str]] = {}
            for e in edges:
                if e.get("target") == oid or e.get("source") == oid:
                    lbl = (e.get("label") or "").strip()
                    if not lbl:
                        continue
                    if re.search(r"_pdg_en$", lbl, flags=re.I):
                        # 取对端节点的“漂亮名”
                        other = e["target"] if e["source"] == oid else e["source"]
                        if not other:
                            continue
                        en_src = get_pretty_label(other)
                        domain = lbl if lbl.endswith(
                            "_pdg_en") else f"{lbl}_pdg_en"
                        pd_list.setdefault(domain, {})[
                            "enable_from_pmu_connection"] = en_src
            if pd_list:
                pdo["POWER_DOMAIN_LIST"] = pd_list

        out[name] = bisr

    return out


def _postprocess_titles_chain_groups(node: Any) -> Any:
    """递归：把 'ChainGroup(G1, G2, ...)' 面板重命名/拆分成
       'chain_groups(G1): {...}', 'chain_groups(G2): {...}'。
       若存在 instance1/instance2/... 则自动对应到各组名；其余键照搬。
    """
    if not isinstance(node, dict):
        return node

    out: Dict[str, Any] = {}
    for k, v in node.items():
        v = _postprocess_titles_chain_groups(v)  # 先递归处理子树

        m = re.match(r"(?i)^\s*chaingroup\s*\(([^)]*)\)\s*$", k)
        if not m:
            out[k] = v
            continue

        # 解析组名
        groups = [g.strip() for g in m.group(1).split(",") if g.strip()]
        if not isinstance(v, dict):
            # 意外：不是 dict，就原样塞一个统一名
            out[f"chain_groups({','.join(groups)})"] = v
            continue

        # 收集 instanceN
        idx2inst: Dict[int, str] = {}
        for kk, vv in v.items():
            m2 = re.match(r"(?i)^instance(\d+)$", kk)
            if m2:
                idx2inst[int(m2.group(1))] = str(vv)

        for idx, g in enumerate(groups, start=1):
            sub = {}
            # 复制除 instance*/instance 外的键
            for kk, vv in v.items():
                if kk.lower() == "instance":
                    # 若有 instance1/2/...，统一改由 instanceN 覆盖；否则保留
                    if idx2inst:
                        continue
                    sub["instance"] = vv
                elif re.match(r"(?i)^instance\d+$", kk):
                    continue
                else:
                    sub[kk] = vv
            # 覆盖 instance
            if idx in idx2inst:
                sub["instance"] = idx2inst[idx]
            out[f"chain_groups({g})"] = sub
    return out

def nest_panels_by_arrows(parent_oid: str,
                          entry: Dict[str, Any],
                          panel_id2title: Dict[str, str],
                          edges: List[Dict[str, Optional[str]]],
                          only_when_src_title_starts: Optional[str] = None) -> Dict[str, Any]:
    """
    同一分组内：A->B 则把顶层 B 嵌到 A 下（A[B] = ...），然后从顶层删 B；仅一级。
    若 only_when_src_title_starts 指定，比如 "connection"，则仅当 A 标题以此开头才嵌。
    """
    local_ids = set(panel_id2title.keys())
    nested_targets = set()

    for e in edges:
        s, t = e.get("source"), e.get("target")
        if not s or not t:
            continue
        if s not in local_ids or t not in local_ids:
            continue
        src_title = panel_id2title[s]
        tgt_title = panel_id2title[t]
        if only_when_src_title_starts and not src_title.lower().startswith(only_when_src_title_starts):
            continue
        if src_title not in entry or tgt_title not in entry:
            continue
        src_dict = entry.setdefault(src_title, {})
        tgt_payload = entry[tgt_title]
        box = src_dict.setdefault(tgt_title, {})
        if isinstance(box, dict) and isinstance(tgt_payload, dict):
            for k, v in tgt_payload.items():
                box.setdefault(k, v)
        nested_targets.add(tgt_title)

    for ttitle in nested_targets:
        entry.pop(ttitle, None)
    return entry


# --------------------------------------------------------------------------------------
# parse instruments 
# --------------------------------------------------------------------------------------
def parse_instruments(ctx) -> Dict[str, Dict]:
    objects_by_id = ctx["objects_by_id"]
    children_by_parent = ctx["children_by_parent"]
    edges = ctx["edges"]
    get_pretty_label = ctx["get_pretty_label"]

    buckets: Dict[str, Dict[str, Any]] = defaultdict(dict)

    def type_bucket_name(raw_type: str) -> str:
        t = (raw_type or "").lower()
        if t == "edt":
            return "EDT"
        if t in ("sh", "scanhost"):
            return "SCAN_HOST"
        return (raw_type or "MISC").upper()

    for oid, at in objects_by_id.items():
        t = at.get("type") or ""
        name = get_pretty_label(oid) or at.get("label") or oid

        # 收集面板
        panels, id2title = _collect_panels(children_by_parent, oid)
        if not panels:
            continue  # 没有 k=v 的面板就不算“有内容”

        # 箭头驱动的多级嵌套 + ChainGroup 后处理
        nested = _build_hierarchy_by_edges(panels, id2title, edges)
        nested = _postprocess_titles_chain_groups(nested)

        buckets[type_bucket_name(t)][name] = nested

    return buckets

# --------------------------------------------------------------------------------------
# SSN stream datapath
# --------------------------------------------------------------------------------------
def parse_datapath1(ctx, *, cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    支持点：
      1) 主路径：从每个 ssn_bus_data_in 找到最近的 ssn_bus_data_out
      2) sMux：两路（secondary、master）分别“线性就近回溯”；合并时按 secondary→master 的“两两交错（pairwise interleave）”
      3) 嵌套：为当前 sMux 向上查找最近父级 sMux，按 smux_lvl2 逐层包裹（外层在外、内层在内）
      4) 防重/防环/屏障：不重复包自己，也不会把已走过的主路径节点/下游节点吸进来
    """
    import re
    from collections import defaultdict, deque
    from typing import Optional, Tuple, List, Dict, Any, Set

    # ---------- 配置 ----------
    cfg = cfg or {}
    DEBUG = bool(cfg.get("debug", True))
    MAX_BACK = int(cfg.get("loop_max_back_hops", 32))

    LOOP_TYPES = set(
        cfg.get("loop_types", ["core", "sub_core", "pp", "ext_core"]))
    LOOP_STOPS = set(cfg.get("loop_stop_types", [
        "smux", "rppl", "ssn_bus_data_in", "op", "sh", "scanhost", "ssn_bus_data_out"
    ]))
    STOP_NEST_TYPES = set(
        cfg.get("stop_nest_types", ["sh", "scanhost", "op", "ssn_bus_data_out"]))
    SIBLING_SMUX = bool(
        cfg.get("sibling_smux_when_cascaded", False))  # False=默认嵌套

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

    # ---------- 调试 ----------
    def ntype(nid: str) -> str:
        return (get_type(nid) or "").lower() or "node"

    def nname(nid: str) -> str:
        return get_pretty_label(nid) or get_label(nid) or nid

    def dprint(*args, **kwargs):
        if DEBUG:
            print("[DP]", *args, **kwargs)

    # ---------- 主路径：从 IN 到 OUT（不强排） ----------
    def ordered_successors(nid: str) -> List[str]:
        return list(out_next.get(nid, []))

    # ---------- sMux 入端（secondary 优先） ----------
    def smux_inputs(smux_id: str) -> List[str]:
        secondary, master, others = [], [], []
        if DEBUG:
            dprint(
                f"  smux_inputs({smux_id} [{nname(smux_id)}]) in_prev edges:")
            for s, lbl in in_prev.get(smux_id, []):
                dprint(f"    {s} [{ntype(s)} {nname(s)}] --{lbl}--> {smux_id}")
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
            idx = 1 if secondary else 0
            starts.append(others[idx])
        # 去重
        uniq, seen = [], set()
        for x in starts:
            if x and x not in seen:
                uniq.append(x)
                seen.add(x)
        if DEBUG:
            dprint(
                f"    -> chosen starts (max 2): {[nname(x) for x in uniq[:2]]}")
        return uniq[:2]

    # ---------- 线性回溯（保持自然顺序，遇分叉就停） ----------
    def follow_upstream_line(start_id: str, barrier: set) -> List[str]:
        out: List[str] = []
        cur, steps = start_id, 0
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
                dprint(
                    f"    multiple predecessors for {cur} -> {[nname(p) for p in preds]}, stop here")
                break
            cur = preds[0]
        return out  # 近->远

    # ---------- 两路“成对交错” ----------
    def interleave_in_pairs(sec_seq: List[str], mst_seq: List[str]) -> List[str]:
        out, i, j = [], 0, 0
        while i < len(sec_seq) or j < len(mst_seq):
            if i < len(sec_seq):
                out.append(sec_seq[i])
                i += 1
            if i < len(sec_seq):
                out.append(sec_seq[i])
                i += 1
            if j < len(mst_seq):
                out.append(mst_seq[j])
                j += 1
            if j < len(mst_seq):
                out.append(mst_seq[j])
                j += 1
        return out

    # ---------- 找“最近上游 sMux”（避开自己与屏障） ----------
    def is_smux(nid: str) -> bool: return ntype(nid) == "smux"

    def find_nearest_upstream_smux(start_ids: List[str], barrier: set, avoid_smux: Set[str], max_back: int = 16) -> Optional[str]:
        dq, seen = deque(), set(barrier)
        for s in start_ids:
            if s not in seen:
                dq.append((s, 0))
                seen.add(s)
        while dq:
            nid, d = dq.popleft()
            if d > max_back:
                continue
            if is_smux(nid):
                if nid in avoid_smux:  # 避免自包、重复包
                    continue
                return nid
            t = ntype(nid)
            if t in LOOP_TYPES:
                for p, _ in in_prev.get(nid, []):
                    if p not in seen:
                        seen.add(p)
                        dq.append((p, d + 1))
        return None

    # ---------- 只构建“单个 sMux”的内部块（不含父/子） ----------
    def build_single_smux_block(smux_id: str, barrier: set) -> Dict[str, Any]:
        blk: Dict[str, Any] = {"name": nname(smux_id)}
        starts = smux_inputs(smux_id)
        # 两路线性回溯
        sec_seq = follow_upstream_line(starts[0], barrier | {smux_id}) if len(
            starts) >= 1 and starts[0] else []
        mst_seq = follow_upstream_line(starts[1], barrier | {smux_id}) if len(
            starts) >= 2 and starts[1] else []
        dprint(f"    seq.secondary (near->far): {[nname(x) for x in sec_seq]}")
        dprint(f"    seq.master    (near->far): {[nname(x) for x in mst_seq]}")
        merged = interleave_in_pairs(sec_seq, mst_seq)
        dprint(f"    merged pairwise: {[nname(x) for x in merged]}")
        inner_lvl = 1
        for uid in merged:
            blk[f"{ntype(uid)}_lvl{inner_lvl}"] = nname(uid)
            inner_lvl += 1
        return blk

    # ---------- 在主路径上继续向前找“下一个 sMux”（可选：同级或子级） ----------
    def next_smux_index(path: List[str], start_idx: int) -> Optional[int]:
        j = start_idx + 1
        dprint(
            f"  scan next sMux from path[{start_idx+1}..{len(path)-2}] (stop on {STOP_NEST_TYPES})")
        while j < len(path) - 1:
            tj = ntype(path[j])
            if tj in STOP_NEST_TYPES:
                dprint(
                    f"    stop_nest at path[{j}] = {path[j]} [{tj} {nname(path[j])}]")
                return None
            if tj == "smux":
                dprint(
                    f"    found next sMux at path[{j}] = {path[j]} [{nname(path[j])}]")
                return j
            j += 1
        dprint("    no further sMux found before tail")
        return None

    # ---------- 构造“当前 sMux + 子 + 父链”的嵌套块 ----------
    def parent_smux_chain(smux_id: str, barrier: set) -> List[str]:
        chain, seen = [], {smux_id}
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
        chain = [p for p in chain if p != smux_id]
        chain.reverse()  # 最外层在前
        if chain:
            dprint(
                f"  parents for smux {smux_id} [{nname(smux_id)}]: {[nname(x) for x in chain]}")
        return chain

    def build_smux_chain(path: List[str], i: int, barrier: set) -> Tuple[Dict[str, Any], int]:
        cur_smux = path[i]
        dprint(
            f"build_smux_chain: i={i}, smux={cur_smux} [{nname(cur_smux)}], barrier size={len(barrier)}")
        # (1) 当前 sMux 自身
        cur_block = build_single_smux_block(cur_smux, barrier)

        # (2) 子 sMux（沿主路径向前），默认做“嵌套子级”；若 SIBLING_SMUX=True 则同级
        j = next_smux_index(path, i)
        if j is not None and not SIBLING_SMUX:
            between = set(path[i+1:j+1])  # 防把中间主路径节点吸回上游
            child_block, j2 = build_smux_chain(path, j, barrier | between)
            # 只占一个键 smux_lvl2
            cur_block["smux_lvl2"] = child_block
            j = j2
        else:
            j = i

        # (3) 父链（向上游回溯），逐层把父 sMux 包在外面
        parents = parent_smux_chain(cur_smux, barrier)
        wrapped = cur_block
        for p in reversed(parents):  # 先包最近的
            if nname(p) == wrapped.get("name"):
                continue
            p_block = build_single_smux_block(p, barrier | {cur_smux})
            p_block["smux_lvl2"] = wrapped
            wrapped = p_block

        return wrapped, j

    # ---------- 主流程 ----------
    entries = [oid for oid, at in objects_by_id.items() if ntype(oid)
               == "ssn_bus_data_in"]
    dprint(
        f"FOUND {len(entries)} ssn_bus_data_in entries: {[nname(x) for x in entries]}")
    datapaths: Dict[str, Any] = {}
    dp_idx = 0

    for ei, bus_in_id in enumerate(entries):
        dprint("=" * 70)
        dprint(f"[ENTRY {ei}] start from {bus_in_id} [{nname(bus_in_id)}]")

        # BFS 到最近的 ssn_bus_data_out
        seen, prev, q = {bus_in_id}, {}, deque([bus_in_id])
        out_id: Optional[str] = None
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
            dprint("  !!! no ssn_bus_data_out reachable, skip this entry")
            continue

        # 回溯主路径
        path, cur = [], out_id
        while True:
            path.append(cur)
            if cur == bus_in_id:
                break
            cur = prev[cur]
        path.reverse()
        dprint("MAIN PATH:",
               " -> ".join(f"[{ntype(n)} {nname(n)}]" for n in path))

        # 连接信息
        bin_lbl, bout_lbl = nname(bus_in_id), nname(out_id)
        m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", bin_lbl or "")
        width = (abs(int(m.group(1)) - int(m.group(2))) + 1) if m else 0
        clk = get_node_attr(out_id).get("clock", "")

        # 构建 order
        order: Dict[str, Any] = {}
        lvl, barrier_seen = 0, {bus_in_id}
        i = 1
        while i < len(path) - 1:
            nid, t = path[i], ntype(path[i])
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
            order[f"{t}_lvl{lvl}"] = nname(nid)
            dprint(f"  write order key {t}_lvl{lvl} = {nname(nid)}")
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


def parse_datapath(ctx, *, cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    规则：
      • 从每个 SSN_BUS_DATA_OUT 出发反向到最近的 SSN_BUS_DATA_IN；
      • 最终 order 严格按 OUT→…→IN；
      • 主路径遇到 sMux：在块内先 master、后 secondary 回溯；分支中遇到 sMux 递归缩进；
      • 若 master 与 secondary 在同一上游节点汇合（LCA），该节点属于主干，不进入 sMux；
        两条分支在到达 LCA 前的那段才进入 sMux；
      • 主路径上只有“相邻”的 sMux 才嵌套；一旦二者之间有主干模块，则不嵌套。
    """
    # ---------- 配置 ----------
    cfg = cfg or {}
    DEBUG: bool = bool(cfg.get("debug", True))
    MAX_BACK: int = int(cfg.get("loop_max_back_hops", 64))

    BRANCH_TYPES: Set[str] = set(cfg.get("branch_types", [
        "pp", "core", "sub_core", "ext_core", "fifo", "bfd", "bfm"
    ]))
    BRANCH_STOPS: Set[str] = set(cfg.get("branch_stop_types", [
        "op", "sh", "scanhost", "rppl", "ssn_bus_data_in", "ssn_bus_data_out"
    ]))
    STOP_NEST_TYPES: Set[str] = set(cfg.get("stop_nest_types", [
        "op", "sh", "scanhost", "ssn_bus_data_out"
    ]))

    # ---------- 便捷访问 ----------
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

    # ---------- 邻接 ----------
    out_next: Dict[str, List[str]] = defaultdict(list)             # u -> [v ...]
    in_prev: Dict[str, List[Tuple[str, str]]] = defaultdict(list)  # v -> [(u, edge_label), ...]

    for e in edges:
        s, t = e.get("source"), e.get("target")
        if s and t:
            out_next[s].append(t)
            in_prev[t].append((s, (e.get("label") or "").strip()))

    # ---------- 反向 BFS：从 OUT 找最近 IN ----------
    def ordered_predecessors(nid: str) -> List[str]:
        return [s for (s, _) in in_prev.get(nid, [])]

    # ---------- sMux 入端：先 master 后 secondary ----------
    def smux_inputs_master_first(smux_id: str) -> List[str]:
        master, secondary, others = [], [], []
        dprint(f"  smux_inputs({smux_id} [{nname(smux_id)}]) in_prev edges:")
        for s, lbl in in_prev.get(smux_id, []):
            dprint(f"    {s} [{ntype(s)} {nname(s)}]  --{lbl}--> {smux_id}")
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

        uniq, seen = [], set()
        for x in starts:
            if x and x not in seen:
                uniq.append(x)
                seen.add(x)
        dprint(f"    -> chosen starts (max 2): {[nname(x) for x in uniq[:2]]}")
        return uniq[:2]

    # ---------- 多前驱的择优 ----------
    def choose_pred(preds: List[str]) -> Optional[str]:
        if not preds:
            return None
        if len(preds) == 1:
            return preds[0]
        prio = {"smux": 0, "pp": 1, "ext_core": 2, "core": 3, "sub_core": 4}
        preds_sorted = sorted(preds, key=lambda p: prio.get(ntype(p), 9))
        dprint(f"    multiple predecessors -> choose {nname(preds_sorted[0])}")
        return preds_sorted[0]

    # ---------- 仅为“找 LCA”而采集的直线上游（不做嵌套） ----------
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
            if not cur:
                break
        return seq  # 近→远

    # ---------- 分支线性回溯（支持：遇到 smux 递归；遇到 extra_stop/LCA 停） ----------
    def walk_branch_with_nested_smux(start_id: str, barrier: set, extra_stop: Set[str]) -> List[Tuple[str, Any]]:
        res: List[Tuple[str, Any]] = []
        cur, steps, local_seen = start_id, 0, set()

        while cur and cur not in barrier and steps < MAX_BACK:
            if cur in extra_stop:
                dprint(f"    stop branch at {nname(cur)} (hit LCA/trunk)")
                break

            t = ntype(cur)
            if t in BRANCH_STOPS:
                dprint(
                    f"    stop branch at {cur} [{t} {nname(cur)}] (BRANCH_STOP)")
                break
            if cur in local_seen:
                dprint(f"    stop branch at {cur} (local cycle)")
                break

            if is_smux(cur):
                dprint(f"    hit nested sMux at {cur} [{nname(cur)}], recurse")
                nested = build_smux_block_recursive(
                    cur, barrier | local_seen | {cur})
                res.append(("smux", nested))
                break  # 嵌套块负责更上游，当前线到此为止
            else:
                res.append(("node", cur))

            local_seen.add(cur)
            steps += 1

            preds = [p for (p, _) in in_prev.get(cur, []) if p not in barrier]
            if not preds:
                break
            nxt = choose_pred(preds)
            if not nxt:
                break
            cur = nxt

        return res  # 近→远的条目序列

    # ---------- 构建“单个 sMux 内部块”（LCA/主干感知 + 分支嵌套） ----------
    def build_smux_block_recursive(smux_id: str, barrier: set) -> Dict[str, Any]:
        blk: Dict[str, Any] = {"name": nname(smux_id)}
        starts = smux_inputs_master_first(smux_id)

        # 计算 LCA（主干节点）：以 master 链为参考，secondary 碰到的第一个公共点
        lca: Optional[str] = None
        if len(starts) == 2 and starts[0] and starts[1]:
            master_chain = collect_up_line_nodes(
                starts[0], barrier | {smux_id})
            master_set = set(master_chain)
            sec_cur, steps = starts[1], 0
            while sec_cur and sec_cur not in barrier and steps < MAX_BACK:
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
        if lca:
            dprint(
                f"    LCA(trunk) detected for {nname(smux_id)}: {nname(lca)}")

        # 先 master 分支（止步于 LCA，不包含 LCA）
        inner_lvl = 1
        if len(starts) >= 1 and starts[0]:
            stop_set = {lca} if lca else set()
            seq = walk_branch_with_nested_smux(
                starts[0], barrier | {smux_id}, stop_set)
            dprint(
                f"    master branch entries: {[('smux' if k=='smux' else nname(v)) for k,v in seq]}")
            for kind, payload in seq:
                if kind == "node":
                    uid = payload
                    blk[f"{pref(ntype(uid))}_lvl{inner_lvl}"] = nname(uid)
                    inner_lvl += 1
                else:
                    blk[f"smux_lvl{inner_lvl}"] = payload
                    inner_lvl += 1

        # 再 secondary 分支（同样止步于 LCA，不包含 LCA）
        if len(starts) >= 2 and starts[1]:
            stop_set = {lca} if lca else set()
            seq = walk_branch_with_nested_smux(
                starts[1], barrier | {smux_id}, stop_set)
            dprint(
                f"    secondary branch entries: {[('smux' if k=='smux' else nname(v)) for k,v in seq]}")
            for kind, payload in seq:
                if kind == "node":
                    uid = payload
                    blk[f"{pref(ntype(uid))}_lvl{inner_lvl}"] = nname(uid)
                    inner_lvl += 1
                else:
                    blk[f"smux_lvl{inner_lvl}"] = payload
                    inner_lvl += 1

        return blk

    # ---------- 仅当“紧邻”下一个节点就是 sMux 时，才在主路径里嵌套 ----------
    def next_adjacent_smux_index(path: List[str], i: int) -> Optional[int]:
        j = i + 1
        if j < len(path) - 1 and ntype(path[j]) == "smux":
            dprint(
                f"    found adjacent sMux at path[{j}] = {path[j]} [{nname(path[j])}]")
            return j
        return None

    def build_smux_chain_on_main(path: List[str], i: int, barrier: set) -> Tuple[Dict[str, Any], int]:
        cur_smux = path[i]
        dprint(
            f"build_smux_chain: i={i}, smux={cur_smux} [{nname(cur_smux)}], barrier size={len(barrier)}")
        cur_block = build_smux_block_recursive(cur_smux, barrier)
        j = next_adjacent_smux_index(path, i)
        if j is not None:
            between = set(path[i+1: j+1])
            child_block, j2 = build_smux_chain_on_main(
                path, j, barrier | between)
            cur_block["smux_lvl2"] = child_block
            j = j2
        else:
            j = i
        return cur_block, j

    # ---------- 主流程：以每个 OUT 为入口 ----------
    entries = [oid for oid, at in objects_by_id.items() if ntype(oid)
               == "ssn_bus_data_out"]
    dprint(
        f"FOUND {len(entries)} ssn_bus_data_out entries: {[nname(x) for x in entries]}")

    datapaths: Dict[str, Any] = {}
    dp_idx = 0

    for ei, bus_out_id in enumerate(entries):
        dprint("=" * 70)
        dprint(
            f"[ENTRY {ei}] start from OUT {bus_out_id} [{nname(bus_out_id)}]")

        seen = {bus_out_id}
        prev: Dict[str, str] = {}
        q = deque([bus_out_id])
        in_id: Optional[str] = None

        while q:
            u = q.popleft()
            if ntype(u) == "ssn_bus_data_in":
                in_id = u
                dprint(f"  reached IN at {u} [{nname(u)}]")
                break
            for p in ordered_predecessors(u):
                if p not in seen:
                    seen.add(p)
                    prev[p] = u
                    q.append(p)
                    dprint(
                        f"    enqueue {p} [{ntype(p)} {nname(p)}], prev[{p}]={u}")

        if not in_id:
            dprint("  !!! no ssn_bus_data_in reachable, skip this OUT")
            continue

        # 构造 OUT→…→IN 主路径
        path_in_to_out: List[str] = []
        cur = in_id
        while True:
            path_in_to_out.append(cur)
            if cur == bus_out_id:
                break
            cur = prev[cur]
        path: List[str] = list(reversed(path_in_to_out))
        dprint("MAIN PATH (OUT->IN):",
               " -> ".join(f"[{ntype(n)} {nname(n)}]" for n in path))

        # 连接信息
        bin_lbl = nname(in_id)
        bout_lbl = nname(bus_out_id)
        width = width_from(bin_lbl) or 0
        clk = get_node_attr(bus_out_id).get("clock", "")

        # 填 order
        order: Dict[str, Any] = {}
        lvl = 0
        barrier_seen = {bus_out_id}
        i = 1
        while i < len(path) - 1:
            nid = path[i]
            t = ntype(nid)
            dprint(
                f"ORDER STEP: path[{i}] = {nid} [{t} {nname(nid)}], lvl={lvl}")

            if t == "smux":
                block, j = build_smux_chain_on_main(
                    path, i, barrier_seen.copy())
                order[f"sMux_lvl{lvl}"] = block
                dprint(f"  write order key sMux_lvl{lvl}, jump i {i} -> {j+1}")
                lvl += 1
                i = j + 1
                barrier_seen.update(path[:i])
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

# --------------------------------------------------------------------------------------
# Main entry
# --------------------------------------------------------------------------------------
def parse_drawio(xml_path: str) -> Dict[str, Any]:
    ctx = parse_graph(xml_path)

    out: Dict[str, Any] = {}
    out["#yaml"] = 'DFT_SPEC'
    # TAP
    taps = parse_taps(ctx)
    if taps:
        out["MGC_IJTAG_INS_SPEC"] = taps
        
    bisr = parse_all_bisr(ctx)
    if bisr:
        out["MGC_REPAIR_INS_SPEC"] = bisr

    # SSN stream
    ssn_stream: Dict[str, Any] = {}

    dp = parse_datapath(ctx, cfg={"debug": True, "sibling_smux_when_cascaded": True})
    if dp:
        ssn_stream["DATAPATH"] = dp

    instruments = parse_instruments(ctx)
    if instruments:
        ssn_stream["INSTRUMENTS"] = instruments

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
