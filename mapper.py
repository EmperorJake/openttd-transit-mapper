"""Bounded JGRPP reader and grouped service discovery for save-only imports.

Adapted from OpenTTD Transit Mapper v1.4. The shared metro CLI now handles
all route geometry and rendering.
"""
from __future__ import annotations
import lzma, os, re, tempfile
from pathlib import Path


class Reader:
    def __init__(self,f): self.f=f
    def tell(self): return self.f.tell()
    def read(self,n):
        if n > 64<<20: raise ValueError('Oversized savegame record')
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
                count=r.gamma()
                if count > 1000000: raise ValueError('Oversized array')
                d[key]=[one(t,fname) for _ in range(count)]
            else:d[key]=one(t,fname)
        return d
    return using('root')

def decompress_to_temp(save):
    src=open(save,'rb'); tag=src.read(4); ver=int.from_bytes(src.read(2),'big'); src.read(2)
    if tag not in (b'OTTX',b'OTTZ',b'OTTN'):
        src.close(); raise ValueError(f'Unsupported save compression {tag!r}')
    tmp=tempfile.NamedTemporaryFile(prefix='ottd-map-',suffix='.bin',delete=False)
    try:
        if tag==b'OTTN':
            while chunk:=src.read(1<<20):tmp.write(chunk)
        elif tag==b'OTTX':
            d=lzma.LZMADecompressor(memlimit=256<<20)
            while not d.eof:
                chunk = src.read(1<<20) if d.needs_input else b''
                if not chunk and d.needs_input: raise ValueError('Incomplete savegame')
                tmp.write(d.decompress(chunk, max_length=1<<20))
                if tmp.tell() > 1<<30: raise ValueError('Decompressed save exceeds 1 GiB')
        else:
            import zlib; d=zlib.decompressobj()
            while chunk:=src.read(1<<16):
                tmp.write(d.decompress(chunk))
                if tmp.tell() > 1<<30: raise ValueError('Decompressed save exceeds 1 GiB')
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
        out[idx]={'x':ty-tx,'y':tx+ty,'tile_x':tx,'tile_y':ty,'name':label or f'Station {idx}', 'via':bool(rec.get('waypoint')),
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

def vehicle_routes(parsed,mode='both'):
    groups,ancestors=group_info(parsed); order_lists=parsed['ORDL']['records']; candidates={}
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
        calls=set()
        for o in order_lists[oid].get('order_vector',[]):
            # The low nibble is the order type. Ignore depots, labels and conditionals.
            if (o.get('type', 0) & 15) not in (1, 6):continue
            d=o.get('dest')
            if d is None:continue
            seq.append(d)
            # A non-stop destination still constrains the track path.
            if (o['type'] & 15) == 1 and not o['type'] & 128:
                calls.add(d)
        seq=[x for i,x in enumerate(seq) if i==0 or x!=seq[i-1]]
        # Collapse explicit there-and-back pattern.
        for turn in range(1,len(seq)):
            if seq[turn+1:]==list(reversed(seq[1:turn])):
                seq=seq[:turn+1];break
        # Structural top-level group label. Do not infer hierarchy from company-name text.
        operator=aa[-1] if aa else ''
        lines.append({'vehicle_type':'train' if typ==0 else 'tram','group_id':gid,'name':groups[gid].get('name',f'Line {gid}'),'operator':operator,'stops':seq,'calls':sorted(calls),'ancestors':aa})
    def natural(s):return [int(x) if x.isdigit() else x.lower() for x in re.split(r'(\d+)',s)]
    lines.sort(key=lambda L:(0 if L['vehicle_type']=='train' else 1,L['operator'],natural(L['name'])))
    return lines
