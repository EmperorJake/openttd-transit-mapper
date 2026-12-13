"""Adapter between the local editor and the JGRPP metro CLI."""
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import partial
from io import BytesIO
from itertools import pairwise
import json
import lzma
from pathlib import Path
import re
import tempfile
import zlib

from PIL import Image

from cli import json_metro_map as metro, metro_save
import mapper


def clean(value):
    return ' '.join(str(value).split())


def from_save(path):
    """Retain the editor's save-only discovery for games without JSON exports."""
    parsed, _ = mapper.parse_selected(path)
    records, _ = mapper.station_info(parsed)
    lines = []
    for route in mapper.vehicle_routes(parsed):
        calls = set(route["calls"])
        sequence = route["stops"]
        stops = [j for j,s in enumerate(sequence) if s in calls and s in records and not records[s]["via"]]
        edges, vias = set(), defaultdict(dict)
        for j,k in pairwise(stops):
            a,b = sequence[j],sequence[k]
            if a==b:
                continue
            link = metro.edge(a,b)
            edges.add(link)
            between = sequence[j+1:k]
            for sid in (between if a<b else reversed(between)):
                if sid in records and sid not in link:
                    r = records[sid]
                    vias[link][sid] = (metro.Station(r["name"],r["tile_x"],r["tile_y"]),
                                       "Waypoint" if r["via"] else "Via")
        if edges:
            lines.append(metro.Line(
                route["name"] or f"Group {route['group_id']}", "", edges, route["vehicle_type"],
                group=tuple(s for s in reversed(route["ancestors"][1:]) if s), vias=dict(vias),
                waypoints={leg:{tuple((s.y,s.x) for s,_ in pts.values())} for leg,pts in vias.items()}))
    if not lines:
        raise ValueError("No grouped rail or road services found in this save.")
    metro.assign_line_colors(lines)
    stations = {sid: metro.Station(records[sid]["name"], records[sid]["tile_x"], records[sid]["tile_y"])
                for sid in sorted(metro.network_links(lines)[1])}
    return stations, lines


def load_project(files, save):
    warnings = []
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        # Use generated local names, never paths supplied by a browser.
        for i, item in enumerate(sorted(files, key=lambda f: f["name"])):
            path = Path(tmp) / f"export-{i+1}.json"
            document = item["data"]
            if isinstance(document, dict) and "order-data" in document:
                document = document["order-data"]
            path.write_text(json.dumps(document), encoding="utf-8")
            paths.append(path)
        if save:
            path = Path(tmp) / "map.sav"
            path.write_bytes(save)
        if paths:
            stations, lines = metro.load_network(paths)
        elif save:
            stations, lines = from_save(path)
        else:
            raise ValueError("Choose JSON files or a savegame.")
        evidence = None
        if save:
            try:
                evidence = metro_save.read_save(path, stations, lines, metro.network_links(lines)[0],
                                                trace_road_trams=True)
                if evidence.shifted:
                    warnings.append("Slightly shifted stations use their JSON locations.")
                if len(evidence.traces) < evidence.legs:
                    warnings.append(f"Traced {len(evidence.traces)} of {evidence.legs} track connections.")
                if len(evidence.ferry_paths) < evidence.ferry_legs:
                    warnings.append(f"Traced {len(evidence.ferry_paths)} of {evidence.ferry_legs} ferry connections.")
            except (OSError, ValueError, EOFError, KeyError, lzma.LZMAError, zlib.error) as exc:
                if not files:
                    raise
                warnings.append(f"Save enhancement skipped. {exc}")
    return Project(stations, lines, evidence, warnings)


def adjacency(edges):
    graph = defaultdict(set)
    for a,b in edges:
        graph[a].add(b)
        graph[b].add(a)
    return graph


def line_details(line):
    # Traverse each branch from a terminus, inserting pass-through orders
    # between the calls they belong to, even when IDs are out of order.
    graph = adjacency(line.edges)
    stops, roles = {}, {}
    for root in sorted(graph, key=lambda s:(len(graph[s])!=1,s)):
        if root in stops:
            continue
        pending = [(None,root)]
        while pending:
            parent,sid = pending.pop()
            if parent is not None:
                points = line.vias.get(metro.edge(parent,sid),{})
                for v in (points if parent<sid else reversed(points)):
                    if v not in graph:
                        stops[v] = None
                        roles[v] = points[v][1]
            if sid not in stops:
                stops[sid] = None
                pending.extend((sid,n) for n in sorted(graph[sid],reverse=True) if n!=parent)
    return dict(name=line.name, mode=line.mode, group=line.group, stops=list(stops),
                calls=[s for s in stops if s in graph], viaKinds=roles,
                colour=line.color, width=line.stroke_width,
                style="Dashed" if line.mode == "ship" else "Solid")


def trim_edges(edges, hidden):
    """Prune hidden leaves repeatedly. Internal stops still guide the path."""
    graph = adjacency(edges)
    leaves = [s for s in graph if s in hidden and len(graph[s])==1]
    while leaves:
        sid = leaves.pop()
        if graph[sid]:
            other = graph[sid].pop()
            graph[other].remove(sid)
            if len(graph[other])==1 and other in hidden:
                leaves.append(other)
    return {(a,b) for a,b in edges if b in graph[a]}


def edited_route(line, shown, hidden, evidence, owner):
    # When a waypoint is displayed it becomes an anchor on its original leg.
    # Divide any recorded path at the closest successive trace samples.
    edges, waypoints, ferries = set(), {}, {}
    mode = "tram" if line.mode=="road" else line.mode
    for leg in sorted(line.edges):
        a,b = leg
        points = line.vias.get(leg,{})
        via = [s for s in points if s in shown and s not in hidden]
        ferry = evidence.ferry_paths.get((leg,owner)) if evidence else None
        if not via:
            edges.add(leg)
            if leg in line.waypoints:
                waypoints[leg] = line.waypoints[leg]
            if ferry:
                ferries[leg] = ferry
            continue
        trace = ferry or (evidence.traces.get((mode,leg)) if evidence else None)
        path = trace or tuple((s.y,s.x) for s,_ in points.values())
        start = 0
        for u,v in pairwise([a,*via,b]):
            end = len(path)
            if v!=b and start<len(path):
                point = points[v][0]
                end = min(range(start,len(path)),key=lambda j:metro.distance(path[j],(point.y,point.x)))
            link = metro.edge(u,v)
            part = path[start:end]
            oriented = part if u<v else part[::-1]
            edges.add(link)
            waypoints[link] = {oriented}
            if ferry and oriented:
                ferries[link] = oriented
            start = end+1
    if hidden:
        edges = trim_edges(edges,hidden)
    return edges,waypoints,{leg:p for leg,p in ferries.items() if leg in edges}


class EditorCanvas(metro.Canvas):
    """Use the CLI's SVG for the preview, rasterising only on PNG export."""

    def __init__(self, width, height, title, fonts, *, output, dimensions):
        self.output = output
        self.dimensions = dimensions
        if output == "png" and width * height > 18_000_000:
            raise ValueError("This map is too large for PNG. Export SVG or select fewer lines.")
        super().__init__(width, height, title, fonts, raster=output == "png")

    def line_stroke(self, path, line):
        width = line.stroke_width
        dash = {
            "Dashed": (3 * width, 2 * width + 1),
            "Dotted": (0.01, 2 * width),
            "Dash-dot": (3 * width, 2 * width, 0.01, 2 * width),
        }.get(line.style)
        if self.output == "preview":
            self.svg.append(f'<g data-line="{line.index}">')
        self.stroke(path, line.color, width, dash)
        if line.style == "Double":
            self.stroke(path, metro.BG, max(0.5, width / 3), dash)
        if self.output == "preview":
            self.svg.append('</g>')

    def write(self, base):
        if self.output != "png":
            if self.dimensions:
                w, h = self.dimensions
                self.svg[0] = self.svg[0].replace(f'width="{self.width}" height="{self.height}"',
                                                  f'width="{w}" height="{h}" style="background:{metro.BG}"')
            return "\n".join([*self.svg, "</svg>", ""]).encode()
        image = self.image.resize((self.width, self.height), Image.Resampling.LANCZOS)
        if self.dimensions:
            w, h = self.dimensions
            scale = min(w / self.width, h / self.height)
            resized = image.resize((max(1, round(self.width*scale)), max(1, round(self.height*scale))),
                                   Image.Resampling.LANCZOS)
            image = Image.new("RGB", (w,h), metro.BG)
            image.paste(resized, ((w-resized.width)//2, (h-resized.height)//2))
        out = BytesIO()
        image.save(out, "PNG")
        return out.getvalue()


@dataclass
class Project:
    stations: dict
    lines: list
    evidence: object
    warnings: list
    _layout_key: tuple = field(default=None, init=False)
    _paths: dict = field(default=None, init=False)

    def route(self, positions, corridors, geography, approaches):
        # The path search dominates large maps. Reuse it for edits that
        # leave every input to the CLI router unchanged.
        key = (tuple(positions.items()), tuple(corridors.items()), tuple(geography.items()), approaches)
        if key != self._layout_key:
            self._paths = metro.route_network(positions, corridors, geography, approaches)
            self._layout_key = key
        return self._paths

    def all_stations(self):
        extra = {sid:s for line in self.lines for points in line.vias.values()
                 for sid,(s,_) in points.items()}
        return {**self.stations, **{i:s for i,s in extra.items() if i not in self.stations}}

    def describe(self):
        return dict(stations=[dict(id=i, name=s.name or f"Station {i}", x=s.y, y=s.x)
                              for i,s in self.all_stations().items()],
                    lines=[line_details(line) for line in self.lines],
                    water=self.evidence is not None, warnings=self.warnings)

    def render(self, state, output):
        options = state.get("options", {})
        edits = state.get("lines", {})
        names = state.get("stations", {})
        lines = []
        labels = {int(s):value for s,value in state.get("stationLabels",{}).items() if type(value) is bool}
        markers = {}
        for sid,override in state.get("stationStyles",{}).items():
            style = override["style"]
            if style not in ("Solid","Coloured circle","Black circle","Black dot","Square",
                             "Interchange circle","Interchange box"):
                raise ValueError("Choose a valid station style.")
            color = override["colour"]
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError("Choose a valid RGB colour.")
            markers[int(sid)] = style,color
        paths = {}
        for i, source in enumerate(self.lines):
            edit = edits.get(str(i), {})
            if edit.get("hidden"):
                continue
            color = edit.get("colour", source.color)
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError("Choose a valid RGB colour.")
            hidden = frozenset(edit.get("hiddenStations",()))
            edges,waypoints,ferries = edited_route(source,set(edit.get("shownVia",[])),hidden,self.evidence,i)
            if len({s for leg in edges for s in leg if s not in hidden}) < 2:
                continue
            if edit.get("routing")=="Geographic":
                paths.update({(leg,len(lines)):path for leg,path in ferries.items()})
            lines.append(replace(source, index=i, edges=edges, waypoints=waypoints, hidden_stations=hidden,
                                 name=clean(edit.get("name", source.name)),
                                 color=color, width=max(1, min(24, int(edit.get("width", source.stroke_width)))),
                                 style=edit.get("style", "Dashed" if source.mode=="ship" else "Solid"),
                                 station_style=edit.get("stationStyle", "Auto"),
                                 geographic=edit.get("routing")=="Geographic"))
        if not lines:
            raise ValueError("Show at least one line.")
        overlay = options.get("overlay", False) and any(l.mode=="train" for l in lines)
        if overlay:
            for line in lines:
                if metro.drawing_mode(line.mode)=="road":
                    line.width = min(2,line.width)
        used = metro.network_links(lines)[1]
        stations = {sid:replace(s, name=clean(names.get(str(sid), s.name)))
                    for sid,s in self.all_stations().items() if sid in used}
        evidence = self.evidence
        if evidence:
            evidence = replace(evidence, ferry_paths=paths)

        dimensions = None
        if output != "preview" and options.get("exportWidth") and options.get("exportHeight"):
            w,h = int(options["exportWidth"]),int(options["exportHeight"])
            if not 100 <= min(w,h) <= max(w,h) <= 16384 or w*h > 32_000_000:
                raise ValueError("Invalid export dimensions. Choose at most 32 megapixels.")
            dimensions = w,h
        factory = partial(EditorCanvas, output=output, dimensions=dimensions)
        schematic = any(l.mode=="ship" and not l.geographic for l in lines)
        return metro.render_map(
            stations,lines,clean(state["title"]),None,evidence,schematic_ferries=schematic,
            canvas_factory=factory, show_labels=options.get("labels", True),
            font_size=max(7,min(32,int(options.get("fontSize",14)))), overlay=overlay,
            show_legend=options.get("legend",True), show_water=options.get("water",True),
            interactive=output=="preview", router=self.route, label_overrides=labels,
            marker_overrides=markers, north_right=options.get("northRight",False))
