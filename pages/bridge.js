// Loaded only by the static build. Start Python on the first file import.
let mapperWorker;
let nextRequest = 0;
const pending = new Map();

function createMapperWorker() {
  const worker = new Worker('worker.mjs',{type:'module'});
  worker.onmessage = ({data: {id,bytes,error}}) => {
    const {resolve,reject} = pending.get(id);
    pending.delete(id);
    if (error) reject(Error(error));
    else resolve(bytes);
  };
  worker.onerror = () => {
    worker.terminate();
    mapperWorker = null;
    for (const {reject} of pending.values()) reject(Error('Could not load the browser renderer. Please retry.'));
    pending.clear();
  };
  return worker;
}

async function pagesMapperRequest(action,payload,file) {
  const save = file ? new Uint8Array(await file.arrayBuffer()) : null;
  mapperWorker ??= createMapperWorker();
  const id = ++nextRequest;
  const bytes = await new Promise((resolve,reject) => {
    pending.set(id,{resolve,reject});
    mapperWorker.postMessage({id,action,payload,save},save ? [save.buffer] : []);
  });
  const mime = action==='import' ? 'application/json' :
    payload.format==='png' ? 'image/png' : 'image/svg+xml';
  return new Response(bytes,{headers:{'Content-Type':mime}});
}
