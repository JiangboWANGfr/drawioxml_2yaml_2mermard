import xml.etree.ElementTree as ET
import yaml

tree = ET.parse("./test_tap.drawio.xml")
graph_root = tree.find(".//root")

objects = {}
for obj in graph_root.findall("object"):
    objects[obj.attrib["id"]] = {
        "label": obj.attrib.get("label", ""),
        "type": obj.attrib.get("type", ""),
        "attrs": {k: v for k, v in obj.attrib.items() if k not in ["label", "id", "type"]}
    }

edges = [
    {"src": e.attrib.get("source"), "dst": e.attrib.get("target")}
    for e in graph_root.findall("mxCell")
    if e.attrib.get("edge") == "1"
]


def connected(id_):
    return [e["dst"] for e in edges if e["src"] == id_] + \
           [e["src"] for e in edges if e["dst"] == id_]


spec = {}

for tap_id, tap_obj in objects.items():
    if tap_obj["type"] != "TAP":
        continue
    tap_label = tap_obj["label"]
    tap_block = {"TAP_PORTS_ATTRIBUTE": {},
                 "TAP_PORTS": {}, "TAP_INTERFACE": {}}

    if "tdo_en_polarity" in tap_obj["attrs"]:
        tap_block["TAP_INTERFACE"]["MBIST_CHIP_IJTAG_TDO_EN_POLARITY"] = tap_obj["attrs"]["tdo_en_polarity"]

    # 找所有与 TAP 相连的 persistent buffer
    for buf_id in connected(tap_id):
        buf = objects.get(buf_id)
        if not buf:
            continue
        buf_label = buf["label"]
        # 找 GPIO
        for gpio_id in connected(buf_id):
            gpio = objects.get(gpio_id)
            if not gpio or not gpio["label"].startswith("GPIO"):
                continue
            sig = list(gpio["attrs"].values())[0]  # 比如 "TDI"
            key = f"MBIST_CHIP_IJTAG_{sig}"
            tap_block["TAP_PORTS_ATTRIBUTE"][key] = gpio["label"]
            tap_block["TAP_PORTS"][key] = gpio["label"]
            tap_block["TAP_INTERFACE"][key] = buf_label
            if sig == "TDO":
                # 找对应的 TDO_EN buffer
                for buf2_id in connected(tap_id):
                    buf2 = objects.get(buf2_id)
                    if buf2 and "tdo_en" in buf2["label"]:
                        tap_block["TAP_INTERFACE"]["MBIST_CHIP_IJTAG_TDO_EN"] = buf2["label"]

    spec[tap_label] = tap_block

yaml_str = yaml.dump({"MGC_IJTAG_INS_SPEC": spec},
                     allow_unicode=True, sort_keys=False)
print(yaml_str)
