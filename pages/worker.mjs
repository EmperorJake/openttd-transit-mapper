import {startRenderer} from './renderer.mjs';

async function initialise() {
  const response = await fetch(new URL('mapper.zip',import.meta.url));
  if (!response.ok) throw Error('Failed to load the mapper bundle.');
  return startRenderer(await response.arrayBuffer());
}

let renderer;
self.onmessage = async ({data: {id,action,payload,save}}) => {
  try {
    renderer ??= initialise().catch(error => {
      renderer = null;
      throw error;
    });
    const request = await renderer;
    const bytes = request(action,payload,save);
    self.postMessage({id,bytes},[bytes.buffer]);
  } catch (error) {
    // Show the last line of a Python traceback in the editor.
    self.postMessage({id,error:error.message.trim().split('\n').at(-1)});
  }
};
