from __future__ import annotations
from typing import Dict, Any, List, Optional, Tuple
import xml.etree.ElementTree as ET
import re
import html
import json


# ----------------------------
# Small utils
# ----------------------------
def strip_html(s: Optional[str]) -> str:
    if not s:
        return ""
    txt = html.unescape(s)
    txt = re.sub(r"(?i)<br\s*/?>", "\n", txt)
    txt = re.sub(r"(?i)<hr[^>]*>", "\n", txt)
    txt = re.sub(r"(?i)</\s*(p|div|li|h[1-6]|table|tr|td|th)\s*>", "\n", txt)
    txt = re.sub(r"(?i)<\s*(p|div|li|h[1-6]|table|tr|td|th)[^>]*>", "", txt)
    txt = re.sub(
        r"(?i)</?\s*(span|b|u|i|strong|em|small|sup|sub|font)[^>]*>", "", txt)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = txt.replace("\xa0", " ").replace("&nbsp;", " ")
    txt = re.sub(r"\r\n|\r", "\n", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt.strip()


def parse_style_kv(style: Optional[str]) -> Dict[str, str]:
    """
    mxCell 的 style 通常是: key=value;key=value;...; 也可能有裸 token。
    我们只抽 key=value 的部分。
    """
    if not style:
        return {}
    out: Dict[str, str] = {}
    parts = style.split(";")
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip()] = v.strip()
        else:
            # 裸 token 也可能有用，但这里先不收
            pass
    return out
  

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
            "source_pin": src,
            "target_pin": tgt,
            "source_ip": src_ip,
            "target_ip": tgt_ip,
            "label": edge_label,
        }

    return {"ips": ips, "ports": ports, "edges": edges}


# ----------------------------
# CLI usage
# ----------------------------
if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python parse_dftsip.py <drawio.xml> [--pretty]")
        sys.exit(1)

    res = parse_three_tables(sys.argv[1])
    pretty = (len(sys.argv) > 2 and sys.argv[2] == "--pretty")
    print(json.dumps(res, ensure_ascii=False, indent=2 if pretty else None))
