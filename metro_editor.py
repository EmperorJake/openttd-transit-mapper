"""Adapter between the local editor and the JGRPP metro CLI."""
from collections import Counter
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
        stops = [s for s in route["stops"] if s in calls and s in records and not records[s]["via"]]
        edges = {metro.edge(a, b) for a, b in pairwise(stops) if a != b}
        if edges:
            lines.append(metro.Line(
                route["name"] or f"Group {route['group_id']}", "", edges, route["vehicle_type"],
                group=tuple(s for s in reversed(route["ancestors"][1:]) if s)))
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


def line_details(line):
    # The CLI stores an edge graph, not a sequence. Keep true endpoints for
    # optional badges and use the whole graph for stop membership.
    degree = Counter(s for link in sorted(line.edges) for s in link)
    ends = [sid for sid, count in degree.items() if count == 1]
    stops = list(degree)
    if len(ends) >= 2:
        stops = [ends[0], *(s for s in stops if s not in ends[:2]), ends[1]]
    return dict(name=line.name, mode=line.mode, group=line.group, stops=stops,
                colour=line.color, width=line.stroke_width,
                style="Dashed" if line.mode == "ship" else "Solid")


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
        if line.style == "Double" or line.category == "HSR / Railway":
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

    def describe(self):
        return dict(stations=[dict(id=i, name=s.name or f"Station {i}", x=s.y, y=s.x)
                              for i,s in self.stations.items()],
                    lines=[line_details(line) for line in self.lines],
                    water=self.evidence is not None, warnings=self.warnings)

    def render(self, state, output):
        options = state.get("options", {})
        edits = state.get("lines", {})
        names = state.get("stations", {})
        lines = []
        owners = {}
        for i, source in enumerate(self.lines):
            edit = edits.get(str(i), {})
            if edit.get("hidden"):
                continue
            color = edit.get("colour", source.color)
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError("Choose a valid RGB colour.")
            owners[i] = len(lines)
            lines.append(replace(source, index=i, name=clean(edit.get("name", source.name)),
                                 color=color, width=max(1, min(24, int(edit.get("width", source.stroke_width)))),
                                 style=edit.get("style", "Dashed" if source.mode=="ship" else "Solid"),
                                 category=edit.get("category", ""),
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
                    for sid,s in self.stations.items() if sid in used}
        evidence = self.evidence
        if evidence:
            # Ferry traces refer to line indices. Filtering must never transfer
            # a hidden line's waypoints to a different service.
            paths = {(edge,owners[i]):path for (edge,i),path in evidence.ferry_paths.items()
                     if i in owners and lines[owners[i]].geographic}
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
            interactive=output=="preview", router=self.route)
