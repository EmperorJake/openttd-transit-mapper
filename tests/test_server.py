import json
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import numpy as np
from PIL import Image, ImageColor
from cli import json_metro_map as metro, metro_save
from metro_editor import from_save, load_project, line_details, trim_edges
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
        self.assertEqual(line_details(lines[0])["viaKinds"], {2:"Via",3:"Waypoint"})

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

    def test_north_top_right_rotates_network_and_water_before_labelling(self):
        project=load_project([{"name":"test.json","data":service("Train","train",[1,2,3,2])}],b"")
        project.evidence=metro_save.SaveEvidence(self.water,{}, {},0,())
        for routing in ("Diagrammatic","Geographic"):
            state={**self.state,"lines":{"0":{"routing":routing}}}
            original=project.render(state,"preview")
            rotated={**state,"options":{"northRight":True}}
            svg=project.render(rotated,"preview")
            def positions(markup):
                root=ET.fromstring(markup)
                self.assertIsNotNone(root.find(".//*[@id='line-legend']"))
                self.assertFalse(root.findall(".//{*}text[@transform]"))
                return np.array([[float(c.get("cx")),float(c.get("cy"))]
                                 for c in root.findall(".//*[@data-station-id]/{*}circle")])
            before,after=positions(original),positions(svg)
            self.assertEqual(len(after),3)
            np.testing.assert_allclose(after-after[0],(before-before[0])[:,::-1]*[-1,1],atol=.01)
            self.assertEqual(original,project.render(state,"preview"))
        # The asymmetric save has water to the right. After a clockwise turn
        # it must be below the stations, even with unequal map scales.
        image=Image.open(BytesIO(project.render(rotated,"png")))
        self.assertEqual(image.getpixel((55,200)),ImageColor.getrgb(metro.BG))
        self.assertEqual(image.getpixel((55,int(max(after[:,1]))-10)),ImageColor.getrgb(metro.WATER))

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

    def test_station_styles_keep_line_and_interchange_independent(self):
        # Station 6 is an intermediate tram dot by default. Station 3 is shared.
        styles = {
            "Auto": ("circle","#234567","#234567"),
            "Solid": ("circle","#234567","#ffffff"),
            "Coloured circle": ("circle",metro.BG,"#234567"),
            "Black circle": ("circle","#ffffff","#000000"),
            "Black dot": ("circle","#000000","#ffffff"),
            "Square": ("rect","#ffffff","#000000"),
        }
        for style,(shape,fill,stroke) in styles.items():
            with self.subTest(style=style):
                edit=dict(stationStyle=style,colour="#234567",style="Dashed",width=4)
                state={**self.state,"lines":{"3":edit}}
                svg=self.project.render(state,"preview")
                root=ET.fromstring(svg)
                mark=root.find(".//*[@data-station-id='6']/{*}"+shape)
                self.assertEqual((mark.get("fill"),mark.get("stroke")),(fill,stroke))
                interchange=root.find(".//*[@data-station-id='3']/{*}rect")
                self.assertEqual(interchange.get("stroke"),metro.INK)
                line=root.find(".//*[@data-line='3']/{*}polyline")
                self.assertEqual(line.get("stroke-dasharray"),"12 9")
                self.assertEqual(line.get("stroke-width"),"4")
                self.assertNotIn(b'>Stop 6</text>',svg)

    def test_station_overrides_take_priority_without_changing_connections(self):
        state = {**self.state, "lines":{"3":{"stationStyle":"Square"}}}
        original = self.project.render(state,"svg")
        state["stationStyles"] = {
            "6":{"style":"Solid","colour":"#124578"},
            "3":{"style":"Interchange circle","colour":"#124578"},
            "2":{"style":"Square","colour":"#124578"},
        }
        for output in ("preview","svg"):
            root = ET.fromstring(self.project.render(state,output))
            def marker(sid):
                return root.find(f".//*[@data-station-id='{sid}']")
            self.assertEqual(marker(6).find("{*}circle").get("fill"),"#124578")
            self.assertEqual(marker(7).find("{*}rect").get("rx"),"1")
            self.assertEqual(len(marker(3).findall("{*}circle")),2)
            self.assertEqual(marker(2).find("{*}rect").get("rx"),"1")
            self.assertIsNone(marker(2).find("{*}circle"))
        state["lines"]["3"]["hiddenStations"]=[6]
        self.assertNotIn(b'data-station-id="6"',self.project.render(state,"svg"))
        state["lines"]["3"]["hiddenStations"]=[]
        state["stationStyles"].clear()
        self.assertEqual(original,self.project.render(state,"svg"))

    def test_labels_override_tram_dots_and_global_default(self):
        state = {**self.state, "stationLabels":{"6":True, "2":False}}
        for output in ("preview","svg"):
            svg = self.project.render(state,output)
            self.assertIn(b'>Stop 6</text>',svg)
            self.assertNotIn(b'>Stop 2</text>',svg)
            self.assertIn(b'data-station-id="2"',svg)
        state["options"] = {"overlay":True, "labels":False}
        svg = self.project.render(state,"svg")
        self.assertIn(b'>Stop 6</text>',svg)
        self.assertNotIn(b'>Stop 1</text>',svg)

    def test_trim_hidden_termini_but_keep_internal_routes(self):
        edges = {(1,2),(2,3),(3,4),(4,5),(3,6)}
        self.assertEqual(trim_edges(edges,{1,2,4}),{(3,4),(4,5),(3,6)})
        self.assertEqual(trim_edges(edges,{3}),edges)
        loop = {(1,2),(2,3),(1,3)}
        self.assertEqual(trim_edges(loop,{2}),loop)
        state = {**self.state,"lines":{"0":{"hiddenStations":[1]},"1":{"hiddenStations":[1]},
                                     "3":{"hiddenStations":[6]}}}
        svg = self.project.render(state,"preview")
        self.assertNotIn(b'data-station-id="1"',svg)
        self.assertNotIn(b'data-station-id="6"',svg)
        self.assertNotIn(b'data-line="0"',svg)  # two-stop ferry now has one stop
        self.assertNotIn(b'>Ferry</text>',svg)
        self.assertIn(b'data-line="3"',svg)
        self.assertIn(b'data-station-id="1"',self.project.render(self.state,"preview"))

    def test_shared_stop_visibility_by_line(self):
        project=load_project([{"name":"routes.json","data":{"groups":[
            service("A","train",[1,2,3,2]),service("B","train",[2,4,5,4])
        ]}}],b"")
        for routing in ("Diagrammatic","Geographic"):
            for owner in (0,1):  # internal stop on A, terminus on B
                lines={str(i):dict(routing=routing,hiddenStations=[2] if i==owner else []) for i in (0,1)}
                state={**self.state,"lines":lines}
                for output in ("preview","svg"):
                    svg=project.render(state,output)
                    marker=ET.fromstring(svg).find(".//*[@data-station-id='2']/{*}circle")
                    self.assertEqual(marker.get("stroke"),project.lines[1-owner].color)
                    self.assertIn(b'>Stop 2</text>',svg)
                    self.assertNotIn(b'>Interchange</text>',svg)
                    if output=="preview":
                        self.assertIn(b'data-line="0"',svg)
                        self.assertIn(b'data-line="1"',svg)
        self.assertIn(b'>Interchange</text>',project.render(self.state,"svg"))
        lines["0"]["hiddenStations"]=[2]
        self.assertNotIn(b'data-station-id="2"',project.render(state,"svg"))

    def test_pass_points_follow_route_order_and_are_optional(self):
        for mode,kind in (("train","Waypoint"),("ship","Buoy")):
            doc=service("Local",mode,[1,5,3,2,4,2,3,5])
            for order in doc["orderlists"][0]["order-data"]["orders"]:
                if order["destination-id"]==5:
                    order["type"]="go-to-waypoint"
                if order["destination-id"]==3:
                    order["stopping-pattern"]="go-nonstop-via"
            project=load_project([{"name":"local.json","data":doc}],b"")
            route=project.describe()["lines"][0]
            self.assertEqual(route["stops"],[1,5,3,2,4])
            self.assertEqual(route["calls"],[1,2,4])
            self.assertEqual(route["viaKinds"],{5:kind,3:"Via"})
            svg=project.render(self.state,"preview")
            self.assertNotIn(b'data-station-id="5"',svg)
            self.assertNotIn(b'data-station-id="3"',svg)
            for routing in ("Geographic","Diagrammatic"):
                state={**self.state,"lines":{"0":{"shownVia":[5],"routing":routing}}}
                svg=project.render(state,"svg")
                self.assertIn(b'data-station-id="5"',svg)
                self.assertNotIn(b'data-station-id="3"',svg)
                self.assertEqual(project.lines[0].edges,{(1,2),(2,4)})

    def test_straighten_meandering_run_without_moving_transfers(self):
        grid={1:(0,0),2:(2,-8),3:(9,9),4:(13,-6),5:(20,0),6:(20,8)}
        links={(1,2):[0],(2,3):[0],(3,4):[0],(4,5):[0],(5,6):[1]}
        metro.straighten_runs(grid,links,set())
        self.assertEqual([grid[i] for i in range(1,6)],[(x,0) for x in range(0,21,5)])
        self.assertEqual(grid[6],(20,8))

    def test_reject_invalid_colour(self):
        self.state.update(lines={"1":{"colour":'red" onload="invalid'}})
        with self.assertRaisesRegex(ValueError, "RGB"):
            self.project.render(self.state,"svg")
