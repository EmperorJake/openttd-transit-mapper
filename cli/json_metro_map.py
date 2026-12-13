#!/usr/bin/env python3
"""Draw a metro schematic from JGRPP order-list JSON exports.

Python 3.10+ and Pillow are required. Pass files, directories, or both.
Exports must come from the same game, where station IDs identify interchanges.
The importer accepts grouped order lists, group trees, and company exports.
Ungrouped schedules are skipped.
The tile grid is drawn flat with OpenTTD's northern corner at the upper left.
For optional save assistance, pass --save and keep the companion modules
beside this script. Save assistance also requires NumPy.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import partial
from heapq import heappop, heappush
from html import escape
from itertools import chain, cycle, groupby, pairwise
import json
import lzma
from math import atan2, ceil, hypot, pi, sqrt
from pathlib import Path
import sys
import zlib

from PIL import Image, ImageColor, ImageDraw, ImageFont


DIRECTIONS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
COLORS = (
    "#1B64B0", "#007B60", "#C45B08", "#823B9D", "#BC365E", "#826400",
    "#008BA4", "#5041BA", "#54792B", "#AB3C8E", "#8E462F", "#466785",
    "#267BCE", "#186948", "#B64208", "#583186", "#A71546", "#AC7400",
    "#007377", "#38498F", "#386222", "#842B73", "#874A17", "#445561",
    "#294F76", "#167D37", "#BE3C30", "#AA57C1", "#C43F78", "#755319",
    "#116374", "#684DC8", "#647800", "#6D365A", "#A45844", "#585D7A",
    "#086DCA", "#2B876D", "#CB602E", "#744AA0", "#8E2431", "#AA5923",
    "#0A8292", "#302A78", "#406D46", "#A42864", "#6E4540", "#3C5C4D",
    "#2D6F9C", "#34844E", "#995027", "#8E3FBB", "#A25060", "#6A5D2A",
    "#1F5669", "#4D639F", "#727437", "#7D526D", "#733C19", "#656374",
    "#3668AB", "#008565", "#AB6C2B", "#865FC1", "#AA2E3B", "#817514",
    "#28657E", "#514A9E", "#476B0A", "#A34559", "#903C2B", "#47626B",
)
NAMED_LINE_COLORS = {
    "blue line": "#1B64B0",
    "green line": "#007B60",
    "red line": "#BA3044",
    "yellow line": "#BD8800",
}
BG = "#FBFCFD"
INK = "#152635"
SECONDARY = "#495D6D"
RULE = "#DCE4EB"
WATER = "#DDEFF7"
STEP = 27
LINE_WIDTH = 7
ROAD_WIDTH = 3
FERRY_WIDTH = 3
FERRY_DASH = (9,7)
MODE_KEYS = (("train","Rail"),("road","Road / tram"),("ship","Ferry"))
LANE_GAP = 10
SCALE = 3


@dataclass(frozen=True)
class Station:
    name: str
    x: int
    y: int


@dataclass
class Line:
    name: str
    color: str
    edges: set
    mode: str = "train"
    waypoints: dict = field(default_factory=dict)
    group: tuple = ()
    # Optional editor overrides. The CLI uses the defaults for each mode.
    width: int = 0
    style: str = ""
    geographic: bool = False
    station_style: str = "Auto"
    index: int = -1
    # Optional pass-through points, in canonical edge order. Keep them out of
    # the stopping graph and save validation until explicitly shown.
    vias: dict = field(default_factory=dict)
    hidden_stations: frozenset = frozenset()

    @property
    def stroke_width(self):
        return self.width or {"road": ROAD_WIDTH, "ship": FERRY_WIDTH}.get(drawing_mode(self.mode), LINE_WIDTH)


def drawing_mode(mode):
    return "road" if mode=="tram" else mode


def color_distance(first,second):
    r,g,b = first
    s,t,u = second
    red = (r+s)/510
    return (2+red)*(r-s)**2+4*(g-t)**2+(3-red)*(b-u)**2


def assign_line_colors(lines):
    # Use different colours at interchanges and across consecutive legend entries.
    used = Counter(line.color for line in lines if line.color)
    palette = [color for color in COLORS if color not in used]
    rgb = {color:ImageColor.getrgb(color) for color in (*COLORS,*used)}
    stations = [{sid for leg in line.edges for sid in leg} for line in lines]
    for i,line in enumerate(lines):
        if line.color:
            continue
        nearby = {other.color for j,other in enumerate(lines) if other.color
                  and (stations[i] & stations[j] or i-2<=j<i)}
        available = [color for color in palette if not used[color]] or palette

        def score(color):
            local = min((color_distance(rgb[color],rgb[other]) for other in nearby),default=0)
            overall = min((color_distance(rgb[color],rgb[other]) for other in used),default=0)
            return -used[color],sqrt(local)+2*sqrt(overall),local

        line.color = max(available,key=score)
        used[line.color] += 1


def order_documents(entries):
    if not isinstance(entries,list):
        raise ValueError("order lists must be a list")
    for entry in entries:
        if not isinstance(entry,dict) or "order-data" not in entry:
            raise ValueError("expected order-data inside each order list")
        yield entry["order-data"]


def named_exports(document, parents=()):
    if not isinstance(document, dict):
        raise ValueError("expected an order export object")
    if "orders" in document:
        yield document, parents
        return
    if "groups" in document or "ungrouped" in document:
        groups = document.get("groups",[])
        if not isinstance(groups,list):
            raise ValueError("company groups must be a list")
        for group in groups:
            yield from named_exports(group,parents)
        return
    if "orderlists" not in document and "children" not in document:
        raise ValueError("expected an order list, group export, or company export")
    name = document.get("group-name")
    if isinstance(name, str) and name.strip():
        parents += (name.strip(),)
    orderlists = document.get("orderlists", [])
    children = document.get("children", [])
    if not isinstance(children,list):
        raise ValueError("group children must be a list")
    for data in order_documents(orderlists):
        yield from named_exports(data,parents)
    for child in children:
        yield from named_exports(child, parents)


def indexed_station_calls(orders):
    if not isinstance(orders, list):
        raise ValueError("orders must be a list")
    for index,order in enumerate(orders):
        if not isinstance(order, dict):
            raise ValueError("expected an order object")
        kind = order.get("type")
        if kind != "go-to-station":
            continue
        if order.get("stopping-pattern") in ("go-via", "go-nonstop-via"):
            continue
        sid = order.get("destination-id")
        location = order.get("destination-location")
        if type(sid) is not int or sid < 0 or not isinstance(location, dict):
            raise ValueError("station orders need a numeric destination ID and coordinates")
        x, y = location.get("X"), location.get("Y")
        if type(x) is not int or type(y) is not int:
            raise ValueError(f"station {sid} needs integer X and Y coordinates")
        name = order.get("destination-name")
        name = " ".join(name.split()) if isinstance(name, str) else ""
        yield index,(sid,Station(name,x,y))


def station_calls(orders):
    for _,call in indexed_station_calls(orders):
        yield call


def edge(a, b):
    return (min(a, b), max(a, b))


def order_legs(orders, calls):
    """Find the next station on each possible path through cyclic orders."""
    conditions = [i for i,order in enumerate(orders) if order.get("type")=="conditional"]
    if not conditions:
        indices = list(calls)
        for i,j in pairwise(indices+indices[:1]):
            a,b = calls[i][0],calls[j][0]
            if a != b:
                between = orders[i+1:j] if i<j else orders[i+1:]+orders[:j]
                yield edge(a,b), between if a<b else between[::-1]
        return
    labels = {order["jump-from"]:i for i,order in enumerate(orders) if isinstance(order.get("jump-from"),str)}
    following = [((i+1)%len(orders),) for i in range(len(orders))]
    for i in conditions:
        target = orders[i].get("jump-to")
        if not isinstance(target,str) or target not in labels:
            raise ValueError("conditional order has an unresolved jump target")
        jump = (labels[target],)
        following[i] = jump if orders[i].get("condition-variable")=="unconditional" else following[i]+jump

    reachable = set()
    todo = [0]
    while todo:
        i = todo.pop()
        if i not in reachable:
            reachable.add(i)
            todo.extend(following[i])
    for i,(start,_) in calls.items():
        if i not in reachable:
            continue
        seen = set()
        todo = [(j,[]) for j in following[i]]
        while todo:
            j,between = todo.pop()
            if j in seen:
                continue
            seen.add(j)
            if j in calls:
                destination = calls[j][0]
                if start!=destination:
                    yield edge(start,destination), between if start<destination else between[::-1]
            else:
                todo.extend((k,between+[orders[j]]) for k in following[j])


def stopping_links(orders, calls):
    return {link for link,_ in order_legs(orders,calls)}


def pass_points(orders, mode, anonymous):
    for order in orders:
        kind = order.get("type")
        if kind in ("go-to-buoy", "buoy") or (kind=="go-to-waypoint" and mode=="ship"):
            role = "Buoy"
        elif kind=="go-to-waypoint":
            role = "Waypoint"
        elif kind=="go-to-station" and order.get("stopping-pattern") in ("go-via","go-nonstop-via"):
            role = "Via"
        else:
            continue
        location = order.get("destination-location")
        if not isinstance(location,dict) or not all(type(location.get(k)) is int for k in ("X","Y")):
            continue
        x,y = location["X"],location["Y"]
        sid = order.get("destination-id")
        if type(sid) is not int or sid < 0:
            sid = anonymous.setdefault((role,x,y),-len(anonymous)-1)
        name = str(order.get("destination-name") or f"{role} {abs(sid)}")
        yield sid,(Station(name,x,y),role)


def load_network(files):
    stations = {}
    patterns = defaultdict(set)
    navigation = defaultdict(lambda: defaultdict(set))
    vias = defaultdict(lambda: defaultdict(dict))
    anonymous = {}
    for path in files:
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
            for data, parents in named_exports(document):
                hierarchy = data.get("nested-vehicle-group-names")
                names = tuple(n.strip() for n in hierarchy if isinstance(n, str) and n.strip()) if isinstance(hierarchy, list) else ()
                name = data.get("vehicle-group-name")
                name = name.strip() if isinstance(name, str) else ""
                # JGRPP lists the vehicle's own group first. The tree walked
                # by named_exports instead lists its ancestors first.
                if names and (names[0] == name or names[::-1] == parents):
                    names = names[::-1]
                line_path = names or parents or ((name,) if name else ())
                if not line_path:
                    continue
                mode = data.get("vehicle-type", "service")
                if not isinstance(mode, str):
                    raise ValueError("vehicle-type must be a string")

                orders = data.get("orders")
                calls = dict(indexed_station_calls(orders))
                segments = list(order_legs(orders,calls))
                legs = {leg for leg,_ in segments}
                if not legs:
                    continue
                served = {sid for leg in legs for sid in leg}
                for sid, station in calls.values():
                    if sid not in served:
                        continue
                    old = stations.get(sid)
                    if old and ((old.x, old.y) != (station.x, station.y)
                                or (old.name and station.name and old.name != station.name)):
                        raise ValueError(f"conflicting data for station {sid}. Use exports from the same game snapshot")
                    if old is None or station.name:
                        stations[sid] = station

                route = (line_path, mode)
                patterns[route].update(legs)
                for leg,between in segments:
                    points = {sid:item for sid,item in pass_points(between,mode,anonymous) if sid not in leg}
                    if points:
                        vias[route][leg].update(points)
                        navigation[route][leg].add(tuple((s.y,s.x) for s,_ in points.values()))
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValueError(f"{path.name}: {exc}") from exc

    if not patterns:
        raise ValueError("no grouped services with at least two different station stops were found")
    repeated_names = Counter(path[-1].casefold() for path, _ in patterns)
    repeated_paths = Counter(path for path, _ in patterns)
    lines = []
    for path, mode in sorted(patterns, key=lambda k: (tuple(n.casefold() for n in k[0]), k)):
        leaf = path[-1].casefold()
        name = path[-1] if repeated_names[leaf] == 1 else " / ".join(path)
        if repeated_paths[path] > 1:
            name += f" ({mode})"
        color = NAMED_LINE_COLORS.get(leaf,"")
        lines.append(Line(name,color,patterns[path,mode],mode,dict(navigation[path,mode]),path[:-1],
                          vias=dict(vias[path,mode])))
    assign_line_colors(lines)
    return stations, lines


def find_exports(inputs):
    files = set()
    for path in inputs:
        if path.is_dir():
            entries = {p.resolve() for p in path.iterdir() if p.is_file() and p.suffix.lower() == ".json"}
            if not entries:
                raise ValueError(f"no JSON files in {path}")
            files.update(entries)
        elif path.is_file() and path.suffix.lower() == ".json":
            files.add(path.resolve())
        else:
            raise ValueError(f"expected a JSON file or directory: {path}")
    return sorted(files)


def network_links(lines):
    links = defaultdict(list)
    memberships = defaultdict(set)
    for i, line in enumerate(lines):
        for a, b in sorted(line.edges):
            links[a, b].append(i)
            memberships[a].add(i)
            memberships[b].add(i)
    return links, memberships


def grid_projection(stations):
    # Flatten the viewport's down-left (tile X) and down-right (tile Y) axes
    # to down and right, respectively. Tile (0, 0) is the northern corner.
    projected = {sid: (s.y, s.x) for sid, s in stations.items()}
    # Expand the drawing as the network grows. The two axes can be stretched
    # slightly independently to make room for labels on long, narrow maps.
    span = max(36, ceil(sqrt(len(stations)) * 8))
    min_x = min(x for x, _ in projected.values())
    min_y = min(y for _, y in projected.values())
    dx = max(x for x, _ in projected.values()) - min_x
    dy = max(y for _, y in projected.values()) - min_y
    longest = max(dx, dy, 1)
    width = round(span * max(0.58, dx / longest)) if dx else 0
    height = round(span * max(0.58, dy / longest)) if dy else 0
    return (min_x,min_y),(width,height),(dx,dy),span/longest


def grid_stations(stations, memberships):
    (min_x,min_y),(width,height),(dx,dy),_ = grid_projection(stations)
    positions = {}
    for sid in sorted(stations, key=lambda s: (-len(memberships[s]), s)):
        x,y = stations[sid].y,stations[sid].x
        cx = round((x - min_x) * width / max(dx, 1))
        cy = round((y - min_y) * height / max(dy, 1))
        radius = 0
        while sid not in positions:
            choices = ((cx + a, cy + b)
                       for a in range(-radius, radius + 1)
                       for b in range(-radius, radius + 1)
                       if max(abs(a), abs(b)) == radius)
            for x, y in sorted(choices, key=lambda p: ((p[0]-cx)**2 + (p[1]-cy)**2, p)):
                if all(max(abs(x-u), abs(y-v)) >= 2 for u, v in positions.values()):
                    positions[sid] = x, y
                    break
            radius += 1
    return positions


def stopping_path(a, b, graph, positions, excluded_stops, *, slack=1):
    start, end = positions[a], positions[b]
    dx,dy = end[0]-start[0],end[1]-start[1]
    length = hypot(dx,dy)
    tolerance = max(2,min(6,length*0.20))*slack

    def reading(sid):
        x,y = positions[sid]
        x,y = x-start[0],y-start[1]
        return (x*dx+y*dy)/length,abs(x*dy-y*dx)/length

    best = {a:0}
    queue = [(0,(a,))]
    while queue:
        cost,path = heappop(queue)
        sid = path[-1]
        if cost != best[sid]:
            continue
        if sid == b:
            return cost,path
        along,_ = reading(sid)
        for other,step in graph[sid]:
            if step >= length or (other != b and other in excluded_stops):
                continue
            progress,lateral = reading(other)
            following = cost+step
            if (progress <= along or progress > length+1e-8 or lateral > tolerance
                    or following > length*1.43*slack or following >= best.get(other,float('inf'))):
                continue
            best[other] = following
            heappush(queue,(following,path+(other,)))
    return None


def infer_corridors(links, memberships, positions, lines=None, evidence=None, *, schematic_ferries=False):
    """Add bypass lanes along aligned stopping patterns with common endpoints."""
    corridors = {link:set(owners) for link,owners in links.items()}
    graphs = defaultdict(lambda: defaultdict(list))
    reserved = defaultdict(set)
    lengths = {}
    for (a,b),owners in links.items():
        length = hypot(positions[b][0]-positions[a][0],positions[b][1]-positions[a][1])
        lengths[a,b] = length
        for owner in owners:
            graphs[owner][a].append((b,length))
            graphs[owner][b].append((a,length))
            reserved[owner].update((a,b))

    # Long links may adopt shorter sections. Keep the real stopping links used
    # as a reference in place when we consider those sections in turn.
    references = set()
    for a,b in sorted(links,key=lambda link: (-lengths[link],link)):
        owners = links[a,b]
        alternatives = sorted(memberships[a].intersection(memberships[b]).difference(owners))
        for owner in owners:
            if (not schematic_ferries and evidence is not None and lines[owner].mode=="ship"
                    and ((a,b),owner) in evidence.ferry_paths):
                # A traced ferry route already has a waterway, even when a
                # geographically similar service calls at different docks.
                continue
            if ((a,b),owner) in references:
                continue
            candidates = []
            for local in alternatives:
                if lines is not None and drawing_mode(lines[owner].mode)!=drawing_mode(lines[local].mode):
                    continue
                route = stopping_path(a,b,graphs[local],positions,reserved[owner])
                score = None
                if evidence is not None and lines[owner].mode == lines[local].mode:
                    mode = lines[owner].mode
                    if route:
                        score = evidence.corridor_score(a,b,route[1],mode)
                        if score is not None and score<0.28:
                            continue
                    else:
                        extended = stopping_path(a,b,graphs[local],positions,reserved[owner],slack=1.6)
                        if extended:
                            score = evidence.corridor_score(a,b,extended[1],mode)
                            if score is not None and score>=0.62:
                                route = extended
                if route:
                    cost,hops = route
                    candidates.append((cost*(1-0.28*(score or 0)),hops,local))
            if candidates:
                _,route,local = min(candidates)
                corridors[a,b].remove(owner)
                # Two legs of one service must not merge at a bypassed station.
                reserved[owner].update(route[1:-1])
                for u,v in pairwise(route):
                    link = edge(u,v)
                    corridors[link].add(owner)
                    references.add((link,local))
    return {link:sorted(owners) for link,owners in corridors.items() if owners}


def heading_change(a, b):
    return min((a - b) % 8, (b - a) % 8)


def distance(a, b):
    dx, dy = abs(a[0]-b[0]), abs(a[1]-b[1])
    return max(dx, dy) + 0.42 * min(dx, dy)


def align_stations(geography, links, fixed=()):
    """Prefer straight connections and distinct exits before fine geography."""
    neighbors = defaultdict(list)
    for (a,b),members in links.items():
        neighbors[a].append((b,members))
        neighbors[b].append((a,members))
    positions = dict(geography)
    order = sorted(positions, key=lambda sid: (-len(neighbors[sid]), sid))
    for sweep in (order, reversed(order)):
        for sid in sweep:
            origin = geography[sid]
            incident = neighbors[sid]
            services = defaultdict(list)
            for other,members in incident:
                for service in members:
                    services[service].append(other)
            through = {edge(*ends) for ends in services.values() if len(ends)==2}
            occupied = {p for other,p in positions.items() if other != sid}

            def score(point):
                x,y = point
                penalty = (1.3 if sid in fixed else .72) * distance(origin, point)
                headings = {}
                for other,_ in incident:
                    u,v = positions[other]
                    dx,dy = abs(u-x),abs(v-y)
                    gap = min(dx,dy,abs(dx-dy))
                    # A perfect axis removes the bend. A small miss incurs just
                    # as much of a bend as a much larger miss in this layout.
                    if gap:
                        penalty += 2.1 + 0.25*min(gap,4)
                    if sid not in fixed:
                        penalty += .14*distance(point,(u,v))
                    headings[other] = round(atan2(v-y,u-x)*4/pi)%8
                if sid not in fixed:
                    penalty += 5*(len(headings)-len(set(headings.values())))
                for a,b in through:
                    penalty += (0, 2.6, 6, 10, 15)[4-heading_change(headings[a],headings[b])]
                return penalty, distance(origin,point), point

            candidates = [positions[sid]]
            radius = 2 if sid in fixed else 4
            for x in range(origin[0]-radius,origin[0]+radius+1):
                for y in range(origin[1]-radius,origin[1]+radius+1):
                    if all((x+a,y+b) not in occupied for a in (-1,0,1) for b in (-1,0,1)):
                        candidates.append((x,y))
            positions[sid] = min(candidates,key=score)
    straighten_runs(positions, links, fixed)
    return positions


def straighten_runs(positions, links, fixed):
    """Space through stops along a straight run or a single 45-degree bend."""
    adjacent = defaultdict(dict)
    for (a,b),owners in links.items():
        adjacent[a][b] = adjacent[b][a] = owners
    # Lock junctions, changes in service and connections to geographic lines.
    anchors = {s for s,near in adjacent.items()
               if len(near)!=2 or len(set(map(tuple,near.values())))!=1 or s in fixed}
    visited = set()
    for start in sorted(anchors):
        for second in sorted(adjacent[start]):
            if edge(start,second) in visited:
                continue
            run = [start,second]
            while run[-1] not in anchors:
                run.append(next(s for s in adjacent[run[-1]] if s!=run[-2]))
            visited.update(edge(a,b) for a,b in pairwise(run))
            if len(run)<3 or run[-1]==start:
                continue
            a,b = positions[start],positions[run[-1]]
            dx,dy = b[0]-a[0],b[1]-a[1]
            length = max(abs(dx),abs(dy))
            if length < 2*(len(run)-1):
                continue
            diagonal = min(abs(dx),abs(dy))
            vx,vy = (dx>0)-(dx<0),(dy>0)-(dy<0)
            axis = (vx,0) if abs(dx)>abs(dy) else (0,vy)
            interior = set(run[1:-1])
            outside = [p for s,p in positions.items() if s not in interior]
            other = [(positions[u],positions[v]) for u,v in links
                     if u not in interior and v not in interior]
            # Avoid turning a genuine diversion around another line into a crossing.
            choices = []
            for offset in {0,length-diagonal}:
                path = []
                for i in range(len(run)):
                    t = round(length*i/(len(run)-1))
                    d = min(diagonal,max(0,t-offset))
                    path.append((a[0]+vx*d+axis[0]*(t-d), a[1]+vy*d+axis[1]*(t-d)))
                bend = (a[0]+axis[0]*offset+vx*(diagonal if not offset else 0),
                        a[1]+axis[1]*offset+vy*(diagonal if not offset else 0))
                segments = [(u,v) for u,v in pairwise([a,bend,b]) if u!=v]
                if any(max(abs(x-u),abs(y-v))<2 for x,y in path[1:-1] for u,v in outside):
                    continue
                if any(segment_hits(u,v,(x-.6,y-.6,x+.6,y+.6))
                       for u,v in segments for x,y in outside if (x,y) not in (a,b)):
                    continue
                if any(crosses(u,v,p,q) or any(segment_hits(p,q,(x-.6,y-.6,x+.6,y+.6))
                                               for x,y in path[1:-1])
                       for p,q in other for u,v in segments):
                    continue
                choices.append((sum(distance(positions[s],p) for s,p in zip(run,path)),path))
            if choices:
                positions.update(zip(run,min(choices)[1]))


def parallel_neighbors(positions, links):
    """Find distinct links with close, overlapping geographic bearings."""
    profiles = {}
    for link in links:
        a,b = (positions[sid] for sid in link)
        dx,dy = b[0]-a[0],b[1]-a[1]
        length = hypot(dx,dy)
        profiles[link] = a,b,(dx/length,dy/length),length
    near = defaultdict(list)
    ordered = sorted(profiles)
    for i,first in enumerate(ordered):
        a,_,(ux,uy),length = profiles[first]
        for second in ordered[i+1:]:
            c,d,(vx,vy),other_length = profiles[second]
            shortest = min(length,other_length)
            if shortest < 3 or abs(ux*vx+uy*vy) < 0.94:
                continue
            begin,end = sorted(((c[0]-a[0])*ux+(c[1]-a[1])*uy,
                                (d[0]-a[0])*ux+(d[1]-a[1])*uy))
            overlap = min(length,end)-max(0,begin)
            max_spacing = min(7, max(2.5,0.35*shortest))
            # Both ends must be nearby. An isolated crossing between two long
            # links provides little reason to bring the paths together.
            side = [(p[1]-a[1])*ux-(p[0]-a[0])*uy for p in (c,d)]
            if overlap >= max(2.5,0.35*shortest) and max(map(abs,side)) <= max_spacing:
                near[first].append(second)
                near[second].append(first)
    return near


def parallel_steps(path):
    """Mark the adjacent grid edges alongside each substantial straight run."""
    guides = set()
    for a,b in pairwise(path):
        span = max(abs(b[0]-a[0]),abs(b[1]-a[1]))
        if span < 3:
            continue
        dx,dy = (b[0]-a[0])//span,(b[1]-a[1])//span
        offsets = ((1,0),(-1,0),(0,1),(0,-1)) if dx and dy else ((-dy,dx),(dy,-dx))
        for ox,oy in offsets:
            for step in range(span):
                u = a[0]+ox+dx*step,a[1]+oy+dy*step
                guides.add(edge(u,(u[0]+dx,u[1]+dy)))
    return guides


def plan_link(start, end, other_stations, bounds, tracks, points, midpoints, start_ports, end_ports, members, guides,
              starts_toward=None, ends_toward=None):
    left, top, right, bottom = bounds

    def port_cost(direction, ports):
        if direction in ports:
            return 24
        return min(26, sum((0, 4.2, 9, 15, 24)[4-heading_change(direction,used)]
                           for used,lines in ports.items() if lines.intersection(members)))

    initial = (start, -1)
    best = {initial: 0}
    previous = {}
    # Guided steps are cheaper. Discount the lower bound when they are in play.
    heuristic = 0.7 if guides else 1
    queue = [(heuristic*distance(start,end), 0, initial)]
    while queue:
        _, cost, state = heappop(queue)
        if cost != best[state]:
            continue
        point, incoming = state
        if point == end:
            path = [point]
            while state != initial:
                state = previous[state]
                path.append(state[0])
            return path[::-1]
        x, y = point
        for direction, (dx, dy) in enumerate(DIRECTIONS):
            nxt = x+dx, y+dy
            if not (left <= nxt[0] <= right and top <= nxt[1] <= bottom):
                continue
            if nxt in other_stations or nxt == start:
                continue
            turn = heading_change(incoming, direction) if incoming >= 0 else 0
            if turn > 2:
                continue
            added = 1.42 if dx and dy else 1.0
            added += (0, 4.6, 12)[turn]
            if incoming < 0:
                added += port_cost(direction, start_ports)
                if starts_toward is not None:
                    added += min(heading_change(direction,starts_toward)*1.7,6)
            if nxt == end:
                added += port_cost((direction+4)%8, end_ports)
                if ends_toward is not None:
                    added += min(heading_change((direction+4)%8,ends_toward)*1.7,6)
            elif nxt in points:
                added += 11
            step = edge(point,nxt)
            if step in tracks:
                added += 65
            elif (x+nxt[0], y+nxt[1]) in midpoints:
                added += 12
            elif step in guides:
                added -= 0.3
            following = (nxt, direction)
            score = cost+added
            if score < best.get(following, float("inf")):
                best[following] = score
                previous[following] = state
                heappush(queue, (score+heuristic*distance(nxt,end), score, following))
    raise ValueError("a schematic connection could not be laid out")


def route_network(positions, links, geography=None, approaches=None):
    all_points = set(positions.values())
    left = min(x for x, _ in all_points) - 4
    top = min(y for _, y in all_points) - 4
    right = max(x for x, _ in all_points) + 4
    bottom = max(y for _, y in all_points) + 4
    tracks, points, midpoints = set(), set(), set()
    ports = defaultdict(dict)
    paths = {}
    guides_by_link = {}
    approaches = approaches or {}
    nearby = parallel_neighbors(geography if geography is not None else positions, links)
    order = sorted(links, key=lambda e: (-len(links[e]), distance(positions[e[0]], positions[e[1]]), e))
    for a, b in order:
        start, end = positions[a], positions[b]
        members = set(links[a, b])
        guides = set().union(*(guides_by_link.get(link, ()) for link in nearby[a,b]))
        path = plan_link(start, end, all_points-{start, end}, (left, top, right, bottom),
                         tracks, points, midpoints, ports[a], ports[b], members, guides,
                         approaches.get((a,b)),approaches.get((b,a)))
        for u, v in pairwise(path):
            tracks.add(edge(u, v))
            midpoints.add((u[0]+v[0], u[1]+v[1]))
        points.update(path[1:-1])
        for sid, p, q in ((a, path[0], path[1]), (b, path[-1], path[-2])):
            direction = DIRECTIONS.index((q[0]-p[0], q[1]-p[1]))
            ports[sid].setdefault(direction, set()).update(members)
        simple = [path[0]]
        for i in range(1, len(path)-1):
            p, q, r = path[i-1:i+2]
            if (q[0]-p[0], q[1]-p[1]) != (r[0]-q[0], r[1]-q[1]):
                simple.append(q)
        paths[a, b] = simple + [path[-1]]
        guides_by_link[a,b] = parallel_steps(paths[a,b])
    return paths


def shift_path(path, offset):
    if offset == 0:
        return path
    normals = []
    for a, b in pairwise(path):
        dx, dy = b[0]-a[0], b[1]-a[1]
        length = hypot(dx, dy)
        normals.append((-dy/length, dx/length))
    shifted = []
    first,last = normals[0],normals[-1]
    closed = path[0]==path[-1] and first[0]*last[0]+first[1]*last[1]>=0
    for i, (x, y) in enumerate(path):
        u = normals[-1] if closed and i==0 else normals[max(0,i-1)]
        v = normals[0] if closed and i==len(path)-1 else normals[min(i,len(normals)-1)]
        factor = offset/max(0.5,1+u[0]*v[0]+u[1]*v[1])
        shifted.append((x+(u[0]+v[0])*factor, y+(u[1]+v[1])*factor))
    return shifted


def corridor_runs(corridors, paths):
    """Join links with the same lanes so a bypass stays continuous at stops."""
    neighbors = defaultdict(lambda: defaultdict(list))
    for (a,b),owners in corridors.items():
        if len(owners)>1:
            adjacent = neighbors[tuple(owners)]
            adjacent[a].append(b)
            adjacent[b].append(a)
    remaining = set(paths)

    def outward(sid,other):
        path = paths[edge(sid,other)]
        a,b = path[:2] if sid<other else (path[-1],path[-2])
        return b[0]-a[0],b[1]-a[1]

    for a,b in paths:
        link = a,b
        if link not in remaining:
            continue
        remaining.remove(link)
        owners = tuple(corridors[link])
        adjacent = neighbors[owners]

        def extend(previous,sid):
            tail = []
            while len(adjacent[sid])==2:
                other = next(x for x in adjacent[sid] if x!=previous)
                link = edge(sid,other)
                if link not in remaining:
                    break
                u,v = outward(sid,previous),outward(sid,other)
                if u[0]*v[0]+u[1]*v[1]>0:
                    break
                remaining.remove(link)
                tail.append(other)
                previous,sid = sid,other
            return tail

        stops = [*reversed(extend(b,a)),a,b,*extend(a,b)]
        path = []
        indices = [(stops[0],0)]
        for u,v in pairwise(stops):
            leg = paths[edge(u,v)]
            forward = leg if u<v else leg[::-1]
            path.extend(forward[1:] if path else forward)
            indices.append((v,len(path)-1))
        yield owners,path,indices


def draw_corridor_lanes(canvas, corridors, paths, memberships, lines, ferry_runs=(), *, schematic_ferries=False):
    lane_points = defaultdict(lambda: defaultdict(set))
    strokes = []
    # The final lane offsets and station joins also define the water layer.
    route_drawing = []
    ferry_water = []

    def service(owner,track):
        line = lines[owner]
        route_drawing.append(partial(canvas.line_stroke,track,line))
        strokes.extend(pairwise(track))
        if schematic_ferries and line.mode=="ship" and not line.geographic:
            ferry_water.append(track)

    for owners,path,indices in chain(ferry_runs,corridor_runs(corridors,paths)):
        heavy = [owner for owner in owners if drawing_mode(lines[owner].mode) not in ("road","ship")]
        light = [owner for owner in owners if owner not in heavy]
        serves = {owner:sum(owner in memberships[sid] for sid,_ in indices) for owner in owners}
        # Preserve the original lane centres at standard widths. Widen the
        # pitch only where a custom stroke would touch an adjacent line.
        gap = max(LANE_GAP, max(lines[i].stroke_width for i in owners)+3)
        if all(count==len(indices) for count in serves.values()):
            offsets = {owner:(i-(len(owners)-1)/2)*gap for i,owner in enumerate(heavy+light)}
        else:
            # Keep the stopping line in the middle of the local station. Its
            # dot and any joining branch can stay clear of the bypass lanes.
            ranked = sorted(owners,key=lambda owner: (-serves[owner],owner))
            offsets = {owner:((i+1)//2)*(1 if i%2 else -1)*gap for i,owner in enumerate(ranked)}

        def tracks(sign):
            return {owner:shift_path(path,offset*sign) for owner,offset in offsets.items()}

        def continuity(tracks):
            score = 0
            for owner,track in tracks.items():
                for sid,i in indices:
                    prior = lane_points.get(sid,{}).get(owner)
                    if prior:
                        score += min(hypot(track[i][0]-x,track[i][1]-y) for x,y in prior)
            return score

        sign = 1
        drawn = tracks(sign)
        if len(owners)>1:
            flipped = tracks(-1)
            if continuity(flipped)<continuity(drawn):
                sign,drawn = -1,flipped
        if heavy:
            left = min(offsets[owner] for owner in heavy)
            right = max(offsets[owner] for owner in heavy)
            casing = shift_path(path,sign*(left+right)/2)
            route_drawing.append(partial(canvas.stroke,casing,BG,int(right-left)+max(lines[i].stroke_width for i in heavy)+5))
        for owner,track in drawn.items():
            service(owner,track)
            for sid,i in indices:
                lane_points[sid][owner].add(track[i])
    # Keep a lane continuous at a station where the number of parallel
    # services changes, even when that service does not stop there.
    for services in lane_points.values():
        for owner,points in services.items():
            if len(points)>1:
                service(owner,sorted(points))
    if ferry_water:
        canvas.svg.append('<g id="schematic-ferry-water">')
        for track in ferry_water:
            canvas.stroke(track,WATER,FERRY_WIDTH+16)
        canvas.svg.append('</g>')
    for draw in route_drawing:
        draw()
    return lane_points,strokes


def font_pair():
    for family, normal, bold in (
        ("DejaVu Sans", "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
        ("Liberation Sans", "LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf"),
        ("Arial", "arial.ttf", "arialbd.ttf"),
    ):
        try:
            ImageFont.truetype(normal, 16)
            ImageFont.truetype(bold, 16)
            return family, normal, bold
        except OSError:
            continue
    raise ValueError("no supported TrueType font found. Install DejaVu Sans, Liberation Sans, or Arial")


def dashed_sections(path, pattern):
    """Keep the same dash phase across turns in a route."""
    lengths = cycle(pattern)
    remaining = next(lengths)
    visible = True
    section = [path[0]]
    for a,b in pairwise(path):
        dx,dy = b[0]-a[0],b[1]-a[1]
        length = hypot(dx,dy)
        offset = 0
        while length-offset>1e-8:
            step = min(remaining,length-offset)
            offset += step
            point = a[0]+dx*offset/length,a[1]+dy*offset/length
            if visible:
                section.append(point)
            remaining -= step
            if remaining <= 1e-8:
                if visible:
                    yield section
                    section = []
                else:
                    section = [point]
                visible = not visible
                remaining = next(lengths)
    if len(section)>1:
        yield section


class Canvas:
    def __init__(self, width, height, title, fonts, *, raster=True):
        self.width = width
        self.height = height
        self.image = Image.new("RGB", (width*SCALE, height*SCALE), BG) if raster else None
        self.draw = ImageDraw.Draw(self.image) if raster else None
        self.family, self.regular, self.bold = fonts
        self.fonts = {}
        self.svg = [
            f'<svg xmlns="http://www.w3.org/2000/svg" role="img" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
            f'<title>{escape(title)}</title>',
            '<desc>Metro schematic generated from OpenTTD order lists. Outlined markers with a center dot are interchanges.</desc>',
            f'<rect width="100%" height="100%" fill="{BG}"/>',
        ]

    def font(self, size, bold=False):
        key = size, bold
        if key not in self.fonts:
            self.fonts[key] = ImageFont.truetype(self.bold if bold else self.regular, size*SCALE)
        return self.fonts[key]

    def measure(self, text, size, bold=False):
        return self.font(size, bold).getlength(text)/SCALE

    def text(self, x, y, text, size, color=INK, bold=False):
        if self.draw:
            self.draw.text((x*SCALE, y*SCALE), text, font=self.font(size,bold), fill=color, anchor="lt")
        bbox = self.font(size, bold).getbbox(text, anchor="ls")
        weight = 700 if bold else 400
        self.svg.append(f'<text x="{x:.2f}" y="{y-bbox[1]/SCALE:.2f}" fill="{color}" '
                        f'font-family="{self.family}, sans-serif" font-size="{size}" font-weight="{weight}">{escape(text)}</text>')

    def stroke(self, path, color, width, dashes=None):
        for section in (() if not self.draw else dashed_sections(path,dashes) if dashes else (path,)):
            points = [(round(x*SCALE), round(y*SCALE)) for x,y in section]
            self.draw.line(points, fill=color, width=round(width*SCALE), joint="curve")
            radius = width*SCALE/2
            for x, y in (points[0], points[-1]):
                self.draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)
        coords = " ".join(f"{x:.2f},{y:.2f}" for x,y in path)
        dash_attr = f' stroke-dasharray="{" ".join(map(str, dashes))}"' if dashes else ""
        self.svg.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="{width}" '
                        f'stroke-linecap="round" stroke-linejoin="round"{dash_attr}/>')

    def line_stroke(self, path, line):
        self.service_stroke(path, line.color, line.mode)

    def service_stroke(self, path, color, mode):
        if mode=="ship":
            self.stroke(path,color,FERRY_WIDTH,FERRY_DASH)
        elif drawing_mode(mode)=="road":
            self.stroke(path,color,ROAD_WIDTH)
        else:
            self.stroke(path,color,LINE_WIDTH)

    def dot(self, x, y, radius, color, outline, width):
        if self.draw:
            outer = (radius+width/2)*SCALE
            x_px,y_px = x*SCALE,y*SCALE
            self.draw.ellipse((x_px-outer,y_px-outer,x_px+outer,y_px+outer),fill=outline,width=1)
            inner = (radius-width/2)*SCALE
            self.draw.ellipse((x_px-inner,y_px-inner,x_px+inner,y_px+inner),fill=color)
        self.svg.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{color}" stroke="{outline}" stroke-width="{width}"/>')

    def marker_box(self, x, y, half_width, half_height, *, radius=5, fill=BG, stroke=INK, outline=2.4):
        left,top = x-half_width,y-half_height
        right,bottom = x+half_width,y+half_height
        inset = outline/2
        if self.draw:
            bounds = ((left-inset)*SCALE,(top-inset)*SCALE,(right+inset)*SCALE,(bottom+inset)*SCALE)
            self.draw.rounded_rectangle(bounds,radius=(radius+inset)*SCALE,fill=fill,outline=stroke,width=round(outline*SCALE))
        self.svg.append(f'<rect x="{left}" y="{top}" width="{2*half_width}" height="{2*half_height}" '
                        f'rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="{outline}"/>')

    def station_marker(self, x, y, radius, style, color, minor):
        black,white = "#000000","#ffffff"
        if style == "Square":
            self.marker_box(x,y,radius,radius,radius=1,fill=white,stroke=black,outline=2)
        elif style in ("Solid","Black dot"):
            self.dot(x,y,radius,color if style=="Solid" else black,white,1.2)
        elif style == "Black circle":
            self.dot(x,y,radius,white,black,2.1)
        elif style == "Auto" and minor:
            self.dot(x,y,radius,color,color,0)
        else:
            self.dot(x,y,radius,BG,color,2.1)

    def water(self, contours):
        if not contours:
            return
        if self.image:
            mask = Image.new("L",self.image.size)
            draw = ImageDraw.Draw(mask)
        parts = []
        for area,points in contours:
            if self.image:
                draw.polygon([(round(x*SCALE),round(y*SCALE)) for x,y in points],fill=255 if area>0 else 0)
            parts.append("M"+" ".join(f"{x:.1f},{y:.1f}" for x,y in points)+"Z")
        if self.image:
            self.image.paste(WATER,mask=mask)
        self.svg.append(f'<path id="water" fill="{WATER}" fill-rule="evenodd" d="{" ".join(parts)}"/>')

    def write(self, base):
        png = Path(f"{base}.png")
        svg = Path(f"{base}.svg")
        self.image.resize((self.width,self.height), Image.Resampling.LANCZOS).save(png)
        svg.write_text("\n".join(self.svg+["</svg>", ""]), encoding="utf-8")
        return png, svg


def legend_groups(lines):
    modes = defaultdict(lambda:defaultdict(list))
    for line in lines:
        modes[drawing_mode(line.mode)][line.group].append(line)
    labels = dict(MODE_KEYS)
    order = [*labels, *sorted(modes.keys()-labels.keys())]
    groups = []
    for mode in order:
        if mode not in modes:
            continue
        sections = modes[mode]
        named = [path for path in sections if path]
        shared = 0
        if len(named)>1:
            for names in zip(*(path[:-1] for path in named)):
                if len(set(names))>1:
                    break
                shared += 1
        for path in sorted(sections,key=lambda p: (not p,tuple(name.casefold() for name in p),p)):
            groups.append((labels.get(mode,mode.replace("_"," ").capitalize()),
                           " / ".join(path[shared:]),sections[path]))
    return groups


def legend_bands(groups,column_count):
    total = sum(len(lines) for _,_,lines in groups)
    if len(groups)<=column_count:
        counts = [1]*len(groups)
        for _ in range(column_count-len(groups)):
            i = max(range(len(groups)),key=lambda n: len(groups[n][2])/counts[n])
            counts[i] += 1
    else:
        target = ceil(total/column_count)
        counts = [ceil(len(lines)/target) for _,_,lines in groups]
    row = []
    for (mode,heading,lines),count in zip(groups,counts):
        if len(row)+count>column_count:
            yield row
            row = []
        size,extra = divmod(len(lines),count)
        start = 0
        for i in range(count):
            end = start+size+(i<extra)
            row.append((mode,heading if i==0 else "",lines[start:end]))
            start = end
    if row:
        yield row


def legend_band_height(band):
    return 37+24*any(heading for _,heading,_ in band)+24*max(len(lines) for _,_,lines in band)


def draw_legend(canvas,bands,column_width,top):
    for band in bands:
        x = 55
        for mode,columns in groupby(band,key=lambda col: col[0]):
            count = sum(1 for _ in columns)
            canvas.text(x,top,mode,13,SECONDARY,True)
            end = x+count*column_width
            canvas.stroke([(x,top+20),(end-20,top+20)],RULE,1)
            x = end
        headings = any(heading for _,heading,_ in band)
        for i,(_,heading,lines) in enumerate(band):
            x = 55+i*column_width
            if heading:
                canvas.text(x,top+28,heading,16,INK,True)
            y = top+30+24*headings
            for line in lines:
                canvas.line_stroke([(x+3,y+7),(x+26,y+7)],line)
                canvas.text(x+37,y,line.name,15)
                y += 24
        top += legend_band_height(band)


def padded(box, amount):
    l,t,r,b = box
    return l-amount,t-amount,r+amount,b+amount


def overlaps(a, b):
    return a[0]<b[2] and b[0]<a[2] and a[1]<b[3] and b[1]<a[3]


def segment_hits(a, b, rect):
    left, top, right, bottom = rect
    if ((a[0]<left and b[0]<left) or (a[0]>right and b[0]>right)
            or (a[1]<top and b[1]<top) or (a[1]>bottom and b[1]>bottom)):
        return False
    lo, hi = 0.0, 1.0
    for origin, delta, min_value, max_value in ((a[0],b[0]-a[0],left,right),(a[1],b[1]-a[1],top,bottom)):
        if delta == 0:
            if origin < min_value or origin > max_value:
                return False
            continue
        u, v = sorted(((min_value-origin)/delta,(max_value-origin)/delta))
        lo, hi = max(lo,u),min(hi,v)
        if lo > hi:
            return False
    return True


def crosses(a, b, c, d):
    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])

    return side(a,b,c)*side(a,b,d) < 0 and side(c,d,a)*side(c,d,b) < 0


def nearest_point(point, box):
    x,y = point
    left,top,right,bottom = box
    return min(max(x,left),right),min(max(y,top),bottom)


def line_breaks(canvas, name, size, bold):
    words = name.split()
    options = [([name], canvas.measure(name, size, bold))]
    if options[0][1] > 153 and len(words) > 1:
        splits = [([" ".join(words[:i]), " ".join(words[i:])]) for i in range(1,len(words))]
        best = min(splits, key=lambda seq: max(canvas.measure(text, size, bold) for text in seq))
        options.append((best, max(canvas.measure(text,size,bold) for text in best)))
    return options


class LabelPlacementError(ValueError):
    """A station label cannot fit at the current diagram spacing."""


def place_labels(canvas, stations, positions, markers, strokes, bounds, memberships, font_size=14):
    directions = ((1,0),(-1,0),(0,-1),(0,1),(1,-1),(-1,-1),(1,1),(-1,1))
    occupied, labels = [], {}
    segments = [((min(a[0],b[0]),min(a[1],b[1]),max(a[0],b[0]),max(a[1],b[1])),a,b)
                for a,b in strokes]
    l,t,r,b = bounds
    for sid in sorted(stations, key=lambda s: (-len(memberships[s]), -len(stations[s].name), s)):
        x,y = positions[sid]
        bold = len(memberships[sid])>1
        size = font_size + int(bold)
        parts = line_breaks(canvas, stations[sid].name or f"Station {sid}", size, bold)
        # Discard obstacles outside the reach of every possible label
        # and leader for this stop. Keep the CLI's original candidate order.
        reach = 300 + max(max(w, len(words)*(size+5)) for words,w in parts)
        region = (x-reach,y-reach,x+reach,y+reach)
        nearby_marks = {i:m for i,m in markers.items() if overlaps(region,m)}
        nearby_labels = [box for box in occupied if overlaps(region,box)]
        nearby_tracks = [(a,b) for rect,a,b in segments if overlaps(region,rect)]
        choices = []
        best_score = float("inf")
        for index, (words, width) in enumerate(parts):
            height = len(words)*(size+5)-3
            for gap in (13,18,25,34,46,62,82,110,145,188,236,292):
                for rank,(dx,dy) in enumerate(directions):
                    # Penalties can only increase this score. Keep equal
                    # candidates for the CLI's deterministic tie breaking.
                    if gap + rank*1.2 + index*5 > best_score:
                        break
                    left = x+gap if dx>0 else x-gap-width if dx<0 else x-width/2
                    top = y+gap if dy>0 else y-gap-height if dy<0 else y-height/2
                    box = left,top,left+width,top+height
                    if left<l or top<t or box[2]>r or box[3]>b:
                        continue
                    keepout = padded(box,4)
                    if any(overlaps(keepout, marker) for marker in nearby_marks.values()):
                        continue
                    if any(overlaps(keepout, other) for other in nearby_labels):
                        continue
                    line_box = padded(box,6)
                    crossings = sum(segment_hits(a,b,line_box) for a,b in nearby_tracks)
                    score = gap + rank*1.2 + index*5 + crossings*420
                    if gap >= 34:
                        near = nearest_point((x,y),box)
                        if any(segment_hits((x,y),near,marker)
                               for other,marker in nearby_marks.items() if other != sid):
                            continue
                        score += 30*sum(crosses((x,y),near,a,b) for a,b in nearby_tracks)
                    best_score = min(best_score, score)
                    choices.append((score,left,top,gap,box,words))
        if not choices:
            raise LabelPlacementError(f"could not fit the label for {stations[sid].name or sid}")
        _,left,top,gap,box,words = min(choices)
        occupied.append(padded(box,2))
        labels[sid] = left,top,gap,box,words,size,bold
    return labels


def render_map(stations, lines, title, base, evidence=None, *, schematic_ferries=False, **options):
    # Only increase spacing on a collision. Smaller maps keep their original
    # dimensions, and all attempts retain the same topological layout.
    for step in (STEP,35,44,55):
        try:
            return render_at_spacing(stations,lines,title,base,evidence,step,schematic_ferries=schematic_ferries,**options)
        except LabelPlacementError as exc:
            problem = str(exc)
    raise LabelPlacementError(f"{problem}; try fewer lines in one map")


def render_at_spacing(stations, lines, title, base, evidence, step, *, schematic_ferries=False,
                      canvas_factory=Canvas, show_legend=True, show_labels=True, font_size=14,
                      overlay=False, show_water=True, interactive=False, router=route_network,
                      label_overrides=None, marker_overrides=None, north_right=False):
    links, routes = network_links(lines)
    # A hidden intermediate stop still guides its line through the corridor.
    # Only lines that call here contribute to the marker, label and legend.
    memberships = {sid:{i for i in owners if sid not in lines[i].hidden_stations}
                   for sid,owners in routes.items()}
    # Choose the symbol independently of the services used for routing and labels.
    marker_overrides = marker_overrides or {}
    symbols = {}
    for sid,owners in memberships.items():
        if not owners:
            continue
        line = lines[min(owners)]
        default = ("Interchange",INK) if len(owners)>1 else (line.station_style,line.color)
        symbols[sid] = marker_overrides.get(sid,default)
    # Keep termini and interchanges named. The ordinary stops along a local
    # road service use filled dots so they take up less room on the map.
    local_calls = Counter((owner,sid) for owner,line in enumerate(lines) if drawing_mode(line.mode)=="road"
                          for link in line.edges for sid in link)
    minor_stops = {sid for sid,owners in memberships.items() if len(owners)==1
                   and local_calls[min(owners),sid]==2}
    geography = grid_stations(stations, routes)
    corridors = infer_corridors(links,routes,geography,lines,evidence,schematic_ferries=schematic_ferries)
    fixed = {s for i,line in enumerate(lines) if line.geographic for link in line.edges for s in link}
    positions = align_stations(geography,corridors,fixed)
    # Physical routes replace only their own lanes. All services still
    # participate in station alignment and share the same transfer markers.
    physical = {i for i,line in enumerate(lines) if line.geographic}
    trails = {}
    if evidence is not None:
        for (link,i),path in evidence.ferry_paths.items():
            if not schematic_ferries or i in physical:
                trails[link,i] = path
    if physical or trails:
        corridors = {link:remaining for link,owners in corridors.items()
                     if (remaining:=[i for i in owners if i not in physical and (link,i) not in trails])}
    tile_origin,spans,extents,default_scale = grid_projection(stations)
    sx,sy = (span/extent if extent else default_scale for span,extent in zip(spans,extents))

    def grid_tiles(tile):
        return (tile[0]-tile_origin[0])*sx,(tile[1]-tile_origin[1])*sy

    approaches = evidence.approaches(corridors,routes,lines,grid_tiles) if evidence is not None else None
    paths = router(positions,corridors,geography,approaches)
    for sid, owners in routes.items():
        # Traced ferries use the CLI's dock anchors and water displacement.
        if owners <= physical and not any(lines[i].mode=="ship" and evidence for i in owners):
            station = stations[sid]
            positions[sid] = grid_tiles((station.y,station.x))
    for i in sorted(physical):
        line = lines[i]
        for link in sorted(line.edges):
            if (link,i) in trails:
                continue
            mode = "tram" if line.mode=="road" else line.mode
            trace = evidence.traces.get((mode,link)) if evidence else None
            via = min(line.waypoints.get(link,()), default=())
            trails[link,i] = trace or via
    all_points = list(positions.values())+[p for path in paths.values() for p in path]
    all_points.extend(grid_tiles(tile) for path in trails.values() for tile in path)
    minx,miny = min(x for x,y in all_points), min(y for x,y in all_points)
    dx = ceil((max(x for x,y in all_points)-minx)*step)
    maxy = max(y for x,y in all_points)
    dy = ceil((maxy-miny)*step)
    if north_right:
        dx,dy = dy,dx
    width = max(900, dx+300)
    height = max(630, dy+285)

    fonts = font_pair()
    bold = ImageFont.truetype(fonts[2], 42*SCALE)
    legend_font = ImageFont.truetype(fonts[1], 15*SCALE)
    heading_font = ImageFont.truetype(fonts[2], 16*SCALE)
    groups = legend_groups(lines)
    min_column_width = max(174,max(ceil(legend_font.getlength(line.name)/SCALE)+50 for line in lines),
                           max(ceil(heading_font.getlength(heading)/SCALE)+20 for _,heading,_ in groups))
    width = max(width,ceil(bold.getlength(title)/SCALE)+112,min_column_width+110)
    desired_columns = max(len(groups),ceil(len(lines)/4),min(2,len(lines)))
    column_count = min((width-110)//min_column_width,desired_columns)
    column_width = (width-110)//column_count
    legend = list(legend_bands(groups,column_count))
    has_interchanges = any(style.startswith("Interchange") for style,_ in symbols.values())
    modes = {drawing_mode(line.mode) for line in lines}
    mode_keys = [(mode,label) for mode,label in MODE_KEYS if mode in modes]
    legend_height = (59 if has_interchanges or mode_keys else 28)+sum(map(legend_band_height,legend))
    if not show_legend:
        legend_height = 0
    height += legend_height
    canvas = canvas_factory(width, height, title, fonts)
    legend_y = height-legend_height
    top = 127
    map_left = (width-dx)//2
    map_top = top+(legend_y-top-dy)//2

    def project(point):
        # Turn the finished routes clockwise before placing symbols and text.
        if north_right:
            return map_left+(maxy-point[1])*step, map_top+(point[0]-minx)*step
        return map_left+(point[0]-minx)*step, map_top+(point[1]-miny)*step

    paths = {e:[project(p) for p in path] for e,path in paths.items()}
    ferry_runs = []
    def world_pixel(tile):
        return project(grid_tiles(tile))

    anchors = []
    if evidence is not None:
        if __package__:
            from .metro_save import warp_water_points, water_anchors, water_contours
        else:
            from metro_save import warp_water_points, water_anchors, water_contours
        anchors = water_anchors(evidence,stations,{sid:project(p) for sid,p in positions.items()},
                                corridors,paths,lines,world_pixel)
        if show_water:
            # The contour sampler indexes the mask by screen X then Y.
            # After rotation, screen X runs backwards along the old Y axis.
            water,scale = (evidence.water.T,(-sy*step,sx*step)) if north_right else (evidence.water,(sx*step,sy*step))
            contours = water_contours(water,(0,101,width,legend_y-14),world_pixel((0,0)),scale,anchors)
            canvas.water(contours)
    shared = defaultdict(list)
    for (link,owner),trail in trails.items():
        shared[link,trail].append(owner)
    for ((a,b),trail),owners in shared.items():
        points = [world_pixel(tile) for tile in trail]
        if anchors and points:
            points = warp_water_points(points,anchors)
        if (show_water and evidence and points
                and any(((a,b),i) in evidence.ferry_paths for i in owners)):
            canvas.stroke(points,WATER,(len(owners)-1)*LANE_GAP+FERRY_WIDTH+7)
        drawn = []
        for point in (project(positions[a]),*points,project(positions[b])):
            if not drawn or point!=drawn[-1]:
                drawn.append(point)
        if len(drawn)==1:
            drawn.append((drawn[0][0]+0.01,drawn[0][1]))
        ferry_runs.append((owners,drawn,[(a,0),(b,len(drawn)-1)]))
    lane_points,strokes = draw_corridor_lanes(canvas,corridors,paths,memberships,lines,ferry_runs,
                                             schematic_ferries=schematic_ferries and show_water)
    pixels = {}
    marker_extents = {}
    box_stations = set()
    for sid,services in memberships.items():
        if not services:
            continue
        stops = [point for owner in services for point in lane_points[sid][owner]]
        min_x,max_x = min(x for x,_ in stops),max(x for x,_ in stops)
        min_y,max_y = min(y for _,y in stops),max(y for _,y in stops)
        pixels[sid] = round((min_x+max_x)/2,2),round((min_y+max_y)/2,2)
        style,_ = symbols[sid]
        span_x,span_y = (max_x-min_x)/2,(max_y-min_y)/2
        if style=="Interchange box" or (style=="Interchange" and
                (len(services)>=3 or max(span_x,span_y)>=2)):
            half_side = 6+len(services)
            w = round(max(half_side,span_x+5),2)
            h = round(max(half_side,span_y+5),2)
            box_stations.add(sid)
        elif style=="Interchange":
            w = h = 7
        elif style=="Auto":
            w = h = 3.2 if sid in minor_stops else 4.5
        else:
            # Keep a custom symbol large enough to span parallel lanes.
            radius = max(lines[i].stroke_width for i in services)/2+2
            if len(services)>1 or style=="Interchange circle":
                span = max(span_x,span_y) if style=="Square" else hypot(span_x,span_y)
                radius = max(7,span+max(radius,5))
            w = h = round(max(5.5,radius),2)
        marker_extents[sid] = w,h
    markers = {}
    for sid,(x,y) in pixels.items():
        w,h = marker_extents[sid]
        markers[sid] = padded((x-w,y-h,x+w,y+h),3)
    label_overrides = label_overrides or {}
    hidden = {sid for sid,owners in memberships.items() if overlay and not label_overrides.get(sid)
              and all(drawing_mode(lines[i].mode)=="road" for i in owners)}
    for sid in hidden:
        markers.pop(sid,None)
    named = {sid:stations[sid] for sid in markers
             if label_overrides.get(sid,show_labels and sid not in minor_stops)}
    labels = place_labels(canvas,named,pixels,markers,strokes,(32,101,width-32,legend_y-20),memberships,font_size)
    for sid,(x,y) in pixels.items():
        if sid not in labels:
            continue
        _,_,gap,box,_,_,_ = labels[sid]
        if gap >= 34:
            canvas.stroke([(x,y),nearest_point((x,y),box)], "#9DAEBB", 1)
    for sid,(x,y) in pixels.items():
        if sid in hidden:
            continue
        style,color = symbols[sid]
        canvas.svg.append(f'<g data-station-id="{sid}"><title>{escape(stations[sid].name or f"Station {sid}")}</title>')
        if style.startswith("Interchange"):
            if sid in box_stations:
                canvas.marker_box(x,y,*marker_extents[sid])
            else:
                canvas.dot(x,y,marker_extents[sid][0],BG,INK,2.4)
            canvas.dot(x,y,2.0,INK,INK,0.8)
        else:
            canvas.station_marker(x,y,marker_extents[sid][0],style,color,sid in minor_stops)
        canvas.svg.append("</g>")
    for sid,(x,y,gap,box,words,size,strong) in labels.items():
        if interactive:
            canvas.svg.append(f'<g data-station-id="{sid}">')
        for i,word in enumerate(words):
            canvas.text(x,y+i*(size+5),word,size,INK,strong)
        if interactive:
            canvas.svg.append('</g>')

    canvas.text(55,34,title,42,INK,True)
    canvas.stroke([(55,91),(width-55,91)],RULE,1.3)
    if not show_legend:
        return canvas.write(base)
    canvas.stroke([(55,legend_y),(width-55,legend_y)],RULE,1.3)
    canvas.svg.append('<g id="line-legend">')
    draw_legend(canvas,legend,column_width,legend_y+19)
    canvas.svg.append('</g>')
    y = height-27
    x = 55
    for mode,label in mode_keys:
        canvas.service_stroke([(x+3,y-2),(x+29,y-2)],SECONDARY,mode)
        canvas.text(x+41,y-8,label,13,SECONDARY)
        x += 65+ceil(canvas.measure(label,13))
    if has_interchanges:
        canvas.dot(x+7,y-2,6,BG,INK,2)
        canvas.dot(x+7,y-2,1.5,INK,INK,0.8)
        label_x = x+23
        if box_stations:
            canvas.marker_box(x+29,y-2,8,6)
            canvas.dot(x+29,y-2,1.5,INK,INK,0.8)
            label_x = x+46
        canvas.text(label_x,y-8,"Interchange",13,SECONDARY)
    return canvas.write(base)


def main():
    parser = argparse.ArgumentParser(description="Make a PNG and editable SVG metro map from JGRPP order-list JSON exports.")
    parser.add_argument("inputs", nargs="+", type=Path, help="JSON files or directories of JSON exports from one game")
    parser.add_argument("--title", help="map title (defaults to the input folder or the first file name)")
    parser.add_argument("-o","--output",type=Path,default=Path("metro-map"),help="output basename (default: metro-map)")
    parser.add_argument("--save",type=Path,help="optional matching JGRPP save for track and water detail")
    parser.add_argument("--schematic-ferries",action="store_true",
                        help="keep schematic ferry routes and extend the water beneath them")
    parser.add_argument("--north-top-right",action="store_true",
                        help="rotate routes clockwise by 90 degrees with north at the top right")
    args = parser.parse_args()
    try:
        files = find_exports(args.inputs)
        stations,lines = load_network(files)
        default_title = args.inputs[0].resolve().name if args.inputs[0].is_dir() else files[0].stem
        title = args.title or default_title
        base = args.output
        if base.suffix.lower() in (".svg",".png"):
            base = base.with_suffix("")
        base.parent.mkdir(parents=True, exist_ok=True)
        evidence = None
        if args.save:
            try:
                from metro_save import read_save

                evidence = read_save(args.save,stations,lines,network_links(lines)[0],
                                     trace_ferry_routes=not args.schematic_ferries)
                print(f"Save enhancement traced {len(evidence.traces)} of {evidence.legs} supported legs")
                if evidence.ferry_legs:
                    print(f"Waterways traced for {len(evidence.ferry_paths)} of {evidence.ferry_legs} ferry legs")
                if evidence.shifted:
                    print(f"Using JSON coordinates for slightly shifted stations: {', '.join(evidence.shifted)}",file=sys.stderr)
            except (ImportError,OSError,ValueError,EOFError,KeyError,lzma.LZMAError,zlib.error) as exc:
                print(f"Save enhancement skipped. {exc}",file=sys.stderr)
        try:
            png,svg = render_map(stations,lines,title,base,evidence,schematic_ferries=args.schematic_ferries,
                                 north_right=args.north_top_right)
        except ValueError as exc:
            if evidence is None:
                raise
            print(f"Save-assisted layout skipped. {exc}",file=sys.stderr)
            png,svg = render_map(stations,lines,title,base,schematic_ferries=args.schematic_ferries,
                                 north_right=args.north_top_right)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"metro map: {exc}\n")
    line_count = "1 line" if len(lines) == 1 else f"{len(lines)} lines"
    print(f"{line_count}, {len(stations)} stations")
    print(png)
    print(svg)


if __name__ == "__main__":
    main()
