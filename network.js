// JGRPP exports can contain a company, a group tree, or a single order list.
function parseNetwork(files) {
  const stations = new Map(), lines = [], warnings = [];
  let skipped = 0;

  function readOrderList(item, hierarchy, filename) {
    const data = item['order-data'] || item;
    if (!Array.isArray(data.orders)) return;
    const stops = [], calls = new Set(), viaKinds = Object.create(null);
    for (const order of data.orders) {
      if (!['go-to-station', 'go-to-waypoint', 'go-to-buoy', 'buoy'].includes(order.type)) continue;
      const { X, Y } = order['destination-location'] || {};
      if (![X,Y].every(n => Number.isFinite(n) && Math.abs(n) <= 1e6)) {
        throw Error(filename + ' contains a destination without valid tile coordinates.');
      }
      const id = order['destination-id'] ?? (X + ',' + Y);
      if (!['number','string'].includes(typeof id)) throw Error('Invalid destination ID in ' + filename);
      const role=order.type==='go-to-station' ? (order['stopping-pattern']?.includes('via')?'Via':null) :
        order.type==='go-to-waypoint' && data['vehicle-type']!=='ship' ? 'Waypoint' : 'Buoy';
      const station = {id, name: String(order['destination-name'] || (role || 'Station')+' '+id), x:Y, y:X};
      const existing = stations.get(id);
      if (existing && (existing.x !== station.x || existing.y !== station.y)) {
        throw Error('Conflicting locations for ' + station.name + '. Choose exports from the same game.');
      }
      if (role) viaKinds[id]=role;
      else calls.add(id);
      stations.set(id, station);
      if (stops.at(-1) !== id) stops.push(id);
    }
    if (calls.size < 2) {
      skipped++;
      return;
    }
    // Remove a symmetric return journey, including returns starting mid-route.
    const closed = stops.length > 2 && stops[0] === stops.at(-1);
    if (closed) stops.pop();
    let symmetric = false;
    const n = stops.length, half = n/2;
    if (n % 2 === 0) {
      for (let start=0; start<half; start++) {
        let j=1;
        while (j<half && stops[(start+j)%n] === stops[(start+n-j)%n]) j++;
        if (j === half) {
          symmetric = true;
          stops.splice(0,n,...stops.concat(stops).slice(start,start+half+1));
          break;
        }
      }
    }
    if (closed && !symmetric) stops.push(stops[0]);
    const path = data['nested-vehicle-group-names']?.slice().reverse() || hierarchy;
    const name = data['vehicle-group-name'] || path.at(-1) ||
      [stations.get(stops[0]).name, stations.get(stops.at(-1)).name].join(' – ');
    const mode = data['vehicle-type'] || 'train';
    for (const id of calls) delete viaKinds[id];
    lines.push({name:String(name), group:path.slice(0,-1).map(String), mode:mode === 'road' ? 'tram' : mode, stops, calls:[...calls],viaKinds});
  }

  function walk(node, path, filename) {
    if (Array.isArray(node)) return node.forEach(child => walk(child,path,filename));
    if (!node || typeof node !== 'object') return;
    const group = node['group-name'] ? [...path, node['group-name']] : path;
    if (node.orders || node['order-data']) readOrderList(node, group, filename);
    for (const key of ['orderlists','ungrouped','children','groups']) {
      if (Array.isArray(node[key])) walk(node[key], group, filename);
    }
  }

  for (const {name,data} of files) {
    const before = lines.length;
    walk(data, [], name);
    if (before === lines.length) throw Error(name + ' has no routes with two distinct stations. Select JGRPP order exports.');
  }
  if (skipped) warnings.push(skipped + ' order lists with fewer than two stations were skipped.');
  const used = new Set(lines.flatMap(line => line.stops));
  return {lines, stations:[...stations.values()].filter(s => used.has(s.id)), warnings};
}

async function importNetwork(files) {
  const manifests = [], saves = files.filter(f => /\.sav$/i.test(f.name));
  if (saves.length > 1) throw Error('Choose only one savegame.');
  for (const file of files) {
    if (saves.includes(file)) continue;
    if (!/\.json$/i.test(file.name)) throw Error('Choose JSON or SAV files.');
    try {
      manifests.push({name:file.name, data:JSON.parse(await file.text())});
    } catch {
      throw Error(file.name + ' is not valid JSON.');
    }
  }
  let network;
  if (location.protocol==='file:') {
    if (saves.length) throw Error('Run python3 server.py and open http://127.0.0.1:8000 for savegames.');
    network=parseNetwork(manifests);
    network.warnings.push('Basic preview only. Open the local server for the CLI layout.');
  } else {
    const response=await mapperRequest('import',manifests,saves[0]);
    network=await response.json();
  }
  const stem=(saves[0] || files[0]).name.replace(/\.[^.]+$/,'');
  network.name=manifests[0]?.data?.['company-name'] || stem;
  return network;
}

async function mapperRequest(action,payload,save) {
  if (document.getElementById('pages-renderer')) {
    // Never send files to an HTTP endpoint if the static renderer failed to load.
    if (typeof pagesMapperRequest!=='function') throw Error('Could not load the browser renderer. Reload the page and try again.');
    return pagesMapperRequest(action,payload,save);
  }
  const manifest = new Blob([JSON.stringify(payload)]);
  const response = await fetch('/api/'+action, {
    method:'POST', body:save ? new Blob([manifest,save]) : manifest,
    headers:{'X-Manifest-Bytes':manifest.size}
  });
  if (response.status===400) throw Error(await response.text());
  if (!response.ok || response.headers.get('content-type')?.includes('text/html')) {
    throw Error('Open the editor using python3 server.py at http://127.0.0.1:8000.');
  }
  return response;
}
