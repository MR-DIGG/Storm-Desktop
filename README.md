# ⚡ Storm

Storm is a desktop shell for Windows 10 and 11. While it runs, it hides the Windows taskbar and desktop and
replaces them with:

- **A live weather scene** as the desktop: rain, snow, sleet, hail, fog, lightning, clouds, sun, moon and stars,
  with day, dusk and night skies. It can follow the real weather (via [Open-Meteo](https://open-meteo.com)).
- **The Hive**, a honeycomb app launcher in the center of the screen that takes the place of the taskbar.
- **The Storm Controller**, a small panel for changing the weather by hand.

Exiting Storm restores normal Windows exactly as it was.

## Download

GitHub builds `Storm.exe` automatically whenever the code changes. No Python is needed.

1. Download **`Storm.exe`** from the latest [release](../../releases/latest).
2. Put it in a folder of its own (with the `assets` folder next to it for Storm's icon) and double-click it.

Storm keeps its settings in `storm.json` next to the exe, so replacing the exe with a newer one keeps your layout.
Exit Storm before replacing it.

**To exit:** click the ⏻ hexagon, use the Storm menu, or press **Ctrl+Alt+Shift+Q**.
If the taskbar ever stays hidden, run `Storm.exe --restore` or `scripts\restore_windows.bat`. A watchdog process
also restores it automatically if Storm crashes.

## Features

### The Hive
- Each hexagon is an app; the center hexagon shows the time and weather and opens the Storm menu.
- **Click** an app to open it, switch to it, or minimize it. **Shift+click** opens a new window.
  **Middle-click** closes its windows.
- A glowing rim shows which apps are open. Open apps that aren't pinned appear too.
- **Your apps are imported automatically:** taskbar pins and every Start Menu program, including Microsoft Store
  apps, sorted into groups such as *Games*, *Media & Creative* and *Dev & Terminal*.
- **Drag to arrange:** drop on an empty cell to move, on another app to make a group, or on a group to add to it.
  Drag an open app, or a file or shortcut from Explorer, onto the grid to pin it.
- Box-select or Ctrl+click several hexagons to move, group or remove them together.
- Right-click any hexagon to rename it, change its icon, move it between groups or remove it.
- Press **Ctrl+Alt+Space** or push the mouse into the bottom edge of the screen to bring the Hive above your
  windows.
- **Double-click the center** to see background and tray apps, reopen them or quit them.
- **Storm's tray icon** sits by the Windows clock while Storm runs (you see it whenever the taskbar is showing).
  Click it to bring up the Hive; right-click for Layouts, Reload Storm and Exit Storm.
- **Saved layouts:** *Layouts* (in the tray icon's menu, or *Storm menu → Hive → Layouts*) saves the whole Hive
  under a name and loads it back later. Loading keeps the layout you had as *Undo last load*. Layouts are files in
  the `layouts` folder next to Storm.exe; *Open layouts folder* shows them.

### Weather
- **Live weather** matches the scene to current conditions, checked hourly, including wind direction and the real
  sunrise and sunset.
- Presets (Drizzle, Thunder, Blizzard, Starry night…), sliders for every layer, custom sky colors, and an option to
  run the weather over your own image, GIF or video wallpaper.
- Animation pauses while a maximized or fullscreen window covers the desktop, to save CPU.

### Windows integration
- The real taskbar comes back while any window is maximized and hides again afterwards.
- **Starts with Windows** (on by default; turn it off in the Storm menu under *Start Storm with Windows*), and
  quick access to Start, Run, Explorer, Settings and Task Manager.
- Storm covers the primary monitor; other monitors keep the normal desktop.

### Truly
Truly is Ian's offline assistant. Storm works with her in two ways:

- **Storm opens Truly** a few seconds after it starts, minimized and without taking focus, unless she's already
  running. Her hexagon in the Hive lights up; click it to bring her window up. Storm looks for `Truly.exe` in a
  `Truly` folder beside Storm's own folder (`Projects\Truly`); set `truly.path` in `storm.json` if it's elsewhere,
  or `truly.open_on_start` to `false` to stop this.
- **Truly can use Storm's commands.** Storm writes `connections\storm\truly-connection.toml` into Truly's folder
  (with a random secret made on this PC) and answers her on `http://127.0.0.1:47650` while it runs. Ian switches
  the connection on in Truly's dashboard (Tools → Connected apps). Storm doesn't start for Truly: she uses it only
  while it's open.

| Command | What it does | Effect |
|---|---|---|
| `status` | How Storm is doing: open apps, live weather, the scene, start-with-Windows | looks |
| `list_apps` | Hive apps by group, and which are open | looks |
| `list_open_windows` | Every open app window | looks |
| `get_weather` | The latest real weather for Mukilteo, and what the scene shows | looks |
| `open_app` (name) | Opens a Hive app, or brings it forward if it's open | adds |
| `pin_app` (name, target, args) | Adds a new hexagon | adds |
| `switch_to_app` (name) | Brings an open app to the front | changes |
| `minimize_app` (name) | Minimizes an app's windows | changes |
| `show_hive`, `hide_hive` | Brings the Hive up over the windows, or puts it back | changes |
| `set_weather` (preset) | Switches the scene to a preset (turns live weather off) | changes |
| `live_weather` (on) | Live weather on or off | changes |
| `show_controller` (show) | Shows or hides the Storm Controller | changes |
| `rename_app` (name, new_name) | Renames a hexagon | changes |
| `start_with_windows` (on) | Start Storm with Windows on or off | changes |
| `reload_storm` | Reloads settings and redraws the Hive | changes |
| `exit_storm` | Closes Storm and brings back normal Windows | changes |
| `close_app` (name) | Asks an app's windows to close | removes |
| `unpin_app` (name) | Removes a hexagon (the app stays installed) | removes |

Truly runs *looks* and *adds* straight away, asks Ian before *changes* until he says "always", and asks every
time before *removes*. Storm's connection says it uses the internet, because live weather comes from Open-Meteo.

## Configuration

Storm saves every change to **`storm.json`** next to the exe. Each Hive entry looks like:

```json
{ "name": "Steam", "target": "C:\\Program Files (x86)\\Steam\\steam.exe", "icon": "", "match": ["steam.exe", "steamwebhelper.exe"] }
```

| Key | Meaning |
|---|---|
| `name`, `target`, `icon` | Label, program or file to launch, and an optional icon file |
| `args`, `cwd` | Command-line arguments and start folder |
| `match` | Process names that count as "this app is open" |
| `match_title`, `title_exe` | Match by window title instead (for Python, Java or WSL apps), optionally limited to certain programs |
| `fallback` | What to launch if `target` doesn't exist |

Other sections: `weather` (`place`, `lat`, `lon`, `units`, `live`), `storm` (scene settings, including `fps`),
`behavior` (including `start_with_windows`) and `truly` (`open_on_start`, `minimized`, `path`, `connect`).

Storm rewrites `storm.json` when it exits, so edit it from the Storm menu (*Edit storm.json*, then *Reload*).
To add apps from outside while Storm runs, write them to `storm.add.json` as `{"items": [ ... ]}`; Storm adds them
on the next start or reload.

Storm writes `storm.json` straight to disk on every save and keeps the version before it as
`storm.last-good.json`. If `storm.json` is ever empty or damaged (for example after a power cut), Storm loads
`storm.last-good.json` instead of starting with a fresh layout, and keeps the damaged file as `storm.broken.json`.

## Build from source

Requires Windows and Python 3.10 or newer.

```bat
python -m pip install -r requirements.txt
python storm.py                 :: run with a console so errors show
scripts\build_exe.bat           :: build dist\Storm.exe with PyInstaller
```

Errors are written to `storm.log`. `scripts\run_storm.bat` runs Storm without a console, and
`scripts\make_storm_shortcut.bat` creates a `Storm.lnk` you can pin to the taskbar.

## Repository layout

| Path | Contents |
|---|---|
| `storm.py` | The application |
| `truly_link.py` | Truly connection helper (same file as in the Storm Toolkit) |
| `scripts/` | Run, build, restore and shortcut helpers for Windows |
| `assets/` | Storm's icon |
| `icons/` | Icons for bundled project-app pins (SVG sources in `icons/src/`) |
| `.github/workflows/` | Checks, and the `Storm.exe` build and release |

See [CHANGELOG.md](CHANGELOG.md) for history.

## License

MIT. See [LICENSE](LICENSE).
