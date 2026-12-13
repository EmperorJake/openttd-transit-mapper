import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import numpy as np
from cli import json_metro_map as metro, metro_save
from metro_editor import from_save, load_project
import mapper


def stop(i):
    return {"type": "go-to-station", "destination-id": i,
            "destination-name": f"Stop {i}",
            "destination-location": {"X": 20*i, "Y": 10*(i % 3)+10}}


def service(name, mode, seq):
    return {"group-name": name,
            "orderlists": [{"order-data": {"vehicle-type": mode,
                                           "orders": [stop(i) for i in seq]}}]}


def inputs():
    return [{"name": "example.json", "data": {"groups": [
        {"group-name": "Passenger Rail", "children": [
            service("North","train",[1,2,3,2]), service("South","train",[2,3,4,3])]},
        service("Ferry","ship",[1,5]), service("Tram","road",[3,6,7,6])
    ]}}]


class SaveTests(unittest.TestCase):
    def test_bad_save(self):
        with self.assertRaisesRegex(ValueError, "Unsupported save compression"):
            load_project([], b"invalid")

    def test_discover(self):
        vehicle = {"type": 0, "train": [{"common": [
            {"group_id": 5, "unitnumber": 9, "orders": 1}
        ]}]}
        orders = [{"dest": d, "type": kind} for d, kind in [
            (1, 81), (2, 209), (3, 198), (4, 81), (99, 66), (100, 7)
        ]]
        parsed = {
            "VEHS": {"records": {1: vehicle, 2: vehicle}},
            "GRPS": {"records": {1: {"name": "Local"}, 5: {"name": "Green", "parent": 1}}},
            "ORDL": {"records": {0: {"order_vector": orders}}},
        }
        records = {i: {"name": str(i), "tile_x": i, "tile_y": i, "via": i == 3}
                   for i in range(1, 5)}
        with patch.object(mapper, "parse_selected", return_value=(parsed, 33060)), \
             patch.object(mapper, "station_info", return_value=(records,(64,64))):
            stations,lines = from_save("unused")
        self.assertEqual(set(stations), {1,4})
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].group, ("Local",))
        self.assertEqual(lines[0].edges, {(1,4)})

    def test_unrelated_save_warns_and_keeps_json(self):
        with patch.object(metro_save, "read_save", side_effect=ValueError("wrong save")):
            project = load_project(inputs(), b"bad")
        self.assertIn("wrong save", project.warnings[0])
        self.assertFalse(project.describe()["water"])
        self.assertEqual(len(project.lines),4)


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.project = load_project(inputs(), b"")
        self.state = {"title":"Sample & islands"}
        self.water = np.zeros((64,160), dtype=bool)
        self.water[25:,:] = True

    def test_flat_orientation_and_parallel_lanes(self):
        stations = {1:metro.Station("A",10,10), 2:metro.Station("B",50,10)}
        coords = metro.grid_stations(stations,{1:[0],2:[0]})
        self.assertEqual(coords[1][0],coords[2][0])
        self.assertGreater(coords[2][1],coords[1][1])
        svg = self.project.render(self.state, "preview")
        self.assertIn(b'data-line="0"',svg)
        self.assertIn(b'Passenger Rail',svg)
        self.assertIn(b'Road / tram',svg)
        self.assertIn(b'Ferry',svg)
        self.assertIn(b'stroke-dasharray="9 7"',svg)
        root = ET.fromstring(svg)
        self.assertIsNotNone(root.find(".//*[@data-station-id='2']/{*}rect"))
        self.assertEqual(len(root.findall(".//*[@data-station-id='6']")),1)

    def test_default_exports_match_native_cli(self):
        project = self.project
        project.evidence = metro_save.SaveEvidence(self.water, {}, {}, 0, ())
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/"network.json"
            file.write_text(json.dumps(inputs()[0]["data"]))
            stations,lines = metro.load_network([file])
            png, svg = metro.render_map(stations,lines,self.state["title"],
                                        Path(folder)/"output",project.evidence,schematic_ferries=True)
            self.assertEqual(project.render(self.state,"png"),png.read_bytes())
            self.assertEqual(project.render(self.state,"svg"),svg.read_bytes())
            self.assertIn(b'id="water"',svg.read_bytes())

    def test_styles_labels_visibility_and_routing(self):
        project = self.project
        project.evidence = metro_save.SaveEvidence(self.water, {}, {}, 0, (),
            {((1,5),0): ((20,20),(55,60),(30,100))},1)
        self.state.update(lines={"0":dict(routing="Geographic"),
                                 "1":dict(name="Main <West>",colour="#3210ff",width=11,style="Dash-dot"),
                                 "2":dict(hidden=True)},
                          stations={"2":"Market & River"})
        svg = project.render(self.state, "preview")
        self.assertIn(b'Market &amp; River', svg)
        self.assertIn(b'Main &lt;West&gt;',svg)
        self.assertNotIn(b'South',svg)
        self.assertIn(b'data-line="3"',svg)
        self.assertIn(b'stroke="#3210ff" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="33 22 0.01 22"',svg)
        self.assertNotIn(b'schematic-ferry-water',svg)
        self.state["options"] = dict(water=False, legend=False, labels=False)
        minimal = project.render(self.state, "svg")
        self.assertNotIn(b'line-legend',minimal)
        self.assertNotIn(b'id="water"',minimal)
        self.assertNotIn(b'>Market &amp; River</text>',minimal)
        self.assertEqual(project.lines[1].name,"North")

    def test_label_spacing_and_styles_do_not_reroute(self):
        with patch.object(metro,"route_network", wraps=metro.route_network) as router:
            self.project.render(self.state,"preview")
            self.state.update(lines={"3":dict(colour="#abcdef")},options={"fontSize":16})
            self.project.render(self.state,"svg")
            self.assertEqual(router.call_count,1)

    def test_merged_schedules(self):
        doc=inputs()
        doc[0]["data"]["groups"].append(service("Ferry","ship",[5,6]))
        project=load_project(doc,b"")
        self.assertEqual(project.lines[0].edges,{(1,5),(5,6)})

    def test_reject_invalid_colour(self):
        self.state.update(lines={"1":{"colour":'red" onload="invalid'}})
        with self.assertRaisesRegex(ValueError, "RGB"):
            self.project.render(self.state,"svg")
