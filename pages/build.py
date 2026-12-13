"""Package only the files needed to run the editor on a static host."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
VERSION = "314.0.8"
CDN = f"https://cdn.jsdelivr.net/pyodide/v{VERSION}/full/"
CORE = {
    "pyodide.mjs": "1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70",
    "pyodide.asm.mjs": "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
    "pyodide.asm.wasm": "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
    "python_stdlib.zip": "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
    "pyodide-lock.json": "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010",
}
ASSETS = ("styles.css", "app.js", "map.js", "network.js", "icons.js", "sample.js",
          "LICENSE", "LICENSE-lucide.txt")
MODULES = ("mapper.py", "metro_editor.py", "cli/__init__.py", "cli/json_metro_map.py",
           "cli/metro_save.py", "cli/openttd_transit_mapper_revised.py")


def runtime_files(cache, output):
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir()

    def copy(name, digest):
        source = cache / name
        if not source.exists() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            subprocess.run(["curl", "--fail", "--location", "--retry", "3", "--silent",
                            "--show-error", CDN + name, "-o", str(source)], check=True)
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {name}")
        shutil.copyfile(source, output / name)

    for name, digest in CORE.items():
        copy(name, digest)
    packages = json.loads((output / "pyodide-lock.json").read_text())["packages"]
    for name in ("numpy", "pillow"):
        package = packages[name]
        copy(package["file_name"], package["sha256"])


def build(site, cache):
    # Require an empty directory so unrelated local files cannot be published.
    site.mkdir(parents=True, exist_ok=True)
    if any(site.iterdir()):
        raise ValueError(f"Choose an empty site directory: {site}")
    runtime_files(cache, site / "runtime")
    for file in ASSETS:
        shutil.copyfile(ROOT / file, site / file)
    for file in ("bridge.js", "worker.mjs", "renderer.mjs"):
        shutil.copyfile(ROOT / "pages" / file, site / file)

    html = (ROOT / "index.html").read_text(encoding="utf-8")
    html = html.replace("</head>", '  <script id="pages-renderer" src="bridge.js"></script>\n</head>')
    (site / "index.html").write_text(html, encoding="utf-8")
    with ZipFile(site / "mapper.zip", "w", compression=ZIP_DEFLATED) as bundle:
        for path in MODULES:
            bundle.write(ROOT / path, path)
        bundle.write(ROOT / "pages" / "backend.py", "backend.py")
        fonts = Path("/usr/share/fonts/truetype/dejavu")
        license_file = Path("/usr/share/doc/fonts-dejavu-core/copyright")
        if not fonts.exists():
            fonts = Path("/usr/share/fonts/TTF")
            license_file = Path("/usr/share/licenses/ttf-dejavu/LICENSE")
        for font in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
            bundle.write(fonts / font, font)
        bundle.write(license_file, "LICENSE-dejavu.txt")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, default=ROOT / "_site")
    parser.add_argument("--cache", type=Path, default=ROOT / ".pages-cache")
    args = parser.parse_args()
    build(args.site, args.cache)
