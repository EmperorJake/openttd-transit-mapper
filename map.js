const palette = ['#2864ed','#ed4549','#12a66b','#fa9417','#8951da','#06acbf','#e64990','#39465e'];
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const lineCode = i => i < 26 ? String.fromCharCode(65+i) : String(i+1);
const same = (a,b) => a[0] === b[0] && a[1] === b[1];
const dist = (a,b) => Math.hypot(a[0]-b[0], a[1]-b[1]);

function bounds(points) {
  let x=Infinity, y=Infinity, right=-Infinity, bottom=-Infinity;
  for (const [a,b] of points) {
    x=Math.min(x,a); y=Math.min(y,b);
    right=Math.max(right,a); bottom=Math.max(bottom,b);
  }
  return {x,y,w:right-x,h:bottom-y};
}

// Keep connected stops on common axes where possible. Search a small
// neighbourhood on the grid, fixing busy junctions before their branches.
function snapStations(data) {
  const links=new Map(data.stations.map(s=>[s.id,new Set()]));
  for (const l of data.lines) {
    const stops=l.stops.filter(id=>!l.viaKinds[id]);
    for (let j=1;j<stops.length;j++) {
      links.get(stops[j-1]).add(stops[j]);
      links.get(stops[j]).add(stops[j-1]);
    }
  }
  const grid=15, occupied=new Set();
  const ordered=data.stations.slice().sort((a,b)=>links.get(b.id).size-links.get(a.id).size);
  for (const s of ordered) {
    const near=[...links.get(s.id)].map(id=>data.byId.get(id));
    const [x,y]=s.geo.map(n=>Math.round(n/grid));
    let best=Infinity;
    for (let i=-2;i<=2;i++) for (let j=-2;j<=2;j++) {
      const p=[(x+i)*grid,(y+j)*grid];
      if (occupied.has(String(p))) continue;
      let score=(dist(p,s.geo)/grid)**2;
      for (const next of near) {
        const q=next.diagram || next.geo;
        const dx=Math.abs(q[0]-p[0]),dy=Math.abs(q[1]-p[1]);
        const offset=Math.min(dx,dy,Math.abs(dx-dy));
        if (next.diagram && offset) score+=3;
        else score+=Math.min(1,offset/grid);
        if (dist(p,q)<grid*1.5) score+=3;
      }
      if (score<best) {best=score;s.diagram=p;}
    }
    if (!s.diagram) s.diagram=[x*grid,y*grid];
    occupied.add(String(s.diagram));
  }
  // Straighten runs between fixed endpoints and transfers.
  for (const l of data.lines) {
    const calls=l.entries.filter(s=>!l.viaKinds[s.id]);
    if (l.stops[0]===l.stops.at(-1)) continue;
    let start=0;
    for (let i=1;i<calls.length;i++) {
      if (i!==calls.length-1 && calls[i].lines.length===1) continue;
      const a=calls[start].diagram, b=calls[i].diagram;
      const dx=b[0]-a[0],dy=b[1]-a[1],length=Math.max(Math.abs(dx),Math.abs(dy));
      if (length>=2*grid*(i-start)) {
        const at=(d,t)=>Math.sign(d)*Math.min(Math.abs(d),t);
        for (let j=start+1;j<i;j++) {
          const t=grid*Math.round(length*(j-start)/(i-start)/grid);
          const p=[a[0]+at(dx,t),a[1]+at(dy,t)];
          if (!occupied.has(String(p))) {
            occupied.delete(String(calls[j].diagram));
            calls[j].diagram=p;
            occupied.add(String(p));
          }
        }
      }
      start=i;
    }
  }
}

function pointHidden(l,s) {
  return l.viaKinds[s.id] ? !l.shownVia.includes(s.id) : l.hiddenStations.includes(s.id);
}

function visibleStops(l) {
  return l.entries.filter(s=>!pointHidden(l,s));
}

function activeLines(data) {
  return data.lines.filter(l=>!l.hidden && visibleStops(l).length>=2);
}

function initialise(data) {
  const {lines,stations} = data;
  data.byId = new Map(stations.map((s,i) => [s.id, Object.assign(s,{i, lines:[], original:s.name,
    nameMode:'Auto',styleOverride:null})]));
  lines.forEach((l,i) => {
    l.entries = [...new Set(l.stops)].map(id=>data.byId.get(id));
    l.viaKinds ??= {};
    l.shownVia = [];
    l.hiddenStations = [];
    const ids = new Set(l.calls || l.stops);
    for (const s of l.entries) {
      if (ids.has(s.id)) s.lines.push(i);
      else l.viaKinds[s.id] ??= 'Via';
    }
    const initial = {name:l.name, colour:l.colour || palette[i%palette.length],
      width:l.width || (l.mode==='tram'?4:8), style:l.style || 'Solid', routing:'Diagrammatic', stationStyle:'Auto'};
    Object.assign(l,initial,{i,initial,hidden:false});
  });
  if (data.project) return data;
  if (!data.sample) {
    // Preserve the projected aspect ratio. Allow extra map space for dense networks.
    const geo = stations.map(s=>[s.x,s.y]);
    const box = bounds(geo);
    const density = Math.max(1,Math.sqrt(stations.length/40));
    // Register the physical projection with the schematic using a uniform
    // scale. Geographic lines retain tile distances in a mixed map.
    const native = stations[0].diagram && bounds(stations.map(s=>s.diagram));
    const frame = native || {x:0,y:0,w:810*density,h:520*density};
    const scale = Math.min(frame.w/(box.w||1)||Infinity,frame.h/(box.h||1)||Infinity);
    const project = ([x,y])=>[
      frame.x+frame.w/2+(x-box.x-box.w/2)*(Number.isFinite(scale)?scale:1),
      frame.y+frame.h/2+(y-box.y-box.h/2)*(Number.isFinite(scale)?scale:1)
    ];
    for (const s of stations) s.geo=project([s.x,s.y]);
    for (const l of lines) l.track=l.track?.map(leg=>leg.map(project));
    if (!native) snapStations(data);
    // Avoid coincident markers when snapping nearby stops to the diagram grid.
    const occupied = new Set();
    for (const s of stations) {
      const [x,y]=s.diagram;
      let step=0;
      while (!s.lines.some(i=>lines[i].corridors) && occupied.has(String(s.diagram))) {
        step++;
        s.diagram=[x + 15*Math.ceil(step/2)*(step%2?1:-1), y];
      }
      occupied.add(String(s.diagram));
    }
  } else for (const s of stations) s.geo=[s.x,s.y];
  return data;
}

// Round corners without rounding station coordinates off their routes.
function pathD(points, radius=0, anchors=new Set(), project=p=>p) {
  const fmt = p => project(p).map(v=>Math.round(v*100)/100).join(' ');
  const p=points.filter((q,i)=>!i || !same(q,points[i-1]));
  if (!p.length) return '';
  if (!radius) return 'M'+p.map(fmt).join(' L');
  let d='M'+fmt(p[0]);
  for (let i=1;i<p.length-1;i++) {
    const a=p[i-1], b=p[i], c=p[i+1];
    const r=Math.min(radius,dist(a,b)/2,dist(b,c)/2);
    const near = q => b.map((v,k)=>v+(q[k]-v)*r/dist(b,q));
    d += anchors.has(b) ? ' L'+fmt(b) : ' L'+fmt(near(a))+' Q'+fmt(b)+' '+fmt(near(c));
  }
  return d+' L'+fmt(p.at(-1));
}

function diagramPath(points) {
  // Choose a through heading at each stop. Reserve straight sections on
  // both sides and connect them with horizontal, vertical and 45° legs.
  const pairs = points.map((p,i) => {
    const a=points[i-1], b=points[i+1];
    if (!a || !b) return [p,p];
    const angle=Math.round(Math.atan2(b[1]-a[1],b[0]-a[0])*4/Math.PI)*Math.PI/4;
    const d=Math.min(14,dist(a,p)*.21,dist(b,p)*.21);
    const v=[Math.round(Math.cos(angle))*d, Math.round(Math.sin(angle))*d];
    return [-1,1].map(sign=>p.map((n,k)=>n+sign*v[k]));
  });
  const path=[points[0]];
  for (let i=1;i<pairs.length;i++) {
    const a=pairs[i-1][1], b=pairs[i][0];
    const dx=b[0]-a[0], dy=b[1]-a[1];
    const diag=Math.min(Math.abs(dx),Math.abs(dy));
    const straight=[dx-Math.sign(dx)*diag,dy-Math.sign(dy)*diag];
    if (diag) path.push(a.map((n,k)=>n+straight[k]/2),b.map((n,k)=>n-straight[k]/2));
    path.push(b,points[i],pairs[i][1]);
  }
  return path;
}

function geometry(data, options) {
  const lines=activeLines(data);
  const project=options.northRight ? ([x,y])=>[720-y,x] : p=>p;
  const geographic=new Set(lines.filter(l=>l.routing==='Geographic').flatMap(l=>l.stops));
  const positions=new Map();
  for (const s of data.stations) {
    // A shared station takes its location from the geographic service.
    positions.set(s.id, geographic.has(s.id) ? s.geo : s.diagram);
  }
  const anchors=new Set(positions.values());
  const paths=new Map(), drawn=[], services=new Map(), routes=new Map();
  for (const l of lines) {
    const visible=visibleStops(l);
    for (const s of visible) {
      if (!services.has(s)) services.set(s,[]);
      services.get(s).push(l);
    }
    const ids=visible.map(s=>s.id);
    routes.set(l,ids);
    const loop=l.stops[0]===l.stops.at(-1);
    const first=loop?0:l.stops.indexOf(ids[0]);
    const last=loop?l.stops.length-1:l.stops.lastIndexOf(ids.at(-1));
    const route=l.stops.slice(first,last+1);
    const points=route.filter(id=>l.routing==='Geographic' || !l.viaKinds[id] || l.shownVia.includes(id)).map(id=>positions.get(id));
    const moved=route.some(id=>!same(positions.get(id),data.byId.get(id).diagram));
    let pathsForLine, radius=0;
    if (l.routing==='Geographic') {
      pathsForLine=[points.flatMap((p,i)=>i===points.length-1?[p]:[p,...(l.track?.[i+first]||[])])];
    } else if (!moved && l.corridors) pathsForLine=l.corridors;
    else if (l.shape && !moved) {
      const shape=l.shape.slice(l.shape.indexOf(ids[0]),l.shape.lastIndexOf(ids.at(-1))+1);
      pathsForLine=[shape.map(p=>Array.isArray(p)?p:positions.get(p))];
      radius=18;
    } else {
      pathsForLine=[diagramPath(points)];
      radius=5;
    }
    paths.set(l,pathsForLine.map(p=>pathD(p,radius,anchors,project)).join(' '));
    for (const path of pathsForLine) for (const p of path) drawn.push(project(p));
  }
  if (options.northRight) for (const [id,p] of positions) positions.set(id,project(p));
  const hasTrain=lines.some(l=>l.mode==='train');
  const stops=data.stations.filter(s=>services.has(s) && (s.nameMode==='Show' ||
    !options.overlay || !hasTrain || services.get(s).some(l=>l.mode!=='tram')));
  let box=options.northRight?{x:0,y:0,w:720,h:1040}:{x:0,y:0,w:1040,h:720};
  if (!data.sample && drawn.length) {
    box=bounds(drawn);
    box.x-=120; box.y-=80; box.w+=240; box.h+=160;
  }
  const mapBox={...box};
  const legend=[];
  if (options.legend && lines.length) {
    const rows=Math.max(1,Math.floor((box.h-38)/30));
    for (let i=0;i<lines.length;i+=rows) {
      const column=lines.slice(i,i+rows);
      const width=Math.max(...column.map(l=>l.name.length))*9+102;
      column.forEach((line,j)=>legend.push({line,x:box.x+box.w,y:box.y+34+30*j}));
      box.w+=width;
    }
  }
  return {lines,positions,paths,stops,box,mapBox,legend,hasTrain,services,routes,northRight:options.northRight};
}

function lineSVG(line,d,background,width=line.width) {
  const dash = {Dashed:[2.4*width,1.8*width], Dotted:[.01,2*width],
    'Dash-dot':[2.5*width,1.7*width,.01,1.7*width]}[line.style];
  const pattern = dash ? 'stroke-dasharray="'+dash.join(' ')+'"' : '';
  const hollow = line.style==='Double';
  return `<g data-line="${line.i}" fill="none" stroke-linejoin="round" stroke-linecap="round">
    <title>${esc(line.name)}</title>
    <path d="${d}" stroke="transparent" stroke-width="${width+10}"/>
    <path d="${d}" stroke="${line.colour}" stroke-width="${width}" ${pattern}/>
    ${hollow?`<path d="${d}" stroke="${background}" stroke-width="${width*.32}" ${pattern}/>`:''}</g>`;
}

function stationSymbol(style,colour,bg,r) {
  const black='#000000', white='#ffffff';
  if (style==='Interchange circle' || style==='Interchange box') {
    const shape=style==='Interchange box'
      ? `<rect x="-${r*1.3}" y="-${r}" width="${r*2.6}" height="${r*2}" rx="${r*.5}"/>`
      : `<circle r="${r}"/>`;
    return `<g fill="${white}" stroke="${black}" stroke-width="2">${shape}</g><circle r="${r*.3}" fill="${black}"/>`;
  }
  if (style==='Square') {
    return `<rect x="-${r}" y="-${r}" width="${r*2}" height="${r*2}" rx="1" fill="${white}" stroke="${black}" stroke-width="2"/>`;
  }
  const solid=style==='Solid' || style==='Black dot';
  const ink=style==='Black circle' || style==='Black dot' ? black : colour;
  const fill=solid ? ink : style==='Black circle' ? white : bg;
  const width=style==='Auto'?3:solid?1.2:2.1;
  return `<circle r="${r}" fill="${fill}" stroke="${solid?white:ink}" stroke-width="${width}"/>`;
}

const labelOffsets = {
  t:[0,-23,'middle'],b:[0,24,'middle'],r:[16,0,'start'],l:[-16,0,'end'],
  tr:[13,-17,'start'],tl:[-13,-17,'end'],br:[13,17,'start'],bl:[-13,17,'end']
};
function stationSVG(data,geo,options,fg,bg,selected) {
  const {stops,positions,mapBox:box}=geo;
  const occupied=stops.map(s=>{
    const [x,y]=positions.get(s.id);
    return [x-9,y-9,x+9,y+9];
  });
  let labels='', markers='';
  const size=options.fontSize;
  const ordered=stops.slice().sort((a,b)=>(b===selected)-(a===selected)||geo.services.get(b).length-geo.services.get(a).length);
  for (const s of ordered) {
    const [x,y]=positions.get(s.id);
    const lines=geo.services.get(s);
    const l=lines[0], transfer=lines.length>1;
    const r=transfer?10:Math.max(5.5,l.width/2+2);
    const override=s.styleOverride;
    const shape = override ? stationSymbol(override.style,data.lines[override.source].colour,bg,r)
      : transfer ? `<circle r="${r}" fill="${bg}" stroke="${fg}" stroke-width="3.5"/>`
      : stationSymbol(l.stationStyle,l.colour,bg,r);
    markers+=`<g data-station="${s.i}" transform="translate(${x} ${y})"><title>${esc(s.name)}</title>
      <circle r="14" fill="transparent"/>${s===selected?'<circle class="selection" r="15" stroke="#3169f9" stroke-width="2" fill="none"/>':''}
      ${shape}</g>`;
    const route=geo.routes.get(l);
    const minor=!transfer && l.mode==='tram' && route[0]!==s.id && route.at(-1)!==s.id;
    if (s.nameMode==='Hide' || (s.nameMode!=='Show' && (!options.labels || minor))) continue;
    const tw=size*.57*s.name.length+5;
    const preferred=geo.northRight?s.portraitLabel:s.label;
    const choices = preferred && s.name===s.original ? [preferred] : ['tr','br','tl','bl','t','b','r','l'];
    for (const side of choices) {
      let [dx,dy,align]=labelOffsets[side];
      if (data.sample && !geo.northRight && s.id===5) [dx,dy,align]=[15,22,'start'];
      if (data.sample && !geo.northRight && s.id===7) [dx,dy,align]=[18,13,'start'];
      const tx=x+dx,ty=y+dy;
      const left=tx-(align==='start'?0:align==='middle'?tw/2:tw);
      const top=ty-size*.62;
      const rect=[left,top,left+tw,top+size*1.26];
      if (choices.length>1) {
        if (left<box.x || left+tw>box.x+box.w) continue;
        if (s!==selected && s.nameMode!=='Show' && occupied.some(([a,b,c,d])=>left<c && rect[2]>a && top<d && rect[3]>b)) continue;
      }
      occupied.push(rect);
      labels+=`<text data-station="${s.i}" x="${tx}" y="${ty}" dy=".35em" text-anchor="${align}" font-weight="${transfer?700:550}">${esc(s.name)}</text>`;
      break;
    }
  }
  return markers+`<g fill="${fg}" font-size="${size}" stroke="${bg}" stroke-width="4" stroke-linejoin="round" paint-order="stroke">${labels}</g>`;
}

function routeBadges(data,geo,bg) {
  let badges='';
  const used=new Set();
  for (const l of geo.lines) {
    const stops=geo.routes?.get(l) || l.stops;
    for (const end of [0,-1]) {
      const id=stops.at(end);
      if (used.has(id)) continue;
      used.add(id);
      let [x,y]=geo.positions.get(id);
      const [a,b]=geo.positions.get(stops.at(end===0?1:-2));
      const angle=Math.atan2(y-b,x-a);
      let dx=Math.cos(angle)*33, dy=Math.sin(angle)*33;
      if (data.sample && l.i===3 && end===-1) [dx,dy]=geo.northRight?[32,0]:[0,-32];
      if (data.sample && l.i===2 && end===0) [dx,dy]=geo.northRight?[-23,-23]:[-23,23];
      const code=lineCode(l.i),w=Math.max(26,code.length*10+10);
      badges+=`<g data-line="${l.i}" transform="translate(${x+dx} ${y+dy})"><title>${esc(l.name)}</title>
        <rect x="-${w/2}" y="-13" width="${w}" height="26" rx="7" fill="${l.colour}" stroke="${bg}" stroke-width="2"/>
        <text text-anchor="middle" dy=".35em" font-weight="bold" font-size="15" fill="white">${code}</text></g>`;
    }
  }
  return badges;
}

function mapContents(data,geo,options,selected) {
  const bg=options.dark?'#111722':'#ffffff',fg=options.dark?'#f5f7fe':'#202a39';
  let svg='';
  if (data.sample && options.river) {
    svg+=`<path ${geo.northRight?'transform="translate(720 0) rotate(90)"':''} fill="none" stroke="${options.dark?'#1c354f':'#d6ebfc'}" stroke-width="43"
      d="M-400 415 H60 C152 415 207 366 264 386 S386 522 532 505 S693 332 852 340 S998 205 1140 205 H1600"/>`;
  }
  for (const l of geo.lines) {
    const thin=options.overlay && geo.hasTrain && l.mode==='tram';
    svg+=lineSVG(l,geo.paths.get(l),bg,thin?Math.min(2,l.width):l.width);
  }
  svg+=stationSVG(data,geo,options,fg,bg,selected);
  if (options.badges) svg+=routeBadges(data,geo,bg);
  for (const {line,x,y} of geo.legend) {
    svg+=`<g data-line="${line.i}" transform="translate(${x} ${y})">
      ${lineSVG(line,'M0 0 H36',bg,Math.min(8,line.width))}
      <text x="50" dy=".35em" fill="${fg}" font-size="14" font-weight="600">${esc(line.name)}</text></g>`;
  }
  return `<g font-family="Inter, Arial, sans-serif">${svg}</g>`;
}
