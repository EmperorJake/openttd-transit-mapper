const $ = selector => document.querySelector(selector);
const icon = (name,size=18) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]}</svg>`;
document.querySelectorAll('[data-icon]').forEach(e=>e.outerHTML=icon(e.dataset.icon));
const drawing=$('#drawing'), canvas=$('#canvas'), pop=$('#popover'), dialog=$('dialog');
const initialOptions={labels:true,legend:false,grid:true,dark:false,river:true,badges:true,fontSize:15,overlay:false,northRight:false};
const undo=[], redo=[];
let data,geo,tab,line,station,options,hand=false,zoom,centre,toastTimer;

function notify(message) {
  clearTimeout(toastTimer);
  $('#toast').textContent=message;
  $('#toast').hidden=false;
  toastTimer=setTimeout(()=>$('#toast').hidden=true,7500);
}
$('#toast').onclick=()=>$('#toast').hidden=true;

function openNetwork(network) {
  $('#toast').hidden=true;
  data=initialise(network);
  options={...initialOptions,badges:!!data.sample,fontSize:data.sample?15:data.lines.some(l=>l.corridors)?18:13};
  if (data.project) Object.assign(options,{fontSize:14,legend:true,grid:false,water:data.water});
  mapRequest=null;
  $('#renderStatus').hidden=true;
  undo.length=redo.length=0;
  tab='lines'; line=data.lines[0]; station=null;
  $('#filter input').value='';
  $('aside').scrollTop=0;
  $('#list').scrollTop=0;
  render(true);
  if (data.warnings?.length) notify(data.warnings.join(' '));
}

// A history entry stores only changed fields, never tile paths or the SVG.
function record(edits) {
  const changes=edits.map(([object,after])=>({
    object, after, before:Object.fromEntries(Object.keys(after).map(k=>[k,object[k]]))
  })).filter(e=>Object.keys(e.after).some(k=>e.after[k]!==e.before[k]));
  if (!changes.length) return;
  undo.push(changes);
  if (undo.length>100) undo.shift();
  redo.length=0;
  return changes;
}
function change(...edits) {
  const changes=record(edits);
  if (changes) apply(changes,'after');
}
function commitField(object,after) {
  // A blur may be caused by clicking the next control. Preserve that
  // control until its click event has fired.
  if (!record([[object,after]])) return;
  Object.assign(object,after);
  const label=$('#list .selected .pick span');
  if (label) {
    label.textContent=object.name;
    label.parentElement.title=[...(object.group||[]),object.name].join(' / ');
  }
  $('#undo').disabled=false;
  $('#redo').disabled=true;
  draw(options.legend && 'name' in after);
}
function apply(changes,key) {
  for (const edit of changes) Object.assign(edit.object,edit[key]);
  render(changes.some(e=>'hidden' in e.after || 'hiddenStations' in e.after || 'shownVia' in e.after ||
    'routing' in e.after || 'northRight' in e.after || 'legend' in e.after || (options.legend && 'name' in e.after)));
}
function step(from,to,key) {
  if (!from.length) return;
  const edit=from.pop();
  to.push(edit);
  apply(edit,key);
}
$('#undo').onclick=()=>step(undo,redo,'before');
$('#redo').onclick=()=>step(redo,undo,'after');
document.addEventListener('keydown',e=>{
  if (e.key==='Escape') pop.hidden=true;
  if (dialog.open || /INPUT|SELECT/.test(e.target.tagName)) return;
  if ((e.ctrlKey || e.metaKey) && ['z','y'].includes(e.key.toLowerCase())) {
    e.preventDefault();
    $(e.shiftKey || e.key==='y'?'#redo':'#undo').click();
  }
});

function render(fit=false) {
  $('#project span').textContent=data.name;
  $('#sample').hidden=!data.sample;
  $('#undo').disabled=!undo.length;
  $('#redo').disabled=!redo.length;
  renderList();
  renderEditor();
  draw(fit);
}
function selectItem(type, item, fromMap=false) {
  const switching=tab!==type;
  if (switching || fromMap) $('#filter input').value='';
  tab=type;
  if (tab==='lines') line=item||line;
  else {
    if (fromMap && item && (!activeLines(data).includes(line) || !visibleStops(line).includes(item))) {
      line=activeLines(data).find(l=>l.entries.includes(item) && !pointHidden(l,item)) || line;
    }
    station=item || (line.entries.includes(station) ? station : line.entries[0]);
  }
  render();
  if (fromMap || switching) {
    $('#list .selected')?.scrollIntoView({block:'nearest'});
    $('aside').scrollTop=0;
  }
  if (item && matchMedia('(max-width:720px)').matches) {
    $('aside').scrollTop=$('aside').scrollHeight;
  }
}
$('#lines').onclick=()=>selectItem('lines');
$('#stations').onclick=()=>selectItem('stations');
$('#stationLine select').onchange=e=>{
  line=data.lines[e.target.value];
  $('#filter input').value='';
  $('#list').scrollTop=0;
  selectItem('stations',line.entries[0]);
};
$('#filter input').oninput=renderList;
function badge(l) {
  return `<b class="code" style="background:${l.colour}">${lineCode(l.i)}</b>`;
}
function servingLines(s) {
  return s.lines.filter(i=>!pointHidden(data.lines[i],s));
}
function renderList() {
  const isLine=tab==='lines';
  const stops=line.entries;
  $('#lines b').textContent=data.lines.length;
  $('#stations b').textContent=stops.length;
  $('#lines').classList.toggle('active',isLine);
  $('#stations').classList.toggle('active',!isLine);
  $('#filter').hidden=isLine && data.sample;
  $('#groups').hidden=!isLine;
  $('#stationLine').hidden=isLine;
  if (!isLine) {
    $('#stationLine').style.setProperty('--line',line.colour);
    $('#stationLine select').innerHTML=data.lines.map(l=>
      `<option value="${l.i}" ${l===line?'selected':''}>${lineCode(l.i)} · ${esc(l.name)}</option>`).join('');
  }
  $('#filter input').placeholder='Search '+tab;
  const search=$('#filter input').value.trim().toLowerCase();
  const entries=isLine?data.lines:stops;
  $('#list').innerHTML=entries.filter(item=>[item.name,...(item.group||[])].join(' ').toLowerCase().includes(search)).map(item=>{
    const selected=item===(isLine?line:station);
    const name=esc(item.name);
    const services=isLine?null:servingLines(item);
    const prefix=isLine?badge(item):`<b class="dot" style="border-color:${services.length>1?'#263448':line.colour}"></b>`;
    const details=isLine?visibleStops(item).length+' stops':line.viaKinds[item.id] || services.map(lineCode).join(' · ');
    const title=isLine?[...item.group,item.name].map(esc).join(' / '):name;
    const hidden=isLine?item.hidden:pointHidden(line,item);
    const toggle=`<button class="icon visibility" title="${hidden?'Show':'Hide'} ${name}">${icon(hidden?'EyeOff':'Eye',17)}</button>`;
    return `<div class="row ${selected?'selected':''} ${hidden?'off':''}" data-index="${item.i}">
      <button class="pick" title="${title}" aria-pressed="${selected}">${prefix}<span>${name}</span><small>${esc(details)}</small></button>${toggle}</div>`;
  }).join('') || '<p style="padding:10px">No matches</p>';
}
function visibilityEdits(s,show) {
  const via=!!line.viaKinds[s.id];
  const key=via?'shownVia':'hiddenStations';
  const add=via ? show : !show;
  if (line[key].includes(s.id)===add) return [];
  const ids=add ? [...line[key],s.id] : line[key].filter(id=>id!==s.id);
  return [[line,{[key]:ids}]];
}
$('#list').onclick=e=>{
  const row=e.target.closest('.row');
  if (!row) return;
  const item=data[tab][Number(row.dataset.index)];
  if (e.target.closest('.visibility')) {
    if (tab==='lines') change([item,{hidden:!item.hidden}]);
    else change(...visibilityEdits(item,pointHidden(line,item)));
  }
  else selectItem(tab,item);
};

function strokeSample(style) {
  const pattern={Dashed:'7 6',Dotted:'.1 6','Dash-dot':'9 5 .1 5'}[style]||'none';
  return `<svg width="28" height="16" viewBox="0 0 28 16" fill="none" stroke="currentColor" stroke-linecap="round">
    ${style==='Double'?'<path d="M2 6H26 M2 10H26" stroke-width="2"/>':`<path d="M2 8H26" stroke-width="3" stroke-dasharray="${pattern}"/>`}</svg>`;
}
const stationStyles=['Auto','Solid','Coloured circle','Black circle','Black dot','Square'];
const stationOverrides=['Default',...stationStyles.slice(1),'Interchange circle','Interchange box'];
function stationSample(style,colour=line.colour) {
  return `<svg width="24" height="18" viewBox="-12 -9 24 18" aria-hidden="true">
    <path d="M-12 0H12" stroke="${colour}" stroke-width="4"/>
    ${style==='Auto' || style==='Default'
      ? `<circle cx="-5" r="4.5" stroke="${colour}" stroke-width="2" fill="white"/><circle cx="6" r="3.5" fill="${colour}"/>`
      : stationSymbol(style,colour,'#ffffff',5.5)}</svg>`;
}
function renderEditor() {
  const isLine=tab==='lines', item=isLine?line:station;
  const title=isLine?'Line':'Station';
  const nameField=`<div class="heading"><h3>${title} settings</h3><button class="icon" id="reset" title="Reset ${title.toLowerCase()}">${icon('RotateCcw',16)}</button></div>
    <label for="rename">${title} name</label><input id="rename" maxlength="150" value="${esc(item.name)}">`;
  const services=isLine?null:servingLines(station);
  const override=isLine?null:station.styleOverride;
  const styleName=override?.style || 'Default';
  const stationDetails=()=>`
    <label class="station-visibility"><input type="checkbox" id="stationVisible" ${pointHidden(line,station)?'':'checked'}>Show ${line.viaKinds[station.id]?.toLowerCase() || 'station'} on this line</label>
    <label for="stationStyle">Station style</label>
    <button class="field" id="stationStyle">${stationSample(styleName,data.lines[override?.source]?.colour)}${styleName}${icon('ChevronDown',16)}</button>
    ${station.lines.length>1?'<p class="hint">The style, name and label apply to all lines at this station.</p>':''}
    <label>Station name on map</label>
    <div class="segments" role="group" aria-label="Station name on map">
    ${['Auto','Show','Hide'].map(mode=>`<button data-label="${mode}" class="${station.nameMode===mode?'active':''}" aria-pressed="${station.nameMode===mode}">${mode}</button>`).join('')}
    </div>
    ${services.length?'<label>Served by</label>':''}${services.map(i=>`<button data-open="${i}" class="chip">${badge(data.lines[i])}${esc(data.lines[i].name)}</button>`).join('')}
    <button class="link" id="locate" ${pointHidden(line,station)?'disabled':''}>${icon('Focus',16)} Locate on map</button>`;
  const lineDetails=()=>`
    <div class="caption">Line colour<button class="link" id="rgb">Custom RGB</button></div>
    <div class="palette">
      ${palette.map((c,i)=>`<button data-colour="${c}" class="swatch ${line.colour===c?'chosen':''}" style="--colour:${c};background:${c}" title="${['Blue','Red','Green','Orange','Purple','Turquoise','Pink','Slate'][i]} ${c}">${line.colour===c?icon('Check',16):''}</button>`).join('')}
      <button class="swatch custom ${palette.includes(line.colour)?'':'chosen'}" title="Custom colour"></button>
    </div>
    <div class="flex split"><div>
      <label for="style">Line style</label>
      <button class="field" id="style">${strokeSample(line.style)}${line.style}${icon('ChevronDown',16)}</button>
    </div><div>
      <label for="stationStyle">Station style</label>
      <button class="field" id="stationStyle" title="${line.stationStyle}">${stationSample(line.stationStyle)}${line.stationStyle==='Coloured circle'?'Circle':line.stationStyle}${icon('ChevronDown',16)}</button>
    </div></div>
    <div class="flex thickness">
      <label for="thickness">Thickness</label>
      <div class="field" id="width"><button class="icon" title="Thinner">${icon('Minus',15)}</button>
        <span><input id="thickness" type="number" min="1" max="24" value="${line.width}"> px</span>
        <button class="icon" title="Thicker">${icon('Plus',15)}</button>
      </div>
    </div>
    <label>Routing</label><div class="segments">
      ${['Diagrammatic','Geographic'].map((mode,i)=>`<button data-routing="${mode}" class="${line.routing===mode?'active':''}">${icon(i?'Map':'Route',16)}${mode}</button>`).join('')}
    </div>
    ${line.group.length?`<p style="margin-top:14px">${line.group.map(esc).join(' / ')}</p>
      <button id="copyStyle" class="link">Apply style to group…</button>`:''}`;
  $('#editor').innerHTML=nameField+(isLine?lineDetails():stationDetails());
  const input=$('#rename');
  input.onchange=()=>{
    const name=input.value.trim() || item.name;
    input.value=name;
    commitField(item,{name});
  };
  input.onkeydown=e=>{
    if (e.key==='Enter') input.blur();
    if (e.key==='Escape') {input.value=item.name;input.blur();}
  };
  $('#reset').onclick=()=>{
    if (isLine) change([line,line.initial]);
    else change([station,{name:station.original,nameMode:'Auto',styleOverride:null}],...visibilityEdits(station,!line.viaKinds[station.id]));
  };
  if (!isLine) {
    $('#stationVisible').onchange=e=>change(...visibilityEdits(station,e.target.checked));
    $('#stationStyle').onclick=()=>menu($('#stationStyle'),stationOverrides.map(style=>
      [stationSample(style)+style,()=>{
        const styleOverride=style==='Default' ? null : {style,source:line.i};
        change([station,{styleOverride}]);
      },style===styleName]));
    for (const button of document.querySelectorAll('[data-label]')) button.onclick=()=>{
      const nameMode=button.dataset.label;
      change([station,{nameMode}],...(nameMode==='Show' && pointHidden(line,station)?visibilityEdits(station,true):[]));
    };
    $('#locate').onclick=async()=>{
      const target=station;
      if (line.hidden) change([line,{hidden:false}]);
      if (options.overlay && !geo.stops.includes(target)) change([options,{overlay:false}]);
      if (data.project) await mapRequest?.ready;
      if (station!==target || !geo.positions.has(target.id)) return;
      centre=geo.positions.get(target.id);
      zoom=Math.max(2,zoom);
      view();
    };
    return;
  }
  $('#style').onclick=()=>menu($('#style'),['Solid','Dashed','Dotted','Dash-dot','Double'].map(style=>
    [strokeSample(style)+style,()=>change([line,{style}]),line.style===style]));
  $('#stationStyle').onclick=()=>menu($('#stationStyle'),stationStyles.map(stationStyle=>
    [stationSample(stationStyle)+stationStyle,()=>change([line,{stationStyle}]),line.stationStyle===stationStyle]));
  $('#rgb').onclick=$('.custom').onclick=customColour;
  const width=n=>({width:Math.max(1,Math.min(24,Math.round(n)))});
  $('#width button').onclick=()=>change([line,width(line.width-1)]);
  $('#width button:last-child').onclick=()=>change([line,width(line.width+1)]);
  $('#thickness').onchange=e=>{
    commitField(line,width(Number(e.target.value)));
    e.target.value=line.width;
  };
  if ($('#copyStyle')) $('#copyStyle').onclick=()=>{
    const entries=line.group.map((name,i)=>{
      const members=data.lines.filter(l=>l.mode===line.mode && line.group.slice(0,i+1).every((v,j)=>l.group[j]===v));
      return [esc(name)+' ('+members.length+')',()=>{
        const {colour,style,width,stationStyle}=line;
        change(...members.map(l=>[l,{colour,style,width,stationStyle}]));
      }];
    });
    menu($('#copyStyle'),entries);
  };
}
$('#editor').addEventListener('click',e=>{
  const button=e.target.closest('button');
  if (!button) return;
  const {colour,routing,open}=button.dataset;
  if (colour) change([line,{colour}]);
  if (routing) change([line,{routing}]);
  if (open!==undefined) selectItem('lines',data.lines[open],true);
});

// The server holds immutable station/track data. Send only the editable
// attributes so every preview and download has the same inputs.
function mapState() {
  const {labels,legend,water,fontSize,overlay,northRight,exportWidth,exportHeight}=options;
  return {
    project:data.project, title:data.name,
    lines:Object.fromEntries(data.lines.map(({i,name,colour,width,style,stationStyle,routing,hidden,shownVia,hiddenStations})=>
      [i,{name,colour,width,style,stationStyle,routing,hidden,shownVia,hiddenStations}])),
    stations:Object.fromEntries(data.stations.filter(s=>s.name!==s.original).map(s=>[s.id,s.name])),
    stationStyles:Object.fromEntries(data.stations.filter(s=>s.styleOverride).map(s=>
      [s.id,{style:s.styleOverride.style,colour:data.lines[s.styleOverride.source].colour}])),
    stationLabels:Object.fromEntries(data.stations.filter(s=>s.nameMode!=='Auto').map(s=>[s.id,s.nameMode==='Show'])),
    options:{labels,legend,water,fontSize,overlay,northRight,exportWidth,exportHeight}
  };
}

let mapRequest=null;
function highlightStation() {
  drawing.querySelector('.selection')?.remove();
  if (tab!=='stations' || !station || pointHidden(line,station)) return;
  const p=geo.positions.get(station.id);
  if (!p) return;
  const ring=document.createElementNS('http://www.w3.org/2000/svg','circle');
  for (const [k,v] of Object.entries({cx:p[0],cy:p[1],r:11,stroke:'#2864ed',
    'stroke-width':2,fill:'none',class:'selection','pointer-events':'none'})) ring.setAttribute(k,v);
  drawing.append(ring);
}

function showMap(svg,fit) {
  const root=new DOMParser().parseFromString(svg,'image/svg+xml').documentElement;
  if (root.localName!=='svg') throw Error('The mapper returned an invalid SVG.');
  const box={x:0,y:0,w:Number(root.getAttribute('width')),h:Number(root.getAttribute('height'))};
  const positions=new Map();
  for (const g of root.querySelectorAll('[data-station-id]')) {
    const id=Number(g.dataset.stationId);
    g.dataset.station=data.byId.get(id).i;
    const mark=g.querySelector('circle,rect');
    if (!mark) continue;
    const n=k=>Number(mark.getAttribute(k));
    positions.set(id,mark.localName==='circle'?[n('cx'),n('cy')]:[n('x')+n('width')/2,n('y')+n('height')/2]);
  }
  const resized=!geo || geo.box.w!==box.w || geo.box.h!==box.h;
  geo={box,positions,lines:activeLines(data),stops:data.stations.filter(s=>positions.has(s.id))};
  if (options.dark) {
    const tones={'#FBFCFD':'#111722','#152635':'#f5f7fe','#495D6D':'#c3d3e7','#DCE4EB':'#45536a','#DDEFF7':'#1c354f'};
    for (const el of root.querySelectorAll('[fill],[stroke]')) {
      for (const name of ['fill','stroke']) {
        const colour=tones[el.getAttribute(name)];
        if (colour) el.setAttribute(name,colour);
      }
    }
  }
  if (options.badges) {
    const lines=geo.lines.map(l=>({...l,stops:visibleStops(l).map(s=>s.id).filter(id=>positions.has(id))})).filter(l=>l.stops.length>1);
    root.insertAdjacentHTML('beforeend',routeBadges(data,{lines,positions},options.dark?'#111722':'#FBFCFD'));
  }
  if (options.grid) root.querySelector(':scope > rect')?.setAttribute('fill','transparent');
  drawing.replaceChildren(root);
  if (fit || resized) fitMap();
  highlightStation();
  updateSummary();
}

function drawProject(fit) {
  const state=mapState();
  if (!activeLines(data).length) {
    mapRequest=null;
    geo={box:{x:0,y:0,w:900,h:630},positions:new Map(),lines:[],stops:[]};
    drawing.replaceChildren();
    $('#renderStatus').hidden=true;
    updateSummary();
    return;
  }
  const key=JSON.stringify(state);
  if (mapRequest?.key===key) {
    if (mapRequest.svg && mapRequest.theme!==themeKey()) {
      showMap(mapRequest.svg,fit);
      mapRequest.theme=themeKey();
    } else if (mapRequest.svg) highlightStation();
    return;
  }
  const previous=mapRequest;
  const request={key};
  mapRequest=request;
  $('#empty').hidden=true;
  $('#renderStatus').hidden=false;
  $('#renderStatus').textContent='Laying out routes…';
  request.ready=(async()=>{
    // Coalesce rapid changes and discard obsolete responses.
    await Promise.all([previous?.ready,new Promise(resolve=>setTimeout(resolve,80))]);
    if (request!==mapRequest) return;
    const response=await mapperRequest('render',{...state,format:'preview'});
    const svg=await response.text();
    if (request!==mapRequest) return;
    request.svg=svg;
    request.theme=themeKey();
    showMap(svg,fit);
    $('#renderStatus').hidden=true;
  })().catch(error=>{
    if (request!==mapRequest) return;
    $('#renderStatus').textContent=error.message;
    mapRequest=null;
  });
}
function themeKey() { return [options.dark,options.grid,options.badges].join(); }

function draw(fit) {
  canvas.classList.toggle('dark',options.dark);
  canvas.classList.toggle('grid',options.grid);
  if (data.project) {
    if (!mapRequest && fit) {
      drawing.replaceChildren();
      $('#summary').textContent='';
      geo={box:{x:0,y:0,w:900,h:630},positions:new Map(),lines:[],stops:[]};
      fitMap();
    }
    return drawProject(fit);
  }
  geo=geometry(data,options);
  drawing.innerHTML=mapContents(data,geo,options,tab==='stations' && !pointHidden(line,station)?station:null);
  updateSummary();
  if (fit) fitMap();
}
function updateSummary() {
  const n=geo.lines.length, count=geo.stops.length;
  $('#summary').innerHTML=icon('Network',15)+n+' line'+(n===1?'':'s')+' <span>·</span> '+count+' station'+(count===1?'':'s');
  $('#empty').hidden=!!n;
}
function fitMap() {
  const {x,y,w,h}=geo.box;
  centre=[x+w/2,y+h/2];
  zoom=1;
  view();
}
function view() {
  const w=geo.box.w/zoom;
  let h=geo.box.h/zoom;
  // Leave room for the floating controls when a wide map's title and
  // legend would otherwise sit behind them at fit zoom.
  const height=drawing.clientHeight;
  if (data.project && height*w/h > drawing.clientWidth-2*$('.zoom').offsetWidth) {
    const inset=Math.min(height*.2,$('#display').offsetTop+$('#display').offsetHeight+6);
    if (height) h*=height/(height-2*inset);
  }
  drawing.setAttribute('viewBox',[centre[0]-w/2,centre[1]-h/2,w,h].join(' '));
  $('#percent').textContent=Math.round(100*zoom)+'%';
}
function at(e) {
  const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(drawing.getScreenCTM().inverse());
  return [p.x,p.y];
}
function zoomBy(factor,anchor=centre) {
  const next=Math.max(.2,Math.min(40,zoom*factor));
  centre=centre.map((c,i)=>anchor[i]+(c-anchor[i])*zoom/next);
  zoom=next;
  view();
}
$('#fit').onclick=$('#percent').onclick=fitMap;
$('#plus').onclick=()=>zoomBy(1.25);
$('#minus').onclick=()=>zoomBy(.8);
drawing.onwheel=e=>{e.preventDefault();zoomBy(e.deltaY>0?.88:1/.88,at(e));};
$('#select').onclick=$('#hand').onclick=e=>{
  hand=e.currentTarget.id==='hand';
  $('#select').classList.toggle('active',!hand);
  $('#hand').classList.toggle('active',hand);
  drawing.classList.toggle('pan',hand);
};
let drag;
drawing.onpointerdown=e=>{
  if (!e.isPrimary) return;
  drawing.setPointerCapture(e.pointerId);
  drag={point:at(e),target:e.target.closest('[data-line],[data-station]'),x:e.clientX,y:e.clientY};
};
drawing.onpointermove=e=>{
  if (!drag || !e.isPrimary) return;
  if (!drag.moved && Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<4) return;
  drag.moved=true;
  drawing.classList.add('dragging');
  const now=at(e);
  centre=centre.map((c,i)=>c+drag.point[i]-now[i]);
  view();
};
drawing.onpointerup=drawing.onpointercancel=e=>{
  if (!e.isPrimary) return;
  drawing.classList.remove('dragging');
  if (!hand && !drag?.moved && drag?.target && e.type==='pointerup') {
    const id=drag.target.dataset;
    if (id.line!==undefined) selectItem('lines',data.lines[id.line],true);
    else selectItem('stations',data.stations[id.station],true);
  }
  drag=null;
};
$('#empty button').onclick=()=>{
  const restoreStops=!data.lines.some(l=>visibleStops(l).length>=2);
  change(...data.lines.map(l=>[l,restoreStops?{hidden:false,hiddenStations:[]}:{hidden:false}]));
};

function popup(anchor,html) {
  pop.innerHTML=html;
  pop.hidden=false;
  const r=anchor.getBoundingClientRect();
  pop.style.left=Math.max(7,Math.min(r.left,innerWidth-pop.offsetWidth-10))+'px';
  pop.style.top=(r.bottom+pop.offsetHeight+10<innerHeight?r.bottom+6:Math.max(8,r.top-pop.offsetHeight-6))+'px';
}
function menu(anchor,actions) {
  popup(anchor,actions.map(([html,,active])=>`<button class="${active?'active':''}">${html}</button>`).join(''));
  pop.querySelectorAll('button').forEach((button,i)=>button.onclick=()=>{
    pop.hidden=true;
    actions[i][1]();
  });
}
document.addEventListener('pointerdown',e=>{if (!pop.contains(e.target)) pop.hidden=true;});
window.addEventListener('resize',()=>{
  pop.hidden=true;
  if (geo) view();
});
$('aside').onscroll=()=>pop.hidden=true;

$('#display').onclick=()=>{
  const fields={labels:'Station names',badges:'Line badges',legend:'Line legend',grid:'Dot grid',dark:'Dark background'};
  if (data.sample) fields.river='River';
  if (data.water) fields.water='Coastline and water';
  if (data.lines.some(l=>['road','tram'].includes(l.mode))) fields.overlay='Thin tram overlay';
  const ferries=data.project ? data.lines.filter(l=>l.mode==='ship') : [];
  popup($('#display'),`<div class="checks"><h3>Map options</h3>
    <label>North<select id="north">
      <option value="left">↖ Top left</option><option value="right">↗ Top right</option>
    </select></label>
    ${Object.entries(fields).map(([key,text])=>`<label><input type="checkbox" data-key="${key}" ${options[key]?'checked':''}>${text}</label>`).join('')}
    ${ferries.length?`<hr><label>Ferry routes<select id="ferryMode">
      <option value="" disabled>Mixed</option><option>Diagrammatic</option><option>Geographic</option>
    </select></label>`:''}
    <hr><label>Label size <input type="number" min="7" max="32" value="${options.fontSize}" style="width:78px"></label>
    ${data.warnings?.length?'<hr><button class="link" id="report">Download import report</button>':''}
    </div>`);
  $('#north').value=options.northRight?'right':'left';
  $('#north').onchange=e=>change([options,{northRight:e.target.value==='right'}]);
  if (ferries.length) {
    const select=$('#ferryMode');
    select.value=ferries.every(l=>l.routing===ferries[0].routing)?ferries[0].routing:'';
    select.onchange=()=>change(...ferries.map(l=>[l,{routing:select.value}]));
  }
  if ($('#report')) $('#report').onclick=()=>{
    const text=[...data.warnings,'',...(data.diagnostics||[])].join('\n');
    download(new Blob([text],{type:'text/plain;charset=utf-8'}),'txt');
  };
  pop.querySelectorAll('input').forEach(input=>input.onchange=()=>{
    if (input.type==='checkbox') change([options,{[input.dataset.key]:input.checked}]);
    else {
      input.value=Math.max(7,Math.min(32,Math.round(input.value)));
      change([options,{fontSize:Number(input.value)}]);
    }
  });
};
$('#groups').onclick=()=>{
  const groups=new Map();
  function add(key,name,l) {
    if (!groups.has(key)) groups.set(key,{name,lines:[]});
    groups.get(key).lines.push(l);
  }
  for (const l of data.lines) {
    add('all','All lines',l);
    add('mode:'+l.mode,({train:'Trains',tram:'Trams / road',road:'Road / tram',ship:'Ferries',aircraft:'Aircraft'})[l.mode]||l.mode,l);
    l.group.forEach((_,i)=>{
      const path=l.group.slice(0,i+1);
      add(JSON.stringify(path),path.join(' / '),l);
    });
  }
  const list=[...groups.values()];
  popup($('#groups'),`<div class="checks"><h3>Visible services</h3>${list.map(g=>`<label><input type="checkbox">${esc(g.name)} (${g.lines.length})</label>`).join('')}</div>`);
  function refresh() {
    pop.querySelectorAll('input').forEach((c,i)=>{
      const lines=list[i].lines;
      c.checked=lines.every(l=>!l.hidden);
      c.indeterminate=!c.checked && lines.some(l=>!l.hidden);
      c.onchange=()=>{
        change(...lines.map(l=>[l,{hidden:!c.checked}]));
        refresh();
      };
    });
  }
  refresh();
};
function modal(title,content,submit,action) {
  $('#modal h2').textContent=title;
  $('#content').innerHTML=content;
  $('#error').textContent='';
  const save=$('footer .primary');
  save.textContent=submit;
  save.disabled=false;
  const contentRoot=$('#content').firstChild;
  const current=()=>contentRoot===$('#content').firstChild;
  $('#modal').onsubmit=async e=>{
    e.preventDefault();
    save.disabled=true;
    $('#error').textContent='';
    try {
      await action();
      if (current()) dialog.close();
    } catch (error) {
      if (current()) $('#error').textContent=error.message;
    } finally {
      if (current()) {
        save.disabled=false;
        save.textContent=submit;
      }
    }
  };
  dialog.showModal();
}
dialog.querySelectorAll('.close').forEach(button=>button.onclick=()=>dialog.close());
$('#project').onclick=()=>{
  modal('Rename map','<label for="title">Map name</label><input id="title" maxlength="100" required>','Rename',()=>{
    const name=$('#title').value.trim();
    if (!name) throw Error('Enter a name.');
    change([data,{name}]);
  });
  $('#title').value=data.name;
  $('#title').select();
};
function customColour() {
  const channels=['Red','Green','Blue'];
  modal('Custom line colour',`<div class="preview"></div><div class="flex">
    ${channels.map((name,i)=>`<div><label for="rgb${i}">${name}</label><input id="rgb${i}" type="number" min="0" max="255" required value="${parseInt(line.colour.slice(1+2*i,3+2*i),16)}"></div>`).join('')}
    </div>`,'Apply colour',()=>change([line,{colour:hex()}]));
  const inputs=[...dialog.querySelectorAll('input')];
  const hex=()=>'#'+inputs.map(c=>Number(c.value).toString(16).padStart(2,'0')).join('');
  const preview=()=>$('.preview').style.background=hex();
  inputs.forEach(c=>c.oninput=preview);
  preview();
}

function importFiles(initial=[]) {
  const files=[];
  modal('Import files',`<p>Select JGRPP order JSON files. Add a matching savegame for coastlines and route detail, or import a save on its own.</p>
    <input type="file" accept=".json,.sav" multiple hidden id="picker">
    <button id="drop" type="button">${icon('Upload',26)}Choose files or drop them here<small>JSON and optional .sav</small></button>
    <div id="files"></div>
    <label for="mapTitle">Map title</label><input id="mapTitle" maxlength="100" placeholder="Use the file name">
    ${location.protocol==='file:'?'<p>Basic JSON preview only. Run python3 server.py for the full CLI renderer.</p>':''}
    ${$('#pages-renderer')?'<p>The first import downloads about 18 MB to run the mapper in your browser.</p>':''}
    <p>Importing replaces the current map. Files stay on this computer.</p>`,'Import map',async()=>{
      if (!files.length) throw Error('Choose at least one file.');
      $('footer .primary').textContent='Reading routes…';
      const network=await importNetwork([...files]);
      if (dialog.open && $('#picker')===picker) {
        network.name=$('#mapTitle').value.trim() || network.name;
        openNetwork(network);
      }
    });
  const picker=$('#picker');
  function refresh() {
    $('#files').innerHTML=files.map(f=>`<div class="flex">${icon(/\.sav$/i.test(f.name)?'File':'FileJson')}${esc(f.name)}<button type="button" class="icon" title="Remove">${icon('X',16)}</button></div>`).join('');
    $('#files').querySelectorAll('button').forEach((b,i)=>b.onclick=()=>{files.splice(i,1);refresh();});
    $('footer .primary').disabled=!files.length;
  }
  function add(batch) {
    for (const file of batch) if (!files.some(f=>f.name===file.name && f.size===file.size)) files.push(file);
    refresh();
  }
  $('#drop').onclick=()=>picker.click();
  picker.onchange=()=>{add(picker.files);picker.value='';};
  $('#drop').ondrop=e=>{e.preventDefault();add(e.dataTransfer.files);};
  add(initial);
}
$('#import').onclick=()=>importFiles();
document.ondragover=e=>e.preventDefault();
document.ondrop=e=>{
  e.preventDefault();
  if (!dialog.open && e.dataTransfer.files.length) importFiles(e.dataTransfer.files);
};

function download(blob,extension) {
  const href=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=href; a.download=data.name+'.'+extension;
  a.click();
  setTimeout(()=>URL.revokeObjectURL(href),30000);
}
function themedExport(width,height) {
  const copy=drawing.querySelector('svg').cloneNode(true);
  copy.setAttribute('width',width);
  copy.setAttribute('height',height);
  const bg=options.dark?'#111722':'#FBFCFD';
  copy.style.background=bg;
  copy.querySelector(':scope > rect').setAttribute('fill',bg);
  return new XMLSerializer().serializeToString(copy);
}

async function exportMap(type) {
  if (data.project) {
    if (!activeLines(data).length) return notify('Show a line with at least two visible stations to export.');
    try {
      await mapRequest?.ready;
      if (!mapRequest?.svg) throw Error('Wait for the layout to finish before exporting.');
      const large=geo.box.w*geo.box.h>18000000;
      if (!options.dark && !options.badges && !(large && type==='png')) {
        const response=await mapperRequest('render',{...mapState(),format:type});
        download(await response.blob(),type);
        return;
      }
    } catch (error) {return notify(error.message);}
  }
  if (!geo.lines.length) return notify('Show at least one line to export.');
  const {x,y,w,h}=geo.box;
  const scale=type==='png' ? Math.min(1,Math.sqrt(18000000/(w*h)),16384/w,16384/h) : 1;
  const width=options.exportWidth||(data.project?Math.floor(w*scale):Math.min(6000,Math.max(1600,Math.round(w))));
  const height=options.exportHeight||Math.round(width*h/w);
  if (type==='png' && (width*height>32000000 || Math.max(width,height)>16384)) {
    return notify('This PNG is too large. Set smaller export dimensions or use SVG.');
  }
  const bg=options.dark?'#111722':'#ffffff';
  const svg=data.project ? themedExport(width,height) : `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="${x} ${y} ${w} ${h}" style="background:${bg}">
    <title>${esc(data.name)}</title><rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${bg}"/>
    ${mapContents(data,geo,options,null)}</svg>`;
  const blob=new Blob([svg],{type:'image/svg+xml;charset=utf-8'});
  if (type==='svg') return download(blob,'svg');
  const url=URL.createObjectURL(blob);
  try {
    const image=new Image();
    image.src=url;
    await image.decode();
    const bitmap=document.createElement('canvas');
    bitmap.width=width; bitmap.height=height;
    const ctx=bitmap.getContext('2d');
    ctx.fillStyle=bg;
    ctx.fillRect(0,0,width,height);
    ctx.drawImage(image,0,0);
    bitmap.toBlob(result=>result ? download(result,'png') : notify('Image too large. Try SVG instead.'));
  } catch {notify('Could not render PNG. Try SVG instead.');}
  finally {URL.revokeObjectURL(url);}
}
$('#export').onclick=()=>menu($('#export'),[
  [icon('Image')+'PNG image',()=>exportMap('png')],
  [icon('FileImage')+'SVG vector',()=>exportMap('svg')],
  [icon('Settings2')+'Export size',()=>{
    const {w,h}=geo.box;
    const width=options.exportWidth||(data.project?w:Math.min(6000,Math.max(1600,Math.round(w))));
    const height=options.exportHeight||Math.round(width*h/w);
    modal('Export size',`<p>The full map will fit inside these dimensions. Leave both blank to size automatically.</p>
      <div class="flex"><div><label for="outW">Width (px)</label><input type="number" min="100" max="16384" id="outW" value="${width}"></div>
      <div><label for="outH">Height (px)</label><input type="number" min="100" max="16384" id="outH" value="${height}"></div></div>`,
      'Apply',()=>{
        const exportWidth=Number($('#outW').value),exportHeight=Number($('#outH').value);
        if (!!exportWidth!==!!exportHeight) throw Error('Enter both dimensions or leave both blank.');
        change([options,{exportWidth,exportHeight}]);
      });
  }]
]);

openNetwork(exampleNetwork());
