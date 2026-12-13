"""Local transit map editor. Run with python3 server.py."""
import argparse
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import logging
from threading import Lock

from metro_editor import load_project

ROOT = Path(__file__).resolve().parent
ASSETS = {
    "index.html": "text/html", "styles.css": "text/css",
    **{file: "text/javascript" for file in
       ("icons.js", "network.js", "sample.js", "map.js", "app.js")},
}
FORMATS = {"preview": "image/svg+xml", "svg": "image/svg+xml", "png": "image/png"}
# The evidence contains a terrain mask and computed paths. Retain only the
# most recent maps, with no raw save or JSON uploads left on disk.
projects = OrderedDict()
render_lock = Lock()


class Handler(BaseHTTPRequestHandler):
    def send_data(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime if mime=="image/png" else mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        file = self.path.split("?")[0][1:] or "index.html"
        if file not in ASSETS:
            return self.send_error(404)
        self.send_data(200, ASSETS[file], (ROOT / file).read_bytes())

    def do_POST(self):
        if self.path not in ("/api/import", "/api/render"):
            return self.send_error(404)
        host = self.headers.get("Host", "")
        if host.split(":")[0] not in ("localhost", "127.0.0.1") or (
                self.headers.get("Origin", f"http://{host}") != f"http://{host}"):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            size = int(self.headers.get("X-Manifest-Bytes", -1))
            if not 0 < size <= length <= 128 << 20 or size > 32 << 20:
                raise ValueError("Invalid request or file too large (128 MiB total, 32 MiB JSON).")
            manifest = json.loads(self.rfile.read(size))
            save = self.rfile.read(length - size)
            with render_lock:
                if self.path == "/api/import":
                    project = load_project(manifest, save)
                    key = secrets.token_urlsafe()
                    projects[key] = project
                    if len(projects) > 6:
                        projects.popitem(last=False)
                    result = json.dumps(dict(project=key, **project.describe())).encode()
                    mime = "application/json"
                else:
                    key = manifest["project"]
                    if key not in projects:
                        raise ValueError("This map session expired. Import the files again.")
                    projects.move_to_end(key)
                    output = manifest["format"]
                    mime = FORMATS[output]
                    result = projects[key].render(manifest, output)
        except (ValueError, EOFError, RuntimeError) as exc:
            return self.send_data(400, "text/plain", str(exc).encode())
        except Exception:
            logging.exception("Unsupported map data or layout error")
            return self.send_data(400, "text/plain", b"Could not map these files. Check the game version and selected services.")
        try:
            self.send_data(200, mime, result)
        except (BrokenPipeError, ConnectionResetError):
            pass  # Browser cancelled a pending render.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", options.port), Handler) as http:
        print(f"Transit Mapper is running at http://127.0.0.1:{http.server_port}", flush=True)
        http.serve_forever()
