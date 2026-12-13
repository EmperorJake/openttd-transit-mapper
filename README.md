# OpenTTD Transit Mapper

An interactive browser editor for JGR Patch Pack (JGRPP) networks. Both the GitHub Pages and local versions use the same importer, schematic layout, coastline, label placement and grouped legend as [the CLI](cli/json_metro_map.py). The editor starts on a fictional Westbridge network.

## Deploy to GitHub Pages

1. In the repository, go to **Settings → Pages → Build and deployment** and select [GitHub Actions as the source](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages).
2. Push the application and [Pages workflow](.github/workflows/pages.yml) to `main`. Each push builds and tests the editor, then deploys only the generated `_site` directory. You can also run **Deploy Transit Mapper to GitHub Pages** manually from **Actions**.
3. Open the site link in the completed deployment.

The first import downloads about 18 MB of renderer files. A background worker runs the Python mapper in the browser using Pyodide. JSON files and savegames stay on your device. Large saves can require substantial browser memory, and font measurements can shift some labels a few pixels compared with the local renderer.

## Run the local editor

Use Python 3.10 or newer, Pillow, NumPy and a supported TrueType font (preferably DejaVu Sans). From the repository directory, run the following commands if you need a new environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Start the server with `python3 server.py` and open [127.0.0.1:8000](http://127.0.0.1:8000/). Stop it with Ctrl+C. For a different port use `python3 server.py --port 8080`.

Opening [index.html](index.html) directly gives a basic offline JSON preview. Use the Pages build or local server for the full CLI renderer and savegame support.

## Reproduce the Dragon Island map

1. Click **Import files**. Select **Dragon Island Passenger Rail.json**, **Passenger Ferries.json**, **Takumi Tram.json** and **Dragon Island Company Test.sav** together.
2. Enter **Dragon Island** as the map title and click **Import map**.
3. Leave ferry routing on **Diagrammatic** for the illustrated schematic. This matches the CLI's `--schematic-ferries` option. Choose **Map options → Ferry routes → Geographic** for the CLI's traced waterways. Individual ferry services can also be edited separately.
4. Use **Export** for the full PNG or editable SVG. The viewport's zoom and pan do not affect the download.

The equivalent command for the schematic is

```sh
python3 cli/json_metro_map.py "/path/to/Dragon Island Company" \
  --save "/path/to/Dragon Island Company/Dragon Island Company Test.sav" \
  --title "Dragon Island" --schematic-ferries -o dragon-island
```

## Import a network

- **JSON only** — Import one or more JGRPP order lists, group trees or company exports from the same game snapshot. Matching station IDs form interchanges. The mapper combines schedules with the same group path and vehicle type, follows conditional order branches and skips ungrouped schedules. Pass-through destinations do not create station calls.
- **JSON and a save** — The JSON supplies the services, names and stops. A matching JGRPP save supplies terrain, track alignment and navigable waterways. A mismatched or unsupported save produces a warning and leaves the JSON schematic available.
- **Save only** — The editor can also discover grouped rail and road services in a compatible save. Generated town names may be abbreviated or generic. For ferries or exact station names include the JSON exports.

The map uses the CLI's flat orientation. Tile Y increases to the right and tile X increases downwards. The coastline follows the schematic's station and water crossing adjustments. Without a save, no terrain is available.

Use trusted files. Importing replaces the current map. Edits live in the browser tab, so export before reloading or changing games.

The local server listens only on the loopback interface. It uses temporary files during import and retains up to six recently used networks and their derived terrain and route data in memory. Local server uploads are limited to 128 MiB total, including up to 32 MiB of JSON. The decompressed save limit is 1 GiB.

## Edit a map

- Select a route in **Lines** or click a line on the map. Rename it, choose a palette swatch or enter RGB values from 0 to 255. Pick a solid, dashed, dotted, dash-dot or double stroke and a thickness from 1 to 24 map pixels. The legend follows the line edits.
- **Diagrammatic** uses the CLI's aligned stations and shared corridors. **Geographic** uses traced tracks or waterways where available and projected coordinates otherwise. Mixed maps keep shared transfer markers anchored to connecting services.
- Click a station or label, or search **Stations**, to rename a stop across all services. The CLI shows ordinary intermediate road stops as small unlabelled dots. Their names are still available in the station list.
- Use eye buttons or **Filter** to show or hide services by type or nested group. **Apply style to group** copies the selected line's appearance to services of the same type in that group. Imported trains have Metro, Suburban and HSR / Railway presets.
- Drag to pan, scroll to zoom and use the fit button to restore the full view. **Map options** controls labels, the legend, water, badges, background and grid. The thin tram overlay hides tram-only stops when trains are visible.
- **Export size** sets custom dimensions. Clear both dimensions for automatic sizing. Standard exports use the native CLI renderer. Dark mode and optional badges use the browser's SVG rendering. To bound memory use, maps over 18 megapixels use the browser for PNG and scale down automatically unless you set a custom size. SVG keeps its full native size.

## Development

The local editor has no build step. [metro_editor.py](metro_editor.py) adapts editor changes to the shared Python renderer. [mapper.py](mapper.py) contains the bounded save reader and save-only service discovery. The SVG icons are from Lucide, with attribution in [LICENSE-lucide.txt](LICENSE-lucide.txt).

Run the tests with the Python dependencies above and Node.js 18 or newer.

```sh
node tests/network.test.cjs
python3 -m unittest discover -s tests -v
```

### Preview the Pages build

On Ubuntu, use Python 3, curl, Node.js 24 and `fonts-dejavu-core`. Start with an empty or absent `_site` directory. The build downloads and verifies the pinned runtime files and caches them in `.pages-cache`.

```sh
python3 pages/build.py
node tests/pages.mjs
python3 -m http.server --bind 127.0.0.1 --directory _site 8080
```

Open [127.0.0.1:8080](http://127.0.0.1:8080/). The packaged renderer test imports JSON, renames a line and checks the preview and both export formats.
