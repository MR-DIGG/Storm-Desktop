# Changelog

Before Storm moved to git, its history was kept as `storm.py.before-*.bak` snapshots. Those snapshots
were imported as this repo's first commits, each dated to when it was taken, so `git log storm.py`
covers the whole history.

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
