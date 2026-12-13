const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {parseNetwork, initialise, geometry, mapContents, exampleNetwork, diagramPath} =
  vm.runInThisContext(['network','sample','map'].map(name=>
    fs.readFileSync(__dirname+'/../'+name+'.js','utf8')).join('\n')+
    '\n;({parseNetwork, initialise, geometry, mapContents, exampleNetwork, diagramPath})');

const stop = id => ({
  type:'go-to-station', 'destination-id':id, 'destination-name':'Station '+id,
  'destination-location':{X:10+id*5,Y:25+id}
});
const list = (...orders) => ({'order-data':{'vehicle-type':'train',orders}});
const input = orders => ({name:'one.json',data:list(...orders)});
const network = (...ids) => parseNetwork([input(ids.map(stop))]);

test('group trees and ungrouped exports share station IDs across files',()=>{
  const file = {name:'one.json', data:{groups:[{'group-name':'Regional',children:[
    {'group-name':'North',orderlists:[list(...[0,1,2,1].map(stop))]}]}],
    ungrouped:[list(stop(3),stop(0))]}};
  const data=initialise(parseNetwork([file,input([stop(0),stop(4)])]));
  assert.equal(data.lines.length,3);
  assert.deepEqual(data.byId.get(0).lines,[0,1,2]);
  assert.deepEqual(data.lines[1].stops,[0,1,2]);
  assert.deepEqual(data.lines[1].group,['Regional']);
  assert.equal(data.lines[1].name,'North');
  assert.equal(data.byId.get(1).x,26);
  assert.equal(data.byId.get(1).y,15);
});

test('out-and-back orders collapse even if rotated, explicit loops stay closed',()=>{
  assert.deepEqual(network(5,7,5,3).lines[0].stops,[7,5,3]);
  assert.deepEqual(network(3,5,7,5,3).lines[0].stops,[3,5,7]);
  assert.deepEqual(network(1,2,3,1).lines[0].stops,[1,2,3,1]);
});

test('nonstop orders guide only the passing service and do not create transfers',()=>{
  const data=initialise(parseNetwork([input([stop(0),{...stop(1),'stopping-pattern':'go-nonstop-via'},
    {...stop(2),type:'go-to-waypoint'},{type:'conditional'},{type:'go-to-depot'},stop(3)]),
    input([stop(1),stop(3)])]));
  assert.deepEqual(data.lines[0].stops,[0,1,2,3]);
  assert.deepEqual(data.lines[0].calls,[0,3]);
  assert.deepEqual(data.byId.get(1).lines,[1]);
  assert.equal(geometry(data,{}).stops.length,3);
  assert.deepEqual(data.lines[0].entries.map(s=>s.id),[0,1,2,3]);
  assert.equal(data.lines[0].viaKinds[1],'Via');
  assert.equal(data.lines[0].viaKinds[2],'Waypoint');
  data.lines[0].shownVia=[2];
  const geo=geometry(data,{labels:true});
  assert.equal(geo.stops.length,4);
  assert.equal(geo.services.get(data.byId.get(1)).length,1);
  assert.match(mapContents(data,geo,{labels:true,fontSize:13}),/Station 2/);
});

test('station visibility trims the sample route and keeps name overrides separate',()=>{
  const data=initialise(exampleNetwork()),line=data.lines[0];
  const [a,b,c]=line.entries;
  line.hiddenStations=[a.id];
  c.nameMode='Hide';
  const geo=geometry(data,{});
  assert.equal(geo.routes.get(line)[0],b.id);
  assert.ok(geo.paths.get(line).startsWith('M'+b.diagram.join(' ')));
  assert.ok(!geo.stops.includes(a) && geo.stops.includes(c));
  const svg=mapContents(data,geo,{labels:true,fontSize:13,badges:true});
  assert.doesNotMatch(svg,/West End|>Museum<\/text>/);
  assert.match(svg,/>Ashfield<\/text>/);
  line.hiddenStations=line.entries.slice(0,-1).map(s=>s.id);
  assert.ok(!geometry(data,{}).lines.includes(line));
});

test('a shared stop stays visible on other lines when hidden on one',()=>{
  const data=initialise(exampleNetwork()),[a,,,d]=data.lines;
  const museum=data.byId.get(3);
  const original=geometry(data,{});
  assert.deepEqual(original.services.get(museum),[a,d]);
  a.hiddenStations=[museum.id];
  const hidden=geometry(data,{});
  assert.deepEqual(hidden.services.get(museum),[d]);
  assert.ok(!hidden.routes.get(a).includes(museum.id));
  assert.deepEqual(hidden.routes.get(d),original.routes.get(d));
  assert.equal(hidden.paths.get(a),original.paths.get(a));
  assert.equal(hidden.paths.get(d),original.paths.get(d));
  assert.match(mapContents(data,hidden,{labels:true,fontSize:13}),/>Museum<\/text>/);
  d.hiddenStations=[museum.id];
  assert.ok(!geometry(data,{}).stops.includes(museum));
  a.hiddenStations=[];
  assert.deepEqual(geometry(data,{}).services.get(museum),[a]);
});

test('station style changes ordinary stops independently of line strokes and interchanges',()=>{
  const data=initialise(exampleNetwork()),line=data.lines[0];
  const render=()=>mapContents(data,geometry(data,{}),{fontSize:13,labels:true});
  const transfer=svg=>svg.match(/<g data-station="2"[^]*?<\/g>/)[0];
  const original=render();
  line.stationStyle='Square';
  const square=render();
  assert.match(square,/<rect [^>]*fill="#ffffff" stroke="#000000"/);
  assert.equal(transfer(square),transfer(original));
  assert.equal(square.split('<g data-station=')[0],original.split('<g data-station=')[0]);
  line.stationStyle='Solid';
  assert.match(render(),/<circle [^>]*fill="#2864ed" stroke="#ffffff"/);
  Object.assign(line,line.initial);
  assert.equal(render(),original);
});

test('individual markers override line styles and shared symbols until cleared',()=>{
  const data=initialise(exampleNetwork()),[a,,,d]=data.lines;
  const museum=data.byId.get(3),end=data.byId.get(1);
  const render=()=>mapContents(data,geometry(data,{}),{fontSize:13,labels:true});
  const marker=s=>render().split(`<g data-station="${s.i}"`)[1].split('</g>')[0];
  a.stationStyle='Square';
  const initial=render();
  end.styleOverride={style:'Black dot',source:a.i};
  museum.styleOverride={style:'Solid',source:d.i};
  assert.match(marker(end),/fill="#000000" stroke="#ffffff"/);
  assert.match(marker(museum),new RegExp(`fill="${d.colour}"`));
  assert.match(marker(data.byId.get(2)),/<rect/);
  d.colour='#123456';
  assert.match(marker(museum),/fill="#123456"/);
  d.colour=d.initial.colour;
  museum.styleOverride={style:'Interchange box',source:a.i};
  assert.match(marker(museum),/<rect/);
  museum.styleOverride=end.styleOverride=null;
  assert.equal(render(),initial);
});

test('invalid inputs fail without a partial map',()=>{
  assert.throws(()=>network(1,1),/two distinct/);
  assert.throws(()=>parseNetwork([input([stop(0),{type:'go-to-station'}])]),/coordinates/);
  assert.throws(()=>parseNetwork([input([stop(1),stop(2)]),input([stop(2),{...stop(3),'destination-id':1}])]),/Conflicting/);
});

test('north at top right turns sample shapes and geographic tracks clockwise',()=>{
  const data=initialise(exampleNetwork());
  const [a,b]=data.lines;
  const opts={northRight:true,river:true,labels:true,legend:true,fontSize:15};
  const geo=geometry(data,opts);
  assert.deepEqual(geo.mapBox,{x:0,y:0,w:720,h:1040});
  assert.deepEqual(geo.positions.get(1),[410,86]);
  assert.match(geo.paths.get(a),/^M410 86 L410 188/);
  assert.match(mapContents(data,geo,opts),/translate\(720 0\) rotate\(90\)/);
  assert.ok(geo.legend.every(entry=>entry.x>=720));
  b.routing='Geographic';
  b.track=[[[123,456]]];
  assert.match(geometry(data,opts).paths.get(b),/L264 123/);
  assert.deepEqual(geometry(data,{}).positions.get(1),[86,310]);
});

test('mixed geographic and diagrammatic lines share one station and track paths',()=>{
  const data=initialise(parseNetwork([input([stop(1),stop(2)]),input([stop(2),stop(3)])]));
  const [a,b]=data.lines;
  a.routing='Geographic';
  a.track=[[[70,88]]];
  const geo=geometry(data,{});
  assert.match(geo.paths.get(a),/L70 88/);
  assert.equal(geo.positions.get(2),data.byId.get(2).geo);
  assert.equal(geo.positions.get(3),data.byId.get(3).diagram);
  assert.equal(geo.stops.length,3);
  b.hidden=true;
  assert.equal(geometry(data,{}).stops.length,2);
});

test('grid paths visit all anchors with octilinear segments',()=>{
  const points=[[0,0],[25,130],[70,160],[400,250]];
  const path=diagramPath(points);
  for(const p of points) assert.ok(path.includes(p));
  for(let i=1;i<path.length;i++) {
    const dx=Math.abs(path[i][0]-path[i-1][0]),dy=Math.abs(path[i][1]-path[i-1][1]);
    assert.ok(dx<1e-6 || dy<1e-6 || Math.abs(dx-dy)<1e-6);
  }
});

test('renames, line style, colour and thickness appear safely in export markup',()=>{
  const data=initialise(exampleNetwork()), opts={labels:true,legend:true,fontSize:13};
  const [,other]=data.lines;
  const original=geometry(data,opts).paths.get(other);
  Object.assign(data.lines[0],{name:'Line <a>',colour:'#0102fe',width:12,style:'Dashed',routing:'Geographic'});
  data.stations[0].name='A & B';
  const geo=geometry(data,opts);
  assert.equal(geo.paths.get(other),original);
  const svg=mapContents(data,geo,opts,null);
  assert.match(svg,/Line &lt;a&gt;/);
  assert.match(svg,/A &amp; B/);
  assert.match(svg,/stroke="#0102fe" stroke-width="12" stroke-dasharray/);
  assert.doesNotMatch(svg,/NaN|undefined|<a>/);
});
