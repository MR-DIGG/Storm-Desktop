# ⚡ Storm

Storm is a desktop shell for Windows 10/11. While it runs, the Windows taskbar and desktop are gone, and so are desktop icons, the clock and the dock. What's left is:

- **A live 2D weather scene** as the desktop: rain, snow, sleet, hail, fog, lightning, drifting clouds, sun, moon and stars, with day, dusk and night skies.
- **The Hive**, a honeycomb of hexagons in the **dead center of the screen**. It replaces the taskbar: each hexagon launches an app and lights up while that app is open. The center hexagon shows the time and the current weather in Mukilteo.
- **The Storm Controller**, a small panel that changes the weather live. It can minimize to a small hexagon, or follow the **real weather in Mukilteo, WA**.

**Exit Storm:** use the ⏻ hexagon in the Hive, the menu, or **Ctrl+Alt+Shift+Q**. Normal Windows comes back exactly as it was.

---

## Run it

**The easy way (no Python needed):** GitHub builds **`Storm.exe`** automatically every time the code changes.

1. Open the repo's **Releases** page and download **`Storm.exe`** from the latest release.
2. Put it in your Storm folder, next to `storm.json` and the `assets` folder, replacing the old one.
3. Double-click `Storm.exe`, or use `Storm.lnk` (below).

Storm keeps `storm.json`, `storm.log` and `storm.add.json` next to `Storm.exe`, so your layout carries over when you swap in a new exe. Exit Storm before replacing the exe.

**Running from source:** install **Python 3.10 or newer** from python.org (tick "Add python.exe to PATH"), then double-click **`run_storm.bat`**. The first time, it installs PySide6, the only dependency. `build_exe.bat` builds `dist\Storm.exe` locally the same way GitHub does.

Your existing `storm.json` is upgraded automatically. Your pinned apps and their order carry over to the Hive.

## Pin Storm to the taskbar

Use **`Storm.lnk`** in the Storm folder (the hexagon-and-lightning icon):

- **Windows 11:** right-click `Storm.lnk` → *Show more options* → **Pin to taskbar**, or drag it onto the taskbar. *Pin to Start* works the same way.
- Clicking the pin starts Storm with no console window.
- If Storm is **already running**, clicking it again brings up the Hive over your apps. The real taskbar shows whenever a window is maximized, so the pin is a quick way back to your apps.
- Storm has its own taskbar identity, so it never gets lumped together with your other Python apps (Dusk, Carmel, Cinéma…).

How it works: `Storm.lnk` starts **`Storm.exe`** when it's in the folder. Without the exe, it runs **`Storm.vbs`**, a tiny silent launcher that finds `pythonw.exe` and starts `storm.py`. The icon is `assets\storm.ico`. If the shortcut ever stops working (say you move the Storm folder), double-click **`make_storm_shortcut.bat`** to rebuild it, then pin the new one.

## The Hive

The Hive is a honeycomb in the dead center of the screen. The **core** hexagon (time and weather) always stays in the exact middle. Everything else lives on a hex grid you can rearrange freely.

| | |
|---|---|
| **Core** | Shows the time and current weather (green dot = Live weather on). Click it for the Storm menu. Hovering any other hexagon shows its name here. |
| **App hexagons** | Your pins and project apps, plus any open app that isn't pinned. |
| **Group hexagons** | Mini icons of the apps inside, with a count. Click one and its apps bloom out into the surrounding hexagons (ring 1 holds 6; bigger groups add more rings). Click an app to launch it. Click the group again, or click anywhere empty, to fold it back up. |
| **Glowing rim / dots** | The app (or something in the group) is open; dots show how many windows. |
| **⏻ hexagon** | Exit Storm. It can be moved too. |
| **Honeycomb walls** | Thick, soft walls branch off the edges of your hexagons and fade out into the background, so the cluster looks like part of a larger comb. Each hexagon isn't outlined on its own. While you drag, the walls around the cursor light up to show where you'll drop. |

**Rearranging, by dragging any hexagon:**
- Drop on an **empty cell** to move it there; neighbours slide smoothly.
- Drop an app on **another app** to **make a group** (yellow outline, "make group"). Right-click the new group to rename it.
- Drop an app on a **group** to **add it** (green outline, "add to group").
- Drop a group on anything to **swap places**.
- Drag an app **out of an open group** onto an empty cell to take it out, or onto another group to move it there.
- Drag an **open app that isn't pinned** onto the grid to pin it there.
- Drop **files or shortcuts from Explorer** onto any cell to pin them at that spot (or into the group you drop them on).
- The core can't be moved, and nothing can be dropped on it.

**Selecting several at once:**
- **Drag a box** on empty space to select every hexagon whose center it covers. Hold **Ctrl** or **Shift** while starting the box to add to what's already selected.
- **Ctrl+click** a hexagon to add it to the selection or remove it.
- Selected hexagons get a dashed outline and a ✓. The core says how many are selected.
- **Drag any selected hexagon** to move the whole selection together, keeping its shape. A count badge rides on the stack. If a destination cell is taken, that hexagon goes to the nearest free cell.
- Drop the selection on an **app** to make one group of all of them. Drop it on a **group** to add them all to it. A selected group brings its apps along.
- Apps selected inside an open group can be dragged out together, or onto another group.
- **Right-click a selected hexagon:** *Group N selected*, *Move N selected to group ▸*, *Take selected out of their group*, *Remove N selected from hive*, *Select all*, *Clear selection*.
- **Keys:** **Ctrl+A** selects all, **Ctrl+G** groups the selection, **Delete** removes it from the Hive (asks first; the programs themselves aren't touched), **Esc** clears it. A plain click on empty space also clears it.

**Right-click:**
- **An app:** its windows, open/new window, rename, change icon, *Move to group ▸* (any group, or a new one), *Take out of group*, remove from the Hive, close windows.
- **A group:** open/close, rename, *Ungroup* (spreads its apps onto the grid), remove the group and its apps.
- **The core or empty space:** the Storm menu.

**Start Menu programs.** The first time this version runs, Storm adds every program in your Start Menu, sorted into groups: *Games, Internet & Chat, Media & Creative, Dev & Terminal, Office & Notes, Windows & System* and *Apps*. This includes Store apps such as Calculator and Spotify (read with Windows' own Get-StartApps, along with their real icons). Uninstallers, readmes, help files, web links, Startup items and shortcuts to programs that no longer exist are skipped. So are apps you've already pinned. The core announces how many were added. To pick up newly installed programs later, use Storm menu → *Hive ▸ Import Start Menu programs* (it only adds new ones). *Hive ▸ New empty group* makes a group to fill by hand.

**Mouse:**
- **Click** an app to launch it, switch to it, or minimize it (several windows: clicks cycle through them).
- **Shift+click** opens a new window.
- **Middle-click** closes that app's windows.

**Getting to the Hive while apps cover it.** There's no taskbar, so the Hive can rise above your windows:
- press **Ctrl+Alt+Space** (if another app already owns that shortcut, Storm uses **Ctrl+Alt+H** instead and notes it in `storm.log`), or
- push the mouse into the **bottom edge** of the screen (the middle part) for a moment.

The screen dims and the Hive appears on top. Click an app to go to it. Press **Esc**, or click outside the Hive, to close it. The bottom-edge trigger doesn't fire during fullscreen games or video, and you can turn it off under Hive menu → *Summon by pushing the mouse into the bottom edge*.

## Background apps: double-click the core

**Double-click the core hexagon** (the clock) to open a small popup listing everything running in the background, like the little icons next to the clock on the normal taskbar. (A single click on the core still opens the Storm menu, after a short pause.) It also opens from Storm menu → *Background apps…*.

- **What's listed:**
  - Every program that has a tray icon and is running right now (Discord, Steam, OBS, PowerToys, Windows Security…), with its real tray icon. Windows 11 keeps that list; Storm matches it against running programs.
  - Hive apps you've marked for the popup. **Dusk**, **Ward** and **Mono** are marked: they hide when you close their panels but have no tray icon of their own.
- Each row shows whether the app has windows open, is minimized, or is hidden **in the background**.
- **Click a row** to bring the app back. Its hidden window is shown again; if it has none, the program is started again, which makes most tray apps open their window. Dusk, Ward and Mono are reopened the way they're built to be, by launching them again (which brings their panel back).
- **✕ on a row** (or middle-click) **quits** it. Storm closes its windows first. If it's still running 3 seconds later, Storm ends it, unless it has popped up a question such as "save changes?", in which case that question is brought forward and the app is left running.
- **Right-click a row:** *Open*, *Quit*, *Force quit now*, *Open file location*, *Pin to Hive*, *Hide from this list*.
- **Footer:** *Quick settings* (Wi-Fi, sound, battery: Win+A), *Notifications* (Win+N), *Task Manager*.
- To add any Hive app to the popup, right-click it and tick **Show in Background apps**. The list refreshes every 2 seconds while open.

What it can't do: Storm can't open a tray icon's own right-click menu (Windows only gives those to the real taskbar). For those, show the app's window, or briefly maximize something so the real taskbar comes back.

## The real taskbar comes back for maximized windows

While **any window is maximized**, Storm shows the normal Windows taskbar again. Maximized windows resize to stop just above it, as they would in normal Windows. Once nothing is maximized (everything is restored to normal size, minimized or closed), the taskbar hides again within about half a second. The Hive and the weather keep running the whole time.

The bottom-edge Hive summon is turned off while the taskbar is showing, so reaching for the taskbar doesn't trigger it. You can turn this behavior off under center menu → *Show Windows taskbar when a window is maximized*.

## The Storm Controller

- **–** minimizes it to a small ⚡ hexagon you can drag anywhere. Click the hexagon to bring the panel back.
- **✕** hides it completely. Bring it back from the Hive's center menu or by right-clicking the desktop.
- Drag the panel by its header to move it. It remembers its position, tab and minimized state.

**⛅ Live weather.** This button makes the scene match the **current weather in Mukilteo, WA**:
- The weather comes from [Open-Meteo](https://open-meteo.com), which is free and needs no account or API key.
- Storm checks once when it starts and then **every hour**. ⟳ checks right away.
- The panel shows temperature, conditions, wind, when it last updated and when it will check next.
- If your PC is offline, Storm retries every 10 minutes and keeps the last reading.
- Touching a preset or slider switches Live weather off, so your own changes stick. Press the button again to go back to the real weather.

How real conditions become the scene:

| Real weather | Scene |
|---|---|
| Clear, mainly clear, partly cloudy, overcast | Cloud cover follows the real %; sun by day, moon and stars at night |
| Drizzle / rain / showers | Fine, light rain for drizzle, up to heavy rain; the measured rain rate can push it heavier |
| Snow, snow showers, snow grains | Snow, heavier as the snowfall is heavier |
| Freezing drizzle or rain | Sleet |
| Thunderstorm | Lightning and dark clouds; **hail** when the forecast includes hail |
| Fog / rime fog, high humidity | Fog bank / mist |
| Wind speed and direction | Rain slant and cloud drift. A west wind blows things to the right. |
| Time of day | **Auto sky:** day, dusk (around Mukilteo's actual sunrise and sunset) or night |

**Tabs:**
- **Presets:** Drizzle, Downpour, Thunder, Hurricane, Snow, Blizzard, Sleet, Hail, Sunny, Partly cloudy, Starry night, Fog bank.
- **Tune:**
  - **Precipitation type:** Rain, Snow, Sleet or Hail.
  - **Sliders:** amount, speed, length, wind, depth, clouds, drift, shade, fog, lightning and brightness.
  - **Toggles:** splashes and visible bolts.
  - **Strike ⚡** fires lightning on demand.
- **Sky:**
  - Choose Auto, Day, Dusk, Night or Custom.
  - Turn the sun, moon and stars on or off.
  - Pick your own Sky, Horizon and Rain colors (picking a sky color switches to Custom).
  - "Weather over my wallpaper" runs the weather on top of your own image, GIF or video.
  - Reset and Surprise me (random weather and colors).

**CPU use.** The weather and Hive stop animating while a maximized or fullscreen app covers the desktop. Wallpaper GIFs and videos pause too. The scene runs at 30 fps; lower `storm.fps` in `storm.json` to use less CPU.

## Right-click the desktop / click the Hive's center

- Live weather
- Storm controller
- Show Windows taskbar when a window is maximized
- Wallpaper (live scene, image/GIF/video, slideshow folder, fit)
- Hive options:
  - show open apps that aren't pinned
  - bottom-edge summon
  - cell size
  - re-import Windows taskbar pins
- Windows Start menu, Run…, File Explorer, Settings, Task Manager
- Start Storm with Windows
- Edit storm.json, Reload, Exit

## Getting Windows back

Storm has three separate ways to restore Windows:

1. **Normal exit:** ⏻, the menu, or **Ctrl+Alt+Shift+Q**.
2. **Watchdog:** a tiny hidden process restores the taskbar and desktop if Storm crashes or is killed.
3. **Manual:** `restore_windows.bat`. If something is still wrong, it offers to restart Explorer.

## Config: `storm.json`

Storm saves every change to `storm.json` automatically. You can also edit it by hand (center menu → *Edit storm.json*, then *Reload Storm*).

- `weather`: `place`, `lat`, `lon` (Mukilteo is 47.9445, -122.3046), `units` (`"fahrenheit"` or `"celsius"`), `live`.
- `hive.items`: your apps. Each one has:
  - `name`, `target`, `icon`
  - `match`: the process names that count as "this app is open" (Steam includes `steamwebhelper.exe`)
  - `match_title`: for apps that run inside Python, Java or WSL. **Cinéma** is matched by its window title containing "Cinéma"; edit this if its title is different.
  - `args` and `cwd`: command-line arguments, and the folder the app starts in (project apps that read files next to themselves need `cwd`).
  - `title_exe`: limits `match_title` to windows of these programs, so an Explorer window on a folder called "Carmel" doesn't count as the Carmel app.
  - `fallback`: what to launch instead if `target` doesn't exist (e.g. the setup/build script before the app is built).
- `storm`: every controller value, plus `precip`, `sky`, `celestial`, colors, `overlay` and `fps`.

### Adding apps from outside Storm: `storm.add.json`

Storm rewrites `storm.json` from memory when it exits, so hand edits made while it runs get lost. Instead, put
new pins in `storm.add.json` as `{"items": [ ... ]}` (same shape as `hive.items`). The next time Storm starts or
you choose *Reload Storm*, they're appended to the Hive (any name already pinned is skipped) and the file is
renamed to `storm.add.applied.json`.

The same file can also put Hive apps in the background-apps popup: add
`"tray": {"apps": ["Name"], "relaunch": ["Name"]}`. `apps` lists them in the popup; `relaunch` makes clicking a row
launch the app again instead of showing its window (for apps like Dusk that bring their own panel back when relaunched).

### Project apps

These pins launch Ian's own projects. Their icons are in `icons/` (SVG sources in `icons/src/`):

| Pin | Launches | Lit up by |
|---|---|---|
| AetherLink | `Aether\AetherLink\dist\AetherLink.exe` (runs `build_all.bat` if the exe isn't built) | `aetherlink.exe` |
| Carmel | `pythonw carmel.py` | window title "Carmel" |
| Deck | `pythonw "Ytdlp deck.PY"` | window title "YT-DLP DECK" |
| Media Maker | `MediaMaker.bat` (ComfyUI + web UI; its console window is the server, so leave it open) | browser tab "Media Maker" |
| Multiplay | `multiplay.html` in a Chrome app window | window title "Multiplay" |
| TP Transcriber | the project's `.venv` pythonw + `main.py` (runs `run.bat` → setup if the venv is missing) | window title "TRON-scriber" |
| Dusk | `pythonw dusk.py` (full-screen dimmer) | window title "Dusk" |
| Ward | `pythonw ward.py` (closes and logs any new window while armed) | window title "Ward" |
| Mono | `pythonw mono.py` (black-and-white screen + 1959 film grain for games) | window title "Mono" |

## Known limits

- Storm covers the **primary monitor**. Taskbars on other monitors are hidden, but those monitors keep the normal desktop.
- There's no tray or notification area. Tray apps keep running; you just can't see their icons.
- **Ubuntu** opens inside Windows Terminal, so its "open" glow may not light up. Add `"windowsterminal.exe"` to its `match` if you want it to.
- Ctrl+Alt+Space and Ctrl+Alt+Shift+Q only work if no other app has already claimed them. Storm notes any conflict in `storm.log`.

## Repository layout

| Path | What it is |
|---|---|
| `storm.py` | The whole app (one file) |
| `run_storm.bat` | Run Storm (installs PySide6 the first time) |
| `Storm.vbs`, `make_storm_shortcut.bat` | Silent launcher and the script that builds the pinnable `Storm.lnk` |
| `restore_windows.bat` | Emergency restore of the taskbar and desktop |
| `build_exe.bat` | Package Storm as `dist\Storm.exe` with PyInstaller |
| `assets/` | Storm's own icon |
| `icons/` | Icons for the project-app pins (SVG sources in `icons/src/`) |
| `CHANGELOG.md` | What changed and when |

`storm.json`, `storm.add.json`, `storm.log` and `Storm.lnk` are personal or per-machine, so they're not in the repo.

## Development

```
python -m pip install -r requirements.txt
python storm.py            # run with a console, so errors show
python -m py_compile storm.py
```

Running Storm takes over the screen; **Ctrl+Alt+Shift+Q** exits, and `python storm.py --restore` brings the
taskbar back if anything goes wrong. Errors go to `storm.log`. CI checks that `storm.py` compiles and imports
cleanly on Windows.

## License

MIT. See [LICENSE](LICENSE).
