#!/usr/bin/env python3
"""OpenTTD/JGRPP schematic transit map generator.

v1.0 exact-track
- Passenger trains + trams by default.
- Freight excluded using group/company hierarchy (not cargo_type).
- Schematic/octilinear rendering: only horizontal, vertical, 45-degree segments.
- Intermediate stops are placed on long corridors instead of reproducing every
  tiny geographical bend.
- Geography remains a loose guide for the overall network shape.
- PNG is primary; editable SVG is generated beside it.
- Output goes beside this .py file by default.
- Output base is the literal save filename + _train/_tram/_both; existing files get _2, _3, etc.
- GUI includes explicit per-line selection.
- Line geometry passes straight through stations; bends occur between stations.

Tested against JGRPP 0.73.1 / save version 33060.
"""
from __future__ import annotations
import argparse, html, lzma, math, os, re, tempfile
from pathlib import Path
from collections import Counter, defaultdict
from PIL import Image, ImageDraw, ImageFont

PALETTE = [
    "#e31a1c", "#1f78b4", "#33a02c", "#ff7f00", "#6a3d9a", "#00a6ca",
    "#e7298a", "#66a61e", "#e6ab02", "#7570b3", "#a6761d", "#1b9e77",
    "#f03b20", "#3182bd", "#31a354", "#756bb1", "#636363", "#dd3497",
    "#8c510a", "#01665e", "#5e3c99", "#b2182b", "#4d9221", "#c51b7d",
]

class Reader:
    def __init__(self,f): self.f=f
    def tell(self): return self.f.tell()
    def read(self,n):
        b=self.f.read(n)
        if len(b)!=n: raise EOFError("Unexpected end of savegame")
        return b
    def u8(self): return self.read(1)[0]
    def gamma(self):
        pos=self.tell()
        a=self.u8()
        if a<0x80:return a&0x7f
        if a<0xc0:return ((a&0x3f)<<8)|self.u8()
        if a<0xe0:return ((a&0x1f)<<16)|int.from_bytes(self.read(2),'big')
        if a<0xf0:return ((a&0x0f)<<24)|int.from_bytes(self.read(3),'big')
        if a<0xf8:return ((a&0x07)<<32)|int.from_bytes(self.read(4),'big')
        raise ValueError(f"Invalid gamma integer 0x{a:02X} at decompressed offset 0x{pos:X}")
    def gstr(self): return self.read(self.gamma()).decode('utf-8','replace')

PRIM_SIZE={1:(1,True),2:(1,False),3:(2,True),4:(2,False),5:(4,True),6:(4,False),7:(8,True),8:(8,False),9:(2,False)}

def read_headers(r):
    def fields():
        out=[]
        while True:
            t=r.u8()
            if t==0:break
            out.append((t&0xf,bool(t&0x10),r.gstr()))
        return out
    root=fields(); headers={'root':root}
    def descend(h,parent):
        for typ,has_len,key in h:
            if typ==11:
                sub=fields(); full=f'{parent}.{key}'; headers[full]=sub; descend(sub,full)
    descend(root,'root'); return headers

def read_record(r,headers):
    def one(t,name):
        if t==10:return r.gstr()
        if t==11:return using(name)
        n,signed=PRIM_SIZE[t]; return int.from_bytes(r.read(n),'big',signed=signed)
    def using(name):
        d={}
        for t,has_len,key in headers[name]:
            fname=f'{name}.{key}'
            if has_len and t!=10:
                count=r.gamma(); d[key]=[one(t,fname) for _ in range(count)]
            else:d[key]=one(t,fname)
        return d
    return using('root')

def decompress_to_temp(save):
    src=open(save,'rb'); tag=src.read(4); ver=int.from_bytes(src.read(2),'big'); src.read(2)
    if tag not in (b'OTTX',b'OTTZ',b'OTTN'):raise ValueError(f'Unsupported save compression {tag!r}')
    tmp=tempfile.NamedTemporaryFile(prefix='ottd-map-',suffix='.bin',delete=False)
    try:
        if tag==b'OTTN':
            while chunk:=src.read(1<<20):tmp.write(chunk)
        elif tag==b'OTTX':
            d=lzma.LZMADecompressor()
            while chunk:=src.read(1<<20):
                out=d.decompress(chunk)
                if out:tmp.write(out)
        else:
            import zlib; d=zlib.decompressobj()
            while chunk:=src.read(1<<20):tmp.write(d.decompress(chunk))
            tmp.write(d.flush())
        tmp.close(); return Path(tmp.name),ver
    except Exception:
        tmp.close(); os.unlink(tmp.name); raise
    finally:src.close()

def parse_selected(save):
    """Parse only the self-describing chunks needed by the mapper.

    Important: table/array entries have a length prefix. A length value of 1
    means an allocated index with a *zero-byte payload* (an empty slot). Older
    versions of this mapper tried to decode that as a real record and therefore
    consumed bytes belonging to following records, eventually producing a bogus
    "invalid gamma integer" error. Each item is now isolated into its own byte
    buffer before decoding, so a malformed/unsupported record cannot desynchronise
    the rest of the save.
    """
    import io
    temp, ver = decompress_to_temp(save)
    wanted = {'MAPS','GRPS','ORDL','STNN','VEHS','CITY'}
    result = {}

    def gamma_len(v):
        return 1 if v < 128 else 2 if v < 16384 else 3 if v < 2097152 else 4 if v < 268435456 else 5

    try:
        with open(temp, 'rb') as f:
            r = Reader(f)
            while True:
                tagb = r.read(4)
                if tagb == b'\0\0\0\0':
                    break
                tag = tagb.decode('ascii', 'replace')
                marker = r.u8()
                kind = marker & 0x0f

                if kind == 0:  # CH_RIFF
                    size = ((marker >> 4) << 24) | int.from_bytes(r.read(3), 'big')
                    f.seek(size, 1)
                    continue

                if kind in (1, 2):  # legacy array chunks; mapper does not need their payloads
                    while True:
                        encoded = r.gamma()
                        if encoded == 0:
                            break
                        payload_size = encoded - 1
                        if kind == 2:
                            idx = r.gamma()
                            payload_size -= gamma_len(idx)
                        if payload_size < 0:
                            raise ValueError(f'Invalid item length in {tag}')
                        f.seek(payload_size, 1)
                    continue

                if kind not in (3, 4):
                    raise ValueError(f'Unknown chunk type {kind} for {tag}')

                header_size = r.gamma() - 1
                hs = r.tell()
                headers = read_headers(r)
                consumed = r.tell() - hs
                if consumed > header_size:
                    raise ValueError(f'Table header overrun in {tag}')
                if consumed < header_size:
                    f.seek(header_size - consumed, 1)

                keep = tag in wanted
                records = {}
                implicit = -1

                while True:
                    encoded = r.gamma()
                    if encoded == 0:
                        break
                    payload_size = encoded - 1
                    if kind == 4:
                        index_pos = r.tell()
                        index = r.gamma()
                        payload_size -= r.tell() - index_pos
                    else:
                        implicit += 1
                        index = implicit

                    if payload_size < 0:
                        raise ValueError(f'Invalid record length in {tag} #{index}')
                    payload = r.read(payload_size) if payload_size else b''

                    # A zero-byte item is simply an empty/unallocated implicit slot.
                    if not keep or not payload:
                        continue

                    rr = Reader(io.BytesIO(payload))
                    try:
                        rec = read_record(rr, headers)
                    except Exception as e:
                        raise ValueError(f'Could not decode {tag} record #{index}: {e}') from e
                    if rr.tell() != len(payload):
                        # Self-describing table records are expected to consume the item exactly.
                        # Refuse silent desynchronisation/corruption.
                        raise ValueError(
                            f'Decoder left {len(payload)-rr.tell()} unread bytes in {tag} record #{index}'
                        )
                    records[index] = rec

                if keep:
                    result[tag] = {'headers': headers, 'records': records}

        missing = wanted - result.keys()
        if missing:
            raise ValueError('Savegame is missing required chunks: ' + ', '.join(sorted(missing)))
        return result, ver
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass

def station_info(parsed):
    m=next(iter(parsed['MAPS']['records'].values())); dim_x,dim_y=m['dim_x'],m['dim_y']; out={}
    towns=parsed.get('CITY',{}).get('records',{})
    suffixes={
        0x6006:'', 0x6007:'North', 0x6008:'South', 0x6009:'East', 0x600A:'West',
        0x600B:'Central', 0x600C:'Transfer', 0x600D:'Halt', 0x600E:'Valley',
        0x600F:'Heights', 0x6010:'Woods', 0x6011:'Lakeside', 0x6012:'Exchange',
        0x6013:'Airport', 0x6014:'Oilfield', 0x6015:'Mines', 0x6016:'Docks',
        0x6020:'Annexe', 0x6021:'Sidings', 0x6022:'Branch', 0x6023:'Upper',
        0x6024:'Lower', 0x6025:'Heliport', 0x6026:'Forest',
    }
    for idx,rec in parsed['STNN']['records'].items():
        branch=(rec.get('normal') or rec.get('waypoint') or [])
        if not branch: continue
        base=branch[0].get('base') or []
        if not base: continue
        b=base[0]; xy=b['xy']; custom=(b.get('name') or '').strip(); tid=b.get('town',65535)
        town=(towns.get(tid,{}).get('name') or '').strip(); sid=b.get('string_id',0)
        if custom:
            label=custom
        elif sid in suffixes:
            sf=suffixes[sid]
            if sf in ('Upper','Lower'):
                label=(sf+' '+town).strip()
            else:
                label=(town+(' '+sf if sf else '')).strip()
        elif sid==0x6027:
            label=(town+f' Station {idx}').strip()
        else:
            label=town or f'Station {idx}'
        # OpenTTD tile axes are diagonal on screen/map. Convert to conventional
        # map coordinates: east = +u, south = +v.
        tx=xy%dim_x; ty=xy//dim_x
        out[idx]={'x':ty-tx,'y':tx+ty,'tile_x':tx,'tile_y':ty,'name':label,
                  'town':town,'string_id':sid}
    return out,(dim_x,dim_y)

def group_info(parsed):
    groups=parsed['GRPS']['records']
    def ancestors(gid):
        a=[];seen=set()
        while gid in groups and gid not in seen:
            seen.add(gid); a.append(groups[gid].get('name','')); gid=groups[gid].get('parent',65535)
        return a
    return groups,ancestors

def is_passenger_hierarchy(names):
    # Deprecated compatibility hook. Service discovery is structural in v1.3;
    # group names never decide whether a service exists.
    return True

def vehicle_routes(parsed,mode='both'):
    groups,ancestors=group_info(parsed); order_lists=parsed['ORDL']['records']; candidates={}; samples=defaultdict(list)
    for _,v in parsed['VEHS']['records'].items():
        typ=v.get('type')
        if typ not in (0,1):continue
        if mode=='tram' and typ!=1:continue
        if mode=='train' and typ!=0:continue
        branch=(v.get('train') if typ==0 else v.get('roadveh')) or []
        if not branch:continue
        common=branch[0].get('common') or []
        if not common:continue
        c=common[0]; gid=c.get('group_id',65535); oid=c.get('orders',0)
        if c.get('unitnumber',0)!=0:
            samples[(typ,gid)].append({'tile':c.get('tile'),'last':c.get('last_station_visited'),'dest':c.get('current_order.dest'),'order_index':c.get('cur_real_order_index')})
        if gid not in groups or not oid or c.get('unitnumber',0)==0:continue
        gname=groups[gid].get('name',''); aa=ancestors(gid)
        # v1.3: any owned vehicle group with a real order list is a service candidate.
        # Names are DISPLAY ONLY; no Line/Freight/HSR/etc. heuristics.
        order_id=oid-1
        if order_id not in order_lists:continue
        candidates[(typ,gid,order_id)]=(c,aa)
    lines=[]
    for (typ,gid,oid),(c,aa) in candidates.items():
        seq=[]
        for o in order_lists[oid].get('order_vector',[]):
            d=o.get('dest')
            if d is not None:seq.append(d)
        seq=[x for i,x in enumerate(seq) if i==0 or x!=seq[i-1]]
        # Collapse explicit there-and-back pattern.
        for turn in range(1,len(seq)):
            if seq[turn+1:]==list(reversed(seq[1:turn])):
                seq=seq[:turn+1];break
        # Structural top-level group label. Do not infer hierarchy from company-name text.
        operator=aa[-1] if aa else ''
        lines.append({'vehicle_type':'train' if typ==0 else 'tram','group_id':gid,'name':groups[gid].get('name',f'Line {gid}'),'operator':operator,'stops':seq,'ancestors':aa,'samples':samples.get((typ,gid),[])})
    def natural(s):return [int(x) if x.isdigit() else x.lower() for x in re.split(r'(\d+)',s)]
    lines.sort(key=lambda L:(0 if L['vehicle_type']=='train' else 1,L['operator'],natural(L['name'])))
    return lines


import heapq
try:
    import numpy as np
except ImportError:
    np = None

DIR4 = ((1,0),(-1,0),(0,1),(0,-1))

def _find_wmap(save):
    """Return a decompressed temp file and WMAP payload offset."""
    temp, ver = decompress_to_temp(save)
    f = open(temp, 'rb')
    import mmap
    mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    off = mm.find(b'WMAP', 8192)
    if off < 0:
        mm.close(); f.close(); os.unlink(temp)
        raise ValueError('WMAP tile data was not found in this savegame')
    marker = mm[off + 4]
    if (marker & 0x0f) != 0:
        mm.close(); f.close(); os.unlink(temp)
        raise ValueError('Unsupported WMAP encoding')
    size = ((marker >> 4) << 24) | int.from_bytes(mm[off+5:off+8], 'big')
    return temp, f, mm, off + 8, size, ver

class TrackMap:
    """Exact physical train/tram connectivity graph from WMAP.

    The old mapper treated infrastructure tiles as walkable squares.  This version
    uses actual track/road edge ports, so crossings are not junctions and parallel
    infrastructure cannot be crossed merely because the tiles touch.
    """
    # OpenTTD DiagDirection values: NE, SE, SW, NW.
    DIR_DELTA={0:(-1,0),1:(0,1),2:(1,0),3:(0,-1)}
    OPP={0:2,1:3,2:0,3:1}
    # Rail TrackBits -> connected DiagDirection ports.
    TRACK_PORTS={
        0:(0,2), # TRACK_X: NE <-> SW
        1:(3,1), # TRACK_Y: NW <-> SE
        2:(3,0), # UPPER: NW <-> NE
        3:(2,1), # LOWER: SW <-> SE
        4:(3,2), # LEFT: NW <-> SW
        5:(0,1), # RIGHT: NE <-> SE
    }
    # RoadBit order is NW, SW, SE, NE.
    ROADBIT_TO_PORT={0:3,1:2,2:1,3:0}

    def __init__(self, save, dim_x, dim_y, train_station_ids, tram_station_ids, *, map_data=None):
        if np is None:
            raise RuntimeError('This version needs numpy. Install it with: py -m pip install numpy')
        self.dim_x,self.dim_y=dim_x,dim_y
        self.temp,self._fh,self._mm,off,size,self.version=map_data if map_data is not None else _find_wmap(save)
        self.n=dim_x*dim_y
        expected=self.n*12
        if size!=expected:
            self.close();raise ValueError(f'WMAP size {size} does not match {dim_x}x{dim_y} map ({expected}); unsupported save layout')
        bdt=np.dtype([('type','u1'),('height','u1'),('m2','<u2'),('m1','u1'),('m3','u1'),('m4','u1'),('m5','u1')])
        edt=np.dtype([('m6','u1'),('m7','u1'),('m8','<u2')])
        self.base=np.ndarray((self.n,),dtype=bdt,buffer=self._mm,offset=off)
        self.ext=np.ndarray((self.n,),dtype=edt,buffer=self._mm,offset=off+8*self.n)
        self.cls=self.base['type']>>4
        self.station_type=(self.ext['m6']>>3)&0x0F
        tramtype=((self.ext['m8']>>6)&0x3F)

        # Rail-bearing tiles.  Station IDs are filtered by actual rail-station type.
        self.rail=(self.cls==1) | ((self.cls==2)&((self.base['m5']&0x40)!=0))
        self.rail |= (self.cls==5)&np.isin(self.station_type,np.array([0,7],dtype=np.uint8))
        tb=(self.cls==9);transport=(self.base['m5']>>2)&0x03
        self.rail |= tb&(transport==0)

        # Tram-bearing road tiles and real road-stop/waypoint station tiles only.
        self.tram=(self.cls==2)&(tramtype!=0x3F)
        self.tram |= (self.cls==5)&np.isin(self.station_type,np.array([2,3,8],dtype=np.uint8))&(tramtype!=0x3F)
        self.tram |= tb&(transport==1)&(tramtype!=0x3F)

        self.train_station_ids=set(train_station_ids or ())
        self.tram_station_ids=set(tram_station_ids or ())
        self.station_tiles_train=self._station_tiles(self.train_station_ids,'train')
        self.station_tiles_tram=self._station_tiles(self.tram_station_ids,'tram')
        self._ports_cache={};self._internal_cache={}
        self.tb_partner_train=self._build_tunnel_partners('train')
        self.tb_partner_tram=self._build_tunnel_partners('tram')

    def close(self):
        for obj in ('base','ext','rail','tram','cls','station_type'):
            if hasattr(self,obj):
                try:delattr(self,obj)
                except Exception:pass
        try:self._mm.close()
        except Exception:pass
        try:self._fh.close()
        except Exception:pass
        try:os.unlink(self.temp)
        except Exception:pass

    def _station_tiles(self,ids,mode):
        out={}
        if not ids:return out
        if mode=='train':good=(self.cls==5)&np.isin(self.station_type,np.array([0,7],dtype=np.uint8))
        else:
            tramtype=((self.ext['m8']>>6)&0x3F)
            good=(self.cls==5)&np.isin(self.station_type,np.array([2,3,8],dtype=np.uint8))&(tramtype!=0x3F)
        for sid in ids:
            ix=np.flatnonzero(good&(self.base['m2']==sid));out[sid]=[int(x) for x in ix]
        return out

    def _build_tunnel_partners(self,mode):
        mask=self.rail if mode=='train' else self.tram
        heads=set(map(int,np.flatnonzero((self.cls==9)&mask)))
        out={}
        for q in heads:
            d=int(self.base['m5'][q])&3;x=q%self.dim_x;y=q//self.dim_x
            dx,dy=self.DIR_DELTA[d];xx=x+dx;yy=y+dy
            while 0<=xx<self.dim_x and 0<=yy<self.dim_y:
                n=yy*self.dim_x+xx
                if n in heads:
                    nd=int(self.base['m5'][n])&3
                    if nd==self.OPP[d]:out[q]=n
                    break
                xx+=dx;yy+=dy
        return out

    def _rail_trackbits(self,q):
        cls=int(self.cls[q]);m5=int(self.base['m5'][q])
        if cls==1:
            if m5&0x80:return 0 # depots are not through-route tiles
            return m5&0x3F
        if cls==2 and (m5&0x40):
            # crossing: bit0=0 road X / rail Y; bit0=1 road Y / rail X
            return 1<<(0 if (m5&1) else 1)
        if cls==5 and int(self.station_type[q]) in (0,7):
            return 1<<(1 if (m5&1) else 0)
        if cls==9 and self.rail[q]:
            return 1<<((m5&3)&1)
        return 0

    def _tram_ports(self,q):
        cls=int(self.cls[q]);m5=int(self.base['m5'][q]);ports=set()
        if cls==2 and self.tram[q]:
            if m5&0x40: # level crossing: tram follows the road axis
                bits=(0b1010 if (m5&1)==0 else 0b0101) # X = SW+NE, Y = NW+SE in RoadBits order
            else:
                bits=int(self.base['m3'][q])&0x0F
            for bit,p in self.ROADBIT_TO_PORT.items():
                if bits&(1<<bit):ports.add(p)
        elif cls==5 and self.tram[q]:
            gfx=m5
            if gfx==4:ports={0,2} # drive-through X
            elif gfx==5:ports={3,1} # drive-through Y
            elif gfx in (0,1,2,3):ports={gfx} # bay stop; not normally used by trams, but exact if present
        elif cls==9 and self.tram[q]:
            d=m5&3;ports={self.OPP[d]}
        return ports

    def ports(self,q,mode):
        key=(q,mode)
        if key in self._ports_cache:return self._ports_cache[key]
        if mode=='train':
            if int(self.cls[q])==9 and self.rail[q]:
                d=int(self.base['m5'][q])&3;s={self.OPP[d]}
            else:
                bits=self._rail_trackbits(q);s=set()
                for t,(a,b) in self.TRACK_PORTS.items():
                    if bits&(1<<t):s.update((a,b))
        else:s=self._tram_ports(q)
        self._ports_cache[key]=s;return s

    def internal_exits(self,q,d,mode):
        key=(q,d,mode)
        if key in self._internal_cache:return self._internal_cache[key]
        if int(self.cls[q])==9:
            out=[]
        elif mode=='train':
            bits=self._rail_trackbits(q);out=[]
            for t,(a,b) in self.TRACK_PORTS.items():
                if bits&(1<<t):
                    if d==a:out.append(b)
                    elif d==b:out.append(a)
        else:
            ps=self.ports(q,'tram');out=[p for p in ps if p!=d]
        self._internal_cache[key]=out;return out

    def external_neighbor(self,q,d,mode):
        x=q%self.dim_x;y=q//self.dim_x;dx,dy=self.DIR_DELTA[d];xx=x+dx;yy=y+dy
        if not(0<=xx<self.dim_x and 0<=yy<self.dim_y):return None
        n=yy*self.dim_x+xx;od=self.OPP[d]
        return (n,od) if od in self.ports(n,mode) else None

    def nearest_station_nodes(self,sid,mode):
        return (self.station_tiles_train if mode=='train' else self.station_tiles_tram).get(sid,[])

    def astar(self,starts_q,goals_q,mode,max_nodes=1200000):
        starts=[];goals=set()
        for q in starts_q:
            for d in self.ports(q,mode):starts.append((q,d))
        for q in goals_q:
            for d in self.ports(q,mode):goals.add((q,d))
        if not starts or not goals:return None
        gx=sum(q%self.dim_x for q,d in goals)/len(goals);gy=sum(q//self.dim_x for q,d in goals)/len(goals)
        heap=[];came={};gscore={}
        for s in starts:
            gscore[s]=0;q,d=s;x=q%self.dim_x;y=q//self.dim_x
            heapq.heappush(heap,(abs(x-gx)+abs(y-gy),0,s))
        seen=0;partners=self.tb_partner_train if mode=='train' else self.tb_partner_tram
        while heap:
            _,cost,state=heapq.heappop(heap)
            if cost!=gscore.get(state):continue
            if state in goals:
                path=[state];s=state
                while s in came:s=came[s];path.append(s)
                path.reverse();return path
            seen+=1
            if seen>max_nodes:return None
            q,d=state
            # traverse a real track/road piece inside this tile
            for d2 in self.internal_exits(q,d,mode):
                ns=(q,d2);nc=cost+0.15
                if nc<gscore.get(ns,10**18):
                    gscore[ns]=nc;came[ns]=state;x=q%self.dim_x;y=q//self.dim_x
                    heapq.heappush(heap,(nc+abs(x-gx)+abs(y-gy),nc,ns))
            # cross a tile boundary only where both sides have matching ports
            ns=self.external_neighbor(q,d,mode)
            if ns is not None:
                nc=cost+1
                if nc<gscore.get(ns,10**18):
                    gscore[ns]=nc;came[ns]=state;nq,_=ns;x=nq%self.dim_x;y=nq//self.dim_x
                    heapq.heappush(heap,(nc+abs(x-gx)+abs(y-gy),nc,ns))
            # tunnel/bridge wormhole: outside port -> outside port of the other ramp
            if q in partners:
                td=int(self.base['m5'][q])&3
                if d==self.OPP[td]:
                    nq=partners[q];nd=int(self.base['m5'][nq])&3;ns=(nq,self.OPP[nd])
                    x=q%self.dim_x;y=q//self.dim_x;xx=nq%self.dim_x;yy=nq//self.dim_x
                    nc=cost+max(1,abs(xx-x)+abs(yy-y))
                    if nc<gscore.get(ns,10**18):
                        gscore[ns]=nc;came[ns]=state
                        heapq.heappush(heap,(nc+abs(xx-gx)+abs(yy-gy),nc,ns))
        return None


def physical_routes(lines,stations,save,dims):
    """Deterministic route reconstruction from static infrastructure + orders only.

    Live vehicle positions/order indices are intentionally ignored.  Two saves
    with unchanged infrastructure and orders therefore choose the same path.
    """
    train_ids={s for L in lines if L['vehicle_type']=='train' for s in L['stops']}
    tram_ids={s for L in lines if L['vehicle_type']=='tram' for s in L['stops']}
    tm=TrackMap(save,dims[0],dims[1],train_ids,tram_ids)
    try:
        cache={};result=[];failures=[]
        for L in lines:
            mode=L['vehicle_type'];states=[];legs=[];physical=[];stops=[s for s in L['stops'] if s in stations]
            for a,b in zip(stops,stops[1:]):
                key=(mode,min(a,b),max(a,b))
                if key in cache:
                    base=cache[key]
                    path=base if a<=b else (list(reversed(base)) if base is not None else None)
                else:
                    aa,bb=(a,b) if a<=b else (b,a)
                    starts=sorted(tm.nearest_station_nodes(aa,mode))
                    goals=sorted(tm.nearest_station_nodes(bb,mode))
                    base=tm.astar(starts,goals,mode)
                    cache[key]=base
                    path=base if a<=b else (list(reversed(base)) if base is not None else None)
                if path is None:
                    service_name=L['name'] or f'Group {L["group_id"]}'
                    start_name=stations[a]['name'] or f'Station {a}'
                    end_name=stations[b]['name'] or f'Station {b}'
                    failures.append(f'{mode} {service_name}: {start_name} -> {end_name}')
                    continue
                # Adjacent legs may use different platform tiles. A failed leg
                # may also leave a gap. Only add edges traversed within a leg.
                leg_edges=[_edge_key(qa,qb) for (qa,_),(qb,_) in zip(path,path[1:]) if qa!=qb]
                legs.append({'a':a,'b':b,'states':list(path),'edges':leg_edges})
                physical.extend(leg_edges)
                if states:states.extend(path[1:])
                else:states.extend(path)
            tiles=[]
            for q,d in states:
                if not tiles or q!=tiles[-1]:tiles.append(q)
            result.append({'line':L,'states':states,'edges':physical,'tiles':tiles,'stops':stops,'legs':legs})
        return result,failures
    finally:tm.close()

def tile_to_map(q,dim_x):
    tx=q%dim_x;ty=q//dim_x
    return (ty-tx, tx+ty)

def _pdist(p,a,b):
    x,y=p;x1,y1=a;x2,y2=b;dx=x2-x1;dy=y2-y1
    if dx==0 and dy==0:return math.hypot(x-x1,y-y1)
    t=max(0,min(1,((x-x1)*dx+(y-y1)*dy)/(dx*dx+dy*dy)))
    q=(x1+t*dx,y1+t*dy);return math.hypot(x-q[0],y-q[1])

def _rdp(points,tol):
    if len(points)<=2:return points
    best=-1;idx=-1
    for i in range(1,len(points)-1):
        d=_pdist(points[i],points[0],points[-1])
        if d>best:best=d;idx=i
    if best<=tol:return [points[0],points[-1]]
    a=_rdp(points[:idx+1],tol);b=_rdp(points[idx:],tol)
    return a[:-1]+b

def _octi_between(a,b):
    dx=b[0]-a[0];dy=b[1]-a[1];ax=abs(dx);ay=abs(dy)
    if dx==0 or dy==0 or ax==ay:return [a,b]
    sx=1 if dx>0 else -1;sy=1 if dy>0 else -1
    # One diagonal plus one orthogonal leg. Put the longer leg first; this avoids tiny sawteeth.
    if ax>ay:
        mid=(b[0]-sx*ay,a[1])
    else:
        mid=(a[0],b[1]-sy*ax)
    return [a,mid,b] if mid!=a and mid!=b else [a,b]

def coarse_route(tile_path,dim_x,grid):
    """Turn the physical route into a *few* metro-map bends, not a tile staircase."""
    if not tile_path:return []
    pts=[]
    for q in tile_path:
        p=tile_to_map(q,dim_x)
        if not pts or p!=pts[-1]:pts.append(p)
    # Ignore small real-world wiggles. On a 4096 map this is roughly 70-100 tiles.
    tol=max(grid*3.2, 55)
    anchors=_rdp(pts,tol)
    out=[]
    for a,b in zip(anchors,anchors[1:]):
        seg=_octi_between(a,b)
        if out:out.extend(seg[1:])
        else:out.extend(seg)
    if len(anchors)==1:out=anchors
    # Delete zero-length and collinear points.
    clean=[]
    for p in out:
        if clean and p==clean[-1]:continue
        if len(clean)>=2:
            a,b=clean[-2],clean[-1];v1=(b[0]-a[0],b[1]-a[1]);v2=(p[0]-b[0],p[1]-b[1])
            if v1[0]*v2[1]==v1[1]*v2[0] and v1[0]*v2[0]+v1[1]*v2[1]>0:
                clean[-1]=p;continue
        clean.append(p)
    return clean


def _edge_key(a,b):return (a,b) if a<=b else (b,a)

def _best_octi_connector(a,b,prev_dir=None,next_dir=None):
    """Deterministic short octilinear connector that respects the heading
    immediately before A / after B when supplied.  No internal turn >90°.
    """
    if a==b:return [a]
    dx=b[0]-a[0];dy=b[1]-a[1];ax=abs(dx);ay=abs(dy);sx=1 if dx>0 else -1;sy=1 if dy>0 else -1
    cands=[]
    def add(seq):
        out=[]
        for q in seq:
            q=(int(round(q[0])),int(round(q[1])))
            if not out or q!=out[-1]:out.append(q)
        if len(out)>=2:cands.append(out)
    add([a,b])
    add([a,(b[0],a[1]),b])
    add([a,(a[0],b[1]),b])
    if ax and ay and ax!=ay:
        if ax>ay:
            add([a,(b[0]-sx*ay,a[1]),b])      # orthogonal then diagonal
            add([a,(a[0]+sx*ay,b[1]),b])      # diagonal then orthogonal
        else:
            add([a,(a[0],b[1]-sy*ax),b])
            add([a,(b[0],a[1]+sy*ax),b])
    valid=[]
    for q in cands:
        dirs=[];ok=True
        for x,y in zip(q,q[1:]):
            d=_dir_index(x,y)
            if d is None:ok=False;break
            dirs.append(d)
        if not ok:continue
        if prev_dir is not None and _turn_steps(prev_dir,dirs[0])>2:continue
        if next_dir is not None and _turn_steps(dirs[-1],next_dir)>2:continue
        if any(_turn_steps(x,y)>2 for x,y in zip(dirs,dirs[1:])):continue
        length=sum(max(abs(y[0]-x[0]),abs(y[1]-x[1])) for x,y in zip(q,q[1:]))
        bends=sum(x!=y for x,y in zip(dirs,dirs[1:]))
        valid.append(((bends,length,len(q),tuple(q)),q))
    if valid:
        valid.sort(key=lambda z:z[0]);return valid[0][1]
    # Fallback remains octilinear and deterministic; caller's global repair/
    # validator will catch any impossible heading conflict.
    return [(int(round(x)),int(round(y))) for x,y in _octi_between(a,b)]



def _exact_corridor_graph(phys):
    """Exact physical edges, explicitly separated by transport mode."""
    edge_lines=defaultdict(set)
    for li,R in enumerate(phys):
        mode=R['line']['vehicle_type']
        for e in R['edges']:
            edge_lines[(mode,e)].add(li)
    return edge_lines

def _corridor_chains_exact(edge_lines,dim_x):
    # Build train and tram graphs independently. A tram edge can never become a
    # railway corridor just because both happen to cross the same pair of tiles.
    by_mode=defaultdict(dict)
    for (mode,e),members in edge_lines.items():by_mode[mode][e]=members
    chains=[]
    for mode,edges in by_mode.items():
        inc=defaultdict(list)
        for e in edges:
            a,b=e;inc[a].append(e);inc[b].append(e)
        unseen=set(edges)
        while unseen:
            e0=min(unseen);unseen.remove(e0);label=frozenset(edges[e0]);a,b=e0;chain=[a,b]
            def grow(at,prev,right=True):
                nonlocal chain
                while True:
                    cand=[]
                    for e in sorted(inc[at]):
                        if e==_edge_key(prev,at) or e not in unseen:continue
                        if frozenset(edges[e])!=label:continue
                        cand.append(e)
                    if len(cand)!=1:break
                    e=cand[0];unseen.remove(e);x,y=e;nxt=y if x==at else x
                    if right:chain.append(nxt)
                    else:chain.insert(0,nxt)
                    prev,at=at,nxt
            grow(b,a,True);grow(a,b,False)
            chain_edges=[_edge_key(x,y) for x,y in zip(chain,chain[1:])]
            chains.append({'tiles':chain,'edges':chain_edges,'lines':label,'mode':mode})
    return chains

def _compress_point(p,cx,cy,k=300.0):
    # The reference map sacrifices distance aggressively. Preserve bearing, not
    # kilometres: the outer branches are pulled toward the dense core.
    dx=p[0]-cx;dy=p[1]-cy;r=math.hypot(dx,dy)
    if r<=k or r==0:return p
    rr=k+math.sqrt((r-k)*k*0.58)
    f=rr/r
    return (cx+dx*f,cy+dy*f)

def _simplify_exact_chain(tiles,dim_x,cx,cy):
    pts=[]
    for q in tiles:
        p=_compress_point(tile_to_map(q,dim_x),cx,cy)
        if not pts or p!=pts[-1]:pts.append(p)
    if len(pts)<=2:return pts
    xs=[p[0] for p in pts];ys=[p[1] for p in pts]
    span=math.hypot(max(xs)-min(xs),max(ys)-min(ys))
    # Stronger than the old renderer: one broad corridor should normally have
    # only a handful of bends, like a bitmap metro/rail schematic.
    tol=max(32.0,min(180.0,span*0.095))
    anchors=_rdp(pts,tol)
    out=[]
    for a,b in zip(anchors,anchors[1:]):
        seg=_octi_between(a,b)
        if out:out.extend(seg[1:])
        else:out.extend(seg)
    if not out:out=anchors
    clean=[]
    for p in out:
        p=(round(p[0]),round(p[1]))
        if clean and p==clean[-1]:continue
        if len(clean)>=2:
            a,b=clean[-2],clean[-1];v1=(b[0]-a[0],b[1]-a[1]);v2=(p[0]-b[0],p[1]-b[1])
            if v1[0]*v2[1]==v1[1]*v2[0] and v1[0]*v2[0]+v1[1]*v2[1]>0:
                clean[-1]=p;continue
        clean.append(p)
    return clean

def _project_point_t(p,a,b,margin=0.0):
    x,y=p;x1,y1=a;x2,y2=b;dx=x2-x1;dy=y2-y1
    if dx==0 and dy==0:return a,0.0,(x-x1)**2+(y-y1)**2
    t=((x-x1)*dx+(y-y1)*dy)/(dx*dx+dy*dy)
    t=max(margin,min(1.0-margin,t)) if margin<0.5 else 0.5
    q=(x1+t*dx,y1+t*dy)
    return q,t,(x-q[0])**2+(y-q[1])**2

def _dir_index(a,b):
    dx=b[0]-a[0];dy=b[1]-a[1]
    if dx==0 and dy==0:return None
    sx=0 if dx==0 else (1 if dx>0 else -1)
    sy=0 if dy==0 else (1 if dy>0 else -1)
    if dx!=0 and dy!=0 and abs(dx)!=abs(dy):return None
    dirs=((1,0),(1,1),(0,1),(-1,1),(-1,0),(-1,-1),(0,-1),(1,-1))
    try:return dirs.index((sx,sy))
    except ValueError:return None

def _turn_steps(d1,d2):
    if d1 is None or d2 is None:return 0
    x=abs(d2-d1)%8
    return min(x,8-x)

def _erase_coordinate_loops(path,protected=()):
    """Remove repeated-pixel loops without ever deleting a protected station
    anchor (or its protected straight-through tangent points).
    """
    p=list(path);protected=set(protected)
    for _guard in range(128):
        first={};removed=False
        for j,q in enumerate(p):
            if q in first and j-first[q]>1:
                i=first[q]
                interior=p[i+1:j]
                if any(x in protected for x in interior):
                    # Keep the later occurrence as the next possible loop start.
                    first[q]=j;continue
                p=p[:i+1]+p[j+1:];removed=True;break
            first[q]=j
        if not removed:break
    return p


def _repair_large_turns(path,protected=(),clearance=8):
    """Normalize a polyline to strict octilinear geometry and remove turns >90°.
    Protected points (station anchors) are never deleted; if a protected point
    somehow becomes a corner, a straight local passage is rebuilt through it.
    """
    protected=set(protected)
    p=_erase_coordinate_loops([(int(round(x)),int(round(y))) for x,y in path],protected)

    def dedup(seq):
        out=[]
        for q in seq:
            if not out or q!=out[-1]:out.append(q)
        return out

    for _guard in range(128):
        p=dedup(p);changed=False
        # Every individual segment must itself be H/V/45.  If not, replace it
        # by the deterministic one-bend octilinear connector.
        i=0
        while i<len(p)-1:
            if _dir_index(p[i],p[i+1]) is None:
                seg=_octi_between(p[i],p[i+1])
                p=p[:i]+[(int(round(x)),int(round(y))) for x,y in seg]+p[i+2:]
                changed=True;i+=max(1,len(seg)-1);continue
            i+=1
        p=dedup(p)

        bad=None
        for i in range(1,len(p)-1):
            d1=_dir_index(p[i-1],p[i]);d2=_dir_index(p[i],p[i+1])
            if d1 is not None and d2 is not None and _turn_steps(d1,d2)>2:
                bad=i;break
        if bad is None:
            if not changed:break
            continue

        i=bad;A,B,C=p[i-1],p[i],p[i+1]
        if B not in protected and A not in protected and C not in protected:
            # A >90-degree reversal is not a useful schematic bend. Remove the
            # reversal vertex and reconnect A to C with at most one 45-degree
            # internal bend. Any new external conflict is handled next pass.
            seg=[(int(round(x)),int(round(y))) for x,y in _octi_between(A,C)]
            p=p[:i-1]+seg+p[i+2:]
            changed=True;continue

        # A station anchor must remain straight-through. Choose the legal
        # octilinear heading closest to the broad A->C direction, create visible
        # straight track on both sides of B, and reconnect outside that zone.
        dirs=((1,0),(1,1),(0,1),(-1,1),(-1,0),(-1,-1),(0,-1),(1,-1))
        broad=math.atan2(C[1]-A[1],C[0]-A[0]) if C!=A else 0.0
        order=sorted(range(8),key=lambda k:(abs(math.atan2(math.sin(broad-math.atan2(dirs[k][1],dirs[k][0])),math.cos(broad-math.atan2(dirs[k][1],dirs[k][0])))),k))
        k=order[0];u=dirs[k]
        P1=(B[0]-u[0]*clearance,B[1]-u[1]*clearance)
        P2=(B[0]+u[0]*clearance,B[1]+u[1]*clearance)
        left=[(int(round(x)),int(round(y))) for x,y in _octi_between(A,P1)]
        right=[(int(round(x)),int(round(y))) for x,y in _octi_between(P2,C)]
        repl=left[:-1]+[P1,B,P2]+right[1:]
        p=p[:i-1]+repl+p[i+2:]
        changed=True
    return dedup(p)


def _point_on_polyline(pt,path,tol=0.6):
    if len(path)==1:return math.hypot(pt[0]-path[0][0],pt[1]-path[0][1])<=tol
    if len(path)<2:return False
    return min((_project_point_t(pt,a,b,0.0)[2] for a,b in zip(path,path[1:])),default=10**9)<=tol*tol

def build_schematic(lines,stations,save,dims,width,height,display_mode='both'):
    phys,failures=physical_routes(lines,stations,save,dims)
    edge_lines=_exact_corridor_graph(phys)
    if not edge_lines:raise ValueError('No exact physical transit paths could be reconstructed')

    rawedges=sorted(e for mode,e in edge_lines)
    rawnodes=set()
    for a,b in rawedges:rawnodes.add(a);rawnodes.add(b)
    rawpts=[tile_to_map(q,dims[0]) for q in sorted(rawnodes)]
    cx=sum(x for x,y in rawpts)/len(rawpts);cy=sum(y for x,y in rawpts)/len(rawpts)

    chains=_corridor_chains_exact(edge_lines,dims[0])
    # Stable chain order independent of dictionary/set insertion order.
    chains.sort(key=lambda c:(c['mode'],min(c['tiles']),max(c['tiles']),tuple(c['tiles'][:4]),tuple(sorted(c['lines']))))
    for c in chains:c['schem']=_simplify_exact_chain(c['tiles'],dims[0],cx,cy)
    chains=[c for c in chains if len(c['schem'])>=2]

    allpts=[p for c in chains for p in c['schem']]
    xmin=min(x for x,y in allpts);xmax=max(x for x,y in allpts);ymin=min(y for x,y in allpts);ymax=max(y for x,y in allpts)
    margin=24;aw=width-2*margin;ah=height-2*margin
    scale=min(aw/max(1,xmax-xmin),ah/max(1,ymax-ymin))
    ox=margin+(aw-(xmax-xmin)*scale)/2;oy=margin+(ah-(ymax-ymin)*scale)/2
    def cv(p):return(round(ox+(p[0]-xmin)*scale),round(oy+(p[1]-ymin)*scale))
    for c in chains:c['screen']=[cv(p) for p in c['schem']]

    station_lines=defaultdict(set);usage=Counter();line_stops={}
    selected_train_stops={sid for R in phys if R['line']['vehicle_type']=='train' for sid in R['stops']}
    for li,R in enumerate(phys):
        line_stops[li]=list(R['stops'])
        for sid in R['stops']:
            # In BOTH mode ordinary tram stops are intentionally invisible and
            # therefore must not distort the railway schematic. A tram stop only
            # becomes an anchor there if it is the same OpenTTD station as a
            # selected train stop (an actual interchange).
            if display_mode=='both' and R['line']['vehicle_type']=='tram' and sid not in selected_train_stops:
                continue
            station_lines[sid].add(li);usage[sid]+=1

    def nearest_on_path(p,path):
        best=None
        for si,(a,b) in enumerate(zip(path,path[1:])):
            q,t,d2=_project_point_t(p,a,b,0.0)
            cand=(d2,si,t,q)
            if best is None or cand[:3]<best[:3]:best=cand
        return best

    def nearest_dir(a,b):
        dx=b[0]-a[0];dy=b[1]-a[1]
        if dx==0 and dy==0:return (1,0)
        ang=math.atan2(dy,dx)
        dirs=[(1,0),(1,1),(0,1),(-1,1),(-1,0),(-1,-1),(0,-1),(1,-1)]
        return min(dirs,key=lambda u:(abs(math.atan2(math.sin(ang-math.atan2(u[1],u[0])),math.cos(ang-math.atan2(u[1],u[0])))),dirs.index(u)))

    def clean_poly(path,protected=()):
        protected=set(protected);out=[]
        for p in path:
            p=(round(p[0]),round(p[1]))
            if out and p==out[-1]:continue
            if len(out)>=2 and out[-1] not in protected and p not in protected:
                a,b=out[-2],out[-1];v1=(b[0]-a[0],b[1]-a[1]);v2=(p[0]-b[0],p[1]-b[1])
                if v1[0]*v2[1]==v1[1]*v2[0] and v1[0]*v2[0]+v1[1]*v2[1]>0:
                    out[-1]=p;continue
            out.append(p)
        return out

    def force_through(path,si,S,through=True,clearance=10):
        """Force S onto this corridor. For a through station, solve the station
        tangent and BOTH reconnecting bends together.  A candidate is accepted
        only if the station is straight and every resulting local turn is <=90°.
        """
        if len(path)<2:return path
        si=max(0,min(si,len(path)-2));a=path[si];b=path[si+1]
        dirs=((1,0),(1,1),(0,1),(-1,1),(-1,0),(-1,-1),(0,-1),(1,-1))

        def local_ok(full,S):
            # All segments octilinear; no local >90 turns; S straight if internal.
            for x,y in zip(full,full[1:]):
                if _dir_index(x,y) is None:return False
            for k in range(1,len(full)-1):
                d1=_dir_index(full[k-1],full[k]);d2=_dir_index(full[k],full[k+1])
                if _turn_steps(d1,d2)>2:return False
                if full[k]==S and d1!=d2:return False
            return True

        if through:
            broad=nearest_dir(a,b);broad_i=dirs.index(broad)
            best=None
            for clr in (clearance,clearance+4,clearance+8,clearance+16,clearance+24):
                for di,u in enumerate(dirs):
                    P1=(S[0]-u[0]*clr,S[1]-u[1]*clr);P2=(S[0]+u[0]*clr,S[1]+u[1]*clr)
                    left=_octi_between(a,P1);right=_octi_between(P2,b)
                    repl=left[:-1]+[P1,S,P2]+right[1:]
                    full=path[:si]+repl+path[si+2:]
                    full=clean_poly(full,protected={S})
                    # Validate a window including the splice boundaries.
                    lo=max(0,si-2);hi=min(len(full),si+len(repl)+3)
                    local=full[lo:hi]
                    if not local_ok(local,S):continue
                    # Prefer fewer bends, shorter detour, and a heading near the
                    # original broad corridor direction. Deterministic tie-break.
                    bends=0
                    for k in range(1,len(local)-1):
                        d1=_dir_index(local[k-1],local[k]);d2=_dir_index(local[k],local[k+1])
                        bends+=int(d1!=d2)
                    det=sum(max(abs(y[0]-x[0]),abs(y[1]-x[1])) for x,y in zip(repl,repl[1:]))
                    hdiff=_turn_steps(broad_i,di)
                    score=(bends,hdiff,det,clr,di,tuple(repl))
                    if best is None or score<best[0]:best=(score,full)
                if best is not None:break
            if best is not None:return best[1]
            # Deterministic fallback: keep a straight tangent through S even if
            # the broader corridor still needs later repair between stations.
            ux,uy=broad;P1=(S[0]-ux*clearance,S[1]-uy*clearance);P2=(S[0]+ux*clearance,S[1]+uy*clearance)
            repl=_octi_between(a,P1)[:-1]+[P1,S,P2]+_octi_between(P2,b)[1:]
            return clean_poly(path[:si]+repl+path[si+2:],protected={S})
        else:
            ux,uy=nearest_dir(a,b)
            da=math.hypot(S[0]-a[0],S[1]-a[1]);db=math.hypot(S[0]-b[0],S[1]-b[1])
            if da<=db:
                P=(S[0]+ux*clearance,S[1]+uy*clearance);repl=[S,P]+_octi_between(P,b)[1:]
            else:
                P=(S[0]-ux*clearance,S[1]-uy*clearance);repl=_octi_between(a,P)[:-1]+[P,S]
            return clean_poly(path[:si]+repl+path[si+2:],protected={S})

    # Map each exact physical edge to the schematic chain that owns it.
    edge_to_chain={}
    for ci,c in enumerate(chains):
        for e in c.get('edges',[]):edge_to_chain[(c['mode'],e)]=ci

    # For every line/station pair, identify the chain(s) on the physical edges
    # immediately entering/leaving that stop.  This replaces the old "nearest
    # piece of the same line" guess, which could attach a stop to the wrong arm
    # of a loop or junction.
    station_chain_map=defaultdict(set)
    for li,R in enumerate(phys):
        mode=R['line']['vehicle_type']
        for leg in R['legs']:
            edges=leg['edges']
            if not edges:continue
            for sid,edge in ((leg['a'],edges[0]),(leg['b'],edges[-1])):
                ci=edge_to_chain.get((mode,edge))
                if ci is not None and li in chains[ci]['lines']:station_chain_map[(li,sid)].add(ci)

    def chain_candidates(li,sid,want):
        cis=sorted(station_chain_map.get((li,sid),()))
        # Structural fallback only if the station-edge association is absent.
        # It remains deterministic and is reported by the post-layout validator.
        if not cis:cis=[ci for ci,c in enumerate(chains) if li in c['lines']]
        out=[]
        for ci in cis:
            best=nearest_on_path(want,chains[ci]['screen'])
            if best is not None:out.append((best[0],ci,best[1],best[2],best[3]))
        out.sort(key=lambda z:(z[0],z[1],z[2],z[3]))
        return out

    # One actual station ID = one marker.  The anchor is selected from the exact
    # physical serving chains, then every physically relevant chain is forced
    # through it.
    station_pos={};occupied=[]
    for sid in sorted(station_lines):
        if sid not in stations:continue
        lset=station_lines[sid];st=stations[sid]
        raw=_compress_point((st['tile_y']-st['tile_x'],st['tile_x']+st['tile_y']),cx,cy);want=cv(raw)
        candidates=[]
        for li in sorted(lset):candidates.extend(chain_candidates(li,sid,want))
        if not candidates:continue
        candidates.sort(key=lambda z:(z[0],z[1],z[2],z[3]))
        _,base_ci,base_si,base_t,base_q=candidates[0]
        a=chains[base_ci]['screen'][base_si];b=chains[base_ci]['screen'][base_si+1]
        di=_dir_index(a,b)
        dirs=((1,0),(1,1),(0,1),(-1,1),(-1,0),(-1,-1),(0,-1),(1,-1))
        if di is None:
            # This should be rare before the final normalizer; use a stable snapped direction.
            ux0,uy0=nearest_dir(a,b)
        else:
            ux0,uy0=dirs[di]
        steps=max(abs(b[0]-a[0]),abs(b[1]-a[1]))
        # Project to the segment, then convert to an INTEGER number of direction steps.
        _q0,t0,_d0=_project_point_t(want,a,b,0.0)
        base_step=int(round(t0*steps)) if steps else 0
        S=None
        for ring in range(0,80):
            offsets=(0,) if ring==0 else (ring*4,-ring*4)
            for off in offsets:
                stp=max(1,min(max(1,steps-1),base_step+off)) if steps>=2 else max(0,min(steps,base_step+off))
                q=(a[0]+ux0*stp,a[1]+uy0*stp)
                if all(math.hypot(q[0]-x,q[1]-y)>=6 for x,y in occupied):S=q;break
            if S is not None:break
        if S is None:
            S=(round(base_q[0]),round(base_q[1]));k=1
            while any(S==(x,y) for x,y in occupied):S=(round(base_q[0]+k*4),round(base_q[1]));k+=1
        station_pos[sid]=S;occupied.append(S)

        # Throughness is per station in the selected network.  If any selected
        # service continues through it, keep the common anchor straight.
        through=any(sid in line_stops.get(li,[]) and 0<line_stops[li].index(sid)<len(line_stops[li])-1 for li in lset)
        serving=set()
        for li in sorted(lset):serving.update(station_chain_map.get((li,sid),()))
        if not serving:
            serving={ci for li in sorted(lset) for ci,c in enumerate(chains) if li in c['lines']}
        for ci in sorted(serving):
            best=nearest_on_path(S,chains[ci]['screen'])
            if best is not None:chains[ci]['screen']=force_through(chains[ci]['screen'],best[1],S,through=through,clearance=10)

    # Iterate the hard station constraint because forcing a later crowded stop
    # can alter a corridor already anchored at an earlier stop.
    for _pass in range(3):
        for sid in sorted(station_pos):
            S=station_pos[sid];lset=station_lines[sid]
            through=any(sid in line_stops.get(li,[]) and 0<line_stops[li].index(sid)<len(line_stops[li])-1 for li in lset)
            serving=set()
            for li in sorted(lset):serving.update(station_chain_map.get((li,sid),()))
            for ci in sorted(serving):
                if not _point_on_polyline(S,chains[ci]['screen']):
                    best=nearest_on_path(S,chains[ci]['screen'])
                    if best is not None:chains[ci]['screen']=force_through(chains[ci]['screen'],best[1],S,through=through,clearance=10)

    # Rebuild every exact corridor ONCE from its physical station order instead
    # of accumulating many local insertions.  This is the schematic stage: the
    # exact track determines membership/order, while the redraw removes tiny
    # loops and backtracks and keeps stations straight-through.
    chain_station_order=defaultdict(dict)
    for (li,sid),cis in station_chain_map.items():
        if sid not in station_pos or sid not in stations:continue
        st=stations[sid];sq=st['tile_y']*dims[0]+st['tile_x']
        sx=st['tile_x'];sy=st['tile_y']
        for ci in cis:
            c=chains[ci]
            # Physical position along this exact chain; deterministic nearest
            # tile if the station platform spans more than one tile.
            best=min(range(len(c['tiles'])),key=lambda k:(abs((c['tiles'][k]%dims[0])-sx)+abs((c['tiles'][k]//dims[0])-sy),k))
            prev=chain_station_order[ci].get(sid)
            if prev is None or best<prev:chain_station_order[ci][sid]=best

    for ci,c in enumerate(chains):
        anchors=sorted(((idx,sid,station_pos[sid]) for sid,idx in chain_station_order.get(ci,{}).items()),key=lambda z:(z[0],z[1]))
        if not anchors:continue
        startp=c['screen'][0];endp=c['screen'][-1]
        # Deduplicate station anchors while preserving physical order.
        ordered=[];seen_sid=set()
        for idx,sid,S in anchors:
            if sid not in seen_sid:ordered.append((idx,sid,S));seen_sid.add(sid)
        # Exact corridor membership often changes at a station. If the station
        # lies on the first/last physical edge of this chain, that schematic
        # endpoint IS the station anchor, not a nearby free-floating point.
        only_through=False
        if len(ordered)==1:
            _idx,_sid,_S=ordered[0]
            only_through=any(_sid in line_stops.get(li,[]) and 0<line_stops[li].index(_sid)<len(line_stops[li])-1 for li in station_lines[_sid])
        if ordered and ordered[0][0]<=1 and not only_through:startp=ordered[0][2]
        if ordered and ordered[-1][0]>=max(0,len(c['tiles'])-2) and not only_through:endp=ordered[-1][2]
        keypts=[startp]+[S for _,_,S in ordered]+[endp]
        pieces=[];protected=set()
        for j,(idx,sid,S) in enumerate(ordered,1):
            prevp=keypts[j-1];nextp=keypts[j+1]
            seq_any=any(sid in line_stops.get(li,[]) and 0<line_stops[li].index(sid)<len(line_stops[li])-1 for li in station_lines[sid])
            if not seq_any:continue
            # If a corridor endpoint is only a tiny stitch before/after this
            # station, the station itself becomes that corridor endpoint.
            if j==1 and max(abs(startp[0]-S[0]),abs(startp[1]-S[1]))<16:keypts[0]=S;prevp=S
            if j==len(ordered) and max(abs(endp[0]-S[0]),abs(endp[1]-S[1]))<16:keypts[-1]=S;nextp=S
        # Build tangent waypoints. A through station always gets P1-S-P2 in one
        # heading; terminals remain ordinary endpoints/anchors.
        # entries are (point, heading entering this point if fixed,
        # heading leaving this point if fixed).
        way=[(keypts[0],None,None)]
        dirs8=((1,0),(1,1),(0,1),(-1,1),(-1,0),(-1,-1),(0,-1),(1,-1))
        for j,(idx,sid,S) in enumerate(ordered,1):
            seq_any=any(sid in line_stops.get(li,[]) and 0<line_stops[li].index(sid)<len(line_stops[li])-1 for li in station_lines[sid])
            if seq_any:
                prevp=keypts[j-1];nextp=keypts[j+1]
                # Dense schematic cores: if the adjacent station anchor is
                # very close, both stops must share the axis between them.
                # Otherwise independently chosen tangents can overlap and form
                # a tiny reversal loop between consecutive stations.
                prev_station=ordered[j-2][2] if j-2>=0 else None
                next_station=ordered[j][2] if j<len(ordered) else None
                close=[]
                if prev_station is not None:
                    close.append((max(abs(prev_station[0]-S[0]),abs(prev_station[1]-S[1])),0,prev_station))
                if next_station is not None:
                    close.append((max(abs(next_station[0]-S[0]),abs(next_station[1]-S[1])),1,next_station))
                close.sort(key=lambda z:(z[0],z[1],z[2]))
                if close and close[0][0]<=24:
                    _dist,role,N=close[0]
                    u=nearest_dir(N,S) if role==0 else nearest_dir(S,N)
                elif prevp==S and nextp!=S:u=nearest_dir(S,nextp)
                elif nextp==S and prevp!=S:u=nearest_dir(prevp,S)
                else:u=nearest_dir(prevp,nextp)
                dprev=max(abs(prevp[0]-S[0]),abs(prevp[1]-S[1])) if prevp!=S else 999
                dnext=max(abs(nextp[0]-S[0]),abs(nextp[1]-S[1])) if nextp!=S else 999
                near=min(dprev,dnext)
                clr=max(2,min(10,int(near//3) if near<999 else 10))
                P1=(S[0]-u[0]*clr,S[1]-u[1]*clr);P2=(S[0]+u[0]*clr,S[1]+u[1]*clr);ui=dirs8.index(u)
                if way[-1][0]==S:
                    if P2!=S:way.append((P2,ui,None))
                else:
                    way.extend([(P1,None,ui),(S,ui,ui),(P2,ui,None)]);protected.update((P1,S,P2))
            else:
                if way[-1][0]!=S:way.append((S,None,None))
                protected.add(S)
        if way[-1][0]!=keypts[-1]:way.append((keypts[-1],None,None))
        rebuilt=[]
        for Aent,Bent in zip(way,way[1:]):
            A,aprev,anext=Aent;B,bprev,bnext=Bent
            if A==B:continue
            # A's fixed incoming heading constrains how we may leave A; B's
            # fixed outgoing heading constrains how we may arrive at B.
            seg=_best_octi_connector(A,B,prev_dir=aprev,next_dir=bnext)
            if rebuilt:rebuilt.extend(seg[1:])
            else:rebuilt.extend(seg)
        if rebuilt:
            rebuilt=clean_poly(rebuilt,protected=protected)
            rebuilt=_erase_coordinate_loops(rebuilt,protected)
            c['screen']=rebuilt

    # Protect all station anchors belonging to each chain while removing >90°
    # direction reversals.  Bends may be 45° or 90°, but never 135°/180°.
    chain_protected=defaultdict(set)
    for (li,sid),cis in station_chain_map.items():
        if sid in station_pos:
            for ci in cis:chain_protected[ci].add(station_pos[sid])
    for ci,c in enumerate(chains):
        c['screen']=_repair_large_turns(c['screen'],chain_protected.get(ci,set()),clearance=8)

    # Final generic invariants. Repair station misses one last time after turn
    # cleanup; then verify every through station has the same local heading.
    for sid in sorted(station_pos):
        S=station_pos[sid];lset=station_lines[sid]
        through=any(sid in line_stops.get(li,[]) and 0<line_stops[li].index(sid)<len(line_stops[li])-1 for li in lset)
        serving=set()
        for li in sorted(lset):serving.update(station_chain_map.get((li,sid),()))
        for ci in sorted(serving):
            if not _point_on_polyline(S,chains[ci]['screen']):
                best=nearest_on_path(S,chains[ci]['screen'])
                if best is not None:chains[ci]['screen']=force_through(chains[ci]['screen'],best[1],S,through=through,clearance=10)

    # Last turn repair, now with all station anchors protected.
    for ci,c in enumerate(chains):
        c['screen']=_repair_large_turns(c['screen'],chain_protected.get(ci,set()),clearance=8)

    # Collect validation diagnostics without changing output nondeterministically.
    geom_errors=[]
    for li,R in enumerate(phys):
        for sid in R['stops']:
            if sid not in station_pos:continue
            cis=sorted(station_chain_map.get((li,sid),()))
            if cis and not any(_point_on_polyline(station_pos[sid],chains[ci]['screen']) for ci in cis):
                geom_errors.append(f'{R["line"]["name"]}: misses station {stations[sid]["name"]}')
    for ci,c in enumerate(chains):
        p=c['screen']
        for i in range(1,len(p)-1):
            d1=_dir_index(p[i-1],p[i]);d2=_dir_index(p[i],p[i+1])
            if d1 is None or d2 is None:
                geom_errors.append(f'corridor {ci}: non-octilinear segment')
            elif _turn_steps(d1,d2)>2:
                geom_errors.append(f'corridor {ci}: turn exceeds 90 degrees at {p[i]}')

    # A through station is not allowed to be a bend of ANY size.  If the anchor
    # is a vertex, its incoming and outgoing headings must be identical. If it
    # lies inside one segment it is straight by definition.
    for (li,sid),cis in sorted(station_chain_map.items()):
        seq=line_stops.get(li,[])
        if sid not in station_pos or sid not in seq:continue
        j=seq.index(sid)
        if not (0<j<len(seq)-1):continue
        S=station_pos[sid]
        for ci in sorted(cis):
            p=chains[ci]['screen']
            idx=[k for k,q in enumerate(p) if q==S]
            for k in idx:
                if 0<k<len(p)-1:
                    d1=_dir_index(p[k-1],p[k]);d2=_dir_index(p[k],p[k+1])
                    if d1 is None or d2 is None or d1!=d2:
                        geom_errors.append(f'{phys[li]["line"]["name"]}: bend occurs at through station {stations[sid]["name"]}')
    failures.extend('GEOMETRY: '+x for x in geom_errors)
    return station_pos,chains,usage,failures,phys

def safe_font(size=10,bold=False):
    candidates=[]
    if bold:candidates += ['C:/Windows/Fonts/arialbd.ttf','C:/Windows/Fonts/msyhbd.ttc']
    candidates += ['C:/Windows/Fonts/arial.ttf','C:/Windows/Fonts/msyh.ttc','C:/Windows/Fonts/simsun.ttc','/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf','/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc']
    for fp in candidates:
        try:return ImageFont.truetype(fp,size)
        except Exception:pass
    return ImageFont.load_default()

def _offset_polyline(path,off):
    if abs(off)<1e-6:return path
    out=[];n=len(path)
    for i,p in enumerate(path):
        vecs=[]
        if i>0:
            dx=p[0]-path[i-1][0];dy=p[1]-path[i-1][1];L=math.hypot(dx,dy)
            if L:vecs.append((-dy/L,dx/L))
        if i+1<n:
            dx=path[i+1][0]-p[0];dy=path[i+1][1]-p[1];L=math.hypot(dx,dy)
            if L:vecs.append((-dy/L,dx/L))
        if vecs:
            nx=sum(v[0] for v in vecs);ny=sum(v[1] for v in vecs);L=math.hypot(nx,ny)
            if L:nx/=L;ny/=L
            else:nx,ny=vecs[0]
        else:nx,ny=0,0
        out.append((round(p[0]+nx*off),round(p[1]+ny*off)))
    return out

TRAIN_STYLE_NAMES=('Suburban','Metro','HSR / Railway')

def _style_system_key(L):
    return L.get('style_root') or L.get('operator') or L.get('name')

def _system_colour_map(lines):
    # Suburban networks are reference-red; HSR/railway is blue. Metro and tram
    # use line colours. Multiple independent suburban systems receive nearby
    # strong colours only when necessary.
    subkeys=[];railkeys=[]
    for L in lines:
        k=_style_system_key(L);st=L.get('render_style','Suburban')
        if L['vehicle_type']=='train' and st=='Suburban' and k not in subkeys:subkeys.append(k)
        if L['vehicle_type']=='train' and st=='HSR / Railway' and k not in railkeys:railkeys.append(k)
    sub_palette=['#e60000','#c40000','#ff3300','#9e0000']
    rail_palette=['#1f78b4','#0066aa','#555555','#005a8d']
    out={}
    for i,k in enumerate(subkeys):out[('sub',k)]=sub_palette[i%len(sub_palette)]
    for i,k in enumerate(railkeys):out[('rail',k)]=rail_palette[i%len(rail_palette)]
    return out

def _line_color(i,L,syscols):
    if L['vehicle_type']=='tram':return PALETTE[i%len(PALETTE)]
    st=L.get('render_style','Suburban');k=_style_system_key(L)
    if st=='Suburban':return syscols[('sub',k)]
    if st=='HSR / Railway':return syscols[('rail',k)]
    return PALETTE[i%len(PALETTE)]

def _draw_text_bitmap(draw,xy,text,font,fg):
    # Integer coordinates, no supersampling: intentionally tiny/raster-like.
    draw.text((int(xy[0]),int(xy[1])),text,font=font,fill=fg)

def _label_positions(draw,x,y,text,font,width,height,occupied):
    bb=draw.textbbox((0,0),text,font=font);tw=bb[2]-bb[0];th=bb[3]-bb[1]
    candidates=((5,-th-1),(5,2),(-tw-5,-th-1),(-tw-5,2),(2,-th-3))
    for dx,dy in candidates:
        box=(x+dx-1,y+dy-1,x+dx+tw+1,y+dy+th+1)
        if box[0]<1 or box[1]<1 or box[2]>=width or box[3]>=height:continue
        if any(not(box[2]<o[0] or box[0]>o[2] or box[3]<o[1] or box[1]>o[3]) for o in occupied):continue
        occupied.append(box);return (x+dx,y+dy)
    return None

def render(lines,stations,save,dims,outbase,mode='both',width=1400,height=900,background='white'):
    lines=[L for L in lines if sum(s in stations for s in L['stops'])>=2]
    pos,chains,usage,failures,phys=build_schematic(lines,stations,save,dims,width,height,display_mode=mode)
    bg='black' if background=='black' else 'white';fg='white' if bg=='black' else 'black'
    im=Image.new('RGB',(width,height),bg);d=ImageDraw.Draw(im)
    font=safe_font(10)
    label_ascent=font.getmetrics()[0] if hasattr(font,'getmetrics') else 10
    svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',f'<rect width="100%" height="100%" fill="{bg}"/>']
    syscols=_system_colour_map(lines)
    line_colors={i:_line_color(i,L,syscols) for i,L in enumerate(lines)}

    # Railway corridors are the visual backbone.  Suburban and HSR/railway
    # services collapse to ONE infrastructure stroke per system; Metro retains
    # route identity.  In BOTH mode tram is only a fine overlay.
    for c in chains:
        members=sorted(c['lines']);path=c['screen']
        if len(path)<2:continue
        if c['mode']=='train':
            # one stroke per (style, system), metro per line
            buckets=defaultdict(list)
            for li in members:
                L=lines[li];st=L.get('render_style','Suburban')
                key=('metro',li) if st=='Metro' else (st,_style_system_key(L))
                buckets[key].append(li)
            keys=list(buckets)
            for bi,key in enumerate(keys):
                lis=buckets[key];L=lines[lis[0]];st=L.get('render_style','Suburban');col=line_colors[lis[0]]
                # Train systems use the corridor centreline so station markers sit on the route.
                pp=path
                if st=='Suburban':
                    w=5;d.line(pp,fill=col,width=w)
                elif st=='Metro':
                    w=3;d.line(pp,fill=col,width=w)
                else:
                    # Regional/HSR: strong blue/grey outer stroke with a one-pixel
                    # background centre, visually distinct from suburban red.
                    w=5;d.line(pp,fill=col,width=w);d.line(pp,fill=bg,width=1)
                pstr=' '.join(f'{x},{y}' for x,y in pp)
                svg.append(f'<polyline points="{pstr}" fill="none" stroke="{col}" stroke-width="{w}"/>')
                if st not in ('Suburban','Metro'):
                    svg.append(f'<polyline points="{pstr}" fill="none" stroke="{bg}" stroke-width="1"/>')
        else:
            # Tram lines retain route colour.  In BOTH they are thin and stopless;
            # in TRAM mode they are the subject and get a proper 2px stroke.
            spacing=2 if mode=='tram' else 1
            for j,li in enumerate(members):
                off=(j-(len(members)-1)/2)*spacing
                pp=_offset_polyline(path,off);col=line_colors[li];w=2 if mode=='tram' else 1
                d.line(pp,fill=col,width=w)
                pstr=' '.join(f'{x},{y}' for x,y in pp)
                svg.append(f'<polyline points="{pstr}" fill="none" stroke="{col}" stroke-width="{w}"/>')

    train_stop_ids={s for L in lines if L['vehicle_type']=='train' for s in L['stops']}
    tram_stop_ids={s for L in lines if L['vehicle_type']=='tram' for s in L['stops']}
    interchanges=train_stop_ids & tram_stop_ids
    occupied=[]

    def draw_square(x,y,radius,fill,outline=None):
        d.rectangle((x-radius,y-radius,x+radius,y+radius),fill=fill,outline=outline)
        # SVG strokes are centered on the shape boundary. Inset the outline
        # by half a pixel to match Pillow's inclusive pixel bounds.
        edge=radius if outline else radius+0.5
        stroke=f' stroke="{outline}"' if outline else ''
        svg.append(f'<rect x="{x-edge}" y="{y-edge}" width="{2*edge}" height="{2*edge}" fill="{fill}"{stroke}/>')

    # Station grammar is mode-dependent.
    for sid,(x,y) in sorted(pos.items(),key=lambda z:(z[1][1],z[1][0])):
        is_train=sid in train_stop_ids;is_tram=sid in tram_stop_ids
        show=False;label=False;kind='normal'
        if mode=='tram':
            show=is_tram;label=is_tram
            if sid in interchanges:kind='interchange'
        elif mode=='train':
            show=is_train;label=is_train
        else: # both
            show=is_train or sid in interchanges
            label=is_train
            if sid in interchanges:kind='interchange'
        if not show:continue

        # Find a train style serving this stop for marker grammar.
        tstyles=[]
        for li,L in enumerate(lines):
            if L['vehicle_type']=='train' and sid in L['stops']:tstyles.append(L.get('render_style','Suburban'))
        style=tstyles[0] if tstyles else None
        if kind=='interchange':
            draw_square(x,y,3,bg,fg)
            draw_square(x,y,1,fg)
        elif mode=='tram' or (is_tram and not is_train):
            draw_square(x,y,1,fg)
        elif style=='Metro':
            d.ellipse((x-3,y-3,x+3,y+3),fill=bg,outline=fg,width=1)
            svg.append(f'<circle cx="{x}" cy="{y}" r="3" fill="{bg}" stroke="{fg}"/>')
        elif style=='HSR / Railway':
            draw_square(x,y,3,bg,fg)
        else: # suburban reference-map station: tiny square/tick
            draw_square(x,y,2,bg,fg)

        if label:
            text=stations[sid]['name']
            lp=_label_positions(d,x,y,text,font,width,height,occupied)
            if lp and text:
                _draw_text_bitmap(d,lp,text,font,fg)
                label_x,label_y=lp
                svg.append(f'<text x="{label_x}" y="{label_y+label_ascent}" fill="{fg}" '
                           f'font-family="Arial, Liberation Sans, sans-serif" font-size="10">{html.escape(text)}</text>')

    # Endpoint service-name dumps intentionally omitted.
    png=Path(str(outbase)+'.png');svgp=Path(str(outbase)+'.svg');im.save(png)
    svg.append('</svg>');svgp.write_text('\n'.join(svg),encoding='utf-8')
    return png,svgp,len(lines),len(pos),failures

def unique_outbase(base):
    def outputs(b):return Path(str(b)+'.png'),Path(str(b)+'.svg')
    p,s=outputs(base)
    if not p.exists() and not s.exists():return base
    n=2
    while True:
        b=base.with_name(base.name+f'_{n}');p,s=outputs(b)
        if not p.exists() and not s.exists():return b
        n+=1

def choose_lines_dialog(root,lines):
    import tkinter as tk
    from tkinter import ttk
    win=tk.Toplevel(root);win.title('Select systems / lines and train rendering');win.geometry('840x760');win.grab_set()
    ttk.Label(win,text='Select any group or individual line. Train rendering type can be assigned at ANY train group level and is inherited downward.').pack(anchor='w',padx=10,pady=(10,5))
    frame=ttk.Frame(win);frame.pack(fill='both',expand=True,padx=10,pady=5)
    tree=ttk.Treeview(frame,columns=('class',),show='tree headings',selectmode='browse')
    tree.heading('#0',text='OpenTTD group hierarchy');tree.heading('class',text='Train rendering')
    tree.column('#0',width=520,stretch=True);tree.column('class',width=180,stretch=False)
    ys=ttk.Scrollbar(frame,orient='vertical',command=tree.yview);tree.configure(yscrollcommand=ys.set)
    tree.pack(side='left',fill='both',expand=True);ys.pack(side='right',fill='y')

    state={};children=defaultdict(list);node_name={};node_type={};node_path={};leaf_line={};key_node={};explicit_style={}
    def prefix(v):return '[x] ' if v is True else '[ ] ' if v is False else '[-] '
    def add(parent,key,name,typ,path,line=None):
        if key in key_node:return key_node[key]
        iid=tree.insert(parent,'end',open=True,text='[x] '+name,values=('',));key_node[key]=iid
        state[iid]=True;node_name[iid]=name;node_type[iid]=typ;node_path[iid]=path
        if parent:children[parent].append(iid)
        if line is not None:leaf_line[iid]=line
        return iid
    roots={}
    for L in lines:
        typ=L['vehicle_type']
        if typ not in roots:roots[typ]=add('',('type',typ),typ.title(),typ,(typ,))
        parent=roots[typ];parts=list(reversed([x for x in L.get('ancestors',[]) if x]))
        if parts and parts[-1]==L['name']:parts=parts[:-1]
        accum=[typ]
        for name in parts:
            accum.append(name);parent=add(parent,('group',tuple(accum)),name,typ,tuple(accum))
            # sensible defaults, editable by user
            if typ=='train' and parent not in explicit_style:
                low=name.lower()
                if any(k in low for k in ('d-class','g-class','hsr','high speed','intercity')):explicit_style[parent]='HSR / Railway'
        leaf=add(parent,('line',typ,L['group_id'],L['name']),L['name'],typ,tuple(accum+[L['name']]),L)
    # All train roots default to Suburban unless a descendant override says otherwise.
    if 'train' in roots:explicit_style[roots['train']]='Suburban'

    def descendants(iid):
        out=[];stack=[iid]
        while stack:
            n=stack.pop();out.append(n);stack.extend(children.get(n,[]))
        return out
    def inherited_style(iid):
        n=iid
        while n:
            if n in explicit_style:return explicit_style[n]
            n=tree.parent(n)
        return ''
    def refresh(iid=None):
        nodes=descendants(iid) if iid else [n for r in tree.get_children('') for n in descendants(r)]
        for n in nodes:
            cls=inherited_style(n) if node_type[n]=='train' else ''
            if n in explicit_style:cls='* '+cls
            tree.item(n,text=prefix(state[n])+node_name[n],values=(cls,))
    refresh()

    def update_parents(iid):
        p=tree.parent(iid)
        while p:
            vals=[state[c] for c in children.get(p,[])]
            state[p]=True if vals and all(v is True for v in vals) else False if vals and all(v is False for v in vals) else None
            p=tree.parent(p)
    def set_branch(iid,val):
        for n in descendants(iid):state[n]=val
        update_parents(iid);refresh()
    def toggle_selected(event=None):
        sel=tree.selection()
        if not sel:return
        iid=sel[0];set_branch(iid,False if state.get(iid) is True else True)
    tree.bind('<Double-1>',toggle_selected);tree.bind('<space>',toggle_selected)

    controls=ttk.Frame(win);controls.pack(fill='x',padx=10,pady=(2,4))
    ttk.Button(controls,text='Toggle selected',command=toggle_selected).pack(side='left')
    ttk.Button(controls,text='All',command=lambda:[set_branch(r,True) for r in tree.get_children('')]).pack(side='left',padx=(6,0))
    ttk.Button(controls,text='None',command=lambda:[set_branch(r,False) for r in tree.get_children('')]).pack(side='left',padx=6)
    ttk.Label(controls,text='Train rendering:').pack(side='left',padx=(24,4))
    style_var=tk.StringVar(value='Suburban');combo=ttk.Combobox(controls,textvariable=style_var,values=TRAIN_STYLE_NAMES,state='readonly',width=16);combo.pack(side='left')
    def apply_style():
        sel=tree.selection()
        if not sel:return
        iid=sel[0]
        if node_type.get(iid)!='train':return
        explicit_style[iid]=style_var.get();refresh(iid)
    ttk.Button(controls,text='Apply to selected train group',command=apply_style).pack(side='left',padx=5)
    def on_select(event=None):
        sel=tree.selection()
        if sel and node_type.get(sel[0])=='train':style_var.set(inherited_style(sel[0]) or 'Suburban')
    tree.bind('<<TreeviewSelect>>',on_select)

    result={'ok':False,'selected':None,'styles':None}
    buttons=ttk.Frame(win);buttons.pack(fill='x',padx=10,pady=10)

    def collect_result_while_tree_exists():
        selected=set();styles={}
        for iid,L in leaf_line.items():
            key=(L['vehicle_type'],L['group_id'],L['name'])
            if state.get(iid) is True:selected.add(key)
            if L['vehicle_type']=='train':
                styles[key]=inherited_style(iid) or 'Suburban'
                # Resolve the style root while the Treeview still exists.
                n=iid
                while n and n not in explicit_style:n=tree.parent(n)
                styles[(key,'root')]=node_path.get(n,L.get('operator')) if n else L.get('operator')
        return selected,styles

    def ok():
        selected,styles=collect_result_while_tree_exists()
        result['ok']=True;result['selected']=selected;result['styles']=styles
        win.destroy()
    ttk.Button(buttons,text='Generate',command=ok).pack(side='right')
    ttk.Button(buttons,text='Cancel',command=win.destroy).pack(side='right',padx=5)
    root.wait_window(win)
    if not result['ok']:return None,None
    return result['selected'],result['styles']

def run(save,mode='both',width=1400,height=900,output=None,selected_keys=None,styles=None,background='white'):
    save=Path(save);parsed,ver=parse_selected(save);stations,dims=station_info(parsed);lines=vehicle_routes(parsed,mode)
    if selected_keys is not None:lines=[L for L in lines if (L['vehicle_type'],L['group_id'],L['name']) in selected_keys]
    if styles:
        for L in lines:
            key=(L['vehicle_type'],L['group_id'],L['name'])
            if L['vehicle_type']=='train':
                L['render_style']=styles.get(key,'Suburban');L['style_root']=styles.get((key,'root'),L.get('operator'))
    base=Path(__file__).resolve().parent/(save.stem+'_'+mode) if output is None else output
    out=unique_outbase(base) if output is None else base
    png,svg,nl,ns,fail=render(lines,stations,save,dims,out,mode,width,height,background)
    return png,svg,nl,ns,ver,dims,fail

def main():
    if len(os.sys.argv)==1:
        import tkinter as tk
        from tkinter import filedialog,messagebox,simpledialog
        root=tk.Tk();root.withdraw()
        fn=filedialog.askopenfilename(title='Choose an OpenTTD savegame',filetypes=[('OpenTTD savegames','*.sav'),('All files','*.*')])
        if not fn:return
        mode=(simpledialog.askstring('Map contents','Type both, train, or tram:',initialvalue='both',parent=root) or 'both').strip().lower()
        if mode not in ('both','train','tram'):mode='both'
        bg=(simpledialog.askstring('Background','Type white or black:',initialvalue='white',parent=root) or 'white').strip().lower()
        if bg not in ('white','black'):bg='white'
        try:
            save=Path(fn);parsed,ver=parse_selected(save);stations,dims=station_info(parsed);lines=vehicle_routes(parsed,mode)
            selected,styles=choose_lines_dialog(root,lines)
            if selected is None:return
            chosen=[L for L in lines if (L['vehicle_type'],L['group_id'],L['name']) in selected]
            if not chosen:messagebox.showerror('OpenTTD Transit Mapper','No lines selected.');return
            for L in chosen:
                key=(L['vehicle_type'],L['group_id'],L['name'])
                if L['vehicle_type']=='train':
                    L['render_style']=styles.get(key,'Suburban');L['style_root']=styles.get((key,'root'),L.get('operator'))
            base=unique_outbase(Path(__file__).resolve().parent/(save.stem+'_'+mode))
            png,svg,nl,ns,fail=render(chosen,stations,save,dims,base,mode=mode,background=bg)
            msg=f'Created {png.name} and {svg.name}\n{nl} lines / {ns} mapped stations'
            if fail:
                msg+=f'\n\n{len(fail)} route or geometry warnings. See track_failures.txt.'
                (Path(__file__).resolve().parent/'track_failures.txt').write_text('\n'.join(fail),encoding='utf-8')
            messagebox.showinfo('Done',msg)
        except Exception as e:messagebox.showerror('OpenTTD Transit Mapper',str(e));raise
        return
    ap=argparse.ArgumentParser();ap.add_argument('save',type=Path);ap.add_argument('--mode',choices=['both','train','tram'],default='both');ap.add_argument('-o','--output',type=Path);ap.add_argument('--width',type=int,default=1400);ap.add_argument('--height',type=int,default=900);ap.add_argument('--background',choices=['white','black'],default='white');a=ap.parse_args()
    png,svg,nl,ns,ver,dims,fail=run(a.save,a.mode,a.width,a.height,a.output,background=a.background)
    geom_count=sum(warning.startswith('GEOMETRY: ') for warning in fail)
    print(f'{nl} candidate services / {ns} station markers')
    print(f'Failed route legs = {len(fail)-geom_count} / geometry warnings = {geom_count}')
    for warning in fail:
        print(warning,file=os.sys.stderr)
    print(png)
    print(svg)
if __name__=='__main__':main()
