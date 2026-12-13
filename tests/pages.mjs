// Run against the actual artifact, including the WebAssembly interpreter.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {startRenderer} from '../_site/renderer.mjs';

const site = new URL('../_site/', import.meta.url);
const html = await readFile(new URL('index.html',site),'utf8');
assert.match(html, /id="pages-renderer" src="bridge\.js"/);
for (const [,path] of html.matchAll(/(?:src|href)="(?!data:)([^"]+)"/g)) {
  assert.ok(new URL(path,site).href.startsWith(site.href),path);
  await readFile(new URL(path,site));
}

const request = await startRenderer(new Uint8Array(await readFile(new URL('mapper.zip',site))));
const files = [{name:'route.json',data:{
  'vehicle-type':'train','vehicle-group-name':'Coastal Local',
  orders:[1,2,3,2].map(i=>({
    type:'go-to-station','destination-id':i,'destination-name':'Stop '+i,
    'destination-location':{X:10*i,Y:20+i}
  }))
}}];
const decode = bytes => new TextDecoder().decode(bytes);
const network = JSON.parse(decode(request('import',files,null)));
assert.equal(network.stations.length,3);
assert.equal(network.lines.length,1);
const state = {project:network.project,title:'Test map',lines:{0:{name:'Edited line'}}};
for (const format of ['preview','svg','png']) {
  const bytes = request('render',{...state,format});
  assert.ok(bytes instanceof Uint8Array);
  if (format==='png') assert.deepEqual([...bytes.slice(0,4)],[137,80,78,71]);
  else assert.match(decode(bytes),/>Edited line<\/text>/);
}
const trimmed = decode(request('render',{...state,format:'svg',hiddenStations:[1],stationLabels:{2:false}}));
assert.doesNotMatch(trimmed,/data-station-id="1"|>Stop 2<\/text>/);
assert.match(trimmed,/data-station-id="2"/);
console.log('Packaged mapper imported JSON, edited a line and stations and rendered preview, SVG and PNG.');
