# Changelog

Before Storm moved to git, its history was kept as `storm.py.before-*.bak` snapshots on Ian's PC.
The entries below up to 2026-11-01 describe those snapshots; the repo starts from the 2026-11-01 version.

## 2026-12-07
- **Saved layouts:** save the Hive under a name and load it back from *Layouts* in the tray menu or the Hive
  menu. Loading one keeps your previous layout as *Undo last load*.
- **Safer saving:** a sudden shutdown can no longer wipe your Hive layout. Storm forces `storm.json` onto the disk
  when it saves and keeps the previous version as `storm.last-good.json`, which it loads if `storm.json` is damaged.

## 2026-12-04
- **Starts with Windows by default.** The Storm menu option still turns it off, and Storm keeps the sign-in entry
  pointing at wherever Storm.exe now lives.
- **Opens Truly:** a few seconds after Storm starts it opens Truly (Ian's assistant) minimized, unless she's
  already running.
- **Truly connection:** Truly can use 19 Storm commands (open, switch to and close apps; manage Hive pins; change
  the weather scene). See the Truly section of the README.

## 2026-12-02
- **Tray icon:** Storm now shows its own icon by the Windows clock while it runs. Click it for the Hive;
  right-click for Reload Storm and Exit Storm.
- **Tidier repo:** the helper scripts (`run_storm.bat`, `build_exe.bat`, `restore_windows.bat`,
  `make_storm_shortcut.bat`, `Storm.vbs`) moved into `scripts/`, and the README is shorter.

## 2026-12-01
- **Storm.exe from GitHub:** every push to `main` builds `Storm.exe` and publishes it as the latest
  release, so Storm runs without Python. `Storm.lnk` and `restore_windows.bat` use `Storm.exe` when
  it's in the folder.

## 2026-11-01
- **Icons, part 2:** extract app icons straight from Win32 at full size, and find Microsoft Store
  apps again after an update moves their install folder.
- **Icons, part 1:** icons that ship only small sizes are trimmed and scaled to fill their hexagon
  instead of sitting tiny in the corner of a 256px canvas.

## 2026-10-30
- **Size menu:** pick the UI size from the menu; Storm restarts itself in place to apply it.
- **UI scale:** scale the UI to the primary display's resolution.
- **Screen fix:** always use the current primary screen, and refit everything when monitors or the
  resolution change (Storm used to get stuck at the old 4K size on a 1080p display).
- **Tray:** `storm.add.json` can add Hive apps to the background-apps popup (`tray.apps`, `tray.relaunch`).
- **Performance:** slow sky layers are composited into one cached pixmap; rain, snow and lightning
  still animate at full fps. Faster app/window matching.

## 2026-10-26
- First snapshot: the weather scene, the Hive launcher, the Storm Controller and live Mukilteo weather.
