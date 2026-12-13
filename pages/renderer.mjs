// This module lives beside runtime/ in the generated Pages artifact.
import {loadPyodide} from './runtime/pyodide.mjs';

export async function startRenderer(archive) {
  const python = await loadPyodide();
  await python.loadPackage(['numpy','pillow']);
  python.unpackArchive(archive,'zip');
  const backend = python.pyimport('backend');
  return (action, payload, save) => {
    const result = backend.request(action, JSON.stringify(payload), save ?? new Uint8Array());
    try {
      return result.toJs();
    } finally {
      result.destroy();
    }
  };
}
