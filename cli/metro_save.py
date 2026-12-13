"""Optional JGRPP map evidence for the JSON metro mapper."""
from collections import defaultdict
from dataclasses import dataclass, field
from heapq import heappop, heappush
from itertools import pairwise
from math import atan2, ceil, exp, hypot, pi, sqrt
import io
import mmap

from PIL import Image, ImageFilter
if __package__:
    from .openttd_transit_mapper_revised import TrackMap, _rdp, np
    from mapper import Reader, decompress_to_temp, read_headers, read_record
else:
    from openttd_transit_mapper_revised import (
        Reader, TrackMap, _rdp, decompress_to_temp, np, read_headers, read_record,
    )


def read_map_chunks(file, selected_ids):
    """Read WMAP's actual chunk offset and only the relevant table records."""
    reader = Reader(file)
    tables = {}
    whole_map = None
    while (tag := reader.read(4)) != b"\0\0\0\0":
        marker = reader.u8()
        kind = marker & 15
        if kind == 0:
            length = ((marker >> 4) << 24) | int.from_bytes(reader.read(3), "big")
            if tag == b"WMAP":
                whole_map = reader.tell(), length
            file.seek(length, 1)
            continue
        if kind not in (1, 2, 3, 4):
            raise ValueError(f"Unsupported chunk type {kind} in {tag!r}")
        keep = tag in (b"MAPS", b"STNN") and kind in (3, 4)
        if kind in (3, 4):
            header_size = reader.gamma()-1
            if header_size < 0:
                raise ValueError(f"Invalid table header in {tag!r}")
            if keep:
                headers = read_headers(Reader(io.BytesIO(reader.read(header_size))))
                tables[tag] = {}
            else:
                file.seek(header_size, 1)
        index = -1
        while (length := reader.gamma()) != 0:
            length -= 1
            if kind in (2, 4):
                start = reader.tell()
                index = reader.gamma()
                length -= reader.tell()-start
            else:
                index += 1
            if length < 0:
                raise ValueError(f"Invalid record length in {tag!r}")
            if keep and length and (tag == b"MAPS" or index in selected_ids):
                record = Reader(io.BytesIO(reader.read(length)))
                tables[tag][index] = read_record(record, headers)
                if record.tell() != length:
                    raise ValueError(f"Unsupported record in {tag!r}")
            else:
                file.seek(length, 1)
    if not whole_map or not tables.get(b"MAPS") or b"STNN" not in tables:
        raise ValueError("Save has no supported JGRPP WMAP and station tables")
    return whole_map, next(iter(tables[b"MAPS"].values())), tables[b"STNN"]


def pair(a, b):
    return (min(a,b),max(a,b))


def tiles_along(a, b):
    dx,dy = b[0]-a[0],b[1]-a[1]
    length = max(abs(dx),abs(dy))
    if length:
        for step in range(length):
            yield round(a[0]+dx*step/length), round(a[1]+dy*step/length)
    yield b


def wet_runs(path, water):
    """Return the centers of water crossings, including between bridgeheads."""
    run = []
    previous = None
    seen_dry = False
    for a,b in pairwise(path):
        for x,y in tiles_along(a,b):
            if (x,y)==previous:
                continue
            previous = x,y
            if water[y,x]:
                if seen_dry:
                    run.append((x,y))
            else:
                if run:
                    yield run[len(run)//2]
                run = []
                seen_dry = True


def is_water(water, point):
    x,y = point
    return 0<=x<water.shape[0] and 0<=y<water.shape[1] and water[x,y]


def water_access(water, point, radius):
    if is_water(water,point):
        return (point,)
    x,y = point
    options = [(i*i+j*j,(x+i,y+j)) for i in range(-radius,radius+1)
               for j in range(-radius,radius+1) if is_water(water,(x+i,y+j))]
    if not options:
        return ()
    nearest = min(d for d,_ in options)
    return tuple(p for d,p in options if d==nearest)


def water_step(water, a, b):
    if not is_water(water,b):
        return False
    # Permit a diagonal along a shore, but not through a closed land corner.
    return a[0]==b[0] or a[1]==b[1] or water[a[0],b[1]] or water[b[0],a[1]]


def clear_water(water, a, b):
    return is_water(water,a) and all(water_step(water,p,q) for p,q in pairwise(tiles_along(a,b)))


def water_path(water, starts, goals, limit=50000):
    if not starts or not goals:
        return None
    connections = sorted((hypot(a[0]-b[0],a[1]-b[1]),a,b) for a in starts for b in goals)
    _,a,b = connections[0]
    if clear_water(water,a,b):
        return (a,b) if a!=b else (a,)

    def remaining(point):
        return min(hypot(point[0]-x,point[1]-y) for x,y in goals)

    end = set(goals)
    best = dict.fromkeys(starts,0)
    parent = {}
    heap = []
    for p in starts:
        heappush(heap,(remaining(p),0,p))
    explored = 0
    diagonal = sqrt(2)
    while heap:
        _,cost,current = heappop(heap)
        if cost!=best[current]:
            continue
        if current in end:
            path = [current]
            while current in parent:
                current = parent[current]
                path.append(current)
            return tuple(reversed(path))
        explored += 1
        if explored>=limit:
            return None
        x,y = current
        for dx,dy in ((1,0),(0,1),(-1,0),(0,-1),(1,1),(-1,1),(-1,-1),(1,-1)):
            p = x+dx,y+dy
            if not water_step(water,current,p):
                continue
            score = cost+(diagonal if dx and dy else 1)
            if score<best.get(p,float('inf')):
                best[p] = score
                parent[p] = current
                heappush(heap,(score+remaining(p),score,p))
    return None


def simplify_water_path(water,path):
    result = [path[0]]
    i = 0
    while i<len(path)-1:
        j = min(len(path)-1,i+84)
        while j>i+1 and not clear_water(water,path[i],path[j]):
            j -= 1
        result.append(path[j])
        i = j
    return tuple(result)


def trace_ferries(water, stations, records, lines, links, dim_x):
    """Trace each imported ferry leg through the selected buoys and docks."""
    ferries = [(leg,owner) for leg,owners in links.items() for owner in owners
               if lines[owner].mode=="ship"]
    ports = {}
    for sid in {sid for leg,_ in ferries for sid in leg}:
        normal = records[sid].get("normal") or []
        docks = normal[0].get("docking_tiles",[]) if normal else []
        usable = tuple(sorted(divmod(q,dim_x) for q in docks if is_water(water,divmod(q,dim_x))))
        ports[sid] = usable or water_access(water,(stations[sid].y,stations[sid].x),4)
    cache = {}

    def connection(starts,goals):
        key = starts,goals
        if key not in cache:
            trace = water_path(water,starts,goals)
            route = simplify_water_path(water,trace) if trace else None
            cache[key] = route
            cache[goals,starts] = route[::-1] if route else None
        return cache[key]

    result = {}
    for (a,b),owner in ferries:
        options = lines[owner].waypoints.get((a,b),set())
        for via in [*sorted(options,key=lambda points: (-len(points),points)),()]:
            checkpoints = [ports[a],*(water_access(water,p,2) for p in via),ports[b]]
            path = []
            for target in checkpoints[1:]:
                starts = (path[-1],) if path else checkpoints[0]
                segment = connection(starts,target)
                if not segment:
                    break
                path.extend(segment[1:] if path else segment)
            else:
                if len(path)>=2:
                    result[(a,b),owner] = tuple(path)
                    break
    return result,len(ferries)


@dataclass
class SaveEvidence:
    # All coordinates use the metro grid's axes (tile Y, tile X).
    water: object
    traces: dict
    crossings: dict
    legs: int
    shifted: tuple
    ferry_paths: dict = field(default_factory=dict)
    ferry_legs: int = 0

    def corridor_score(self, a, b, route, mode):
        direct = self.traces.get((mode,pair(a,b)))
        parts = [self.traces.get((mode,pair(u,v))) for u,v in pairwise(route)]
        if not direct or not all(parts):
            return None
        fast = {pair(p,q) for p,q in pairwise(direct)}
        slow = {pair(p,q) for part in parts for p,q in pairwise(part)}
        if not fast or not slow:
            return None
        # Either identical track or the same bearing on an adjacent track can
        # be the same metro corridor. Endpoints alone contribute no evidence.
        def fraction(source, target):
            hits = 0
            for p,q in source:
                dx,dy = q[0]-p[0],q[1]-p[1]
                length = max(abs(dx),abs(dy))
                if not length:
                    continue
                nx,ny = -dy//length,dx//length
                if pair(p,q) in target or any(
                    pair((p[0]+i*nx,p[1]+i*ny),(q[0]+i*nx,q[1]+i*ny)) in target
                    for i in (-2,-1,1,2)
                ):
                    hits += 1
            return hits/len(source)
        return min(fraction(fast,slow),fraction(slow,fast))

    def approaches(self, corridors, memberships, lines, projection):
        hints = {}
        degree = defaultdict(int)
        for a,b in corridors:
            degree[a] += 1
            degree[b] += 1
        for (a,b), owners in corridors.items():
            modes = {lines[i].mode for i in owners}
            if len(modes)!=1:
                continue
            path = self.traces.get((modes.pop(),(a,b)))
            if not path or len(path)<4:
                continue
            for sid,other,track in ((a,b,path),(b,a,path[::-1])):
                if degree[sid]<3 or len(memberships[sid])<2:
                    continue
                start = track[0]
                # Look across the throat of the station, smoothing individual
                # switches; the heading is a preference, not a layout lock.
                q = next((p for p in track[1:] if hypot(p[0]-start[0],p[1]-start[1])>=6), track[-1])
                p0,p1 = projection(start),projection(q)
                hints[sid,other] = round(atan2(p1[1]-p0[1],p1[0]-p0[0])*4/pi)%8
        return hints


def read_save(save, stations, lines, links, *, trace_ferry_routes=True, trace_road_trams=False):
    if np is None:
        raise ValueError("Optional save enhancement needs NumPy (python -m pip install numpy)")
    temp, version = decompress_to_temp(save)
    try:
        with temp.open("rb") as file:
            (offset,size), map_record, records = read_map_chunks(file,stations)
            dx,dy = map_record["dim_x"],map_record["dim_y"]
            shifted = []
            for sid,station in stations.items():
                record = records.get(sid,{})
                branch = record.get("normal") or record.get("waypoint") or []
                bases = branch[0].get("base") if branch else []
                if not bases:
                    raise ValueError(f"Station {station.name or sid} differs from the JSON; select its matching save")
                y,x = divmod(bases[0]["xy"],dx)
                delta = abs(x-station.x)+abs(y-station.y)
                if delta>4:
                    raise ValueError(f"Station {station.name or sid} differs from the JSON; select its matching save")
                if delta:
                    shifted.append(station.name or str(sid))
            by_mode = defaultdict(set)
            requested = set()
            for (a,b),owners in links.items():
                for owner in owners:
                    mode = lines[owner].mode
                    # Road JSON includes trams. Keep extra traces under
                    # the tram key so CLI diagram hints remain unchanged.
                    if trace_road_trams and mode=="road":
                        mode = "tram"
                    if mode in ("train","tram"):
                        by_mode[mode].update((a,b))
                        requested.add((mode,(a,b)))
            with mmap.mmap(file.fileno(),0,access=mmap.ACCESS_READ) as view:
                if offset+size>len(view):
                    raise ValueError("Truncated tile map")
                track = TrackMap(save,dx,dy,by_mode["train"],by_mode["tram"],
                                 map_data=(None,None,view,offset,size,version))
                try:
                    cls = track.cls
                    ground_water = ((track.base["m1"]>>5)&3)!=3
                    water = ((cls==6) | (ground_water & np.isin(cls,(4,5,8,10)))).reshape(dy,dx)
                    traces, crossings = {}, {}
                    for mode,(a,b) in sorted(requested):
                        path = track.astar(track.nearest_station_nodes(a,mode),
                                           track.nearest_station_nodes(b,mode),mode,max_nodes=45000)
                        if not path:
                            continue
                        tiles = [path[0][0]]
                        tiles.extend(b[0] for a,b in pairwise(path) if a[0]!=b[0])
                        points = tuple(divmod(tile,dx) for tile in tiles)
                        if len(points)<2:
                            continue
                        traces[mode,(a,b)] = points
                        crossings[mode,(a,b)] = tuple(wet_runs(points,water.T))
                    evidence = SaveEvidence(water,traces,crossings,len(requested),tuple(shifted))
                    if trace_ferry_routes:
                        evidence.ferry_paths,evidence.ferry_legs = trace_ferries(water,stations,records,lines,links,dx)
                    return evidence
                finally:
                    track.close()
    finally:
        temp.unlink(missing_ok=True)


def closest_on_path(point, path):
    x,y = point
    best = None
    for a,b in pairwise(path):
        dx,dy = b[0]-a[0],b[1]-a[1]
        t = max(0,min(1,((x-a[0])*dx+(y-a[1])*dy)/(dx*dx+dy*dy)))
        q = a[0]+dx*t,a[1]+dy*t
        score = hypot(q[0]-x,q[1]-y)
        if best is None or score<best[0]:
            best = score,q
    return best


def water_anchors(evidence, stations, pixels, corridors, paths, lines, world_pixel):
    anchors = [(world_pixel((s.y,s.x)),pixels[sid],1.0) for sid,s in stations.items()]
    for link, owners in corridors.items():
        modes = {lines[i].mode for i in owners}
        for mode in sorted(modes):
            for crossing in evidence.crossings.get((mode,link),()):
                source = world_pixel(crossing)
                distance,target = closest_on_path(source,paths[link])
                if distance<=125:
                    anchors.append((source,target,6.0))
    return anchors


def anchor_radius(strength):
    return 110 if strength>1 else 155


def warp_water_points(points, anchors):
    """Project routes through the same displacement used for the water mask."""
    moves = []
    for source,target,strength in anchors:
        dx,dy = target[0]-source[0],target[1]-source[1]
        if hypot(dx,dy)>=1:
            moves.append((target,dx,dy,strength,anchor_radius(strength)))
    if not moves:
        return points

    # Sample between bends so long straight stretches also warp with the coast.
    samples = [points[0]]
    for (ax,ay),(bx,by) in pairwise(points):
        count = max(1,ceil(hypot(bx-ax,by-ay)/18))
        samples.extend((ax+(bx-ax)*i/count,ay+(by-ay)*i/count) for i in range(1,count))
        samples.append((bx,by))
    result = []
    for ox,oy in samples:
        x,y = ox,oy
        # The contour renderer samples target coordinates back to the terrain.
        # Solve the reverse transformation locally for each route point.
        for _ in range(5):
            vx = vy = 0
            total = 0.24
            for (tx,ty),dx,dy,strength,radius in moves:
                if abs(x-tx)>=radius or abs(y-ty)>=radius:
                    continue
                weight = strength*exp(-2.8*((x-tx)**2+(y-ty)**2)/radius**2)
                total += weight
                vx += weight*dx
                vy += weight*dy
            x,y = ox+vx/total,oy+vy/total
        result.append((x,y))
    return result


def water_contours(water, bounds, origin, scale, anchors):
    """Warp a cropped water mask and contour it at a deliberately coarse scale."""
    left,top,right,bottom = bounds
    step = max(4,ceil(max(right-left,bottom-top)/450))
    xs = np.arange(left+step/2,right,step)
    ys = np.arange(top+step/2,bottom,step)
    correction_x = np.zeros((len(ys),len(xs)),dtype=np.float32)
    correction_y = np.zeros_like(correction_x)
    weights = np.full_like(correction_x,0.24)
    for source,target,strength in anchors:
        tx,ty = target
        dx,dy = tx-source[0],ty-source[1]
        if hypot(dx,dy)<1:
            continue
        radius = anchor_radius(strength)
        xi = slice(*xs.searchsorted((tx-radius,tx+radius)))
        yi = slice(*ys.searchsorted((ty-radius,ty+radius)))
        sq = (xs[xi][None,:]-tx)**2+(ys[yi][:,None]-ty)**2
        w = strength*np.exp(-2.8*sq/radius**2)
        correction_x[yi,xi] += w*dx
        correction_y[yi,xi] += w*dy
        weights[yi,xi] += w
    map_x = (xs[None,:]-correction_x/weights-origin[0])/scale[0]
    map_y = (ys[:,None]-correction_y/weights-origin[1])/scale[1]
    votes = np.zeros_like(correction_x,dtype=np.uint8)
    height,width = water.shape
    for u in (-0.32,0,0.32):
        ix = np.rint(map_x+u*step/scale[0]).astype(int)
        for v in (-0.32,0,0.32):
            iy = np.rint(map_y+v*step/scale[1]).astype(int)
            # Continue the nearest land or sea past the edge of the save.
            # The outermost tile can be void, which is not a coastline.
            votes += water[ix.clip(1,height-2),iy.clip(1,width-2)]
    mask = Image.fromarray((votes>=3).astype(np.uint8)*255)
    mask = mask.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))
    mask = np.asarray(mask.filter(ImageFilter.GaussianBlur(0.65)))>=95
    return trace_water(mask,left,top,right,bottom,step)


def trace_water(mask, left, top, right, bottom, step):
    padded = np.pad(mask,1)
    sides = (padded[:-2,1:-1],padded[1:-1,2:],padded[2:,1:-1],padded[1:-1,:-2])
    corners = ((0,0),(1,0),(1,1),(0,1))
    edges = defaultdict(dict)
    for i,side in enumerate(sides):
        ax,ay = corners[i]
        bx,by = corners[(i+1)%4]
        for y,x in zip(*np.nonzero(mask&~side)):
            edges[(int(x)+ax,int(y)+ay)][i] = int(x)+bx,int(y)+by
    rings = []
    while edges:
        start = next(iter(edges))
        point,heading = start,next(iter(edges[start]))
        ring = [start]
        while True:
            nxt = edges[point].pop(heading)
            if not edges[point]:
                del edges[point]
            ring.append(nxt)
            if nxt==start:
                break
            choices = edges[nxt]
            heading = next((heading+i)%4 for i in (1,0,3,2) if (heading+i)%4 in choices)
            point = nxt
        area = sum(a[0]*b[1]-a[1]*b[0] for a,b in pairwise(ring))/2
        if abs(area)<12:
            continue
        # Simplify in grid units. A light corner cut makes shorelines read as
        # water at a glance while leaving the rail diagram visually dominant.
        simplified = _rdp(ring,1.15)
        if len(simplified)<4:
            continue
        smooth = []
        for a,b in pairwise(simplified):
            cut = min(0.18,1.0/hypot(b[0]-a[0],b[1]-a[1]))
            for t in (cut,1-cut):
                x,y = a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1])
                smooth.append((min(right,left+x*step),min(bottom,top+y*step)))
        rings.append((area,smooth))
    return sorted(rings,key=lambda item: -abs(item[0]))
