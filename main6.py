import xml.etree.ElementTree as ET
import re
import html
from collections import defaultdict, deque
from typing import Optional, Dict, List, Tuple, Any

# -----------------------------
# Utils
# -----------------------------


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


# -----------------------------
# Graph build
# -----------------------------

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


# -----------------------------
# TAP (kept from earlier version)
# -----------------------------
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


# -----------------------------
# EDT / ScanHost (INSTRUMENTS)
# -----------------------------
# -----------------------------
# helpers for dynamic panels
# -----------------------------
def _panel_title(cell_value: Optional[str]) -> str:
    """HTML -> title (第一行非空文本)；保留原字面（区分大小写），用于当作 key。"""
    title, _ = split_panel(cell_value or "")
    return title.strip()


def _panel_kv(cell_value: Optional[str]) -> Dict[str, Any]:
    """HTML -> {k:v}，保留原字段名；不重命名键。"""
    _, kv_lines = split_panel(cell_value or "")
    return parse_kv_lines(kv_lines)

# -----------------------------
# EDT / ScanHost (INSTRUMENTS)  — DYNAMIC
# -----------------------------
# ---------- 公共：收集一个父对象下的“面板” ----------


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


# -------- BISR: helpers --------

def _norm_list_from_value(v: str):
    # 拆逗号/空白，去掉包裹引号
    s = _sanitize_value_quotes(str(v))
    parts = [p.strip() for p in re.split(r"[,\s]+", s) if p.strip()]
    return parts


# -------- BISR: main --------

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


def parse_edt_and_scanhost(ctx) -> Dict[str, Dict]:
    objects_by_id = ctx["objects_by_id"]
    children_by_parent = ctx["children_by_parent"]
    edges = ctx["edges"]
    get_pretty_label = ctx["get_pretty_label"]

    res = {"EDT": {}, "SCAN_HOST": {}}

    for oid, at in objects_by_id.items():
        t = (at.get("type") or "").lower()
        if t not in ("edt", "sh", "scanhost"):
            continue

        # 名称
        if t == "edt":
            name = (at.get("label") or "EDT").lower()   # 保持你原来的 EDT 小写
            bucket = res["EDT"]
        else:
            name = get_pretty_label(oid) or at.get("label") or "ScanHost"
            bucket = res["SCAN_HOST"]

        # 1) 收集本对象内的面板
        panels, id2title = _collect_panels(children_by_parent, oid)

        # 2) 基于箭头的通用层级化（支持多级）
        nested = _build_hierarchy_by_edges(panels, id2title, edges)

        # 3) 可选的标题后处理：只按模式改名/拆分（不对其它标题做任何特判）
        nested = _postprocess_titles_chain_groups(nested)

        bucket[name] = nested

    return res


# -----------------------------
# SSN stream datapath
# -----------------------------

def parse_datapath(ctx) -> Dict[str, Any]:
    objects_by_id = ctx["objects_by_id"]
    neigh = ctx["neigh"]
    get_type = ctx["get_type"]
    get_label = ctx["get_label"]
    get_pretty_label = ctx["get_pretty_label"]
    get_node_attr = ctx["get_node_attr"]
    edges = ctx["edges"]

    # Helper: width from label like NAME[31:0]
    def bus_width_from_label(lbl: str) -> Optional[int]:
        m = re.search(r"\[(\d+)\s*:\s*(\d+)\]", lbl)
        if not m:
            return None
        msb, lsb = int(m.group(1)), int(m.group(2))
        return abs(msb - lsb) + 1

    # find an edge label touching a node that matches token (e.g., secondary_bus_data_in)
    def edge_label_touching(node_id: str, token: str) -> Optional[str]:
        token_l = token.lower()
        for e in edges:
            if e.get("source") == node_id or e.get("target") == node_id:
                lbl = (e.get("label") or "").strip()
                if lbl and token_l in lbl.lower():
                    return lbl
        return None

    datapaths: List[Dict[str, Any]] = []

    # index nodes by type
    by_type: Dict[str, List[str]] = defaultdict(list)
    for oid, at in objects_by_id.items():
        t = (at.get("type") or "").lower()
        if t:
            by_type[t].append(oid)

    for bus_in_id in by_type.get("ssn_bus_data_in", []):
        # rppl neighbor (must exist)
        rppl_id = None
        for nb in neigh.get(bus_in_id, []):
            if get_type(nb).lower() == "rppl":
                rppl_id = nb
                break
        if not rppl_id:
            continue

        # try to find sMux then ScanHost; if no sMux, try rppl -> ScanHost directly
        sMux_id = None
        sh_id = None
        for nb in neigh.get(rppl_id, []):
            tp = get_type(nb).lower()
            if tp == "smux":
                sMux_id = nb
            if tp in ("sh", "scanhost"):
                sh_id = nb
        if not sh_id and sMux_id:
            for nb in neigh.get(sMux_id, []):
                if get_type(nb).lower() in ("sh", "scanhost"):
                    sh_id = nb
                    break
        if not sh_id:
            # unable to build datapath
            continue

        # OutputPipeline neighbor from ScanHost
        op_id = None
        for nb in neigh.get(sh_id, []):
            if get_type(nb).lower() == "op":
                op_id = nb
                break
        if not op_id:
            continue

        # output bus neighbor from op
        bus_out_id = None
        for nb in neigh.get(op_id, []):
            if get_type(nb).lower() == "ssn_bus_data_out":
                bus_out_id = nb
                break
        if not bus_out_id:
            continue

        # connections and width
        bus_in_lbl = get_pretty_label(bus_in_id) or get_label(bus_in_id)
        bus_out_lbl = get_pretty_label(bus_out_id) or get_label(bus_out_id)
        width = bus_width_from_label(bus_in_lbl) or 0
        bus_out_clock = get_node_attr(bus_out_id).get("clock", "")

        # Build sMux sub-sequence only if sMux exists
        smux_block: Dict[str, str] = {}
        if sMux_id:
            # capture secondary_bus_data_in edge label if present
            # sec_lbl = edge_label_touching(sMux_id, "secondary_bus_data_in")
            # if sec_lbl:
            #     smux_block["secondary_bus_data_in"] = sec_lbl

            # collect cores/pp around sMux & rppl (BFS limited depth)
            def collect_core_pp(start_ids: List[str]) -> List[str]:
                seen = set()
                out = []
                dq = deque([(sid, 0) for sid in start_ids])
                while dq:
                    nid, d = dq.popleft()
                    if nid in seen:
                        continue
                    seen.add(nid)
                    if d > 4:
                        continue
                    for nb in neigh.get(nid, []):
                        if nb in seen:
                            continue
                        t = get_type(nb).lower()
                        if t in ("core", "pp"):
                            out.append(nb)
                        dq.append((nb, d + 1))
                # unique keeping order
                uniq = []
                seen2 = set()
                for n in out:
                    if n not in seen2:
                        uniq.append(n)
                        seen2.add(n)
                return uniq

            core_pp_nodes = collect_core_pp([sMux_id, rppl_id])

            # interpret labels -> (kind, index, direction)
            cores: Dict[int, str] = {}
            pp_to: Dict[int, str] = {}
            pp_from: Dict[int, str] = {}
            for nid in core_pp_nodes:
                lbl = get_pretty_label(nid)
                t = get_type(nid).lower()
                if t == "core":
                    m = re.search(r"core\s*(\d+)", lbl, flags=re.I)
                    if m:
                        cores[int(m.group(1))] = lbl
                elif t == "pp":
                    m = re.search(r"to_core\s*(\d+)", lbl, flags=re.I)
                    if m:
                        pp_to[int(m.group(1))] = lbl
                        continue
                    m = re.search(r"from_core\s*(\d+)", lbl, flags=re.I)
                    if m:
                        pp_from[int(m.group(1))] = lbl
                        continue

            lvl = 1
            for idx in sorted(set(list(cores.keys()) + list(pp_to.keys()) + list(pp_from.keys()))):
                # place from->core->to for each index where present
                if idx in pp_from:
                    smux_block[f"pp_lvl{lvl}"] = pp_from[idx]
                    lvl += 1
                if idx in cores:
                    smux_block[f"core_lvl{lvl}"] = cores[idx]
                    lvl += 1
                if idx in pp_to:
                    smux_block[f"pp_lvl{lvl}"] = pp_to[idx]
                    lvl += 1

        # Build order with dynamic levels (rppl level depends on presence of sMux)
        order: Dict[str, Any] = {
            "op_lvl0": get_pretty_label(op_id),
            "sh_lvl1": get_pretty_label(sh_id),
        }
        if sMux_id and smux_block:
            order["sMux_lvl2"] = smux_block
            order["rppl_lvl3"] = get_pretty_label(rppl_id)
        else:
            order["rppl_lvl2"] = get_pretty_label(rppl_id)

        datapaths.append({
            "output_bus_width": width,
            "connections": {
                "bus_clock_in": bus_out_clock,
                "bus_data_in": bus_in_lbl,
                "bus_data_out": bus_out_lbl,
            },
            "order": order,
        })

    out_dp: Dict[str, Any] = {}
    for i, d in enumerate(datapaths):
        out_dp[f"DATAPATH_{i}"] = d
    return out_dp


# -----------------------------
# YAML printer
# -----------------------------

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


# -----------------------------
# Main entry
# -----------------------------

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

    dp = parse_datapath(ctx)
    if dp:
        ssn_stream["DATAPATH"] = dp

    instr = parse_edt_and_scanhost(ctx)
    if instr.get("EDT") or instr.get("SCAN_HOST"):
        ssn_stream["INSTRUMENTS"] = {}
        if instr.get("EDT"):
            ssn_stream["INSTRUMENTS"]["EDT"] = instr["EDT"]
        if instr.get("SCAN_HOST"):
            ssn_stream["INSTRUMENTS"]["SCAN_HOST"] = instr["SCAN_HOST"]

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
