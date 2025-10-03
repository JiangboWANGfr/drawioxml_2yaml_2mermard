#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Dict, List, Tuple, Optional, Set
import argparse
import sys
import re
import html

# -----------------------------
# Helpers: text cleaning / escaping
# -----------------------------


def escape_mermaid_label(s: str) -> str:
    if s is None:
        return ""
    # 不要用反斜杠转义，改用 HTML 实体
    s = s.replace("&", "&amp;")     # 先转 &
    s = s.replace('"', "&quot;")    # " -> &quot;
    s = s.replace("|", "&#124;")    # | -> &#124; （避免和 -->|...| 冲突）
    # 下面这些通常不会触发冲突，但保留也安全
    # s = s.replace("[", "\\[").replace("]", "\\]")
    # s = s.replace("{", "\\{").replace("}", "\\}")
    s = s.replace("\n", "<br/>")    # 多行
    return s


def strip_html(s: Optional[str]) -> str:
    """Draw.io value -> plain text (保留换行语义)"""
    if not s:
        return ""
    t = html.unescape(s)

    # 换行型标签 -> \n
    t = re.sub(r"(?i)<br\s*/?>", "\n", t)
    t = re.sub(r"(?i)<hr[^>]*>", "\n", t)
    t = re.sub(r"(?i)</\s*(p|div|li|h[1-6]|table|tr|td|th)\s*>", "\n", t)
    # 开始标签直接去掉
    t = re.sub(r"(?i)<\s*(p|div|li|h[1-6]|table|tr|td|th)[^>]*>", "", t)
    # 内联标签去掉，不换行
    t = re.sub(
        r"(?i)</?\s*(span|b|u|i|strong|em|small|sup|sub|font)[^>]*>", "", t)
    # 兜底去标签
    t = re.sub(r"<[^>]+>", "", t)

    t = t.replace("\xa0", " ").replace("&nbsp;", " ")
    t = re.sub(r"\r\n?|\r", "\n", t)
    t = re.sub(r"\n{2,}", "\n", t)
    return t.strip()


def split_title_body(value: Optional[str]) -> Tuple[str, List[str]]:
    """把面板文本拆成 标题 + 多行正文（保持原始等号/引号等）"""
    txt = strip_html(value)
    if not txt:
        return "", []
    lines = [ln for ln in (ln.strip() for ln in txt.splitlines()) if ln]
    if not lines:
        return "", []
    return lines[0], lines[1:]


# def escape_mermaid_label(s: str) -> str:
#     """Mermaid 节点/边 文本转义 + 把换行变成 <br/>"""
#     if s is None:
#         return ""
#     s = s.replace("\\", "\\\\")
#     s = s.replace('"', '\\"')
#     s = s.replace("[", "\\[").replace("]", "\\]")
#     s = s.replace("{", "\\{").replace("}", "\\}")
#     s = s.replace("|", "\\|")
#     s = s.replace("\n", "<br/>")
#     return s


def sanitize_id(raw: str) -> str:
    """Mermaid 节点 id 友好化"""
    sid = re.sub(r"[^a-zA-Z0-9_]", "_", raw)
    if not re.match(r"^[A-Za-z_]", sid):
        sid = "N_" + sid
    return sid


# -----------------------------
# Parse draw.io XML to structures
# -----------------------------

def parse_drawio(xml_path: str):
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

    # 收集边（以及它的边文本）
    edges: List[Dict[str, Optional[str]]] = []
    for cid, c in cells_by_id.items():
        if c.get("edge") == "1":
            lbl = None
            for ch in children_by_parent.get(cid, []):
                if ch.get("vertex") == "1":  # 边标签是挂在 edge 节点下的 vertex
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

    return objects_by_id, cells_by_id, children_by_parent, edges


def is_edge_label_vertex(cell_id: str,
                         cells_by_id: Dict[str, Dict[str, str]]) -> bool:
    """判断一个 vertex 是否是边的标签（要跳过，不当作节点输出）"""
    c = cells_by_id.get(cell_id) or {}
    style = c.get("style") or ""
    parent = c.get("parent")
    if "edgeLabel" in style:
        return True
    if parent and (cells_by_id.get(parent) or {}).get("edge") == "1":
        return True
    return False


def is_anchor_cell(cell_attr: Dict[str, str]) -> bool:
    return "shape=mxgraph.er.anchor" in (cell_attr.get("style") or "")


# -----------------------------
# Build Mermaid
# -----------------------------

def build_mermaid(xml_path: str, direction: str = "LR") -> str:
    objects_by_id, cells_by_id, children_by_parent, edges = parse_drawio(
        xml_path)

    # -------- 1) 先准备所有“节点标签”
    node_label: Dict[str, str] = {}
    node_parent: Dict[str, str] = {}  # 节点归属哪个 object（用于 subgraph）
    used_ids: Set[str] = set()

    # a) object 自身（GPIO/TAP 等）
    for oid, at in objects_by_id.items():
        lbl = at.get("label") or ""
        lbl = strip_html(lbl)
        if lbl:
            node_label[oid] = lbl
            used_ids.add(oid)

    # b) 所有 vertex=1 的 mxCell（如三角形、普通面板等）
    for cid, c in cells_by_id.items():
        if c.get("vertex") != "1":
            continue
        if is_edge_label_vertex(cid, cells_by_id):
            continue  # 跳过边标签
        # 跳过 anchor（它只用来给 subgraph 命名）
        if is_anchor_cell(c):
            continue

        value = c.get("value")
        title, body = split_title_body(value)
        if not title and not body:
            continue

        # 面板节点：标题 + 正文多行
        if body:
            label = escape_mermaid_label(title) + "<br/>" + "<br/>".join(
                escape_mermaid_label(b) for b in body
            )
        else:
            label = escape_mermaid_label(title)

        node_label[cid] = label
        used_ids.add(cid)

        # 记录父级（若直接挂在某个 object 下，则视为 subgraph 成员）
        par = c.get("parent")
        if par and par in objects_by_id:
            node_parent[cid] = par

    # -------- 2) subgraph：凡 object 下存在 anchor 的，一律用 subgraph 包裹
    # (object_id, title, node_ids)
    subgraphs: List[Tuple[str, str, List[str]]] = []
    inside_subgraph: Set[str] = set()

    for oid, at in objects_by_id.items():
        # 找 anchor 作为标题；没有就用 object 的 label/type
        title = None
        for ch in children_by_parent.get(oid, []):
            if ch.get("vertex") == "1" and is_anchor_cell(ch):
                title = strip_html(ch.get("value"))
                break
        if not title:
            title = strip_html(at.get("label") or at.get("type") or oid)

        # 收集该 object 直接子面板/子节点
        members: List[str] = []
        for ch in children_by_parent.get(oid, []):
            cid = ch.get("id")
            if not cid:
                continue
            if is_anchor_cell(ch):
                continue
            if ch.get("vertex") == "1" and not is_edge_label_vertex(cid, cells_by_id):
                if cid in node_label:
                    members.append(cid)

        if members:
            subgraphs.append((oid, title, members))
            inside_subgraph.update(members)
            

    # -------- 3) 输出 Mermaid 文本
    out: List[str] = []
    out.append(f"flowchart {direction}")

    # 3a) 先输出 subgraph 模块
    for oid, title, members in subgraphs:
        sg_id = sanitize_id(oid)
        out.append(f'  subgraph {sg_id}["{escape_mermaid_label(title)}"]')
        for mid in members:
            nid = sanitize_id(mid)
            out.append(f'    {nid}["{node_label[mid]}"]')
        out.append("  end")
        out.append("")

    # 3b) 输出“未归属 subgraph”的其余节点（GPIO、TAP、三角形等）
    for nid, label in node_label.items():
        if nid in inside_subgraph:
            continue
        # 不把 subgraph 的 object 自身再次作为节点输出
        if nid in objects_by_id and any(nid == sg_oid for sg_oid, _, _ in subgraphs):
            continue
        out.append(f'  {sanitize_id(nid)}["{label}"]')

    # 3c) 输出边（有标签的用 -->|label| ）
    for e in edges:
        s, t = e.get("source"), e.get("target")
        if not s or not t:
            continue
        # 端点必须存在于 node_label 或者是 object（因为 object 有时也作为端点）
        if (s not in node_label) and (s not in objects_by_id):
            continue
        if (t not in node_label) and (t not in objects_by_id):
            continue

        sid = sanitize_id(s)
        tid = sanitize_id(t)
        lbl = e.get("label")
        if lbl:
            out.append(f'  {sid} -->|{escape_mermaid_label(lbl)}| {tid}')
        else:
            out.append(f'  {sid} --> {tid}')

    return "\n".join(out) + "\n"


# -----------------------------
# CLI
# -----------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Convert draw.io XML to Mermaid flowchart")
    ap.add_argument("xml", help="input draw.io .xml file")
    ap.add_argument("--dir", default="LR", choices=["LR", "TB", "RL", "BT"],
                    help="flow direction: LR/TB/RL/BT (default: LR)")
    args = ap.parse_args()

    try:
        print(build_mermaid(args.xml, args.dir), end="")
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
