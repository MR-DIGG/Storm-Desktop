# Storm — notes for Claude Code

Storm is Ian's desktop shell for Windows 10/11, written in Python + PySide6. While it runs it hides
the Windows taskbar and desktop and replaces them with a live 2D weather scene, a honeycomb app
launcher in the center of the screen ("the Hive"), and a weather controller panel. Exiting restores
normal Windows. `README.md` is the user-facing manual and is the best description of every feature.

## Layout
- `storm.py` — the whole app, one file (~5,800 lines). Rough map, top to bottom:
  - `Win32` class: ctypes wrapper for hiding/showing the taskbar, window enumeration, etc.
    Every method is a safe no-op off Windows.
  - Watchdog / `--restore` emergency restore, `.lnk` parsing, Start-menu scanning, tray registry
  - Config: `load_config`, `_apply_pin_inbox` (storm.add.json), `save_config`, `log`
  - Icons: extraction, normalizing, glyph/bolt/power pixmaps
  - `StormSky` — the weather scene renderer
  - `ControllerChip`, `StormController` — the weather control panel
  - `WeatherService` — live weather for Mukilteo, WA (Open-Meteo, hourly)
  - hex grid helpers, `Cell`, `Hive` (the launcher, the biggest class), `HiveOverlay`
  - `StartMenuImporter`, `TrayRow`, `TrayPopup` (background-apps popup)
  - `Desktop`, `Storm` (top-level controller), `main()`
- `truly_link.py` — connection to Truly (Ian's offline assistant): writes Truly's `connections/storm/truly-connection.toml`
  and serves 127.0.0.1:47650. Identical copy in MR-DIGG/Storm-Toolkit; change both together. Storm's commands for
  Truly are `Storm.truly_actions()` / `_t_*` in storm.py; keep their effects honest and the README table current.
  Changing the command list rewrites the .toml, which switches the connection off until Ian approves it again.
- `assets/` — Storm's own icon (`storm.ico`, `storm.png`)
- `icons/` — PNG icons for Ian's project apps; SVG sources in `icons/src/`
- `scripts/`: `run_storm.bat` (run), `build_exe.bat` (PyInstaller → `dist\Storm.exe`),
  `restore_windows.bat` (emergency restore), `Storm.vbs` + `make_storm_shortcut.bat` (silent launcher / taskbar pin).
  Each one works from the Storm folder above it (`%~dp0..`).
- `requirements.txt` — just PySide6
- `LICENSE` (MIT), `CHANGELOG.md`, `.gitattributes` (keeps `.bat`/`.vbs` CRLF), `.github/workflows/ci.yml`

## Running and testing
- Run: `pythonw storm.py` (or `python storm.py` to see errors). Only one instance runs at a time;
  launching again just summons the Hive.
- Exit: the ⏻ hexagon, or Ctrl+Alt+Shift+Q.
- If the taskbar ever stays hidden: `python storm.py --restore` (or `scripts\restore_windows.bat`).
- Errors and diagnostics go to `storm.log` next to `storm.py`.
- Running Storm takes over the screen. Ask Ian before launching it, and make sure he knows how to exit.
- Quick syntax check without launching: `python -m py_compile storm.py`

## Config and personal files (not in git)
- `storm.json` holds Ian's real layout and app paths. It's gitignored; Storm creates a default one on first run.
- Storm rewrites `storm.json` from memory on exit, so hand edits made while it runs are lost.
  To add pins from outside, write `storm.add.json` (see README).
- `storm.log`, `Storm.lnk` and `Storm.exe` are also gitignored. The old `storm.py.before-*.bak`
  backups stay on Ian's PC only; `*.bak` is ignored.

## Conventions
- Keep `README.md` up to date when features or controls change.
- Keep Win32 calls inside the `Win32` class so the UI still loads off Windows.
- Commit in small steps with clear messages; that's the replacement for the old `.bak` files.
- Add a line to `CHANGELOG.md` for user-visible changes.
- CI (`.github/workflows/ci.yml`) runs a syntax check and an offscreen `import storm` on Windows.
  Importing `storm.py` must stay side-effect free; everything runs from `main()`.
- `.github/workflows/build.yml` builds `Storm.exe` with PyInstaller on every push to `main`, checks
  that it starts and keeps running, and publishes it as a release (`build-<n>`, marked latest).
  Ian runs Storm from that exe in the local Storm folder and doesn't use git.
