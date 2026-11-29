"""Build data/rotterdam_car.json (drivable roads for geo.CarGraph) from data/rotterdam_roads.json
(town roads, already downloaded) plus a small motorway/trunk download (the walking data leaves
those out). Usage: python3 make_car_roads.py motorways.json"""
import json
import sys

CAR = {"primary", "primary_link", "secondary", "secondary_link", "tertiary", "tertiary_link",
       "unclassified", "residential", "living_street"}

roads = json.load(open("data/rotterdam_roads.json"))["elements"]
fast = json.load(open(sys.argv[1]))["elements"]
ways, need = [], set()
for w in roads:
    t = w.get("tags", {}) if w["type"] == "way" else None
    if t is not None and t.get("highway") in CAR and t.get("access") not in ("private", "no") \
            and t.get("motor_vehicle") not in ("private", "no"):
        ways.append(w)
        need.update(w["nodes"])
ways += [e for e in fast if e["type"] == "way"]
need.update(n for e in fast if e["type"] == "way" for n in e["nodes"])
nodes = {e["id"]: e for e in roads + fast if e["type"] == "node" and e["id"] in need}
json.dump({"elements": ways + list(nodes.values())}, open("data/rotterdam_car.json", "w"))
print(len(ways), "ways,", len(nodes), "nodes")
