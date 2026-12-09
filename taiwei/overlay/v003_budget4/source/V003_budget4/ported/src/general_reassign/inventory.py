from __future__ import annotations

import collections
from pathlib import Path
from typing import Any, Iterable

from .common import digest, unhex_name

HBT_MASTERS = {"HBT_BOTIN", "HBT_TOPIN"}


def tier(master: str, suffixes: dict[str, str] | None = None) -> str | None:
    suffixes = suffixes or {"upper": "_upper", "bottom": "_bottom"}
    for name, suffix in suffixes.items():
        if master.endswith(suffix):
            return name
    return None


def is_hbt(instance: dict[str, Any]) -> bool:
    return instance.get("master") in HBT_MASTERS


def parse(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = {
        "dbu": None,
        "core": None,
        "die": None,
        "instances": {},
        "nets": {},
        "hbt_pins": {},
        "masters": {},
        "rows": [],
        "ports": {},
        "wire_status": {},
        "format": "general_reassign_inventory_v1",
        "all_iterms": {}, "sta_instance_names": {}, "sta_port_names": {},
    }
    current_net: str | None = None
    for line_number, raw in enumerate(Path(path).open(encoding="utf-8", errors="strict"), 1):
        raw = raw.rstrip("\r\n")
        if not raw or raw.startswith("#"):
            continue
        fields = raw.split("\t")
        tag = fields[0]
        try:
            if tag == "M":
                data["dbu"] = int(fields[1])
                data["core"] = list(map(int, fields[2:6]))
            elif tag == "TECH_GRID":
                data["manufacturing_grid_dbu"] = int(fields[1])
            elif tag == "D":
                name = unhex_name(fields[1])
                data["masters"].setdefault(name, {}).update(width=int(fields[2]), height=int(fields[3]))
                if len(fields) >= 6:
                    data["masters"][name]["origin"] = list(map(int, fields[4:6]))
            elif tag == "E":
                name, pin = unhex_name(fields[1]), unhex_name(fields[2])
                data["masters"].setdefault(name, {}).setdefault("pins", {}).setdefault(pin, {}).update(io=fields[3])
            elif tag == "HS_UNKNOWN":
                data["masters"].setdefault(unhex_name(fields[1]), {})["pin_geometry_complete"] = False
            elif tag == "HS":
                name, pin, layer = map(unhex_name, fields[1:4])
                record = data["masters"].setdefault(name, {}).setdefault("pins", {}).setdefault(pin, {})
                record.setdefault("boxes", []).append(list(map(int, fields[4:8])))
                record.setdefault("layers", []).append(layer)
            elif tag == "I":
                name, master = unhex_name(fields[1]), unhex_name(fields[2])
                data["instances"][name] = {
                    "name": name,
                    "master": master,
                    "type": fields[3],
                    "box": list(map(int, fields[4:8])),
                    "xy": list(map(int, fields[8:10])),
                    "orient": fields[10],
                    "status": fields[11],
                    "module": unhex_name(fields[12]) if fields[12] else "",
                    "dont_touch": fields[13] in {"1", "true", "True"},
                    "sequential": False,
                    "block": fields[3] == "BLOCK",
                }
            elif tag == "Q":
                name = unhex_name(fields[1])
                if name in data["instances"]:
                    data["instances"][name].update(sequential=fields[2] in {"1", "true", "True"}, block=fields[3] in {"1", "true", "True"})
            elif tag == "H":
                name, pin = unhex_name(fields[1]), unhex_name(fields[2])
                data["hbt_pins"].setdefault(name, {})[pin] = {"io": fields[3], "net": unhex_name(fields[4]) if fields[4] else None}
            elif tag == "N":
                current_net = unhex_name(fields[1])
                data["nets"][current_net] = {"name": current_net, "sigtype": fields[2], "pins": []}
            elif tag == "W":
                data["wire_status"][unhex_name(fields[1])] = fields[2] in {"1", "true", "True"}
            elif tag == "P":
                if current_net is None:
                    raise ValueError("pin record has no preceding net")
                if fields[1] == "I":
                    pin = {"kind": "I", "io": fields[2], "name": unhex_name(fields[3]), "pin": unhex_name(fields[4])}
                else:
                    pin = {"kind": "B", "io": fields[2], "name": unhex_name(fields[3]), "pin": unhex_name(fields[3])}
                    data["ports"].setdefault(pin["name"], {})["io"] = fields[2]
                data["nets"][current_net]["pins"].append(pin)
            elif tag == "L":
                port, layer = unhex_name(fields[1]), unhex_name(fields[2])
                data["ports"].setdefault(port, {}).setdefault("shapes", []).append({"layer": layer, "level": int(fields[3]), "box": list(map(int, fields[4:8]))})
            elif tag == "DIE":
                data["die"] = list(map(int, fields[1:5]))
            elif tag == "ROW":
                data["rows"].append({
                    "name": unhex_name(fields[1]), "site": unhex_name(fields[2]), "box": list(map(int, fields[3:7])),
                    "origin": list(map(int, fields[7:9])), "spacing": int(fields[9]), "orient": fields[10],
                    "site_width": int(fields[11]), "site_height": int(fields[12]),
                    "symmetry_x": int(fields[13]), "symmetry_y": int(fields[14]), "symmetry_r90": int(fields[15]),
                })
            elif tag == "MASTER":
                name = unhex_name(fields[1])
                record = {
                    "name": name, "width": int(fields[2]), "height": int(fields[3]), "site": unhex_name(fields[4]) if fields[4] else "",
                    "symmetry_x": int(fields[5]), "symmetry_y": int(fields[6]), "symmetry_r90": int(fields[7]),
                    "sequential": len(fields) > 8 and fields[8] in {"1", "true", "True"},
                    "block": len(fields) > 9 and fields[9] in {"1", "true", "True"},
                }
                data["masters"].setdefault(name, {}).update(record)
            if fields[0]=='TARGET_MASTER':
                data['masters'][unhex_name(fields[1])].update({'class':fields[2],'origin':list(map(int,fields[3:5]))})
            elif fields[0]=='TARGET_PIN':
                m,p = map(unhex_name,fields[1:3])
                data['masters'][m].setdefault('pin_details',{})[p] = dict(io=fields[3],sigtype=fields[4],geometry=[])
            elif fields[0]=='TARGET_PIN_GEOM':
                m,p,layer = map(unhex_name,fields[1:4])
                data['masters'][m]['pin_details'][p]['geometry'].append(dict(layer=layer,box=list(map(int,fields[4:8]))))
            elif fields[0]=='ITERM':
                n,p = map(unhex_name,fields[1:3])
                data['all_iterms'].setdefault(n,{})[p] = dict(io=fields[3],sigtype=fields[4],net=unhex_name(fields[5]) if fields[5] else None)
            elif fields[0]=='TARGET_PROTECTED':
                data['instances'][unhex_name(fields[1])]['target_protected'] = fields[2]
            elif fields[0]=='TARGET_INSTANCE_NAME':
                sta_name,db_name=map(unhex_name,fields[1:3])
                if sta_name in data['sta_instance_names']:raise ValueError('ambiguous native STA instance name: '+sta_name)
                data['sta_instance_names'][sta_name]=db_name
            elif fields[0]=='TARGET_PORT_NAME':
                sta_name,db_name=map(unhex_name,fields[1:3])
                if sta_name in data['sta_port_names']:raise ValueError('ambiguous native STA port name: '+sta_name)
                data['sta_port_names'][sta_name]=db_name
        except (IndexError, ValueError) as exc:
            raise ValueError(f"invalid inventory record at {path}:{line_number}: {raw[:160]}") from exc
    if data["dbu"] is None or data["core"] is None or data["die"] is None:
        raise ValueError(f"inventory lacks database geometry: {path}")
    for name, inst in data["instances"].items():
        data["masters"].setdefault(inst["master"], {"name": inst["master"]})
    for net in data["nets"].values():
        net["pins"].sort(key=lambda p: (p["kind"], p["name"], p.get("pin", ""), p["io"]))
    return data


def component_groups(data: dict[str, Any], *, hbt_masters: Iterable[str] = HBT_MASTERS) -> list[dict[str, Any]]:
    hbt_masters = set(hbt_masters)
    parents = {name: name for name in data["nets"]}

    def find(name: str) -> str:
        while parents[name] != name:
            parents[name] = parents[parents[name]]
            name = parents[name]
        return name

    for name, pins in data["hbt_pins"].items():
        if data["instances"].get(name, {}).get("master") not in hbt_masters:
            continue
        side_nets = [pins.get(side, {}).get("net") for side in ("BOT", "TOP")]
        if len(side_nets) != 2 or None in side_nets or side_nets[0] not in parents or side_nets[1] not in parents:
            continue
        left, right = map(find, side_nets)
        if left != right:
            parents[max(left, right)] = min(left, right)
    groups: dict[str, dict[str, Any]] = {}
    for name, net in sorted(data["nets"].items()):
        group = groups.setdefault(find(name), {"key": find(name), "nets": [], "hbts": [], "endpoints": []})
        group["nets"].append(name)
        for pin in net["pins"]:
            if pin["kind"] == "B" or data["instances"].get(pin["name"], {}).get("master") not in hbt_masters:
                group["endpoints"].append({**pin, "net": name})
    for name, inst in sorted(data["instances"].items()):
        if inst.get("master") not in hbt_masters or name not in data["hbt_pins"]:
            continue
        pins = data["hbt_pins"][name]
        nets = [pins.get(side, {}).get("net") for side in ("BOT", "TOP")]
        if nets and nets[0] in data["nets"]:
            groups[find(nets[0])]["hbts"].append(name)
    return list(groups.values())


def logical_signature(data: dict[str, Any]) -> list[tuple]:
    result = []
    for group in component_groups(data):
        endpoints = []
        for pin in group["endpoints"]:
            endpoints.append((pin["kind"], pin["name"], pin.get("pin", ""), pin["io"]))
        if endpoints:
            result.append(tuple(sorted(endpoints)))
    return sorted(result)


def actual_signal_endpoints(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {**pin, "net": net["name"]}
        for net in data["nets"].values()
        if net["sigtype"] not in {"POWER", "GROUND"}
        for pin in net["pins"]
        if pin["kind"] == "B" or not is_hbt(data["instances"].get(pin["name"], {}))
    ]


def canonical_solution(data, fixed_b_sha, model_sha):
    def physical(inst):
        return (inst['master'],tuple(inst['xy']),inst['orient'])
    ordinary = sorted((name,physical(inst)) for name,inst in data['instances'].items() if not is_hbt(inst))
    hbts = sorted(physical(inst) for inst in data['instances'].values() if is_hbt(inst))
    # An HBT's master/location/orientation names its physical vertex. Legal
    # HBTs cannot occupy the same place, so this also preserves edge incidence.
    nets = []
    for net in data['nets'].values():
        pins = []
        for p in net['pins']:
            inst = data['instances'].get(p['name']) if p['kind']=='I' else None
            if inst is not None and is_hbt(inst):
                pins.append(('H',physical(inst),p.get('pin',''),p['io']))
            else:
                pins.append((p['kind'],p['name'],p.get('pin',''),p['io']))
        if pins:
            nets.append((net['sigtype'],tuple(sorted(pins))))
    # Native inventories include HBT pin endpoints on nets; check rather
    # than silently accepting a partially reconstructed graph.
    actual = {(p['name'],p['pin'],n) for n,net in data['nets'].items() for p in net['pins']
              if p['kind']=='I' and is_hbt(data['instances'].get(p['name'],{}))}
    expected = {(name,side,pin['net']) for name,pins in data['hbt_pins'].items()
                for side,pin in pins.items() if pin.get('net') is not None}
    if actual != expected:
        raise ValueError('incomplete or inconsistent native HBT incidence for canonical identity')
    return digest({'fixed_B':fixed_b_sha,'model':model_sha,'ordinary':ordinary,'hbts':hbts,'physical_nets':sorted(nets)})


def graph_summary(data: dict[str, Any], suffixes: dict[str, str]) -> dict[str, Any]:
    counts = collections.Counter()
    net_degree = []
    for inst in data["instances"].values():
        counts["hbt" if is_hbt(inst) else "block" if inst.get("block") else "sequential" if inst.get("sequential") else "ordinary"] += 1
        if tier(inst["master"], suffixes):
            counts[f"tier:{tier(inst['master'], suffixes)}"] += 1
    for net in data["nets"].values():
        if net["sigtype"] == "SIGNAL":
            net_degree.append(len(net["pins"]))
    return {
        "dbu": data["dbu"], "core": data["core"], "die": data["die"],
        "instance_counts": dict(counts), "nets": len(data["nets"]),
        "signal_net_degree": {"count": len(net_degree), "max": max(net_degree, default=0), "mean": (sum(net_degree) / len(net_degree) if net_degree else 0.0)},
        "rows": len(data["rows"]), "masters": len(data["masters"]),
    }
