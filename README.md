# OpenTTD Transit Mapper

Create and edit transit maps in your browser from OpenTTD games using JGR’s Patch Pack (JGRPP). The editor shares its layout engine with the [CLI mapper](cli/json_metro_map.py).

Choose **Import files** and select one or more JGRPP order JSON exports from the same game. Add a matching `.sav` file for coastlines and more accurate routes.

## Features

- Switch individual lines between diagrammatic and geographic routing.
- Choose **Map options → North → Top right** to rotate the map 90° clockwise. Labels and the legend stay upright. **Top left** is the default.
- Rename lines and stations. Choose preset colours or enter RGB values, then adjust line style and thickness.
- Choose a marker style for each line and override it at individual stops or interchanges.
- Filter services by type or group and apply styles to a whole group.
- Automatically arrange parallel lines, interchanges, station labels and a grouped legend.
- Export the full map as a PNG image or editable SVG.

## Station settings

Select a line and open **Stations**. The eye button hides a stop only on that line. Other lines still serve the station. Hiding a terminus shortens the selected line to its next visible stop. Lines with fewer than two visible stops disappear.

Choose **Station style** to change just that marker, including its interchange symbol. **Default** restores the line style or automatic interchange. Coloured markers follow the line selected when you set the override.

Names, labels and marker styles are shared across lines. Choose **Auto**, **Show** or **Hide** for each label, including tram stops. Via orders, waypoints and buoys start hidden and can be revealed per line.

## Current limitations

- Company imports skip ungrouped schedules.
- Save-only imports cover grouped rail and road services and may use generic station names. Include JSON exports for ferries and accurate names.
- Geographic routes fall back to station coordinates where the mapper cannot trace a path.
- Edits last only in the current tab. Export before reloading or importing another map.
- PNG exports above 18 megapixels scale down by default. SVG preserves the full map size.

## Run locally

Use Python 3.10+ and a TrueType font such as DejaVu Sans.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 server.py
```

Open [localhost:8000](http://127.0.0.1:8000/). Opening `index.html` directly provides only a basic JSON preview.

## GitHub Pages

Select **GitHub Actions** under **Settings → Pages**. The [deployment workflow](.github/workflows/pages.yml) runs on pushes to `main` or manually from **Actions**.

The first import downloads about 18 MB. Files stay on your device. Large saves can strain browser memory, and label spacing may differ slightly from the local renderer.
