#!/usr/bin/env python3
"""
Storm — a desktop takeover shell for Windows.

While Storm is running:
  * the Windows taskbar and Explorer desktop are hidden
  * the desktop is a live 2D weather scene (rain, snow, sleet, hail, fog, lightning,
    sun / moon / stars, day-dusk-night skies) — or your own wallpaper
  * a honeycomb Hive sits in the dead center of the screen: every hexagon launches an
    app and lights up while it is open; the core shows the time and live weather
  * the Storm Controller tweaks the weather live, or follows the real weather in
    Mukilteo, WA (Open-Meteo, refreshed hourly)

Ctrl+Alt+Space (or pushing the mouse into the bottom edge) summons the Hive over your apps.
The ⏻ cell in the Hive (or Ctrl+Alt+Shift+Q) exits Storm and restores normal Windows.

Run:      pythonw storm.py
Restore:  python storm.py --restore     (emergency: re-show taskbar/desktop)
"""
from __future__ import annotations

import json
import math
import ntpath
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import truly_link as tl     # Truly (Ian's assistant) connection: stdlib only, shared with the Storm Toolkit

IS_WIN = sys.platform == "win32"
FROZEN = getattr(sys, "frozen", False)
APP_DIR = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "storm.json"
LAST_GOOD_PATH = APP_DIR / "storm.last-good.json"
LAYOUTS_DIR = APP_DIR / "layouts"          # saved Hive layouts, one .json per name
# Pin inbox: apps listed here ({"items": [...]}, same shape as hive.items) are added to the Hive the next time
# Storm loads its config (start or Reload). Lets other tools add pins safely even while Storm is running,
# since Storm rewrites storm.json from memory on exit. Items whose name is already pinned are skipped.
ADD_PATH = APP_DIR / "storm.add.json"
LOG_PATH = APP_DIR / "storm.log"
INSTANCE_NAME = "storm-shell-" + (os.environ.get("USERNAME") or os.environ.get("USER") or "user")


IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".ico", ".svg"}
ANIM_EXT = {".gif", ".webp", ".apng"}
VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".wmv"}

# --------------------------------------------------------------------------------------
# Win32 layer (ctypes, no pywin32 needed). Every method is a safe no-op off Windows,
# which lets the UI be developed/tested on other platforms.
# --------------------------------------------------------------------------------------
class Win32:
    SW_HIDE, SW_SHOWNA, SW_MINIMIZE, SW_RESTORE = 0, 8, 6, 9
    SPI_GETWORKAREA, SPI_SETWORKAREA, SPIF_SENDCHANGE = 0x30, 0x2F, 0x2
    GW_OWNER, GWL_EXSTYLE = 4, -20
    WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
    WM_CLOSE, WM_HOTKEY, WM_WINDOWPOSCHANGING = 0x0010, 0x0312, 0x0046
    HWND_BOTTOM = 1
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
    MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
    HOTKEY_EXIT = 0x5701
    HOTKEY_HIVE = 0x5702

    def __init__(self):
        self.ok = IS_WIN
        self.hidden: list[int] = []
        self.saved_work_area: tuple[int, int, int, int] | None = None
        self._hotkey_hwnd = None
        self.hive_hotkey = ""
        self.taskbar_out = False      # True while the real taskbar is revealed (a window is maximized)
        if not self.ok:
            return
        import ctypes
        from ctypes import wintypes as wt
        self.ct, self.wt = ctypes, wt
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            d = ctypes.WinDLL("dwmapi")
        except OSError:
            d = None
        self.u, self.k, self.d = u, k, d
        H, UINT, DWORD, BOOL, INT = wt.HWND, wt.UINT, wt.DWORD, wt.BOOL, ctypes.c_int

        def sig(fn, args, res):
            fn.argtypes, fn.restype = args, res

        sig(u.FindWindowW, [wt.LPCWSTR, wt.LPCWSTR], H)
        sig(u.FindWindowExW, [H, H, wt.LPCWSTR, wt.LPCWSTR], H)
        sig(u.ShowWindow, [H, INT], BOOL)
        sig(u.IsWindowVisible, [H], BOOL)
        sig(u.IsIconic, [H], BOOL)
        sig(u.IsZoomed, [H], BOOL)
        sig(u.IsWindow, [H], BOOL)
        sig(u.GetWindow, [H, UINT], H)
        sig(u.GetWindowLongW, [H, INT], wt.LONG)
        sig(u.SetWindowLongW, [H, INT, wt.LONG], wt.LONG)
        sig(u.GetWindowTextLengthW, [H], INT)
        sig(u.GetWindowTextW, [H, wt.LPWSTR, INT], INT)
        sig(u.GetClassNameW, [H, wt.LPWSTR, INT], INT)
        sig(u.GetForegroundWindow, [], H)
        sig(u.SetForegroundWindow, [H], BOOL)
        sig(u.GetWindowThreadProcessId, [H, ctypes.POINTER(DWORD)], DWORD)
        sig(u.GetWindowRect, [H, ctypes.POINTER(wt.RECT)], BOOL)
        sig(u.SetWindowPos, [H, H, INT, INT, INT, INT, UINT], BOOL)
        sig(u.SystemParametersInfoW, [UINT, UINT, ctypes.c_void_p, UINT], BOOL)
        sig(u.RegisterHotKey, [H, INT, UINT, UINT], BOOL)
        sig(u.UnregisterHotKey, [H, INT], BOOL)
        sig(u.PostMessageW, [H, UINT, wt.WPARAM, wt.LPARAM], BOOL)
        sig(u.keybd_event, [wt.BYTE, wt.BYTE, DWORD, ctypes.c_size_t], None)
        sig(k.OpenProcess, [DWORD, BOOL, DWORD], wt.HANDLE)
        sig(k.QueryFullProcessImageNameW, [wt.HANDLE, DWORD, wt.LPWSTR, ctypes.POINTER(DWORD)], BOOL)
        sig(k.CloseHandle, [wt.HANDLE], BOOL)
        sig(k.WaitForSingleObject, [wt.HANDLE, DWORD], DWORD)
        sig(k.TerminateProcess, [wt.HANDLE, UINT], BOOL)
        try:
            ps = ctypes.WinDLL("psapi")
            sig(ps.EnumProcesses, [ctypes.POINTER(DWORD), DWORD, ctypes.POINTER(DWORD)], BOOL)
        except OSError:
            ps = None
        self.ps = ps
        if d:
            sig(d.DwmGetWindowAttribute, [H, DWORD, ctypes.c_void_p, DWORD], ctypes.c_long)
        self.EnumProc = ctypes.WINFUNCTYPE(BOOL, H, wt.LPARAM)
        sig(u.EnumWindows, [self.EnumProc, wt.LPARAM], BOOL)

        class WINDOWPOS(ctypes.Structure):
            _fields_ = [("hwnd", H), ("hwndInsertAfter", H), ("x", INT), ("y", INT),
                        ("cx", INT), ("cy", INT), ("flags", UINT)]
        self.WINDOWPOS = WINDOWPOS

    # ---- shell windows ------------------------------------------------------------
    def _class_name(self, hwnd) -> str:
        buf = self.ct.create_unicode_buffer(256)
        self.u.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def shell_windows(self) -> list[int]:
        """Taskbar(s), plus the Explorer desktop layers that would cover Storm."""
        if not self.ok:
            return []
        found: list[int] = []
        h = self.u.FindWindowW("Shell_TrayWnd", None)
        if h:
            found.append(h)
        h = None
        while True:  # one per extra monitor
            h = self.u.FindWindowExW(None, h, "Shell_SecondaryTrayWnd", None)
            if not h:
                break
            found.append(h)
        h = self.u.FindWindowW("Progman", None)
        if h:
            found.append(h)
        h = None
        while True:  # wallpaper / icon layers, only if currently visible
            h = self.u.FindWindowExW(None, h, "WorkerW", None)
            if not h:
                break
            if self.u.IsWindowVisible(h):
                found.append(h)
        return found

    def take_over(self):
        for h in self.shell_windows():
            if self.u.IsWindowVisible(h):
                self.u.ShowWindow(h, self.SW_HIDE)
                if h not in self.hidden:
                    self.hidden.append(h)

    TRAY_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")

    def _is_tray(self, h) -> bool:
        return self._class_name(h) in self.TRAY_CLASSES

    def keep_hidden(self):
        """Start menu / Explorer restarts can re-show the taskbar; hide it again
        (unless it's deliberately revealed because a window is maximized)."""
        if not self.ok:
            return
        for h in list(self.hidden):
            if not self.u.IsWindow(h):
                self.hidden.remove(h)
            elif self.u.IsWindowVisible(h) and not (self.taskbar_out and self._is_tray(h)):
                self.u.ShowWindow(h, self.SW_HIDE)
        # Explorer restarted -> new taskbar window
        for cls in (("Progman",) if self.taskbar_out else ("Shell_TrayWnd", "Progman")):
            h = self.u.FindWindowW(cls, None)
            if h and h not in self.hidden and self.u.IsWindowVisible(h):
                self.u.ShowWindow(h, self.SW_HIDE)
                self.hidden.append(h)

    def tray_windows(self) -> list[int]:
        out = []
        h = self.u.FindWindowW("Shell_TrayWnd", None)
        if h:
            out.append(h)
        h = None
        while True:
            h = self.u.FindWindowExW(None, h, "Shell_SecondaryTrayWnd", None)
            if not h:
                break
            out.append(h)
        return out

    def reveal_taskbar(self, show: bool):
        """Show or hide the real Windows taskbar(s) while Storm keeps running."""
        if not self.ok or show == self.taskbar_out:
            return
        self.taskbar_out = show
        for h in self.tray_windows():
            if h not in self.hidden:
                self.hidden.append(h)          # so exiting Storm always shows it again
            self.u.ShowWindow(h, self.SW_SHOWNA if show else self.SW_HIDE)

    def refit_maximized(self, hwnds, wa):
        """Make maximized windows on the primary screen fit the current work area
        (so they stop above the taskbar when it appears, and fill the screen when it hides)."""
        if not self.ok or not wa:
            return
        for h in hwnds:
            if not self.u.IsZoomed(h) or self.u.IsIconic(h):
                continue
            r = self.window_rect(h)
            if not r or r[0] < wa[0] - 40 or r[2] > wa[2] + 40:   # on another monitor
                continue
            border = max(0, wa[1] - r[1])                         # maximized frames overhang a few px
            want_bottom = wa[3] + border
            if abs(r[3] - want_bottom) > 2:
                self.u.SetWindowPos(h, None, r[0], r[1], r[2] - r[0], want_bottom - r[1],
                                    self.SWP_NOZORDER | self.SWP_NOACTIVATE)

    # ---- background ("tray") apps -----------------------------------------------------
    WINDOW_JUNK = {"IME", "MSCTFIME UI", "tooltips_class32", "GDI+ Hook Window Class", "Default IME",
                   "CicMarshalWndClass", "OleMainThreadWndClass", "Chrome_SystemMessageWindow",
                   "Base_PowerMessageWindow", "SystemTray_Main", "Shell_TrayWnd", "WorkerW", "Progman"}

    def all_windows(self) -> list[dict]:
        """Every titled top-level window, hidden ones included (tray apps hide their main window)."""
        if not self.ok:
            return []
        out: list[dict] = []
        u, ct = self.u, self.ct

        def cb(hwnd, _lp):
            n = u.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            cls = self._class_name(hwnd)
            if cls in self.WINDOW_JUNK:
                return True
            buf = ct.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            pid = self.wt.DWORD()
            u.GetWindowThreadProcessId(hwnd, ct.byref(pid))
            r = self.wt.RECT()
            u.GetWindowRect(hwnd, ct.byref(r))
            ex = u.GetWindowLongW(hwnd, self.GWL_EXSTYLE)
            out.append({"hwnd": hwnd, "title": buf.value, "pid": pid.value, "cls": cls,
                        "visible": bool(u.IsWindowVisible(hwnd)), "iconic": bool(u.IsIconic(hwnd)),
                        "tool": bool(ex & self.WS_EX_TOOLWINDOW), "owned": bool(u.GetWindow(hwnd, self.GW_OWNER)),
                        "w": r.right - r.left, "h": r.bottom - r.top})
            return True

        u.EnumWindows(self.EnumProc(cb), 0)
        return out

    def processes(self) -> dict[int, str]:
        """pid -> full exe path for every process we're allowed to query."""
        if not self.ok or not self.ps:
            return {}
        arr = (self.wt.DWORD * 4096)()
        got = self.wt.DWORD()
        if not self.ps.EnumProcesses(arr, self.ct.sizeof(arr), self.ct.byref(got)):
            return {}
        out = {}
        buf = self.ct.create_unicode_buffer(1024)
        for pid in arr[: got.value // self.ct.sizeof(self.wt.DWORD)]:
            if not pid:
                continue
            h = self.k.OpenProcess(0x1000, False, pid)
            if not h:
                continue
            size = self.wt.DWORD(1024)
            if self.k.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                out[int(pid)] = buf.value
            self.k.CloseHandle(h)
        return out

    def pid_alive(self, pid: int) -> bool:
        if not self.ok:
            return False
        h = self.k.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not h:
            return False
        try:
            return self.k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT -> still running
        finally:
            self.k.CloseHandle(h)

    def terminate(self, pid: int) -> bool:
        if not self.ok:
            return False
        h = self.k.OpenProcess(0x0001, False, pid)        # PROCESS_TERMINATE
        if not h:
            return False
        try:
            return bool(self.k.TerminateProcess(h, 1))
        finally:
            self.k.CloseHandle(h)

    def show_window(self, hwnd):
        """Bring back a window an app hid in the tray."""
        if not self.ok:
            return
        if not self.u.IsWindowVisible(hwnd):
            self.u.ShowWindow(hwnd, 5)                     # SW_SHOW
        if self.u.IsIconic(hwnd):
            self.u.ShowWindow(hwnd, self.SW_RESTORE)
        self.u.SetForegroundWindow(hwnd)

    def is_maximized(self, hwnd) -> bool:
        return bool(self.ok and self.u.IsZoomed(hwnd))

    def show_windows(self, hwnds):
        if not self.ok:
            return
        for h in hwnds:
            if self.u.IsWindow(h):
                self.u.ShowWindow(h, self.SW_SHOWNA)

    # ---- work area (so maximized apps stop above the Storm bar) -------------------
    def get_work_area(self):
        if not self.ok:
            return None
        r = self.wt.RECT()
        self.u.SystemParametersInfoW(self.SPI_GETWORKAREA, 0, self.ct.byref(r), 0)
        return (r.left, r.top, r.right, r.bottom)

    def set_work_area(self, rect):
        if not self.ok or not rect:
            return
        r = self.wt.RECT(*rect)
        self.u.SystemParametersInfoW(self.SPI_SETWORKAREA, 0, self.ct.byref(r), self.SPIF_SENDCHANGE)

    # ---- full restore --------------------------------------------------------------
    def restore(self):
        if not self.ok:
            return
        self.unregister_hotkey()
        self.show_windows(self.hidden)
        self.hidden.clear()
        if self.saved_work_area:
            self.set_work_area(self.saved_work_area)

    # ---- running app windows -------------------------------------------------------
    def list_windows(self, exclude: set[int]) -> list[tuple[int, str]]:
        if not self.ok:
            return []
        out: list[tuple[int, str]] = []
        u, ct = self.u, self.ct

        def cb(hwnd, _lp):
            if not hwnd or hwnd in exclude or not u.IsWindowVisible(hwnd):
                return True
            ex = u.GetWindowLongW(hwnd, self.GWL_EXSTYLE)
            if ex & self.WS_EX_TOOLWINDOW:
                return True
            if u.GetWindow(hwnd, self.GW_OWNER) and not (ex & self.WS_EX_APPWINDOW):
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            if self.d:  # skip "cloaked" windows (other virtual desktops, suspended UWP)
                cloaked = ct.c_int(0)
                self.d.DwmGetWindowAttribute(hwnd, 14, ct.byref(cloaked), ct.sizeof(cloaked))
                if cloaked.value:
                    return True
            if self._class_name(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd"):
                return True
            buf = ct.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            out.append((hwnd, buf.value))
            return True

        u.EnumWindows(self.EnumProc(cb), 0)
        return out

    def exe_path(self, hwnd) -> str | None:
        if not self.ok:
            return None
        pid = self.wt.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        h = self.k.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf = self.ct.create_unicode_buffer(1024)
            size = self.wt.DWORD(1024)
            if self.k.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                return buf.value
        finally:
            self.k.CloseHandle(h)
        return None

    def foreground(self):
        return self.u.GetForegroundWindow() if self.ok else None

    def is_minimized(self, hwnd) -> bool:
        return bool(self.ok and self.u.IsIconic(hwnd))

    def activate(self, hwnd):
        if not self.ok:
            return
        if self.u.IsIconic(hwnd):
            self.u.ShowWindow(hwnd, self.SW_RESTORE)
        self.u.SetForegroundWindow(hwnd)

    def minimize(self, hwnd):
        if self.ok:
            self.u.ShowWindow(hwnd, self.SW_MINIMIZE)

    def minimize_quietly(self, hwnd):
        """Minimize without activating anything (SW_SHOWMINNOACTIVE), so whatever Ian is using keeps focus."""
        if self.ok:
            self.u.ShowWindow(hwnd, 7)

    def close(self, hwnd):
        if self.ok:
            self.u.PostMessageW(hwnd, self.WM_CLOSE, 0, 0)

    def covers(self, hwnd, rect) -> bool:
        """True if hwnd covers the whole physical rect (a fullscreen game/video)."""
        if not self.ok or not hwnd:
            return False
        r = self.wt.RECT()
        if not self.u.GetWindowRect(hwnd, self.ct.byref(r)):
            return False
        x, y, w, h = rect
        return r.left <= x and r.top <= y and r.right >= x + w and r.bottom >= y + h

    def window_rect(self, hwnd):
        if not self.ok or not hwnd:
            return None
        r = self.wt.RECT()
        if not self.u.GetWindowRect(hwnd, self.ct.byref(r)):
            return None
        return (r.left, r.top, r.right, r.bottom)

    def no_activate(self, hwnd):
        """Clicking the Storm bar shouldn't steal focus from the app you're using."""
        if self.ok:
            ex = self.u.GetWindowLongW(hwnd, self.GWL_EXSTYLE)
            self.u.SetWindowLongW(hwnd, self.GWL_EXSTYLE, ex | self.WS_EX_NOACTIVATE)

    def send_to_bottom(self, hwnd):
        if self.ok:
            self.u.SetWindowPos(hwnd, self.HWND_BOTTOM, 0, 0, 0, 0,
                                self.SWP_NOMOVE | self.SWP_NOSIZE | self.SWP_NOACTIVATE)

    def pin_bottom_from_msg(self, message) -> None:
        """Called from nativeEvent: force every z-order change to the bottom."""
        if not self.ok:
            return
        msg = self.wt.MSG.from_address(int(message))
        if msg.message == self.WM_WINDOWPOSCHANGING and msg.lParam:
            wp = self.WINDOWPOS.from_address(msg.lParam)
            wp.hwndInsertAfter = self.HWND_BOTTOM
            wp.flags &= ~self.SWP_NOZORDER

    def hotkey_id(self, message) -> int:
        """The id of a WM_HOTKEY message, or 0 for any other message."""
        if not self.ok:
            return 0
        msg = self.wt.MSG.from_address(int(message))
        return int(msg.wParam) if msg.message == self.WM_HOTKEY else 0

    def register_hotkey(self, hwnd):
        """Ctrl+Alt+Shift+Q = exit Storm,  Ctrl+Alt+Space = summon the hive."""
        if not self.ok:
            return
        self._hotkey_hwnd = hwnd
        ok1 = self.u.RegisterHotKey(hwnd, self.HOTKEY_EXIT,
                                    self.MOD_CONTROL | self.MOD_ALT | self.MOD_SHIFT | self.MOD_NOREPEAT, ord("Q"))
        ok2 = self.u.RegisterHotKey(hwnd, self.HOTKEY_HIVE,
                                    self.MOD_CONTROL | self.MOD_ALT | self.MOD_NOREPEAT, 0x20)
        if not ok1:
            log("Ctrl+Alt+Shift+Q (exit Storm) is already in use by another app")
        self.hive_hotkey = "Ctrl+Alt+Space"
        if not ok2:
            if self.u.RegisterHotKey(hwnd, self.HOTKEY_HIVE,
                                     self.MOD_CONTROL | self.MOD_ALT | self.MOD_NOREPEAT, ord("H")):
                self.hive_hotkey = "Ctrl+Alt+H"
                log("Ctrl+Alt+Space is taken by another app; summon the Hive with Ctrl+Alt+H instead")
            else:
                self.hive_hotkey = ""
                log("Ctrl+Alt+Space and Ctrl+Alt+H are both taken; use the bottom edge to summon the Hive")

    def unregister_hotkey(self):
        if self.ok and self._hotkey_hwnd:
            self.u.UnregisterHotKey(self._hotkey_hwnd, self.HOTKEY_EXIT)
            self.u.UnregisterHotKey(self._hotkey_hwnd, self.HOTKEY_HIVE)
            self._hotkey_hwnd = None

    def press_keys(self, *vks):
        if not self.ok:
            return
        for vk in vks:
            self.u.keybd_event(vk, 0, 0, 0)
        for vk in reversed(vks):
            self.u.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP

    def wait_for_pid(self, pid: int):
        h = self.k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if h:
            self.k.WaitForSingleObject(h, 0xFFFFFFFF)
            self.k.CloseHandle(h)


# --------------------------------------------------------------------------------------
# Watchdog: a tiny detached process that restores Windows if Storm is killed/crashes.
# --------------------------------------------------------------------------------------
def run_watchdog(argv):
    w = Win32()
    if not w.ok:
        return
    pid = int(argv[argv.index("--watchdog") + 1])
    hwnds = [int(x) for x in argv[argv.index("--hwnds") + 1].split(",") if x] if "--hwnds" in argv else []
    area = None
    if "--workarea" in argv:
        area = tuple(int(x) for x in argv[argv.index("--workarea") + 1].split(","))
    w.wait_for_pid(pid)
    w.show_windows(hwnds)
    if area:
        w.set_work_area(area)


def run_emergency_restore():
    w = Win32()
    w.show_windows(w.shell_windows() or [])
    if w.ok:  # make sure the taskbar & desktop are visible even if hwnds changed
        for cls in ("Shell_TrayWnd", "Progman"):
            h = w.u.FindWindowW(cls, None)
            if h:
                w.u.ShowWindow(h, 5)
    print("Storm: taskbar and desktop restored.")




# --------------------------------------------------------------------------------------
# Windows shortcut (.lnk) reader + taskbar-pin import (pure Python, no COM needed)
# --------------------------------------------------------------------------------------
TASKBAR_PINS = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Internet Explorer" /
                "Quick Launch" / "User Pinned" / "TaskBar")

EXE_ALIASES = {"steam.exe": ["steamwebhelper.exe"]}
HOST_EXES = {"python.exe", "pythonw.exe", "py.exe", "pyw.exe", "java.exe", "javaw.exe",
             "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "node.exe", "wsl.exe"}


def _cstr(data: bytes, off: int) -> str:
    end = data.index(b"\0", off)
    raw = data[off:end]
    for enc in ("mbcs", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return ""


def _wstr(data: bytes, off: int) -> str:
    end = off
    while data[end:end + 2] != b"\0\0":
        end += 2
    return data[off:end].decode("utf-16-le", "replace")


def parse_lnk(path) -> dict:
    """Read target path, arguments, working dir and icon from a Windows .lnk file."""
    try:
        data = Path(path).read_bytes()
        if len(data) < 0x4C or struct.unpack_from("<I", data, 0)[0] != 0x4C:
            return {}
        flags = struct.unpack_from("<I", data, 0x14)[0]
        off = 0x4C
        if flags & 0x01:
            off += 2 + struct.unpack_from("<H", data, off)[0]
        target = None
        if flags & 0x02:
            li = off
            size, hsize, liflags = struct.unpack_from("<III", data, li)
            if liflags & 0x1:
                if hsize >= 0x24:
                    uoff = struct.unpack_from("<I", data, li + 28)[0]
                    if uoff:
                        target = _wstr(data, li + uoff)
                if not target:
                    base = _cstr(data, li + struct.unpack_from("<I", data, li + 16)[0])
                    suffix = _cstr(data, li + struct.unpack_from("<I", data, li + 24)[0])
                    target = base + suffix
            off += size
        out = {"target": target}
        uni = bool(flags & 0x80)
        for bit, key in ((0x04, "name"), (0x08, "relative"), (0x10, "workdir"),
                         (0x20, "args"), (0x40, "icon")):
            if flags & bit:
                n = struct.unpack_from("<H", data, off)[0]
                off += 2
                if uni:
                    out[key] = data[off:off + 2 * n].decode("utf-16-le", "replace")
                    off += 2 * n
                else:
                    out[key] = data[off:off + n].decode("latin-1")
                    off += n
        return out
    except Exception as e:
        log(f"parse_lnk({path}) failed: {e}")
        return {}


def item_from_lnk(lnk: Path) -> dict:
    info = parse_lnk(lnk)
    name = lnk.stem
    target = expand(info.get("target") or "")
    icon = expand((info.get("icon") or "").split(",")[0])
    args = info.get("args") or ""
    exe = target or (icon if icon.lower().endswith(".exe") else "")
    base = winbase(exe)
    item: dict = {"name": name, "target": str(lnk)}
    if exe:
        item["fallback"] = {"target": exe, "args": args}
    if base == "update.exe":  # Squirrel apps (Discord, Slack, …)
        m = re.search(r'--processStart\s+"?([^"\s]+)', args)
        item["match"] = [m.group(1).lower()] if m else []
    elif base in HOST_EXES:
        item["match"] = []
        item["match_title"] = name.split("-")[0] if base == "wsl.exe" else name
    elif base:
        item["match"] = [base] + EXE_ALIASES.get(base, [])
    if icon and Path(icon).is_file():
        item["icon"] = icon
    elif exe and Path(exe).is_file():
        item["icon"] = exe
    return item


def import_taskbar_pins() -> list[dict]:
    if not TASKBAR_PINS.is_dir():
        return []
    return [item_from_lnk(p) for p in sorted(TASKBAR_PINS.glob("*.lnk"), key=lambda p: p.stem.lower())]


def default_hive_items() -> list[dict]:
    return import_taskbar_pins() or [
        {"name": "File Explorer", "target": "explorer.exe", "icon": "glyph:E8B7", "match": ["explorer.exe"]},
        {"name": "Settings", "target": "ms-settings:", "icon": "glyph:E713"},
        {"name": "Terminal", "target": "storm:terminal", "icon": "glyph:E756",
         "match": ["windowsterminal.exe", "cmd.exe"]},
    ]


# --------------------------------------------------------------------------------------
# Weather model: presets + mapping real conditions (Open-Meteo / WMO codes) to the storm
# --------------------------------------------------------------------------------------
DEFAULT_STORM = {
    "precip": "rain",          # rain | snow | sleet | hail
    "rain": 0.55,              # precipitation amount (key kept as "rain" for older configs)
    "speed": 0.6, "length": 0.5, "wind": -0.25, "depth": 0.7, "splashes": True,
    "clouds": 0.6, "cloud_speed": 0.3, "cloud_dark": 0.65,
    "lightning": 0.35, "lightning_bright": 0.75, "bolts": True,
    "fog": 0.3,
    "sky": "night",            # auto | day | dusk | night | custom
    "celestial": True,         # sun by day; moon + stars by night (fade behind clouds)
    "sky_top": "#070b14", "sky_bottom": "#1a2436", "rain_color": "#a9c6ea",
    "overlay": False,
    "fps": 30,
}

STORM_PRESETS = {
    "Drizzle": dict(precip="rain", rain=0.18, speed=0.35, length=0.3, wind=-0.1, clouds=0.6,
                    cloud_speed=0.2, cloud_dark=0.45, lightning=0.0, fog=0.4),
    "Downpour": dict(precip="rain", rain=0.85, speed=0.8, length=0.65, wind=-0.25, clouds=0.85,
                     cloud_speed=0.35, cloud_dark=0.7, lightning=0.12, fog=0.45),
    "Thunder": dict(precip="rain", rain=0.65, speed=0.7, length=0.55, wind=-0.35, clouds=0.9,
                    cloud_speed=0.45, cloud_dark=0.85, lightning=0.75, lightning_bright=0.9, fog=0.3),
    "Hurricane": dict(precip="rain", rain=1.0, speed=1.0, length=0.85, wind=-0.9, clouds=1.0,
                      cloud_speed=0.95, cloud_dark=0.9, lightning=0.45, fog=0.6),
    "Snow": dict(precip="snow", rain=0.55, speed=0.45, wind=-0.15, clouds=0.8, cloud_speed=0.15,
                 cloud_dark=0.4, lightning=0.0, fog=0.35),
    "Blizzard": dict(precip="snow", rain=1.0, speed=0.9, wind=-0.95, clouds=1.0, cloud_speed=0.9,
                     cloud_dark=0.55, lightning=0.0, fog=0.65),
    "Sleet": dict(precip="sleet", rain=0.6, speed=0.65, length=0.35, wind=-0.3, clouds=0.9,
                  cloud_speed=0.35, cloud_dark=0.65, lightning=0.0, fog=0.35),
    "Hail": dict(precip="hail", rain=0.5, speed=0.85, wind=-0.25, clouds=0.95, cloud_speed=0.5,
                 cloud_dark=0.9, lightning=0.45, lightning_bright=0.85, fog=0.2),
    "Sunny": dict(sky="day", rain=0.0, clouds=0.12, cloud_dark=0.1, cloud_speed=0.15,
                  lightning=0.0, fog=0.08, wind=-0.1),
    "Partly cloudy": dict(sky="day", rain=0.0, clouds=0.5, cloud_dark=0.2, cloud_speed=0.25,
                          lightning=0.0, fog=0.12, wind=-0.2),
    "Starry night": dict(sky="night", rain=0.0, clouds=0.1, cloud_dark=0.6, cloud_speed=0.1,
                         lightning=0.0, fog=0.15, wind=0.0),
    "Fog bank": dict(rain=0.0, clouds=0.7, cloud_dark=0.35, cloud_speed=0.08, lightning=0.0,
                     fog=0.95, wind=-0.05),
}

WMO = {
    0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle",
    57: "Freezing drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains", 80: "Rain showers", 81: "Rain showers", 82: "Violent showers",
    85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm", 96: "Thunderstorm + hail",
    97: "Heavy thunderstorm", 99: "Thunderstorm + hail",
}


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def weather_to_storm(cur: dict) -> dict:
    """Translate current conditions into storm settings.

    cur: Open-Meteo 'current' block (weather_code, cloud_cover %, wind_speed_10m mph,
         wind_direction_10m °, precipitation in/h, relative_humidity_2m %, temperature_2m)."""
    code = int(cur.get("weather_code") or 0)
    clouds = _clamp(float(cur.get("cloud_cover") or 0) / 100.0)
    mph = float(cur.get("wind_speed_10m") or 0)
    deg = cur.get("wind_direction_10m")
    deg = 270.0 if deg is None else float(deg)
    precip_in = float(cur.get("precipitation") or 0)
    humid = float(cur.get("relative_humidity_2m") or 60)

    # wind_direction is where the wind comes FROM; west wind (270°) blows rain to the right (+)
    east = -math.sin(math.radians(deg))
    s: dict = {
        "precip": "rain", "rain": 0.0, "lightning": 0.0,
        "clouds": max(clouds, 0.05),
        "cloud_dark": 0.25 + 0.35 * clouds,
        "wind": round(_clamp(east * mph / 30.0, -1, 1), 2),
        "cloud_speed": round(_clamp(0.08 + mph / 35.0), 2),
        "fog": round(_clamp(0.1 + max(0.0, humid - 80) / 40.0), 2),
        "speed": 0.6, "length": 0.5,
    }
    amount = {51: 0.15, 53: 0.25, 55: 0.35, 56: 0.2, 57: 0.35, 61: 0.35, 63: 0.6, 65: 0.9,
              66: 0.4, 67: 0.7, 71: 0.3, 73: 0.55, 75: 0.85, 77: 0.25, 80: 0.4, 81: 0.65,
              82: 1.0, 85: 0.45, 86: 0.85, 95: 0.7, 96: 0.6, 97: 0.9, 99: 0.75}.get(code, 0.0)
    if precip_in > 0:  # measured rate nudges the amount (0.3 in/h ≈ very heavy)
        amount = max(amount, _clamp(precip_in / 0.3))
    s["rain"] = round(amount, 2)
    if code in (51, 53, 55):
        s.update(speed=0.4, length=0.28)
    if code in (56, 57, 66, 67):
        s["precip"] = "sleet"
    elif code in (71, 73, 75, 77, 85, 86):
        s.update(precip="snow", speed=0.45 + 0.3 * amount)
    if code in (45, 48):
        s["fog"] = 0.9
    if code >= 95:
        s.update(lightning=0.75 if code in (95, 96) else 0.95, lightning_bright=0.85,
                 cloud_dark=0.9, clouds=max(clouds, 0.9))
        if code in (96, 99):
            s["precip"] = "hail"
    elif amount > 0:
        s["cloud_dark"] = round(_clamp(0.45 + 0.45 * amount), 2)
        s["clouds"] = max(s["clouds"], 0.6)
    s["clouds"] = round(s["clouds"], 2)
    s["cloud_dark"] = round(s["cloud_dark"], 2)
    s["sky"] = "auto"
    return s


# --------------------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "background": {
        "path": "",               # image, GIF, video, or a FOLDER (slideshow). "" = live storm
        "mode": "fill",
        "slideshow_seconds": 300,
        "dim": 0.10,
    },
    "storm": DEFAULT_STORM,
    "weather": {
        "live": False,            # ⛅ Live weather: match the sky to real conditions, hourly
        "place": "Mukilteo, WA",
        "lat": 47.9445, "lon": -122.3046,
        "units": "fahrenheit",    # or "celsius"
        "last": None,             # cached last reading
    },
    "theme": {"accent": "#7dd3fc", "font": "Segoe UI"},
    "hive": {
        "items": None,            # None = import your Windows taskbar pins on first run
        "cell": 50,               # hexagon radius in px
        "show_running": True,     # open apps that aren't pinned get their own cells
        "hot_edge": True,         # push the mouse into the bottom edge to summon the hive over apps
    },
    "controller": {"visible": True, "minimized": False, "tab": 0, "pos": None},
    "tray": {
        "apps": ["Dusk"],          # Hive apps that also appear in the background-apps popup
        "relaunch": ["Dusk"],      # open these by launching them again (they bring their own window back)
        "hidden": [],              # tray programs you've hidden from the popup (exe names)
    },
    "behavior": {
        "pause_when_covered": True,
        "taskbar_when_maximized": True,   # bring back the real Windows taskbar while any window is maximized
        "ui_scale": "auto",               # "auto" fits Storm to the screen, or a fixed number like 0.8
        "ui_design_height": 1200,         # screens shorter than this (logical px) shrink Storm to fit
        "start_with_windows": True,       # Storm starts when you sign in to Windows (menu: Start Storm with Windows)
    },
    "truly": {
        "open_on_start": True,    # when Storm starts, it opens Truly (Ian's assistant) minimized, if she isn't open
        "minimized": True,
        "path": "",               # Truly.exe; "" = the Truly folder next to Storm's folder (Projects\Truly)
        "connect": True,          # let Truly use Storm's commands (connections\storm\truly-connection.toml)
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config() -> dict:
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception as e:
            try:
                shutil.copy(CONFIG_PATH, CONFIG_PATH.with_suffix(".broken.json"))
            except OSError:
                pass
            data = _read_last_good()
            if data:
                log(f"storm.json unreadable ({e}); using the backup copy {LAST_GOOD_PATH.name}")
            else:
                log(f"storm.json unreadable ({e}); using defaults")
    elif LAST_GOOD_PATH.exists():
        data = _read_last_good()
        if data:
            log(f"storm.json missing; using the backup copy {LAST_GOOD_PATH.name}")
    # drop settings from older versions that no longer exist
    for old in ("icons", "dock", "clock"):
        legacy = data.pop(old, None)
        if old == "dock" and isinstance(legacy, dict) and legacy.get("items") and \
                not (data.get("hive") or {}).get("items"):
            data.setdefault("hive", {})["items"] = legacy["items"]  # keep pins/order from v2
    cfg = _merge(DEFAULT_CONFIG, data)
    if cfg["hive"]["items"] is None:
        cfg["hive"]["items"] = default_hive_items()
    _apply_pin_inbox(cfg)
    return cfg


def _apply_pin_inbox(cfg: dict):
    if not ADD_PATH.exists():
        return
    try:
        add = json.loads(ADD_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"storm.add.json unreadable ({e}); left in place")
        return
    items = cfg["hive"]["items"]
    have = {(it.get("name") or "").lower() for it in items}
    added = [it for it in (add.get("items") or [])
             if isinstance(it, dict) and it.get("name") and it["name"].lower() not in have]
    items.extend(added)
    # optional: {"tray": {"apps": [...], "relaunch": [...]}} adds Hive apps to the background-apps popup
    tray_added = []
    tray_add = add.get("tray") if isinstance(add.get("tray"), dict) else {}
    tc = cfg.setdefault("tray", {})
    for key in ("apps", "relaunch"):
        lst = tc.setdefault(key, [])
        for name in tray_add.get(key) or []:
            if isinstance(name, str) and name and name.lower() not in (n.lower() for n in lst):
                lst.append(name)
                if key == "apps":
                    tray_added.append(name)
    try:
        save_config(cfg)
        os.replace(ADD_PATH, ADD_PATH.with_suffix(".applied.json"))
        if added:
            log("pinned from storm.add.json: " + ", ".join(it["name"] for it in added))
        if tray_added:
            log("added to background apps from storm.add.json: " + ", ".join(tray_added))
    except OSError as e:
        log(f"couldn't apply storm.add.json: {e}")




def _read_last_good() -> dict:
    try:
        data = json.loads(LAST_GOOD_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_synced(path: Path, text: str):
    """Write text and force it onto the disk, so a power cut can't leave an empty file."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def save_config(cfg: dict):
    text = json.dumps(cfg, indent=2, ensure_ascii=False)
    # Keep the last good storm.json as a backup that load_config falls back to.
    try:
        old = CONFIG_PATH.read_text(encoding="utf-8")
        if old != text and isinstance(json.loads(old), dict):
            tmp_good = LAST_GOOD_PATH.with_name(LAST_GOOD_PATH.name + ".tmp")
            _write_synced(tmp_good, old)
            os.replace(tmp_good, LAST_GOOD_PATH)
    except Exception:
        pass
    tmp = CONFIG_PATH.with_suffix(".tmp")
    _write_synced(tmp, text)
    os.replace(tmp, CONFIG_PATH)


LAYOUT_KEYS = ("items", "cell", "exit_hex")   # the parts of cfg["hive"] a saved layout holds
UNDO_LAYOUT = "Before last load"


def layout_names() -> list:
    try:
        return sorted((f.stem for f in LAYOUTS_DIR.glob("*.json") if f.stem != UNDO_LAYOUT), key=str.lower)
    except OSError:
        return []


def _layout_path(name: str) -> Path:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().strip(".")
    return LAYOUTS_DIR / f"{safe or 'Layout'}.json"


def save_layout(name: str, hive: dict) -> Path:
    LAYOUTS_DIR.mkdir(exist_ok=True)
    path = _layout_path(name)
    data = {"storm_layout": 1, "saved": time.strftime("%Y-%m-%d %H:%M"),
            "hive": {k: hive[k] for k in LAYOUT_KEYS if k in hive}}
    tmp = path.with_name(path.name + ".tmp")
    _write_synced(tmp, json.dumps(data, indent=2, ensure_ascii=False))
    os.replace(tmp, path)
    return path


def read_layout(name: str) -> dict | None:
    try:
        data = json.loads(_layout_path(name).read_text(encoding="utf-8"))
        hive = data.get("hive") if isinstance(data, dict) else None
        if isinstance(hive, dict) and isinstance(hive.get("items"), list):
            return hive
    except Exception as e:
        log(f"layout {name!r} unreadable ({e})")
    return None


def log(text: str):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")
    except OSError:
        pass


def winbase(path: str) -> str:
    return ntpath.basename(path or "").lower()


def expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(path or ""))


def matchers(items: list[dict]) -> list[tuple]:
    """Pre-digested match rules for match_item (lower-cased, env vars expanded) so a poll over N windows
    doesn't redo this work N times per item."""
    out = []
    for it in items:
        mt = it.get("match_title")
        only = frozenset(x.lower() for x in (it.get("title_exe") or []))
        m = it.get("match")
        if m is None:
            tgt = expand(it.get("target", ""))
            m = [winbase(tgt)] if tgt.lower().endswith(".exe") else []
        out.append((mt.lower() if mt else "", only, frozenset(x.lower() for x in m)))
    return out


def match_item(items: list[dict], title: str, exe: str, rules: list[tuple] | None = None) -> int | None:
    """Which hive item does a window (title + process exe) belong to?"""
    if rules is None:
        rules = matchers(items)
    t = (title or "").lower()
    base = winbase(exe)
    for i, (mt, only, _) in enumerate(rules):
        if mt and mt in t:
            if only and base and base not in only:
                continue        # e.g. an Explorer window on the "Carmel" folder isn't Carmel itself
            return i
    if not base:
        return None
    for i, (_, _, exes) in enumerate(rules):
        if base in exes:
            return i
    return None


# --------------------------------------------------------------------------------------
# Start Menu import — every program, sorted into themed groups
# --------------------------------------------------------------------------------------
START_MENU_DIRS = [
    Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
]
SKIP_NAME = re.compile(
    r"uninstall|un-install|\bremove\b|readme|read me|\bhelp\b|documentation|\bdocs?\b|manual|licen[cs]e|"
    r"release notes|changelog|what'?s new|website|web site|\bsupport\b|\bfaq\b|on the web|online guide|"
    r"\bsetup\b|installer|\brepair\b|\bmodify\b|report a bug|send feedback|\bupdater?\b", re.I)
SKIP_EXT = {".txt", ".pdf", ".chm", ".htm", ".html", ".rtf", ".md", ".log", ".ini", ".xml", ".hlp",
            ".doc", ".docx", ".url.txt"}
SKIP_FOLDERS = {"startup"}
SYSTEM_FOLDERS = re.compile(r"windows|accessib|accessories|administrative|system tools|maintenance|"
                            r"powershell|ease of access", re.I)

CATEGORIES = [
    ("Games", r"steam|epic games|battle\.?net|gog galaxy|ubisoft|\bea app\b|\borigin\b|riot|xbox|minecraft|"
              r"playnite|itch|rockstar|bethesda|\bgames?\b|rungameid|launcher"),
    ("Internet & Chat", r"chrome|firefox|\bedge\b|opera|brave|vivaldi|discord|slack|zoom|teams|telegram|"
                        r"whatsapp|signal|skype|outlook|\bmail\b|thunderbird|messenger|browser"),
    ("Media & Creative", r"\bvlc\b|spotify|\bobs\b|audacity|gimp|krita|blender|photoshop|premiere|davinci|"
                         r"resolve|handbrake|\bmpc|media player|\bmusic\b|\bphotos?\b|\bvideos?\b|camera|"
                         r"clipchamp|\bpaint\b|movies|plex|kodi|foobar|itunes|sound recorder|comfy|"
                         r"stable diffusion|inkscape|affinity|lightroom|illustrator|after effects|figma|"
                         r"media|\bdeck\b|\bmpv\b|potplayer|mkv|cin[eé]ma|\bfilms?\b|movie|anime|manga|comic"),
    ("Dev & Terminal", r"visual studio|\bcode\b|python|\bidle\b|\bgit\b|github|terminal|powershell|"
                       r"command prompt|\bcmd\b|\bwsl\b|ubuntu|debian|kali|docker|node\.?js|jetbrains|pycharm|"
                       r"intellij|android studio|notepad\+\+|sublime|unity|unreal|godot|anaconda|jupyter|"
                       r"postman|putty|winscp|filezilla|developer|\bsdk\b|arduino|cursor|claude"),
    ("Office & Notes", r"\bword\b|excel|powerpoint|onenote|\boffice\b|\baccess\b|publisher|acrobat|\bpdf\b|"
                       r"libreoffice|notion|obsidian|evernote|calendar|to ?do|sticky notes|planner"),
    ("Windows & System", r"control panel|task manager|settings|regedit|registry|device manager|\bdisk\b|"
                         r"computer management|event viewer|services|resource monitor|defragment|"
                         r"character map|magnifier|narrator|on-screen keyboard|remote desktop|snipping|"
                         r"calculator|\bclock\b|notepad|wordpad|file explorer|\brun\b|microsoft store|"
                         r"recovery|odbc|iscsi|print management|task scheduler|performance monitor|"
                         r"memory diagnostic|security|defender|backup|phone link|feedback hub|get help|"
                         r"\btips\b|\bmaps\b|weather|quick assist|steps recorder|\bxps\b|\bfax\b|3d viewer|"
                         r"copilot|cortana|windows|system|dev home|power automate|\bdrivers?\b"),
]
_CAT_RX = [(g, re.compile(rx, re.I)) for g, rx in CATEGORIES]


def categorize(name: str, folder: str = "", target: str = "", appid: str = "") -> str:
    """Pick a themed group for a Start Menu program."""
    base = winbase(target)
    for text in (name, "" if base in HOST_EXES else base):
        for group, rx in _CAT_RX:
            if text and rx.search(text):
                return group
    if folder:
        if re.search(r"steam|games?|epic|gog|ubisoft|riot|battle", folder, re.I):
            return "Games"
        if SYSTEM_FOLDERS.search(folder):
            return "Windows & System"
        for group, rx in _CAT_RX:
            if rx.search(folder):
                return group
    if appid.lower().startswith(("microsoft.windows", "windows.", "microsoft.")):
        return "Windows & System"
    return "Apps"


def parse_url_file(path: Path) -> dict:
    """Internet shortcut (.url): Steam games live in the Start Menu like this."""
    out = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip().lower()] = v.strip()
    except OSError:
        pass
    return out


def scan_start_menu(dirs=None) -> list[tuple[str, dict]]:
    """[(group, item)] for every launchable program in the Start Menu folders."""
    found: list[tuple[str, dict]] = []
    seen: set[str] = set()
    for root in (dirs or START_MENU_DIRS):
        if not root.is_dir():
            continue
        for f in sorted(root.rglob("*")):
            if f.suffix.lower() not in (".lnk", ".url") or not f.is_file():
                continue
            rel = f.relative_to(root).parts
            folder = rel[0] if len(rel) > 1 else ""
            if folder.lower() in SKIP_FOLDERS:
                continue
            name = f.stem.strip()
            if not name or SKIP_NAME.search(name) or name.lower() in seen:
                continue
            if f.suffix.lower() == ".url":
                info = parse_url_file(f)
                url = info.get("url", "")
                if not url or url.lower().startswith(("http:", "https:")):
                    continue                          # web links, not programs
                item = {"name": name, "target": str(f), "match": []}
                icon = expand(info.get("iconfile", ""))
                if icon:
                    item["icon"] = icon
                tgt = url
            else:
                item = item_from_lnk(f)
                item["name"] = name
                tgt = (item.get("fallback") or {}).get("target", "")
                if tgt and Path(tgt).suffix.lower() in SKIP_EXT:
                    continue
                if tgt and re.match(r"^[a-zA-Z]:[\\/]", tgt) and IS_WIN and not Path(tgt).exists():
                    continue                          # stale shortcut to an uninstalled program
            seen.add(name.lower())
            found.append((categorize(name, folder, tgt), item))
    return found


# Known-folder GUIDs that appear in Get-StartApps AppIDs for desktop programs
KNOWN_FOLDERS = {
    "{6D809377-6AF0-444B-8957-A3773F02200E}": os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", ""),
    "{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}": os.environ.get("ProgramFiles(x86)", ""),
    "{F38BF404-1D43-42F2-9305-67DE0B28FC23}": os.environ.get("windir", ""),
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}": os.path.join(os.environ.get("windir", ""), "System32"),
    "{D65231B0-B2F1-4857-A4CE-A8E7C6EA7D27}": os.path.join(os.environ.get("windir", ""), "SysWOW64"),
    "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}": os.environ.get("LOCALAPPDATA", ""),
    "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}": os.environ.get("APPDATA", ""),
    "{5E6C858F-0E22-4760-9AFE-EA3317B67173}": os.environ.get("USERPROFILE", ""),
    "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}": os.environ.get("PROGRAMDATA", ""),
    "{905E63B6-C1BF-494E-B29C-65B732D3D21A}": os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", ""),
}


def expand_known_folder(path: str) -> str:
    p = path or ""
    for guid, folder in KNOWN_FOLDERS.items():
        if p.upper().startswith(guid) and folder:
            return folder + p[len(guid):]
    return expand(p)


# --------------------------------------------------------------------------------------
# Background ("tray") apps — what the little icons by the clock would show
# --------------------------------------------------------------------------------------
def read_tray_registry() -> list[dict]:
    """Windows 11 keeps every app that has shown a notification-area icon under
    HKCU\\Control Panel\\NotifyIconSettings (exe path, tooltip and a PNG snapshot of the icon)."""
    if not IS_WIN:
        return []
    import winreg
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings")
    except OSError:
        return out
    with root:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, sub) as k:
                    def val(name, default=None):
                        try:
                            return winreg.QueryValueEx(k, name)[0]
                        except OSError:
                            return default
                    exe = val("ExecutablePath", "")
                    if exe:
                        out.append({"exe": expand_known_folder(exe), "tooltip": val("InitialTooltip", "") or "",
                                    "png": val("IconSnapshot", None), "promoted": bool(val("IsPromoted", 0))})
            except OSError:
                continue
    return out


TRAY_SKIP_EXES = HOST_EXES | {"explorer.exe", "searchhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
                              "textinputhost.exe", "systemsettings.exe", "applicationframehost.exe"}


def _window_matches(it: dict, w: dict) -> bool:
    title = (w.get("title") or "").lower()
    base = winbase(w.get("exe", ""))
    mt = (it.get("match_title") or "").lower()
    only = [x.lower() for x in (it.get("title_exe") or [])]
    if mt:
        return mt in title and (not only or base in only)
    m = [x.lower() for x in (it.get("match") or [])]
    if not m:
        tgt = expand(it.get("target", ""))
        m = [winbase(tgt)] if tgt.lower().endswith(".exe") else []
    return bool(base) and base in m


def build_tray_entries(procs: dict[int, str], windows: list[dict], registry: list[dict],
                       apps: list[dict], hidden: list[str], own_pids: set[int]) -> list[dict]:
    """Merge the tray registry with running processes, plus Hive apps marked for the popup (like Dusk,
    which hides itself when closed but has no tray icon of its own)."""
    for w in windows:
        w["exe"] = procs.get(w["pid"], "")
    by_path: dict[str, list[int]] = {}
    by_base: dict[str, list[int]] = {}
    for pid, exe in procs.items():
        if pid in own_pids or not exe:
            continue
        by_path.setdefault(exe.lower(), []).append(pid)
        by_base.setdefault(winbase(exe), []).append(pid)
    hide = {h.lower() for h in hidden}
    entries: list[dict] = []
    seen: set[str] = set()
    for r in registry:
        exe = r.get("exe") or ""
        base = winbase(exe)
        if not base or base in TRAY_SKIP_EXES or base in seen or base in hide or exe.lower() in hide:
            continue
        pids = by_path.get(exe.lower()) or by_base.get(base)
        if not pids:
            continue
        seen.add(base)
        tip = (r.get("tooltip") or "").strip().splitlines()
        name = tip[0].strip() if tip and tip[0].strip() else ntpath.splitext(ntpath.basename(exe))[0]
        if " - " in name and len(name.split(" - ")[0]) >= 3:
            name = name.split(" - ")[0].strip()        # "Windows Security - No actions needed." -> "Windows Security"
        if len(name) > 40:
            name = ntpath.splitext(ntpath.basename(exe))[0]
        entries.append({"key": "reg:" + base, "kind": "tray", "name": name, "exe": exe, "pids": sorted(pids),
                        "windows": [w for w in windows if w["pid"] in pids], "png": r.get("png")})
    for it in apps:
        wins = [w for w in windows if w["pid"] not in own_pids and _window_matches(it, w)]
        if not wins:
            continue
        entries.append({"key": "app:" + it.get("name", ""), "kind": "app", "name": it.get("name", "App"),
                        "item": it, "exe": wins[0].get("exe", ""), "pids": sorted({w["pid"] for w in wins}),
                        "windows": wins, "png": None})
    for e in entries:
        vis = [w for w in e["windows"] if w["visible"] and not w["tool"] and not w["owned"] and not w["iconic"]]
        mins = [w for w in e["windows"] if w["iconic"]]
        e["status"] = (f"{len(vis)} window" + ("s" if len(vis) > 1 else "")) if vis else \
            ("minimized" if mins else "in the background")
    entries.sort(key=lambda e: e["name"].lower())
    return entries


def main_window(entry: dict) -> dict | None:
    """The window worth showing for an entry: a real app window (visible first, else the biggest hidden one)."""
    cands = [w for w in entry["windows"] if not w["tool"] and not w["owned"] and w["w"] * w["h"] >= 40000]
    if not cands:
        return None
    cands.sort(key=lambda w: (not w["visible"], -(w["w"] * w["h"])))
    return cands[0]

STARTAPPS_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$pk = @{}; Get-AppxPackage | ForEach-Object { $pk[$_.PackageFamilyName] = $_ }
$out = foreach ($a in Get-StartApps) {
  $logo = $null
  if ($a.AppID -match '^([^!]+)!(.+)$') {
    $p = $pk[$matches[1]]; $aid = $matches[2]
    if ($p) {
      try {
        [xml]$m = Get-Content (Join-Path $p.InstallLocation 'AppxManifest.xml') -Raw
        $app = $m.Package.Applications.Application | Where-Object { $_.Id -eq $aid } | Select-Object -First 1
        $ve = $app.VisualElements
        $rel = $ve.Square44x44Logo; if (-not $rel) { $rel = $ve.Square150x150Logo }
        if (-not $rel) { $rel = $m.Package.Properties.Logo }
        if ($rel) {
          $full = Join-Path $p.InstallLocation $rel
          $dir = Split-Path $full
          $base = [IO.Path]::GetFileNameWithoutExtension($full); $ext = [IO.Path]::GetExtension($full)
          $c = Get-ChildItem $dir -Filter "$base*$ext" | Where-Object { $_.Name -notmatch 'contrast|altform-lightunplated|altform-unplated_contrast' } |
               Sort-Object Length -Descending | Select-Object -First 1
          if ($c) { $logo = $c.FullName } elseif (Test-Path $full) { $logo = $full }
        }
      } catch {}
    }
  }
  [pscustomobject]@{ name = $a.Name; appid = $a.AppID; logo = $logo }
}
@($out) | ConvertTo-Json -Compress
"""


def items_from_startapps(apps: list[dict], have: set[str]) -> list[tuple[str, dict]]:
    """Store apps and anything Get-StartApps lists that the shortcut scan didn't find."""
    out = []
    for a in apps or []:
        name = (a.get("name") or "").strip()
        appid = (a.get("appid") or "").strip()
        if not name or not appid or name.lower() in have or SKIP_NAME.search(name):
            continue
        if appid.lower().startswith(("http:", "https:")):
            continue
        have.add(name.lower())
        item: dict = {"name": name, "target": f"shell:AppsFolder\\{appid}", "match": []}
        if "!" in appid:   # Store (UWP) app: its windows belong to ApplicationFrameHost
            item["match_title"] = name
            first = re.sub(r"[^a-z0-9]", "", name.split()[0].lower()) if name.split() else ""
            item["title_exe"] = ["applicationframehost.exe"] + ([first + ".exe"] if first else [])
            if a.get("logo"):
                item["icon"] = a["logo"]
        else:
            path = appid
            for guid, folder in KNOWN_FOLDERS.items():
                if path.upper().startswith(guid) and folder:
                    path = folder + path[len(guid):]
            if path.lower().endswith(".exe"):
                item["match"] = [winbase(path)]
                if Path(path).exists():
                    item["icon"] = path
        out.append((categorize(name, "", item.get("icon", ""), appid), item))
    return out


# --------------------------------------------------------------------------------------
# Qt
# --------------------------------------------------------------------------------------
from PySide6.QtCore import (QDateTime, QElapsedTimer, QFileInfo, QLineF, QLockFile, QObject, QPoint,
                            QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal)
from PySide6.QtNetwork import (QLocalServer, QLocalSocket, QNetworkAccessManager, QNetworkReply,
                               QNetworkRequest)
from PySide6.QtGui import (QActionGroup, QBrush, QColor, QCursor, QDesktopServices, QFont,
                           QFontDatabase, QFontMetrics, QIcon, QImage, QLinearGradient, QMovie,
                           QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient,
                           QRegion)
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QFileDialog,
                               QFileIconProvider, QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QMenu, QMessageBox, QPushButton, QSlider,
                               QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

try:
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    HAS_VIDEO = True
except Exception:  # pragma: no cover
    HAS_VIDEO = False

GLYPH_FONT: str | None = None  # resolved after QApplication exists
_icon_provider: QFileIconProvider | None = None


def _extract_icon(path: str, size: int = 256) -> QPixmap | None:
    """Pull an exe/dll/ico icon straight from its resources at `size` px. Windows' shell "jumbo" icon for
    apps that only ship 32/48px icons is a tiny icon parked in the corner of an empty 256px canvas;
    PrivateExtractIcons instead hands back the best-fitting image stretched to the full size."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.WinDLL("user32")
        fn = u.PrivateExtractIconsW
        fn.argtypes = [wt.LPCWSTR, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       ctypes.POINTER(wt.HICON), ctypes.POINTER(wt.UINT), wt.UINT, wt.UINT]
        fn.restype = wt.UINT
        u.DestroyIcon.argtypes = [wt.HICON]
        hicon, iid = wt.HICON(), wt.UINT()
        n = fn(path, 0, size, size, ctypes.byref(hicon), ctypes.byref(iid), 1, 0)
        if n in (0, 0xFFFFFFFF) or not hicon.value:
            return None
        try:
            if hasattr(QImage, "fromHICON"):
                img = QImage.fromHICON(hicon.value)
            else:
                img = _hicon_to_image(hicon)
        finally:
            u.DestroyIcon(hicon)
        return None if img is None or img.isNull() else QPixmap.fromImage(img)
    except Exception:
        return None


def _hicon_to_image(hicon) -> QImage | None:
    """HICON → QImage by hand (GetIconInfo + GetDIBits), for Qt builds without QImage.fromHICON."""
    import ctypes
    from ctypes import wintypes as wt

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                    ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("bmType", wt.LONG), ("bmWidth", wt.LONG), ("bmHeight", wt.LONG),
                    ("bmWidthBytes", wt.LONG), ("bmPlanes", wt.WORD), ("bmBitsPixel", wt.WORD),
                    ("bmBits", ctypes.c_void_p)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    u.GetIconInfo.argtypes = [wt.HICON, ctypes.POINTER(ICONINFO)]
    g.GetObjectW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p]
    g.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    g.DeleteObject.argtypes = [wt.HANDLE]
    u.GetDC.restype = wt.HDC
    u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    ii = ICONINFO()
    if not u.GetIconInfo(hicon, ctypes.byref(ii)):
        return None
    try:
        if not ii.hbmColor:
            return None
        bm = BITMAP()
        g.GetObjectW(ii.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm))
        w, h = bm.bmWidth, bm.bmHeight
        if w <= 0 or h <= 0:
            return None

        def bits(hbmp) -> bytes:
            bih = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(w * h * 4)
            hdc = u.GetDC(None)
            try:
                g.GetDIBits(hdc, hbmp, 0, h, buf, ctypes.byref(bih), 0)
            finally:
                u.ReleaseDC(None, hdc)
            return buf.raw

        px = bytearray(bits(ii.hbmColor))
        if not any(px[3::4]) and ii.hbmMask:          # old-style icon: no alpha, transparency is in the mask
            mk = bits(ii.hbmMask)
            for i in range(0, len(px), 4):
                px[i + 3] = 0 if mk[i] else 255
        return QImage(bytes(px), w, h, w * 4, QImage.Format_ARGB32).copy()
    finally:
        if ii.hbmColor:
            g.DeleteObject(ii.hbmColor)
        if ii.hbmMask:
            g.DeleteObject(ii.hbmMask)


def file_icon(path: str) -> QPixmap | None:
    """The real Windows icon of a file/exe/shortcut (largest available)."""
    global _icon_provider
    if Path(path).suffix.lower() in (".exe", ".dll", ".ico"):
        pm = _extract_icon(path)
        if pm is not None and not pm.isNull():
            return pm
    if _icon_provider is None:
        _icon_provider = QFileIconProvider()
    ic = _icon_provider.icon(QFileInfo(path))
    if ic.isNull():
        return None
    pm = ic.pixmap(QSize(256, 256))
    return pm if not pm.isNull() else None


def scaled(pm: QPixmap, size: int, dpr: float = 2.0) -> QPixmap:
    out = pm.scaled(int(size * dpr), int(size * dpr), Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out.setDevicePixelRatio(dpr)
    return out


def _alpha_bbox(img: QImage, thresh: int = 24) -> QRect | None:
    """Bounding box of the pixels that are actually visible (alpha above thresh)."""
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    if w == 0 or h == 0:
        return None
    data = bytes(img.constBits())[: bpl * h]
    a = 3 if __import__("sys").byteorder == "little" else 0   # ARGB32 is BGRA in memory on x86
    rows = [y for y in range(h) if max(data[y * bpl + a: y * bpl + w * 4: 4]) > thresh]
    if not rows:
        return None
    y0, y1 = rows[0], rows[-1]
    cols = [x for x in range(w)
            if max(data[y0 * bpl + x * 4 + a: y1 * bpl + x * 4 + a + 1: bpl]) > thresh]
    if not cols:
        return None
    return QRect(cols[0], y0, cols[-1] - cols[0] + 1, y1 - y0 + 1)


def normalize_icon(pm: QPixmap, fill: float = 0.84) -> QPixmap:
    """Make every icon sit the same way in its cell: crop away transparent padding (Windows often hands
    back a small 32/48px icon parked in the top-left corner of a 256px canvas, and hand-made PNGs have
    uneven margins), then centre the artwork in a square canvas so it fills `fill` of it."""
    if pm is None or pm.isNull():
        return pm
    img = pm.toImage()
    box = _alpha_bbox(img)
    if box is None:
        return pm
    art = img.copy(box)
    side = max(box.width(), box.height())
    canvas_side = max(1, int(math.ceil(side / fill)))
    out = QImage(canvas_side, canvas_side, QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(QPointF((canvas_side - box.width()) / 2, (canvas_side - box.height()) / 2), art)
    p.end()
    return QPixmap.fromImage(out)


def glyph_pixmap(code: str, size: int, accent: QColor, fallback: str = "?") -> QPixmap:
    """Storm-style tile: frosted rounded square + Segoe Fluent/MDL2 glyph."""
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    r = QRectF(1.5, 1.5, size - 3, size - 3)
    g = QLinearGradient(r.topLeft(), r.bottomRight())
    g.setColorAt(0, QColor(255, 255, 255, 46))
    g.setColorAt(1, QColor(255, 255, 255, 14))
    p.setBrush(g)
    p.setPen(QPen(QColor(255, 255, 255, 60), 1))
    p.drawRoundedRect(r, size * 0.24, size * 0.24)
    if GLYPH_FONT:
        f = QFont(GLYPH_FONT)
        f.setPixelSize(int(size * 0.44))
        text = chr(int(code, 16))
    else:
        f = QFont()
        f.setPixelSize(int(size * 0.42))
        f.setBold(True)
        text = (fallback or "?")[0].upper()
    p.setFont(f)
    p.setPen(accent)
    p.drawText(r, Qt.AlignCenter, text)
    p.end()
    return pm


def bolt_pixmap(size: int, color: QColor) -> QPixmap:
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pts = [(0.60, 0.04), (0.20, 0.56), (0.46, 0.56), (0.36, 0.96), (0.80, 0.40), (0.54, 0.40), (0.66, 0.04)]
    path = QPainterPath(QPointF(pts[0][0] * size, pts[0][1] * size))
    for x, y in pts[1:]:
        path.lineTo(x * size, y * size)
    path.closeSubpath()
    p.fillPath(path, color)
    p.end()
    return pm


def power_pixmap(size: int, color: QColor) -> QPixmap:
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(color, max(2.0, size * 0.11), Qt.SolidLine, Qt.RoundCap)
    p.setPen(pen)
    m = size * 0.16
    r = QRectF(m, m, size - 2 * m, size - 2 * m)
    p.drawArc(r, 120 * 16, 300 * 16)          # open circle, gap at the top
    p.drawLine(QPointF(size / 2, m * 0.4), QPointF(size / 2, size * 0.48))
    p.end()
    return pm


_appx_roots: dict[str, str] | None = None


def appx_current_path(stale: str) -> str | None:
    """Map a file inside an old Store-app folder (…\\WindowsApps\\Name_1.2.3.0_x64__pubid\\Assets\\x.png)
    to the same file in the currently installed version. WindowsApps itself can't be listed, so the
    installed package folders are read from the per-user AppModel repository in the registry."""
    global _appx_roots
    m = re.search(r"\\windowsapps\\([^\\_]+)_[^\\]*?__([^\\]+)\\(.+)$", stale, re.I)
    if not m or os.name != "nt":
        return None
    name, pub, rest = m.group(1).lower(), m.group(2).lower(), m.group(3)
    if _appx_roots is None:
        _appx_roots = {}
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\Local Settings\Software"
                                 r"\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages")
            i = 0
            while True:
                try:
                    full = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(key, full) as sk:
                        root = winreg.QueryValueEx(sk, "PackageRootFolder")[0]
                    _appx_roots[full] = root
                except OSError:
                    pass
        except OSError:
            pass

    def ver(full: str) -> tuple:
        try:
            return tuple(int(x) for x in full.split("_")[1].split("."))
        except Exception:
            return ()
    cands = [(f, r) for f, r in _appx_roots.items()
             if f.lower().startswith(name + "_") and f.lower().endswith("__" + pub) and Path(r).is_dir()]
    for full, root in sorted(cands, key=lambda fr: ver(fr[0]), reverse=True):
        exact = Path(root) / rest
        if exact.is_file():
            return str(exact)
        d = exact.parent        # asset names can shift between versions: take the biggest same-stem image
        stem = exact.name.split(".")[0]
        try:
            alts = [f for f in d.glob(stem + "*" + exact.suffix) if "contrast" not in f.name.lower()]
        except OSError:
            alts = []
        if alts:
            return str(max(alts, key=lambda f: f.stat().st_size))
    return None


def icon_for(data: dict, size: int, accent: QColor) -> QPixmap:
    """Resolve an item's picture: glyph:XXXX, image, .exe/.lnk icon, or the target's icon."""
    icon = data.get("icon", "") or ""
    target = expand(data.get("target", ""))
    if icon.startswith("glyph:"):
        return glyph_pixmap(icon[6:], size, accent, data.get("name", "?"))
    pm = None
    ip = expand(icon)
    if ip and not Path(ip).exists() and "\\windowsapps\\" in ip.lower():
        moved = appx_current_path(ip)       # Store app updated → its versioned folder name changed
        if moved:
            ip = data["icon"] = moved
    if ip and Path(ip).exists():
        if Path(ip).suffix.lower() in (".exe", ".dll", ".lnk"):
            pm = file_icon(ip)
        else:
            pm = QPixmap(ip)
            if pm.isNull():
                pm = file_icon(ip)
    if (pm is None or pm.isNull()) and target and Path(target).exists():
        pm = file_icon(target)
    if pm is None or pm.isNull():
        return glyph_pixmap("E774" if "://" in target else "E8FC", size, accent, data.get("name", "?"))
    return scaled(normalize_icon(pm), size)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _mix(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor(int(_lerp(c1.red(), c2.red(), t)), int(_lerp(c1.green(), c2.green(), t)),
                  int(_lerp(c1.blue(), c2.blue(), t)))


# --------------------------------------------------------------------------------------
# The live 2D weather engine
#   sky gradient (day / dusk / night / custom) → sun · moon · stars → lightning bolts
#   → drifting clouds → [wallpaper dim] → rain · snow · sleet · hail → splashes → fog → flash
# --------------------------------------------------------------------------------------
SKY_PALETTES = {
    #          clear sky top / horizon       overcast top / horizon       cloud light / dark
    "day":   (("#2c6fbd", "#a9d3f2"), ("#5c6775", "#aab4bf"), ("#f2f5f9", "#4b5361")),
    "dusk":  (("#1c1f4d", "#e58f63"), ("#3a3550", "#8c7072"), ("#d9a7a0", "#2a2236")),
    "night": (("#050912", "#1a2436"), ("#0c1018", "#262c36"), ("#6b7a94", "#0d121b")),
}


def time_mode(now: QDateTime, sunrise: QDateTime | None, sunset: QDateTime | None) -> str:
    """day / dusk / night for 'auto' skies. Dawn uses the dusk palette."""
    if sunrise is None or sunset is None or not sunrise.isValid() or not sunset.isValid():
        h = now.time().hour() + now.time().minute() / 60
        sr, ss = 7.0, 18.5
    else:
        h = now.time().hour() + now.time().minute() / 60
        sr = sunrise.time().hour() + sunrise.time().minute() / 60
        ss = sunset.time().hour() + sunset.time().minute() / 60
    if abs(h - sr) < 0.75 or abs(h - ss) < 0.75:
        return "dusk"
    return "day" if sr < h < ss else "night"


_NOISE: QPixmap | None = None


def _noise_tile() -> QPixmap:
    """A small grey-noise tile used to dither sky gradients (no visible banding)."""
    global _NOISE
    if _NOISE is None:
        n = 128
        img = QImage(os.urandom(n * n), n, n, n, QImage.Format_Grayscale8).copy()
        _NOISE = QPixmap.fromImage(img)
    return _NOISE


class StormSky:
    MAX_DROPS = 1800
    CLOUD_SPRITES = 6
    # The slow layers (sky, sun/moon/stars, drifting clouds, and fog when nothing falls in front of it)
    # move a few px per second, so they are composited into one screen-sized pixmap and refreshed at this
    # rate instead of being re-blended every frame. Rain/snow/lightning still animate at the full fps.
    BACK_INTERVAL = 1 / 12

    def __init__(self):
        self._back: QPixmap | None = None
        self._back_key = None
        self._back_fog = False
        self._back_dirty = True
        self.back_age = 0.0
        self.w, self.h = 1, 1
        self.c = dict(DEFAULT_STORM)
        self.auto_mode = "night"
        self.drops: list[list[float]] = []      # [x, y, z, phase]  z: 0 far … 1 near
        self.splashes: list[list[float]] = []   # [x, y, age, z]
        self.clouds: list[list[float]] = []     # [sprite, x, y, speed-mult]
        self.stars: list[tuple[float, float, float, float]] = []
        self._masks: list[QPixmap] = []
        self._shade: list[QPixmap] = []
        self._lit: list[QPixmap] = []
        self._shade_key = None
        self._sky: QPixmap | None = None
        self._sky_key = None
        self._fog_key = None
        self._fog_band: QPixmap | None = None
        self._fog_blob: QPixmap | None = None
        self.flash = 0.0
        self.bolts: list[tuple[list[QPointF], float]] = []
        self.bolt_t = 0.0
        self.until_strike = 4.0
        self.reflash = -1.0
        self.t = 0.0

    # -- setup -----------------------------------------------------------------------
    def configure(self, c: dict):
        old = self.c
        self.c = _merge(DEFAULT_STORM, c)
        self._sync_drops()
        self._sync_clouds()
        self._back_dirty = True
        if old.get("lightning") != self.c["lightning"]:
            self._schedule()

    def set_auto_mode(self, mode: str):
        if mode != self.auto_mode:
            self.auto_mode = mode
            self._sync_clouds()
            self._back_dirty = True

    def resize(self, w: int, h: int):
        w, h = max(w, 1), max(h, 1)
        if (w, h) == (self.w, self.h):
            return
        self.w, self.h = w, h
        self.drops, self.clouds, self._masks = [], [], []
        self._sky = None
        self._back = None
        self._back_dirty = True
        self._shade_key = None
        rnd = random.Random(11)
        self.stars = [(rnd.uniform(0, w), rnd.uniform(0, h * 0.72) ** 1.0, rnd.uniform(0.6, 1.0),
                       rnd.uniform(0, 6.28)) for _ in range(int(260 * min(2.0, w * h / (1920 * 1080))))]
        self._sync_drops()
        self._sync_clouds()

    def mode(self) -> str:
        s = self.c.get("sky", "night")
        return self.auto_mode if s == "auto" else s

    def palette(self):
        """(top, horizon, cloud color) for the current sky + cloud cover."""
        mode = self.mode()
        if mode == "custom":
            top, bot = QColor(self.c["sky_top"]), QColor(self.c["sky_bottom"])
            light, dark = QColor("#7d8aa2"), QColor("#0d121b")
        else:
            (ct, cb), (ot, ob), (cl, cd) = SKY_PALETTES.get(mode, SKY_PALETTES["night"])
            o = min(1.0, float(self.c["clouds"]) * 0.85 + float(self.c["rain"]) * 0.3)
            top, bot = _mix(QColor(ct), QColor(ot), o), _mix(QColor(cb), QColor(ob), o)
            light, dark = QColor(cl), QColor(cd)
        return top, bot, _mix(light, dark, float(self.c["cloud_dark"]))

    def _area(self) -> float:
        return min(2.2, max(0.4, self.w * self.h / (1920 * 1080)))

    def _new_drop(self, anywhere: bool, z: float | None = None) -> list[float]:
        w, h = self.w, self.h
        z = random.random() if z is None else z
        y = random.uniform(-0.2 * h, h) if anywhere else random.uniform(-0.25 * h, -10)
        return [random.uniform(-0.45 * w, 1.45 * w), y, z, random.uniform(0, 6.283)]

    def _sync_drops(self):
        n = int(self.MAX_DROPS * float(self.c["rain"]) ** 1.35 * self._area())
        if len(self.drops) < n:
            self.drops.extend(self._new_drop(True) for _ in range(n - len(self.drops)))
        else:
            del self.drops[n:]

    def _make_masks(self):
        self._masks = []
        rnd = random.Random(7)
        for _ in range(self.CLOUD_SPRITES):
            cw = int(self.w * rnd.uniform(0.35, 0.65))
            ch = int(cw * rnd.uniform(0.26, 0.38))
            pm = QPixmap(cw, ch)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            for _ in range(40):
                cx = min(max(rnd.gauss(cw / 2, cw * 0.18), cw * 0.12), cw * 0.88)
                cy = min(max(rnd.gauss(ch * 0.55, ch * 0.1), ch * 0.3), ch * 0.7)
                taper = 1 - abs(cx - cw / 2) / (cw / 2) * 0.6
                r = min(rnd.uniform(0.35, 0.5) * ch * taper, cx, cw - cx, cy, ch - cy)
                g = QRadialGradient(cx, cy, r)
                g.setColorAt(0, QColor(255, 255, 255, 70))
                g.setColorAt(0.6, QColor(255, 255, 255, 30))
                g.setColorAt(1, QColor(255, 255, 255, 0))
                p.setBrush(g)
                p.drawEllipse(QPointF(cx, cy), r, r)
            p.end()
            self._masks.append(pm)

    def _tint(self, mask: QPixmap, color: QColor) -> QPixmap:
        out = QPixmap(mask)
        p = QPainter(out)
        p.setCompositionMode(QPainter.CompositionMode_SourceIn)
        p.fillRect(out.rect(), color)
        p.end()
        return out

    def _sync_clouds(self):
        if self.w < 64 or self.h < 64:
            return
        if not self._masks:
            self._make_masks()
        shade = self.palette()[2]
        key = shade.name()
        if key != self._shade_key:
            self._shade = [self._tint(m, shade) for m in self._masks]
            self._lit = [self._tint(m, QColor(214, 228, 255)) for m in self._masks]
            self._shade_key = key
        cov = float(self.c["clouds"])
        n = 0 if cov < 0.02 else int(round(2 + 18 * cov))
        while len(self.clouds) < n:
            i = random.randrange(len(self._masks))
            m = self._masks[i]
            self.clouds.append([i, random.uniform(-m.width(), self.w),
                                random.uniform(-0.45 * m.height(), self.h * 0.32 - m.height() * 0.4),
                                random.uniform(0.6, 1.4)])
        del self.clouds[n:]

    def _schedule(self):
        f = float(self.c["lightning"])
        if f <= 0.001:
            self.until_strike = float("inf")
        else:
            self.until_strike = max(0.6, random.expovariate(1 / _lerp(70.0, 2.5, f)))

    # -- lightning -------------------------------------------------------------------
    def _jag(self, x0, y0, x1, y1, disp, depth) -> list[QPointF]:
        pts = [(x0, y0), (x1, y1)]
        for _ in range(depth):
            new = [pts[0]]
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                new.append(((ax + bx) / 2 + random.uniform(-disp, disp),
                            (ay + by) / 2 + random.uniform(-disp, disp) * 0.3))
                new.append((bx, by))
            pts = new
            disp *= 0.55
        return [QPointF(x, y) for x, y in pts]

    def strike(self):
        w, h = self.w, self.h
        self.flash = 1.0
        self.reflash = random.uniform(0.08, 0.18) if random.random() < 0.4 else -1
        if self.c["bolts"]:
            x0 = random.uniform(0.08, 0.92) * w
            y0 = random.uniform(0.02, 0.12) * h
            x1 = x0 + random.uniform(-0.22, 0.22) * w
            y1 = random.uniform(0.5, 0.92) * h
            main = self._jag(x0, y0, x1, y1, w * 0.05, 7)
            self.bolts = [(main, 1.0)]
            for _ in range(random.randint(2, 6)):
                s = main[random.randint(len(main) // 8, len(main) * 2 // 3)]
                ex = s.x() + random.uniform(-0.14, 0.14) * w
                ey = s.y() + random.uniform(0.06, 0.22) * h
                self.bolts.append((self._jag(s.x(), s.y(), ex, ey, w * 0.025, 5), 0.45))
            self.bolt_t = 0.42
        self._schedule()

    # -- simulation ------------------------------------------------------------------
    def step(self, dt: float):
        c, w, h = self.c, self.w, self.h
        self.t += dt
        f = dt * 60.0
        kind = c.get("precip", "rain")
        speed = 6 + 28 * float(c["speed"])
        wind = float(c["wind"])
        depth = float(c["depth"])
        splashes = c["splashes"] and kind in ("rain", "sleet", "hail")
        sp = self.splashes
        t = self.t
        self.back_age += dt
        # per-frame constants hoisted out of the per-drop loop (this loop runs for every drop, every frame)
        dk = depth * 0.65
        gk = h * 0.22 * depth
        sin = math.sin
        snow = kind == "snow"
        if snow:
            sy = (0.9 + 3.4 * float(c["speed"])) * f
            sx = wind * (1.5 + 6 * float(c["speed"])) * f
            t13, wob = t * 1.3, 0.7 * f
        else:
            sy = speed * f
            sx = wind * speed * 0.75 * f
            hail, sleet = kind == "hail", kind == "sleet"
        for d in self.drops:
            z = d[2]
            k = 1 - dk * (1 - z)
            if snow:
                d[0] += sx * k + sin(t13 + d[3]) * wob
                d[1] += sy * k
            else:
                d[0] += sx * k
                d[1] += sy * k * (0.85 if hail or (sleet and d[3] < 2.1) else 1.0)
            ground = h - (1 - z) * gk
            if d[1] > ground:
                if splashes and z > 0.45 and len(sp) < 450:
                    sp.append([d[0], ground, 0.0, z])
                d[0], d[1], d[2], d[3] = self._new_drop(False, z)
        for s in sp:
            s[2] += dt
        self.splashes = [s for s in sp if s[2] < 0.26]

        drift = (wind * 0.9 + 0.12) * (8 + 70 * float(c["cloud_speed"]))
        for cl in self.clouds:
            m = self._masks[cl[0]]
            cl[1] += drift * cl[3] * dt
            if cl[1] > w + 20:
                cl[1] = -m.width()
            elif cl[1] < -m.width() - 20:
                cl[1] = w

        self.until_strike -= dt
        if self.until_strike <= 0:
            self.strike()
        if self.reflash > 0:
            self.reflash -= dt
            if self.reflash <= 0:
                self.flash = max(self.flash, 0.8)
                self.reflash = -1
        self.flash = max(0.0, self.flash - dt * 3.0)
        self.bolt_t = max(0.0, self.bolt_t - dt)

    # -- painting --------------------------------------------------------------------
    def animated(self) -> bool:
        """Is anything on screen that has to move every frame (precipitation, splashes, lightning)?
        If not, the desktop only needs a repaint each time the cached back layer refreshes."""
        return bool(self.drops or self.splashes or self.flash > 0 or self.bolt_t > 0)

    def back_stale(self) -> bool:
        return self._back is None or self._back_dirty or self.back_age >= self.BACK_INTERVAL

    def can_cache(self) -> bool:
        # lightning is drawn between the sky and the clouds (and lights the clouds), so while a strike
        # is on screen the full layered path is used for that fraction of a second
        return self.flash <= 0 and self.bolt_t <= 0

    def back_layer(self, accent: QColor, dpr: float, refresh: bool = False) -> QPixmap:
        """Sky + celestial + clouds (+ fog when no drops are in front of it), in device pixels so it
        blits 1:1 with no per-frame scaling. Re-rendered at BACK_INTERVAL, not every frame. Timed refreshes happen only when `refresh` is set
        (the desktop's own whole-screen tick), so a small partial repaint can never refresh just part
        of the screen and leave a seam in the drifting clouds."""
        fog_in = float(self.c["fog"]) > 0.01 and not self.drops and not self.splashes
        key = (self.w, self.h, dpr, accent.name())
        if self._back is None or key != self._back_key or self._back_dirty or fog_in != self._back_fog \
                or (refresh and self.back_age >= self.BACK_INTERVAL):
            pm = self._back if (self._back is not None and key == self._back_key) else None
            if pm is None:
                pm = QPixmap(max(1, int(self.w * dpr)), max(1, int(self.h * dpr)))
                pm.setDevicePixelRatio(dpr)
            p = QPainter(pm)
            self.paint_back(p, draw_sky=True, accent=accent)
            if fog_in:
                self._paint_fog(p)
            p.end()
            self._back, self._back_key, self._back_fog = pm, key, fog_in
            self.back_age = 0.0
            self._back_dirty = False
        return self._back

    @property
    def fog_cached(self) -> bool:
        return self._back_fog

    def sky_pixmap(self, accent: QColor) -> QPixmap:
        top, bot, _ = self.palette()
        key = (self.w, self.h, top.name(), bot.name(), accent.name(), self.mode())
        if self._sky is None or key != self._sky_key:
            pm = QPixmap(self.w, self.h)
            p = QPainter(pm)
            g = QLinearGradient(0, 0, 0, self.h)
            g.setColorAt(0.0, top)
            g.setColorAt(0.6, _mix(top, bot, 0.6))
            g.setColorAt(1.0, bot)
            p.fillRect(pm.rect(), g)
            if self.mode() in ("night", "custom"):
                glow = QColor(accent)
                glow.setAlpha(22)
                rg = QRadialGradient(self.w * 0.5, self.h * 1.05, self.w * 0.6)
                rg.setColorAt(0, glow)
                rg.setColorAt(1, QColor(0, 0, 0, 0))
                p.fillRect(pm.rect(), rg)
            p.setOpacity(0.045)
            p.drawTiledPixmap(pm.rect(), _noise_tile())
            p.end()
            self._sky, self._sky_key = pm, key
        return self._sky

    def _paint_celestial(self, p: QPainter):
        if not self.c.get("celestial", True):
            return
        mode = self.mode()
        clear = max(0.0, 1.0 - float(self.c["clouds"]) * 1.05 - float(self.c["rain"]) * 0.4)
        if clear <= 0.02:
            return
        w, h = self.w, self.h
        p.setPen(Qt.NoPen)
        if mode == "day" or mode == "dusk":
            sx, sy = (w * 0.8, h * 0.17) if mode == "day" else (w * 0.74, h * 0.8)
            r = w * (0.26 if mode == "day" else 0.36)
            core = QColor(255, 250, 235) if mode == "day" else QColor(255, 196, 140)
            rg = QRadialGradient(QPointF(sx, sy), r)
            for stop, a in ((0.0, 230), (0.05, 210), (0.12, 90), (0.4, 28), (1.0, 0)):
                col = QColor(core)
                col.setAlpha(int(a * clear))
                rg.setColorAt(stop, col)
            p.setBrush(rg)
            p.drawEllipse(QPointF(sx, sy), r, r)
        if mode in ("night", "dusk", "custom"):
            vis = clear * (1.0 if mode != "dusk" else 0.35)
            if self.stars and vis > 0.02:
                buckets: tuple[list, list, list] = ([], [], [])
                for x, y, b, ph in self.stars:
                    tw = 0.5 + 0.5 * math.sin(self.t * (1.2 + b) + ph)
                    buckets[min(2, int(tw * b * 3))].append(QPointF(x, y))
                for pts, a, wd in zip(buckets, (60, 130, 220), (1.2, 1.6, 2.2)):
                    if pts:
                        p.setPen(QPen(QColor(235, 242, 255, int(a * vis)), wd, Qt.SolidLine, Qt.RoundCap))
                        p.drawPoints(pts)
                p.setPen(Qt.NoPen)
            if mode == "night":
                mx, my, mr = w * 0.78, h * 0.16, max(18.0, w * 0.016)
                rg = QRadialGradient(QPointF(mx, my), mr * 6)
                rg.setColorAt(0, QColor(220, 230, 255, int(70 * clear)))
                rg.setColorAt(1, QColor(220, 230, 255, 0))
                p.setBrush(rg)
                p.drawEllipse(QPointF(mx, my), mr * 6, mr * 6)
                p.setBrush(QColor(236, 241, 250, int(240 * clear)))
                p.drawEllipse(QPointF(mx, my), mr, mr)
                p.setBrush(QColor(200, 210, 228, int(70 * clear)))   # a few soft maria
                for ox, oy, rr in ((-0.3, -0.2, 0.28), (0.25, 0.15, 0.22), (-0.05, 0.35, 0.16)):
                    p.drawEllipse(QPointF(mx + ox * mr, my + oy * mr), rr * mr, rr * mr)

    def paint_back(self, p: QPainter, draw_sky: bool, accent: QColor):
        if draw_sky:
            p.drawPixmap(0, 0, self.sky_pixmap(accent))
            p.setRenderHint(QPainter.Antialiasing)
            self._paint_celestial(p)
            p.setRenderHint(QPainter.Antialiasing, False)
        bright = float(self.c["lightning_bright"])
        if self.bolts and self.bolt_t > 0:
            flicker = 1.0 if int(self.bolt_t * 30) % 3 else 0.45
            a = flicker * min(1.0, self.bolt_t / 0.15) * bright
            p.setRenderHint(QPainter.Antialiasing)
            for pts, wgt in self.bolts:
                poly = QPolygonF(pts)
                for width, alpha, col in ((14 * wgt, 26, QColor(150, 190, 255)),
                                          (5 * wgt, 90, QColor(190, 215, 255)),
                                          (1.6 * wgt + 0.6, 255, QColor(255, 255, 255))):
                    col.setAlpha(int(alpha * a))
                    p.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                    p.drawPolyline(poly)
            p.setRenderHint(QPainter.Antialiasing, False)
        if self.clouds and self._shade:
            p.setOpacity(0.35 + 0.6 * float(self.c["clouds"]))
            for i, x, y, _ in self.clouds:
                p.drawPixmap(QPointF(x, y), self._shade[i])
            if self.flash > 0:
                p.setOpacity(min(1.0, self.flash * bright * 0.9))
                for i, x, y, _ in self.clouds:
                    p.drawPixmap(QPointF(x, y), self._lit[i])
            p.setOpacity(1.0)

    def _fog_cache(self, fog: float):
        bot = self.palette()[1]
        key = (self.w, self.h, bot.name(), round(fog, 2))
        if key == self._fog_key:
            return
        w, h = self.w, self.h
        fc = QColor(bot).lighter(190)
        band = QPixmap(w, h - h // 2)
        band.fill(Qt.transparent)
        p = QPainter(band)
        g = QLinearGradient(0, 0, 0, band.height())
        fc.setAlpha(0)
        g.setColorAt(0, fc)
        fc.setAlpha(int(150 * fog))
        g.setColorAt(1, fc)
        p.fillRect(band.rect(), g)
        p.end()
        rx, ry = int(w * 0.28), int(h * 0.11)
        blob = QPixmap(2 * rx, 2 * ry)
        blob.fill(Qt.transparent)
        p = QPainter(blob)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(1.0, ry / rx)
        rg = QRadialGradient(QPointF(rx, rx), rx)
        fc.setAlpha(int(70 * fog))
        rg.setColorAt(0, fc)
        fc.setAlpha(0)
        rg.setColorAt(1, fc)
        p.setPen(Qt.NoPen)
        p.setBrush(rg)
        p.drawEllipse(QPointF(rx, rx), rx, rx)
        p.end()
        self._fog_band, self._fog_blob, self._fog_key = band, blob, key

    def _paint_fog(self, p: QPainter):
        c, w, h = self.c, self.w, self.h
        fog = float(c["fog"])
        if fog <= 0.01:
            return
        self._fog_cache(fog)
        p.drawPixmap(0, h // 2, self._fog_band)
        dirn = 1 if float(c["wind"]) >= 0 else -1
        bw, bh = self._fog_blob.width(), self._fog_blob.height()
        for i in range(5):
            span = w * 1.6
            x = ((i * 0.33 * w + dirn * self.t * (10 + 6 * i)) % span) - 0.3 * w
            y = h * (0.74 + 0.05 * math.sin(self.t * 0.15 + i * 1.7))
            p.drawPixmap(QPointF(x - bw / 2, y - bh / 2), self._fog_blob)

    def paint_front(self, p: QPainter, fog: bool = True):
        c, w, h = self.c, self.w, self.h
        kind = c.get("precip", "rain")
        depth = float(c["depth"])
        if self.drops:
            col = QColor(c["rain_color"])
            lines: tuple[list, list, list] = ([], [], [])
            dots: tuple[list, list, list] = ([], [], [])
            wind = float(c["wind"])
            ux, uy = wind * 0.75, 1.0
            n = math.hypot(ux, uy)
            ux, uy = ux / n, uy / n
            base_len = (6 + 50 * float(c["length"])) * (0.55 if kind == "sleet" else 1.0)
            for x, y, z, ph in self.drops:
                layer = 0 if z < 0.4 else 1 if z < 0.75 else 2
                if kind == "snow" or kind == "hail" or (kind == "sleet" and ph < 2.1):
                    dots[layer].append(QPointF(x, y))
                else:
                    ln = base_len * (1 - depth * 0.6 * (1 - z))
                    lines[layer].append(QLineF(x, y, x - ux * ln, y - uy * ln))
            for ls, alpha, width in zip(lines, (50, 95, 165), (1.0, 1.0, 1.5)):
                if ls:
                    col.setAlpha(alpha)
                    p.setPen(QPen(col, width))
                    p.drawLines(ls)
            if any(dots):
                p.setRenderHint(QPainter.Antialiasing)
                if kind == "snow":
                    spec = ((120, 2.6), (185, 4.0), (240, 6.0))
                    dc = QColor(246, 249, 255)
                elif kind == "hail":
                    spec = ((170, 2.6), (215, 3.4), (245, 4.4))
                    dc = QColor(236, 242, 250)
                else:
                    spec = ((120, 1.8), (175, 2.4), (225, 3.0))
                    dc = QColor(220, 232, 246)
                for pts, (alpha, wd) in zip(dots, spec):
                    if not pts:
                        continue
                    if kind == "snow":          # soft halo + bright core = fluffy flakes
                        dc.setAlpha(int(alpha * 0.22))
                        p.setPen(QPen(dc, wd * 2.2, Qt.SolidLine, Qt.RoundCap))
                        p.drawPoints(pts)
                    if kind == "hail":          # short motion streak behind each stone
                        trail = wd * 2.2
                        tc = QColor(dc)
                        tc.setAlpha(int(alpha * 0.35))
                        p.setPen(QPen(tc, wd * 0.8, Qt.SolidLine, Qt.RoundCap))
                        p.drawLines([QLineF(pt.x(), pt.y(), pt.x() - ux * trail * 2, pt.y() - uy * trail * 2)
                                     for pt in pts])
                    dc.setAlpha(alpha)
                    p.setPen(QPen(dc, wd, Qt.SolidLine, Qt.RoundCap))
                    p.drawPoints(pts)
                p.setRenderHint(QPainter.Antialiasing, False)
            if self.splashes:
                if kind == "hail":
                    pts = []
                    for x, y, age, z in self.splashes:
                        t = age / 0.26
                        r = (3 + 8 * z) * (0.3 + t)
                        hop = math.sin(t * math.pi) * (6 + 10 * z)
                        pts += [QPointF(x - r, y - hop), QPointF(x + r * 0.7, y - hop * 0.8)]
                    p.setPen(QPen(QColor(236, 242, 250, 150), 2.0, Qt.SolidLine, Qt.RoundCap))
                    p.drawPoints(pts)
                else:
                    buckets: tuple[list, list, list] = ([], [], [])
                    for x, y, age, z in self.splashes:
                        t = age / 0.26
                        r = (2 + 7 * z) * (0.35 + t)
                        b = buckets[min(2, int(t * 3))]
                        b.append(QLineF(x, y, x - r, y - r * 0.9))
                        b.append(QLineF(x, y, x + r, y - r * 0.9))
                    for ls, alpha in zip(buckets, (110, 60, 25)):
                        if ls:
                            col.setAlpha(alpha)
                            p.setPen(QPen(col, 1.0))
                            p.drawLines(ls)
        if kind == "snow" and float(c["rain"]) > 0.05:   # soft snow cover along the bottom
            g = QLinearGradient(0, h - 70, 0, h)
            g.setColorAt(0, QColor(240, 245, 255, 0))
            g.setColorAt(1, QColor(240, 245, 255, int(110 * min(1.0, float(c["rain"]) * 1.4))))
            p.fillRect(QRectF(0, h - 70, w, 70), g)
        if fog:
            self._paint_fog(p)
        if self.flash > 0:
            a = int(255 * 0.42 * self.flash * float(c["lightning_bright"]))
            p.fillRect(QRectF(0, 0, w, h), QColor(205, 222, 255, a))


# --------------------------------------------------------------------------------------
# Storm Controller — floating panel (minimizes to a small hex chip)
# --------------------------------------------------------------------------------------
def hex_path(cx: float, cy: float, r: float, flat: bool = True) -> QPainterPath:
    path = QPainterPath()
    for i in range(6):
        a = math.radians(60 * i + (0 if flat else 30))
        pt = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    return path


class _DragHeader(QWidget):
    def __init__(self, panel: QWidget, on_release, on_double=None):
        super().__init__(panel)
        self.panel = panel
        self.on_release, self.on_double = on_release, on_double
        self._off: QPoint | None = None
        self._moved = False
        self.setCursor(Qt.SizeAllCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._moved = False
            self._off = self.panel.parentWidget().mapFromGlobal(e.globalPosition().toPoint()) - self.panel.pos()

    def mouseMoveEvent(self, e):
        if self._off is not None:
            self._moved = True
            self.panel.move_clamped(self.panel.parentWidget().mapFromGlobal(e.globalPosition().toPoint()) - self._off)

    def mouseReleaseEvent(self, e):
        if self._off is not None:
            self._off = None
            self.on_release(self._moved)

    def mouseDoubleClickEvent(self, e):
        if self.on_double:
            self.on_double()


class ControllerChip(QWidget):
    """The minimized controller: a small glowing hexagon. Click to restore, drag to move."""
    SIZE = 54

    def __init__(self, desktop: "Desktop"):
        super().__init__(desktop)
        self.desktop = desktop
        self.storm = desktop.storm
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Storm Controller — click to open, drag to move")
        self._press: QPoint | None = None
        self._off = QPoint()
        self._moved = False
        self._hover = False
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        a = QColor(self.storm.cfg["theme"]["accent"])
        c = self.SIZE / 2
        path = hex_path(c, c, c - 3)
        p.fillPath(path, QColor(12, 16, 26, 230 if self._hover else 205))
        glow = QColor(a)
        glow.setAlpha(140 if self._hover else 90)
        p.setPen(QPen(glow, 1.6))
        p.drawPath(path)
        bp = bolt_pixmap(22, a)
        p.drawPixmap(QPointF(c - 11, c - 13), bp)
        if self.storm.cfg["weather"]["live"]:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#4ade80"))
            p.drawEllipse(QPointF(c + 12, c + 12), 3.2, 3.2)

    def event(self, e):
        if e.type() in (e.Type.HoverEnter, e.Type.HoverLeave):
            self._hover = e.type() == e.Type.HoverEnter
            self.update()
        return super().event(e)

    def move_clamped(self, pt: QPoint):
        d = self.desktop
        self.move(min(max(pt.x(), 4), d.width() - self.width() - 4),
                  min(max(pt.y(), 4), d.height() - self.height() - 4))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._off = self.parentWidget().mapFromGlobal(self._press) - self.pos()
            self._moved = False

    def mouseMoveEvent(self, e):
        if self._press is not None:
            gp = e.globalPosition().toPoint()
            if (gp - self._press).manhattanLength() > 5:
                self._moved = True
            if self._moved:
                self.move_clamped(self.parentWidget().mapFromGlobal(gp) - self._off)

    def mouseReleaseEvent(self, e):
        if self._press is None:
            return
        self._press = None
        if self._moved:
            self.storm.cfg["controller"]["chip_pos"] = [self.x(), self.y()]
            self.storm.save_soon()
        else:
            self.desktop.controller.set_minimized(False)

    def contextMenuEvent(self, e):
        m = QMenu(self)
        m.addAction("Open Storm Controller", lambda: self.desktop.controller.set_minimized(False))
        m.addAction("Hide completely", lambda: self.storm.set_controller_visible(False))
        m.exec(e.globalPos())


class StormController(QFrame):
    TUNE = [("Amount", "rain", 0, 1), ("Speed", "speed", 0, 1), ("Length", "length", 0, 1),
            ("Wind", "wind", -1, 1), ("Depth", "depth", 0, 1), ("Clouds", "clouds", 0, 1),
            ("Drift", "cloud_speed", 0, 1), ("Shade", "cloud_dark", 0, 1), ("Fog", "fog", 0, 1),
            ("Lightning", "lightning", 0, 1), ("Brightness", "lightning_bright", 0, 1)]
    PRECIP = [("Rain", "rain"), ("Snow", "snow"), ("Sleet", "sleet"), ("Hail", "hail")]
    SKIES = [("Auto", "auto"), ("Day", "day"), ("Dusk", "dusk"), ("Night", "night"), ("Custom", "custom")]
    COLORS = [("Sky", "sky_top"), ("Horizon", "sky_bottom"), ("Rain", "rain_color")]

    def __init__(self, desktop: "Desktop"):
        super().__init__(desktop)
        self.desktop = desktop
        self.storm = desktop.storm
        self.setObjectName("ctl")
        self.setFixedWidth(300)
        self.sliders: dict[str, tuple[QSlider, QLabel, float, float]] = {}
        self.checks: dict[str, QCheckBox] = {}
        self.swatches: dict[str, QPushButton] = {}
        self.segs: dict[str, dict[str, QPushButton]] = {}
        self.chip = ControllerChip(desktop)
        self.chip.hide()

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 12)
        root.setSpacing(7)

        # header
        head = _DragHeader(self, lambda moved: moved and self.save_pos())
        hl = QHBoxLayout(head)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        bolt = QLabel(head)
        bolt.setPixmap(bolt_pixmap(16, QColor(self.storm.cfg["theme"]["accent"])))
        title = QLabel("STORM CONTROL", head)
        title.setObjectName("title")
        mini = QToolButton(head)
        mini.setObjectName("hbtn")
        mini.setText("–")
        mini.setToolTip("Minimize to a small hexagon")
        mini.clicked.connect(lambda: self.set_minimized(True))
        close = QToolButton(head)
        close.setObjectName("hbtn")
        close.setText("✕")
        close.setToolTip("Hide (bring back from the Hive core menu or right-click)")
        close.clicked.connect(lambda: self.storm.set_controller_visible(False))
        hl.addWidget(bolt)
        hl.addWidget(title)
        hl.addStretch(1)
        hl.addWidget(mini)
        hl.addWidget(close)
        root.addWidget(head)

        # live weather card
        card = QFrame(self)
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(4)
        row = QHBoxLayout()
        self.live_btn = QPushButton("⛅  Live weather", card)
        self.live_btn.setObjectName("live")
        self.live_btn.setCheckable(True)
        self.live_btn.setCursor(Qt.PointingHandCursor)
        self.live_btn.setToolTip("Match the sky to the real weather in Mukilteo, WA — refreshed every hour")
        self.live_btn.clicked.connect(lambda on: self.storm.set_live(on))
        refresh = QToolButton(card)
        refresh.setObjectName("hbtn")
        refresh.setText("⟳")
        refresh.setToolTip("Check the weather now")
        refresh.clicked.connect(self.storm.weather.fetch)
        row.addWidget(self.live_btn, 1)
        row.addWidget(refresh)
        cl.addLayout(row)
        self.wx_now = QLabel(card)
        self.wx_now.setObjectName("wxnow")
        self.wx_meta = QLabel(card)
        self.wx_meta.setObjectName("val")
        cl.addWidget(self.wx_now)
        cl.addWidget(self.wx_meta)
        root.addWidget(card)

        # tabs
        tabs = QHBoxLayout()
        tabs.setSpacing(4)
        self.tab_btns: list[QPushButton] = []
        for i, name in enumerate(("Presets", "Tune", "Sky")):
            b = QPushButton(name, self)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, i=i: self.set_tab(i))
            tabs.addWidget(b)
            self.tab_btns.append(b)
        root.addLayout(tabs)
        self.pages: list[QWidget] = []

        # -- presets page
        pg = QWidget(self)
        grid = QGridLayout(pg)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(5)
        for i, name in enumerate(STORM_PRESETS):
            b = QPushButton(name, pg)
            b.setObjectName("chip")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=name: self.apply_preset(n))
            grid.addWidget(b, i // 3, i % 3)
        self.pages.append(pg)

        # -- tune page
        pg = QWidget(self)
        tl = QVBoxLayout(pg)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(6)
        tl.addLayout(self._segmented(pg, "precip", self.PRECIP))
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(3)
        for r, (label, key, lo, hi) in enumerate(self.TUNE):
            lab = QLabel(label, pg)
            sl = QSlider(Qt.Horizontal, pg)
            sl.setRange(int(lo * 100), int(hi * 100))
            sl.setFocusPolicy(Qt.NoFocus)
            val = QLabel(pg)
            val.setObjectName("val")
            val.setFixedWidth(34)
            val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            sl.valueChanged.connect(lambda v, k=key: self._slider_changed(k, v))
            g.addWidget(lab, r, 0)
            g.addWidget(sl, r, 1)
            g.addWidget(val, r, 2)
            self.sliders[key] = (sl, val, lo, hi)
        g.setColumnStretch(1, 1)
        tl.addLayout(g)
        row = QHBoxLayout()
        self._check(row, pg, "Splashes", "splashes")
        self._check(row, pg, "Bolts", "bolts")
        row.addStretch(1)
        strike = QPushButton("Strike ⚡", pg)
        strike.setObjectName("chip")
        strike.setCursor(Qt.PointingHandCursor)
        strike.clicked.connect(lambda: self.desktop.sky.strike())
        row.addWidget(strike)
        tl.addLayout(row)
        self.pages.append(pg)

        # -- sky page
        pg = QWidget(self)
        sl_ = QVBoxLayout(pg)
        sl_.setContentsMargins(0, 0, 0, 0)
        sl_.setSpacing(7)
        sl_.addLayout(self._segmented(pg, "sky", self.SKIES))
        self._check(sl_, pg, "Sun, moon && stars", "celestial")
        crow = QHBoxLayout()
        crow.setSpacing(6)
        for label, key in self.COLORS:
            b = QPushButton(label, pg)
            b.setObjectName("swatch")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key, lab=label: self._pick_color(k, lab))
            crow.addWidget(b)
            self.swatches[key] = b
        sl_.addLayout(crow)
        self._check(sl_, pg, "Weather over my wallpaper image/video", "overlay")
        foot = QHBoxLayout()
        reset = QPushButton("Reset", pg)
        reset.setObjectName("chip")
        reset.clicked.connect(self.reset)
        rnd = QPushButton("Surprise me", pg)
        rnd.setObjectName("chip")
        rnd.clicked.connect(self.randomize)
        foot.addWidget(reset)
        foot.addStretch(1)
        foot.addWidget(rnd)
        sl_.addLayout(foot)
        self.pages.append(pg)

        for pg in self.pages:
            root.addWidget(pg)
        self.restyle()
        self.sync()
        self.show_weather(self.storm.cfg["weather"].get("last"))
        self.set_tab(int(self.storm.cfg["controller"].get("tab", 0)), save=False)

    # -- builders ------------------------------------------------------------------
    def _segmented(self, parent, key: str, options) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(0)
        self.segs[key] = {}
        for i, (label, val) in enumerate(options):
            b = QPushButton(label, parent)
            b.setObjectName("segL" if i == 0 else "segR" if i == len(options) - 1 else "seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key, v=val: self._set_choice(k, v))
            row.addWidget(b)
            self.segs[key][val] = b
        return row

    def _check(self, layout, parent, text: str, key: str):
        cb = QCheckBox(text, parent)
        cb.setFocusPolicy(Qt.NoFocus)
        cb.toggled.connect(lambda v, k=key: self._set(k, bool(v)))
        layout.addWidget(cb)
        self.checks[key] = cb

    def restyle(self):
        a = QColor(self.storm.cfg["theme"]["accent"])
        rgb = f"{a.red()},{a.green()},{a.blue()}"
        font = self.storm.cfg["theme"]["font"]
        self.setStyleSheet(f"""
            QFrame#ctl {{ background: rgba(10,14,24,0.86); border: 1px solid rgba(255,255,255,0.10);
                          border-radius: 16px; }}
            QFrame#card {{ background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07);
                           border-radius: 11px; }}
            QLabel {{ color:#cbd5e1; font-family:'{font}'; font-size:9pt; background: transparent; }}
            QLabel#title {{ color:{a.name()}; font-weight:600; letter-spacing:2px; font-size:8.5pt; }}
            QLabel#val {{ color:#94a3b8; font-size:8pt; }}
            QLabel#wxnow {{ color:#e2e8f0; font-size:9.5pt; }}
            QToolButton#hbtn {{ color:#94a3b8; background:transparent; border:none; border-radius:6px;
                                padding:1px 7px; font-size:11pt; }}
            QToolButton#hbtn:hover {{ background: rgba(255,255,255,0.10); color:#fff; }}
            QPushButton {{ font-family:'{font}'; font-size:8.5pt; color:#e2e8f0; }}
            QPushButton#chip, QPushButton#tab {{ background: rgba(255,255,255,0.06);
                                border: 1px solid rgba(255,255,255,0.09); border-radius: 9px; padding: 5px 6px; }}
            QPushButton#chip:hover, QPushButton#tab:hover {{ background: rgba({rgb},0.20); border-color:{a.name()}; }}
            QPushButton#tab:checked {{ background: rgba({rgb},0.28); border-color:{a.name()}; color:#fff; }}
            QPushButton#live {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12);
                                border-radius: 9px; padding: 6px 8px; font-size:9pt; text-align:left; }}
            QPushButton#live:hover {{ border-color: #4ade80; }}
            QPushButton#live:checked {{ background: rgba(74,222,128,0.20); border-color:#4ade80; color:#fff; }}
            QPushButton#seg, QPushButton#segL, QPushButton#segR {{ background: rgba(255,255,255,0.05);
                                border: 1px solid rgba(255,255,255,0.09); padding: 4px 2px; border-radius:0; }}
            QPushButton#segL {{ border-top-left-radius:8px; border-bottom-left-radius:8px; }}
            QPushButton#segR {{ border-top-right-radius:8px; border-bottom-right-radius:8px; }}
            QPushButton#seg:checked, QPushButton#segL:checked, QPushButton#segR:checked {{
                                background: rgba({rgb},0.30); border-color:{a.name()}; color:#fff; }}
            QPushButton#swatch {{ border-radius: 9px; padding: 5px 4px; border: 1px solid rgba(255,255,255,0.18); }}
            QCheckBox {{ color:#cbd5e1; font-family:'{font}'; font-size:9pt; spacing:6px; }}
            QCheckBox::indicator {{ width:14px; height:14px; border-radius:4px;
                                    border:1px solid rgba(255,255,255,0.25); background: rgba(255,255,255,0.04); }}
            QCheckBox::indicator:checked {{ background:{a.name()}; border-color:{a.name()}; }}
            QSlider::groove:horizontal {{ height:4px; border-radius:2px; background: rgba(255,255,255,0.12); }}
            QSlider::sub-page:horizontal {{ border-radius:2px; background: {a.name()}; }}
            QSlider::handle:horizontal {{ width:12px; height:12px; margin:-4px 0; border-radius:6px; background:#e2e8f0; }}
        """)

    # -- state <-> widgets ----------------------------------------------------------
    def sync(self):
        c = self.storm.cfg["storm"]
        for key, (sl, val, lo, hi) in self.sliders.items():
            sl.blockSignals(True)
            sl.setValue(int(round(float(c.get(key, DEFAULT_STORM[key])) * 100)))
            sl.blockSignals(False)
            self._show_val(key, sl.value())
        for key, cb in self.checks.items():
            cb.blockSignals(True)
            cb.setChecked(bool(c.get(key, DEFAULT_STORM[key])))
            cb.blockSignals(False)
        for key, btns in self.segs.items():
            cur = c.get(key, DEFAULT_STORM[key])
            for v, b in btns.items():
                b.setChecked(v == cur)
        for key, b in self.swatches.items():
            col = QColor(c.get(key, DEFAULT_STORM[key]))
            fg = "#0b1020" if col.lightness() > 140 else "#f1f5f9"
            b.setStyleSheet(f"background:{col.name()}; color:{fg};")
        self.live_btn.setChecked(bool(self.storm.cfg["weather"]["live"]))
        self.chip.update()

    def show_weather(self, info: dict | None, status: str | None = None):
        place = self.storm.cfg["weather"].get("place", "Mukilteo, WA")
        if info:
            u = info.get("unit", "°F")
            self.wx_now.setText(f"<b>{round(info['temp'])}{u}</b>  {info['desc']}  ·  "
                                f"wind {round(info.get('wind_mph', 0))} mph {info.get('wind_compass', '')}")
            when = QDateTime.fromString(info.get("fetched", ""), Qt.ISODate)
            nxt = self.storm.weather.next_fetch()
            meta = f"{place}  ·  updated {when.toString('h:mm AP') if when.isValid() else '—'}"
            if nxt:
                meta += f"  ·  next {nxt.toString('h:mm AP')}"
        else:
            self.wx_now.setText("<b>—</b>  waiting for weather…")
            meta = place
        if status:
            meta = status
        self.wx_meta.setText(meta)

    def _show_val(self, key: str, v: int):
        lab = self.sliders[key][1]
        if key == "wind":
            lab.setText("·" if v == 0 else (f"←{-v}" if v < 0 else f"{v}→"))
        else:
            lab.setText(f"{v}%")

    def _slider_changed(self, key: str, v: int):
        self._show_val(key, v)
        self._set(key, v / 100.0)

    def _set(self, key: str, value, manual: bool = True):
        self.storm.cfg["storm"][key] = value
        if manual and key not in ("overlay", "celestial", "splashes", "bolts"):
            self.storm.manual_change()
        self.desktop.storm_changed()

    def _set_choice(self, key: str, value: str):
        self._set(key, value)
        self.sync()

    def _pick_color(self, key: str, label: str):
        cur = QColor(self.storm.cfg["storm"].get(key, DEFAULT_STORM[key]))
        col = QColorDialog.getColor(cur, self, f"Storm — {label} color")
        if col.isValid():
            if key in ("sky_top", "sky_bottom"):
                self.storm.cfg["storm"]["sky"] = "custom"
            self._set(key, col.name())
            self.sync()

    def apply_preset(self, name: str):
        self.storm.manual_change()
        self.storm.cfg["storm"].update(STORM_PRESETS[name])
        self.sync()
        self.desktop.storm_changed()

    def reset(self):
        keep = {k: self.storm.cfg["storm"].get(k) for k in ("overlay",)}
        self.storm.manual_change()
        self.storm.cfg["storm"] = dict(DEFAULT_STORM, **keep)
        self.sync()
        self.desktop.storm_changed()

    def randomize(self):
        c = self.storm.cfg["storm"]
        self.storm.manual_change()
        for key, (_, _, lo, hi) in self.sliders.items():
            c[key] = round(random.uniform(lo, hi), 2)
        c["precip"] = random.choice(["rain", "rain", "snow", "sleet", "hail"])
        c["sky"] = random.choice(["day", "dusk", "night", "custom"])
        top = QColor.fromHsv(random.randint(180, 300), random.randint(60, 170), random.randint(12, 40))
        c["sky_top"] = top.name()
        c["sky_bottom"] = QColor.fromHsv((top.hue() + random.randint(-40, 40)) % 360, top.saturation(),
                                         random.randint(45, 90)).name()
        self.sync()
        self.desktop.storm_changed()

    # -- tabs / minimize / position --------------------------------------------------
    def set_tab(self, i: int, save: bool = True):
        i = max(0, min(i, len(self.pages) - 1))
        for j, (b, pg) in enumerate(zip(self.tab_btns, self.pages)):
            b.setChecked(j == i)
            pg.setVisible(j == i)
        self.adjustSize()
        self.move_clamped(self.pos())
        if save:
            self.storm.cfg["controller"]["tab"] = i
            self.storm.save_soon()

    def set_minimized(self, minimized: bool, save: bool = True):
        if minimized:
            cp = self.storm.cfg["controller"].get("chip_pos")
            self.chip.move_clamped(QPoint(*cp) if isinstance(cp, list) and len(cp) == 2
                                   else self.geometry().topRight() - QPoint(self.chip.width(), 0))
            self.hide()
            self.chip.show()
            self.chip.raise_()
        else:
            self.chip.hide()
            self.place()
            self.show()
            self.raise_()
        if save:
            self.storm.cfg["controller"]["minimized"] = minimized
            self.storm.save_soon()

    def default_pos(self) -> QPoint:
        return QPoint(self.desktop.width() - self.width() - 28, 28)

    def place(self):
        pos = self.storm.cfg["controller"].get("pos")
        self.adjustSize()
        self.move_clamped(QPoint(*pos) if isinstance(pos, list) and len(pos) == 2 else self.default_pos())

    def move_clamped(self, pt: QPoint):
        d = self.desktop
        x = min(max(pt.x(), 4), max(4, d.width() - self.width() - 4))
        y = min(max(pt.y(), 4), max(4, d.height() - self.height() - 4))
        self.move(x, y)

    def save_pos(self):
        self.storm.cfg["controller"]["pos"] = [self.x(), self.y()]
        self.storm.save_soon()

    def mousePressEvent(self, e):
        e.accept()

    def contextMenuEvent(self, e):
        e.accept()


# --------------------------------------------------------------------------------------
# Live weather (Open-Meteo — free, no API key)
# --------------------------------------------------------------------------------------
def compass(deg: float) -> str:
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int((deg % 360) / 45 + 0.5) % 8]


class WeatherService(QObject):
    updated = Signal(dict)
    failed = Signal(str)
    HOUR_MS = 60 * 60 * 1000

    def __init__(self, storm: "Storm"):
        super().__init__()
        self.storm = storm
        self.nam = QNetworkAccessManager(self)
        self.timer = QTimer(self, timeout=self.fetch)
        self.retry = QTimer(self, singleShot=True, timeout=self.fetch)
        self._busy = False
        self._next: QDateTime | None = None

    def start(self):
        QTimer.singleShot(1500, self.fetch)
        self.timer.start(self.HOUR_MS)

    def next_fetch(self) -> QDateTime | None:
        return self._next

    def url(self) -> QUrl:
        w = self.storm.cfg["weather"]
        cur = ("temperature_2m,relative_humidity_2m,is_day,precipitation,weather_code,"
               "cloud_cover,wind_speed_10m,wind_direction_10m")
        unit = "celsius" if str(w.get("units", "")).lower().startswith("c") else "fahrenheit"
        return QUrl(f"https://api.open-meteo.com/v1/forecast?latitude={w['lat']}&longitude={w['lon']}"
                    f"&current={cur}&daily=sunrise,sunset&temperature_unit={unit}"
                    f"&wind_speed_unit=mph&precipitation_unit=inch&timezone=auto&forecast_days=1")

    def fetch(self):
        if self._busy:
            return
        self._busy = True
        req = QNetworkRequest(self.url())
        req.setRawHeader(b"User-Agent", b"Storm-desktop/3")
        req.setTransferTimeout(20000)
        reply = self.nam.get(req)
        reply.finished.connect(lambda r=reply: self._done(r))

    def _done(self, reply):
        self._busy = False
        try:
            if reply.error() != QNetworkReply.NoError:
                raise RuntimeError(reply.errorString())
            data = json.loads(bytes(reply.readAll()).decode("utf-8"))
            self.updated.emit(self.parse(data, self.storm.cfg["weather"].get("units", "fahrenheit")))
            self.timer.start(self.HOUR_MS)          # every hour from the last good reading
            self._next = QDateTime.currentDateTime().addMSecs(self.HOUR_MS)
        except Exception as e:
            log(f"weather fetch failed: {e}")
            self.retry.start(10 * 60 * 1000)
            self._next = QDateTime.currentDateTime().addSecs(600)
            self.failed.emit(str(e))
        finally:
            reply.deleteLater()

    @staticmethod
    def parse(data: dict, units: str = "fahrenheit") -> dict:
        cur = data["current"]
        daily = data.get("daily") or {}
        code = int(cur.get("weather_code") or 0)
        return {
            "temp": float(cur.get("temperature_2m") or 0),
            "unit": "°C" if str(units).lower().startswith("c") else "°F",
            "code": code,
            "desc": WMO.get(code, "—"),
            "wind_mph": float(cur.get("wind_speed_10m") or 0),
            "wind_compass": compass(float(cur.get("wind_direction_10m") or 0)),
            "is_day": int(cur.get("is_day") or 0),
            "sunrise": (daily.get("sunrise") or [None])[0],
            "sunset": (daily.get("sunset") or [None])[0],
            "fetched": QDateTime.currentDateTime().toString(Qt.ISODate),
            "raw": cur,
        }


# --------------------------------------------------------------------------------------
# The Hive — honeycomb launcher in the dead center of the screen
# --------------------------------------------------------------------------------------
SQRT3 = math.sqrt(3)
# clockwise ring walk for flat-top axial coordinates, starting at the top cell
RING_DIRS = [(1, 0), (0, 1), (-1, 1), (-1, 0), (0, -1), (1, -1)]


def hex_ring(k: int) -> list[tuple[int, int]]:
    if k == 0:
        return [(0, 0)]
    q, r = 0, -k
    out = []
    for dq, dr in RING_DIRS:
        for _ in range(k):
            out.append((q, r))
            q, r = q + dq, r + dr
    return out


def hex_dist(a: tuple[int, int], b: tuple[int, int]) -> int:
    dq, dr = a[0] - b[0], a[1] - b[1]
    return (abs(dq) + abs(dr) + abs(dq + dr)) // 2


def ease_out_back(x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    c1 = 1.70158
    return 1 + (c1 + 1) * (x - 1) ** 3 + c1 * (x - 1) ** 2


def ease_out_cubic(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def is_group(it: dict) -> bool:
    return isinstance(it, dict) and it.get("type") == "group"


class Cell:
    """One hexagon. kind: core | exit | pin | group | run | petal (an app shown out of an open group)."""
    __slots__ = ("key", "kind", "item", "q", "r", "hwnds", "titles", "active", "parent", "index")

    def __init__(self, key, kind, item, q, r, parent=None, index=0):
        self.key, self.kind, self.item, self.q, self.r = key, kind, item, q, r
        self.parent, self.index = parent, index
        self.hwnds: list[int] = []
        self.titles: list[str] = []
        self.active = False

    @property
    def hex(self) -> tuple[int, int]:
        return (self.q, self.r)


class Hive(QWidget):
    """The honeycomb. Covers the whole desktop; the core hexagon sits at the exact center.

    Every hexagon lives on an axial hex grid and can be dragged to any free cell. Drop an app on
    another app to make a group; drop it on a group to add it. A group hexagon shows mini icons of
    its apps and, when clicked, blooms its apps out into the surrounding hexagons."""
    GAP = 7

    def __init__(self, storm: "Storm", parent: QWidget):
        super().__init__(parent)
        self.storm = storm
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.cells: list[Cell] = []
        self.petals: list[Cell] = []
        self.anim: dict[str, dict] = {}
        self.ripples: list[list] = []          # [QPointF, age, QColor]
        self.running: dict[str, list] = {}     # unpinned open apps: key -> [exe, hwnds, titles]
        self.state: dict[int, tuple[list, list]] = {}
        self.active_hwnd: int | None = None
        self.hover: Cell | None = None
        self._press: Cell | None = None
        self._press_pos = QPoint()
        self.drag: Cell | None = None
        self.drag_pos = QPointF()
        self.selected: set[str] = set()      # keys of selected hexagons (drag-select / Ctrl+click)
        self._band_start: QPointF | None = None
        self._band: QRectF | None = None
        self._band_base: set[str] = set()
        self.expanded: dict | None = None      # the open group
        self.expand_t = 0.0
        self.msg: tuple[str, str] | None = None
        self.msg_left = 0.0
        self._pix: dict[str, QPixmap] = {}
        self._bounds = QRect()
        self._layer: QPixmap | None = None     # the rendered honeycomb, reused until something changes
        self._layer_key = None
        self._layer_dirty = True
        self._idle_n = 0
        self.t = 0.0
        self._et = QElapsedTimer()
        self._et.start()
        self.timer = QTimer(self, timeout=self._tick)
        self.timer.start(33)
        self.rebuild()
        self.play_spawn()

    def update(self, *args):
        self._layer_dirty = True
        super().update(*args)

    # -- geometry --------------------------------------------------------------------------
    def R(self) -> float:
        return float(self.storm.cfg["hive"].get("cell", 50))

    def S(self) -> float:
        return self.R() + self.GAP / 2

    def origin(self) -> QPointF:
        return QPointF(self.width() / 2, self.height() / 2)

    def hex_to_px(self, q: float, r: float) -> QPointF:
        S = self.S()
        o = self.origin()
        return QPointF(o.x() + S * 1.5 * q, o.y() + S * SQRT3 * (r + q / 2))

    def px_to_hex(self, pt: QPointF) -> tuple[int, int]:
        S = self.S()
        o = self.origin()
        x, y = (pt.x() - o.x()) / S, (pt.y() - o.y()) / S
        q = 2 / 3 * x
        r = -1 / 3 * x + SQRT3 / 3 * y
        cx, cz = q, r
        cy = -cx - cz
        rx, ry, rz = round(cx), round(cy), round(cz)
        dx, dy, dz = abs(rx - cx), abs(ry - cy), abs(rz - cz)
        if dx > dy and dx > dz:
            rx = -ry - rz
        elif dy > dz:
            ry = -rx - rz
        else:
            rz = -rx - ry
        return (int(rx), int(rz))

    # -- model -----------------------------------------------------------------------------
    def items(self) -> list[dict]:
        return self.storm.cfg["hive"]["items"]

    @staticmethod
    def key_of(it: dict) -> str:
        return f"obj:{id(it)}"

    def flat_apps(self) -> list[dict]:
        out = []
        for it in self.items():
            out.extend(it.get("items", [])) if is_group(it) else out.append(it)
        return out

    def taken(self, skip=None) -> dict[tuple[int, int], object]:
        t: dict[tuple[int, int], object] = {(0, 0): "core"}
        ex = self.storm.cfg["hive"].get("exit_hex")
        if isinstance(ex, list) and len(ex) == 2:
            t[tuple(ex)] = "exit"
        for it in self.items():
            if it is not skip and isinstance(it.get("hex"), list) and len(it["hex"]) == 2:
                t[tuple(it["hex"])] = it
        return t

    @staticmethod
    def nearest_free(start: tuple[int, int], taken) -> tuple[int, int]:
        for k in range(0, 60):
            for dq, dr in hex_ring(k):
                h = (start[0] + dq, start[1] + dr)
                if h not in taken:
                    return h
        return start

    def ensure_positions(self) -> bool:
        """Give every top-level item (and the exit) a grid cell. Older configs had no positions:
        lay those out exactly like the previous fixed honeycomb so nothing jumps around."""
        hv = self.storm.cfg["hive"]
        items = self.items()
        changed = False
        if items and not any(isinstance(it.get("hex"), list) for it in items) and not hv.get("exit_hex"):
            n = len(items) + 1
            rings, cap = 1, 6
            while cap < n:
                rings += 1
                cap += 6 * rings
            slots = [rc for k in range(1, rings + 1) for rc in hex_ring(k)]
            hv["exit_hex"] = list(slots[-1])
            free = iter(s for s in slots[:-1])
            for it in items:
                it["hex"] = list(next(free))
            return True
        taken: dict = {(0, 0): "core"}
        ex = hv.get("exit_hex")
        if isinstance(ex, list) and len(ex) == 2:
            taken[tuple(ex)] = "exit"
        need = []
        for it in items:
            h = it.get("hex")
            if isinstance(h, list) and len(h) == 2 and tuple(h) not in taken:
                taken[tuple(h)] = it
            else:
                need.append(it)
        for it in need:
            it["hex"] = list(self.nearest_free((0, 0), taken))
            taken[tuple(it["hex"])] = it
            changed = True
        if not (isinstance(ex, list) and len(ex) == 2):
            hv["exit_hex"] = list(self.nearest_free((0, -2), taken))
            changed = True
        return changed

    def rebuild(self):
        changed = self.ensure_positions()
        old = {c.key: c for c in self.cells}
        hv = self.storm.cfg["hive"]
        cells = [Cell("core", "core", None, 0, 0)]
        ex = hv["exit_hex"]
        cells.append(Cell("exit", "exit", None, ex[0], ex[1]))
        for it in self.items():
            cells.append(Cell(self.key_of(it), "group" if is_group(it) else "pin", it, it["hex"][0], it["hex"][1]))
        taken = self.taken()
        for key, (exe, hs, ts) in self.running.items():
            h = self.nearest_free((0, 0), taken)
            taken[h] = key
            name = ntpath.splitext(ntpath.basename(exe))[0] if exe else (ts[0] if ts else "App")
            cells.append(Cell(key, "run", {"name": name, "target": exe, "match": [winbase(exe)] if exe else []},
                              h[0], h[1]))
        for c in cells:
            a = self.anim.setdefault(c.key, {"h": 0.0, "spawn": 1.0, "press": 0.0, "tw": None, "twt": 1.0})
            if c.key not in old:
                a["spawn"] = min(a["spawn"], 0.0) if self.cells else a["spawn"]
            elif old[c.key].hex != c.hex:     # slide from the old cell to the new one
                a["tw"], a["twt"] = old[c.key].hex, 0.0
            if c.key in old:
                c.hwnds, c.titles, c.active = old[c.key].hwnds, old[c.key].titles, old[c.key].active
        self.cells = cells
        if self.expanded is not None and self.expanded not in self.items():
            self.expanded = None
        self._build_petals()
        self.hover = None
        live = {c.key for c in self.cells + self.petals}
        self.selected &= live
        self._apply_states()
        self._calc_bounds()
        self.update()
        if changed:
            self.storm.save()

    def _build_petals(self):
        self.petals = []
        g = self.expanded
        if g is None:
            return
        gq, gr = g["hex"]
        kids = g.get("items", [])
        slots = []
        k = 1
        while len(slots) < len(kids):   # bloom ring by ring around the group, never over the core
            slots += [(dq, dr) for dq, dr in hex_ring(k) if (gq + dq, gr + dr) != (0, 0)]
            k += 1
        for i, (it, (dq, dr)) in enumerate(zip(kids, slots)):
            self.petals.append(Cell(self.key_of(it), "petal", it, gq + dq, gr + dr, parent=g, index=i))

    def _calc_bounds(self):
        hexes = [c.hex for c in self.cells] + [c.hex for c in self.petals]
        if not hexes:
            self._bounds = self.rect()
            return
        pts = [self.hex_to_px(q, r) for q, r in hexes]
        m = self.S() * 3.2
        x0, x1 = min(p.x() for p in pts) - m, max(p.x() for p in pts) + m
        y0, y1 = min(p.y() for p in pts) - m, max(p.y() for p in pts) + m
        self._bounds = QRect(int(x0), int(y0), int(x1 - x0), int(y1 - y0)).intersected(self.rect())

    def resizeEvent(self, e):
        self._calc_bounds()
        self._layer_dirty = True
        super().resizeEvent(e)

    def play_spawn(self):
        for c in self.cells:
            a = self.anim.setdefault(c.key, {"h": 0.0, "spawn": 0.0, "press": 0.0, "tw": None, "twt": 1.0})
            a["spawn"] = -(hex_dist(c.hex, (0, 0)) * 0.08 + (abs(c.q * 7 + c.r * 3) % 9) * 0.01)

    def flash(self, title: str, sub: str = "", secs: float = 6.0):
        """Show a short message in the core hexagon."""
        self.msg, self.msg_left = (title, sub), secs

    # -- icons -----------------------------------------------------------------------------
    def icon_item(self, it: dict, size: int) -> QPixmap:
        k = f"{id(it)}@{size}|{it.get('icon')}|{it.get('target')}"
        if k not in self._pix:
            self._pix[k] = icon_for(it, size, QColor(self.storm.cfg["theme"]["accent"]))
        return self._pix[k]

    def icon(self, c: Cell) -> QPixmap:
        size = int(self.R() * 0.82)
        if c.kind == "exit":
            k = f"exit@{size}"
            if k not in self._pix:
                self._pix[k] = power_pixmap(int(size * 0.62), QColor("#fca5a5"))
            return self._pix[k]
        return self.icon_item(c.item, size)

    # -- live window state -----------------------------------------------------------------
    def refresh(self, windows: list[tuple[int, str]], active: int | None, exe_of: dict[int, str]):
        flat = self.flat_apps()
        per: dict[int, tuple[list, list]] = {id(it): ([], []) for it in flat}
        groups: dict[str, list] = {}
        show_running = self.storm.cfg["hive"].get("show_running", True)
        rules = matchers(flat)
        for h, title in windows:
            exe = exe_of.get(h) or ""
            i = match_item(flat, title, exe, rules)
            if i is not None:
                per[id(flat[i])][0].append(h)
                per[id(flat[i])][1].append(title)
            elif show_running:
                key = "run:" + (exe.lower() or f"hwnd:{h}")
                g = groups.setdefault(key, [exe, [], []])
                g[1].append(h)
                g[2].append(title)
        self.state, self.active_hwnd = per, active
        if list(groups) != list(self.running):
            self.running = groups
            self.rebuild()
        else:
            self.running = groups
            self._apply_states()

    def _apply_states(self):
        for c in self.cells + self.petals:
            if c.kind in ("pin", "petal"):
                c.hwnds, c.titles = self.state.get(id(c.item), ([], []))
            elif c.kind == "group":
                hs, ts = [], []
                for it in c.item.get("items", []):
                    a, b = self.state.get(id(it), ([], []))
                    hs += a
                    ts += b
                c.hwnds, c.titles = hs, ts
            elif c.kind == "run":
                _, c.hwnds, c.titles = self.running.get(c.key, ["", [], []])
            else:
                continue
            c.active = bool(self.active_hwnd) and self.active_hwnd in c.hwnds

    # -- animation -------------------------------------------------------------------------
    def set_running(self, on: bool):
        if on and not self.timer.isActive():
            self._et.restart()
            self.timer.start(33)
        elif not on:
            self.timer.stop()

    def _tick(self):
        dt = min(0.1, self._et.restart() / 1000.0)
        self.t += dt
        k = min(1.0, dt * 12)
        kp = min(1.0, dt * 20)
        hk = self.hover.key if self.hover is not None else None
        pk = self._press.key if self._press is not None else None
        moving = False
        for key, a in self.anim.items():
            for name, target, rate in (("h", 1.0 if key == hk else 0.0, k), ("press", 1.0 if key == pk else 0.0, kp)):
                v = a[name]
                if v != target:
                    v += (target - v) * rate
                    a[name] = target if abs(target - v) < 0.003 else v   # settle instead of creeping forever
                    moving = True
            if a["spawn"] < 1.0:
                a["spawn"] = min(1.0, a["spawn"] + dt / 0.42)
                moving = True
            if a["twt"] < 1.0:
                a["twt"] = min(1.0, a["twt"] + dt / 0.28)
                moving = True
        if self.expanded is not None and self.expand_t < 1.0:
            self.expand_t = min(1.0, self.expand_t + dt / 0.38)
            moving = True
        if self.msg is not None:
            self.msg_left -= dt
            if self.msg_left <= 0:
                self.msg = None
                moving = True
        if self.ripples:
            for r in self.ripples:
                r[1] += dt
            self.ripples = [r for r in self.ripples if r[1] < 0.65]
            moving = True
        if self.drag is not None or self._band is not None:
            self.update()
            return
        desk = self.parentWidget()
        desk_drives = isinstance(desk, Desktop) and desk._anim.isActive()   # the weather repaints us anyway
        if moving:                       # hover / press / bloom / spawn: full frame rate
            self._layer_dirty = True
            if not (desk_drives and desk.full_frames):
                super().update(self._bounds)
            return
        # At rest only the slow breathing glow and rim shimmer change, which look the same at ~10 fps.
        # While the weather is animating its repaints redraw the Hive too, so no extra repaint is asked for.
        self._idle_n += 1
        if self._idle_n % 3:
            return
        self._layer_dirty = True
        if not desk_drives:
            super().update(self._bounds)

    # -- painting --------------------------------------------------------------------------
    def center_of(self, c: Cell) -> QPointF:
        a = self.anim.get(c.key)
        tgt = self.hex_to_px(c.q, c.r)
        if c.kind == "petal":
            g = self.hex_to_px(*c.parent["hex"])
            t = ease_out_back(self.expand_t * 1.25 - c.index * 0.04)
            return QPointF(g.x() + (tgt.x() - g.x()) * t, g.y() + (tgt.y() - g.y()) * t)
        if a and a["tw"] is not None and a["twt"] < 1.0:
            src = self.hex_to_px(*a["tw"])
            t = ease_out_cubic(a["twt"])
            return QPointF(src.x() + (tgt.x() - src.x()) * t, src.y() + (tgt.y() - src.y()) * t)
        return tgt

    def paintEvent(self, ev):
        if self.drag is not None or self._band is not None:
            p = QPainter(self)           # dragging / rubber-band can draw anywhere: paint directly
            self._paint_hive(p)
            return
        # Otherwise the honeycomb is drawn once into a cached layer covering its bounds and simply
        # blitted. The weather behind repaints up to 30x a second and every one of those repaints
        # used to redraw the whole Hive (gradients, glows, icons, text) from scratch.
        b = self._bounds
        if b.isEmpty():
            return
        dpr = self.devicePixelRatioF()
        key = (b.x(), b.y(), b.width(), b.height(), dpr)
        if self._layer is None or self._layer_dirty or key != self._layer_key:
            if self._layer is None or key != self._layer_key:
                self._layer = QPixmap(max(1, int(b.width() * dpr)), max(1, int(b.height() * dpr)))
                self._layer.setDevicePixelRatio(dpr)
                self._layer.fill(Qt.transparent)     # gives the pixmap an alpha channel
            # start from the pre-faded honeycomb walls (a straight copy, no blending), then the cells on top
            lp = QPainter(self._layer)
            lp.setCompositionMode(QPainter.CompositionMode_Source)
            lp.drawPixmap(0, 0, self._strut_base(b, dpr))
            lp.setCompositionMode(QPainter.CompositionMode_SourceOver)
            lp.translate(-b.x(), -b.y())
            self._paint_hive(lp, struts=False)
            lp.end()
            self._layer_key, self._layer_dirty = key, False
        p = QPainter(self)
        p.drawPixmap(b.topLeft(), self._layer)

    def _paint_hive(self, p: QPainter, struts: bool = True):
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        accent = QColor(self.storm.cfg["theme"]["accent"])
        R = self.R()
        occupied = {c.hex for c in self.cells}

        # honeycomb walls: thick strokes growing out of the gaps between your hexagons and fading
        # outward (not outlines around every cell). Cached; rebuilt only when the layout changes.
        if struts:
            self._paint_struts(p, occupied, accent)

        dim = 0.32 * min(1.0, self.expand_t * 2) if self.expanded is not None else 0.0
        order = sorted(self.cells, key=lambda c: (c is self.hover, c is self.drag))
        for c in order:
            if c is self.drag:
                continue
            keep = c.kind == "core" or (c.kind == "group" and c.item is self.expanded)
            p.setOpacity(1.0 if (keep or dim == 0) else 1.0 - dim * 2)
            self._paint_cell(p, c, accent, self.center_of(c))
        p.setOpacity(1.0)

        if self.petals:
            g = self.hex_to_px(*self.expanded["hex"])
            # a soft glow that the petals bloom out of
            rg = QRadialGradient(g, self.S() * 3.2)
            glow = QColor(accent)
            glow.setAlpha(int(46 * self.expand_t))
            rg.setColorAt(0, glow)
            rg.setColorAt(1, QColor(0, 0, 0, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(rg)
            p.drawEllipse(g, self.S() * 3.2, self.S() * 3.2)
            for c in sorted(self.petals, key=lambda c: c is self.hover):
                if c is self.drag:
                    continue
                t = max(0.0, min(1.0, self.expand_t * 1.25 - c.index * 0.04))
                self._paint_cell(p, c, accent, self.center_of(c), grow=max(0.05, ease_out_back(t)))

        for center, age, col in self.ripples:
            t = age / 0.65
            col = QColor(col)
            col.setAlpha(int(200 * (1 - t) ** 2))
            p.setPen(QPen(col, 2.0 * (1 - t) + 0.5))
            p.setBrush(Qt.NoBrush)
            p.drawPath(hex_path(center.x(), center.y(), R * (1.0 + 1.6 * t)))

        if self.drag is not None and self.drag.key in self.selected and len(self.sel_cells()) > 1:
            self._paint_multi_drag(p, accent)
        elif self.drag is not None:
            th = self.px_to_hex(self.drag_pos)
            verdict, _ = self._drop_plan(self.drag, th)
            tc = self.hex_to_px(*th)
            col = {"move": accent, "group": QColor("#facc15"), "add": QColor("#4ade80"),
                   "swap": accent}.get(verdict, QColor("#f87171"))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(col, 2.2, Qt.DashLine))
            p.drawPath(hex_path(tc.x(), tc.y(), R * 1.05))
            if verdict in ("group", "add"):
                f = QFont(self.storm.cfg["theme"]["font"])
                f.setPixelSize(int(R * 0.2))
                f.setWeight(QFont.DemiBold)
                p.setFont(f)
                p.setPen(col)
                p.drawText(QRectF(tc.x() - R, tc.y() + R * 0.98, 2 * R, R * 0.4), Qt.AlignCenter,
                           "make group" if verdict == "group" else "add to group")
            self._paint_cell(p, self.drag, accent, self.drag_pos, lift=True)

        # selection outlines + the rubber band
        if self.selected:
            for c in self.cells + self.petals:
                if c.key in self.selected and not (self.drag is not None and self.drag.key in self.selected):
                    ctr = self.center_of(c)
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(accent, 2.0, Qt.DashLine))
                    p.drawPath(hex_path(ctr.x(), ctr.y(), R * 1.08))
                    bx, by = ctr.x() + R * 0.62, ctr.y() - R * 0.7
                    p.setPen(Qt.NoPen)
                    p.setBrush(accent)
                    p.drawEllipse(QPointF(bx, by), 7.5, 7.5)
                    p.setPen(QPen(QColor(8, 12, 22), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                    p.drawPolyline(QPolygonF([QPointF(bx - 3.4, by), QPointF(bx - 0.8, by + 2.6), QPointF(bx + 3.6, by - 2.6)]))
        if self._band is not None:
            band = QColor(accent)
            band.setAlpha(28)
            p.setBrush(band)
            band.setAlpha(170)
            p.setPen(QPen(band, 1.2))
            p.drawRoundedRect(self._band, 6, 6)

    def _paint_multi_drag(self, p: QPainter, accent: QColor):
        R = self.R()
        cells = self.sel_cells()
        th = self.px_to_hex(self.drag_pos)
        verdict, o, dests = self._multi_plan(self.drag, cells, th)
        col = {"move": accent, "group": QColor("#facc15"), "add": QColor("#4ade80")}.get(verdict, QColor("#f87171"))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(col, 2.0, Qt.DashLine))
        if verdict == "move":
            for h in dests.values():
                tc = self.hex_to_px(*h)
                p.drawPath(hex_path(tc.x(), tc.y(), R * 1.05))
        else:
            tc = self.hex_to_px(*th)
            p.drawPath(hex_path(tc.x(), tc.y(), R * 1.05))
            f = QFont(self.storm.cfg["theme"]["font"])
            f.setPixelSize(int(R * 0.2))
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            p.setPen(col)
            n = len(self._apps_in(cells, o))
            label = {"group": f"group {n + 1} apps", "add": f"add {n} to group"}.get(verdict, "can't drop here")
            p.drawText(QRectF(tc.x() - R * 1.5, tc.y() + R * 0.98, 3 * R, R * 0.4), Qt.AlignCenter, label)
        anchor = self.center_of(self.drag)
        for c in sorted(cells, key=lambda c: c is self.drag):
            off = self.center_of(c) - anchor
            self._paint_cell(p, c, accent, self.drag_pos + off, lift=True)
        # count badge on the dragged stack
        f = QFont(self.storm.cfg["theme"]["font"])
        f.setPixelSize(12)
        f.setWeight(QFont.Bold)
        p.setFont(f)
        bx, by = self.drag_pos.x() + R * 0.7, self.drag_pos.y() - R * 0.75
        p.setPen(Qt.NoPen)
        p.setBrush(accent)
        p.drawEllipse(QPointF(bx, by), 11, 11)
        p.setPen(QColor(8, 12, 22))
        p.drawText(QRectF(bx - 11, by - 11, 22, 22), Qt.AlignCenter, str(len(cells)))

    # edge i of a flat-top hex (between corners i and i+1) faces this axial neighbour
    EDGE_NEIGHBOR = [(1, 0), (0, 1), (-1, 1), (-1, 0), (0, -1), (1, -1)]

    def _strut_path(self, occupied: set, cells: set) -> QPainterPath:
        """Every lattice wall of `cells` except walls shared with a placed hexagon, as one path
        (one path = one stroke, so junctions don't double up into bright dots)."""
        S = self.S()
        o = self.origin()
        corners = [(math.cos(math.radians(60 * i)), math.sin(math.radians(60 * i))) for i in range(6)]
        seen: set = set()
        path = QPainterPath()
        for (q, r) in cells:
            cx, cy = o.x() + S * 1.5 * q, o.y() + S * SQRT3 * (r + q / 2)
            for i, (dq, dr) in enumerate(self.EDGE_NEIGHBOR):
                if (q + dq, r + dr) in occupied:
                    continue
                x0, y0 = cx + S * corners[i][0], cy + S * corners[i][1]
                x1, y1 = cx + S * corners[(i + 1) % 6][0], cy + S * corners[(i + 1) % 6][1]
                key = tuple(sorted(((round(x0), round(y0)), (round(x1), round(y1)))))
                if key not in seen:
                    seen.add(key)
                    path.moveTo(x0, y0)
                    path.lineTo(x1, y1)
        return path

    def _strut_pen(self, brush) -> QPen:
        return QPen(brush, max(4.0, self.R() * 0.17), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def _render_struts(self, occupied: set, accent: QColor) -> QPixmap:
        """Honeycomb walls fanning out from the cluster, fading with distance from the nearest hexagon."""
        S = self.S()
        dpr = self.devicePixelRatioF()
        W, H = max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))
        cells = {(q + dq, r + dr) for (q, r) in occupied for k in (1, 2) for dq, dr in hex_ring(k)} - occupied
        layer = QImage(W, H, QImage.Format_ARGB32_Premultiplied)
        layer.fill(Qt.transparent)
        p = QPainter(layer)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(dpr, dpr)
        p.strokePath(self._strut_path(occupied, cells), self._strut_pen(_mix(QColor(226, 236, 248), accent, 0.35)))
        p.end()
        # fade mask = brightest of one soft disc per hexagon ("Lighten" keeps the max, so discs don't add up)
        mask = QImage(W, H, QImage.Format_RGB32)
        mask.fill(QColor(0, 0, 0))
        mp = QPainter(mask)
        mp.setRenderHint(QPainter.Antialiasing)
        mp.scale(dpr, dpr)
        mp.setCompositionMode(QPainter.CompositionMode_Lighten)
        mp.setPen(Qt.NoPen)
        o = self.origin()
        reach = S * 3.1
        for (q, r) in occupied:
            c = QPointF(o.x() + S * 1.5 * q, o.y() + S * SQRT3 * (r + q / 2))
            g = QRadialGradient(c, reach)
            g.setColorAt(0.0, QColor(255, 255, 255))
            start = S / reach
            g.setColorAt(start, QColor(255, 255, 255))
            for t in (0.25, 0.5, 0.75):
                v = int(255 * (1 - t) ** 1.6)
                g.setColorAt(start + (1 - start) * t, QColor(v, v, v))
            g.setColorAt(1.0, QColor(0, 0, 0))
            mp.setBrush(g)
            mp.drawEllipse(c, reach, reach)
        mp.end()
        gray = mask.convertToFormat(QImage.Format_Grayscale8)
        alpha = QImage(gray.constBits(), gray.width(), gray.height(), gray.bytesPerLine(), QImage.Format_Alpha8).copy()
        p = QPainter(layer)
        p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        p.drawImage(0, 0, alpha)
        p.end()
        pm = QPixmap.fromImage(layer)
        pm.setDevicePixelRatio(dpr)
        return pm

    def _strut_pixmap(self, occupied: set, accent: QColor) -> QPixmap:
        key = (frozenset(occupied), self.width(), self.height(), round(self.R(), 1), accent.name())
        if getattr(self, "_strut_key", None) != key:
            self._strut_pm, self._strut_key = self._render_struts(occupied, accent), key
        return self._strut_pm

    def _strut_base(self, b: QRect, dpr: float) -> QPixmap:
        """The resting honeycomb walls cropped to the Hive's bounds with their 26% opacity baked in."""
        accent = QColor(self.storm.cfg["theme"]["accent"])
        pm = self._strut_pixmap({c.hex for c in self.cells}, accent)
        key = (self._strut_key, b.x(), b.y(), b.width(), b.height(), dpr)
        if getattr(self, "_strut_base_key", None) != key:
            base = QPixmap(max(1, int(b.width() * dpr)), max(1, int(b.height() * dpr)))
            base.setDevicePixelRatio(dpr)
            base.fill(Qt.transparent)
            p = QPainter(base)
            p.setOpacity(0.26)
            sd = pm.devicePixelRatio()
            p.drawPixmap(QRectF(0, 0, b.width(), b.height()), pm,
                         QRectF(b.x() * sd, b.y() * sd, b.width() * sd, b.height() * sd))
            p.end()
            self._strut_base_pm, self._strut_base_key = base, key
        return self._strut_base_pm

    def _paint_struts(self, p: QPainter, occupied: set, accent: QColor):
        self._strut_pixmap(occupied, accent)
        drag = self.drag is not None
        p.setOpacity(0.36 if drag else 0.26)
        p.drawPixmap(0, 0, self._strut_pm)
        p.setOpacity(1.0)
        if drag:   # the comb also lights up under the cursor so you can see where you're dropping
            cur = self.px_to_hex(self.drag_pos)
            cells = {(cur[0] + dq, cur[1] + dr) for k in (0, 1) for dq, dr in hex_ring(k)} - occupied
            c = self.hex_to_px(*cur)
            g = QRadialGradient(c, self.S() * 2.3)
            base = _mix(QColor(226, 236, 248), accent, 0.5)
            for stop, a in ((0.0, 120), (0.45, 80), (1.0, 0)):
                col = QColor(base)
                col.setAlpha(a)
                g.setColorAt(stop, col)
            p.strokePath(self._strut_path(occupied, cells), self._strut_pen(QBrush(g)))

    def _paint_cell(self, p: QPainter, c: Cell, accent: QColor, ctr: QPointF, lift=False, grow=1.0):
        a = self.anim.get(c.key, {"h": 0, "spawn": 1, "press": 0})
        R = self.R()
        sc = ease_out_back(a["spawn"]) * grow * (1 + 0.07 * a["h"] - 0.06 * a["press"]) * (1.06 if lift else 1.0)
        if sc <= 0.02:
            return
        cx, cy = ctr.x(), ctr.y()
        path = hex_path(cx, cy, R * sc)
        h = a["h"]
        breathe = 0.5 + 0.5 * math.sin(self.t * 2.2 + (c.q * 3 + c.r * 5) * 0.7)
        running = bool(c.hwnds)
        glow = None
        if c.kind == "exit" and h > 0.02:
            glow = QColor(248, 113, 113, int(110 * h))
        elif c.active:
            glow = QColor(accent.red(), accent.green(), accent.blue(), int(120 + 60 * breathe))
        elif running:
            glow = QColor(accent.red(), accent.green(), accent.blue(), int(40 + 50 * breathe + 60 * h))
        elif c.kind == "core":
            glow = QColor(accent.red(), accent.green(), accent.blue(), int(50 + 30 * breathe))
        elif h > 0.02 or lift:
            glow = QColor(255, 255, 255, int(60 * max(h, 0.6 if lift else 0)))
        if glow is not None and glow.alpha() > 0:
            for width, frac in ((14, 0.25), (7, 0.5)):
                g2 = QColor(glow)
                g2.setAlpha(int(glow.alpha() * frac))
                p.setPen(QPen(g2, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(path)
        # The body (gradient fill, icon or group face, open-window dots) of a hexagon at rest never changes
        # from frame to frame, so it is drawn once into a small sprite and blitted 1:1. Only the breathing
        # glow and rim are drawn live. Hexagons that are scaling (hover, press, spawn, lift) draw directly.
        rest = c.kind != "core" and not lift and h == 0 and a["press"] == 0 and abs(sc - 1.0) < 1e-6
        if rest:
            spr, ox, oy = self._cell_sprite(c, accent, cx, cy, R)
            p.drawPixmap(QPointF(ox, oy), spr)
        else:
            self._paint_body(p, c, accent, cx, cy, R, sc, h, path)
        if c.kind == "exit":
            rim = _mix(QColor(255, 255, 255), QColor(248, 113, 113), h)
            rim.setAlpha(int(50 + 150 * h))
            width = 1.2 + h
        elif c.active:
            rim, width = QColor(accent), 2.2
        elif running or c.kind == "core":
            rim = QColor(accent)
            rim.setAlpha(int(110 + 120 * breathe))
            width = 1.6
        else:
            wave = max(0.0, math.sin(self.t * 0.9 - hex_dist(c.hex, (0, 0)) * 0.85)) ** 14
            rim = QColor(255, 255, 255, int(38 + 60 * wave + 90 * h))
            width = 1.1
        p.setPen(QPen(rim, width))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        if c.kind == "core":
            inner = QColor(accent)
            inner.setAlpha(45)
            p.setPen(QPen(inner, 1))
            p.drawPath(hex_path(cx, cy, R * sc * 0.84))
            self._paint_core(p, cx, cy, R * sc, accent)

    def _paint_body(self, p: QPainter, c: Cell, accent: QColor, cx, cy, R, sc, h, path: QPainterPath):
        grad = QLinearGradient(cx - R, cy - R, cx + R, cy + R)
        if c.kind == "core":
            grad.setColorAt(0, QColor(28, 38, 58, 240))
            grad.setColorAt(1, QColor(8, 12, 22, 245))
        elif c.active:
            top = _mix(QColor(24, 32, 50), accent, 0.35)
            grad.setColorAt(0, QColor(top.red(), top.green(), top.blue(), 240))
            grad.setColorAt(1, QColor(12, 18, 30, 240))
        else:
            lv = int(26 + 16 * h) + (6 if c.kind == "group" else 0)
            grad.setColorAt(0, QColor(lv, lv + 6, lv + 18, 225))
            grad.setColorAt(1, QColor(10, 14, 24, 230))
        p.fillPath(path, grad)
        if c.kind == "core":
            return
        if c.kind == "group":
            self._paint_group_face(p, c, cx, cy, R, sc, accent)
        else:
            pm = self.icon(c)
            dpr = pm.devicePixelRatio()
            pw, ph = pm.width() / dpr * sc, pm.height() / dpr * sc
            p.drawPixmap(QRectF(cx - pw / 2, cy - ph / 2 - R * 0.07 * sc, pw, ph), pm, QRectF(pm.rect()))
        n = len(c.hwnds)
        if n:
            k = min(n, 3)
            y = cy + R * 0.62 * sc
            x0 = cx - (k - 1) * 4.0
            p.setPen(Qt.NoPen)
            p.setBrush(accent if c.active else QColor(226, 232, 240, 200))
            for i in range(k):
                p.drawEllipse(QPointF(x0 + i * 8, y), 2.0, 2.0)

    def _cell_sprite(self, c: Cell, accent: QColor, cx: float, cy: float, R: float):
        """Cached body of a resting hexagon. The sprite is aligned to the device pixel grid (the cell's
        sub-pixel offset is baked in) so blitting it is an exact copy with no resampling blur."""
        dpr = self.devicePixelRatioF()
        half = R + 3
        ox, oy = math.floor((cx - half) * dpr) / dpr, math.floor((cy - half) * dpr) / dpr
        it = c.item or {}
        if c.kind == "group":
            look = (len(it.get("items", [])), tuple((id(k), k.get("icon"), k.get("target"))
                                                    for k in it.get("items", [])[:6]))
        else:
            look = (id(it), it.get("icon"), it.get("target"))
        key = (c.key, c.kind, c.active, min(len(c.hwnds), 3), R, dpr, accent.name(),
               round(cx - ox, 3), round(cy - oy, 3), look, self.storm.cfg["theme"]["font"])
        cache = self.__dict__.setdefault("_sprites", {})
        spr = cache.get(key)
        if spr is None:
            if len(cache) > 400:
                cache.clear()
            side = 2 * half + 2
            spr = QPixmap(int(math.ceil(side * dpr)), int(math.ceil(side * dpr)))
            spr.setDevicePixelRatio(dpr)
            spr.fill(Qt.transparent)
            sp = QPainter(spr)
            sp.setRenderHint(QPainter.Antialiasing)
            sp.setRenderHint(QPainter.SmoothPixmapTransform)
            lx, ly = cx - ox, cy - oy
            self._paint_body(sp, c, accent, lx, ly, R, 1.0, 0.0, hex_path(lx, ly, R))
            sp.end()
            cache[key] = spr
        return spr, ox, oy

    def _paint_group_face(self, p: QPainter, c: Cell, cx, cy, R, sc, accent: QColor):
        kids = c.item.get("items", [])
        inner = QColor(255, 255, 255, 34)
        p.setPen(QPen(inner, 1))
        p.drawPath(hex_path(cx, cy, R * sc * 0.86))
        shown = kids[:6]
        k = max(1, len(shown))
        mini = R * (0.36 if k <= 3 else 0.32) * sc
        ring = R * (0.40 if k <= 3 else 0.47) * sc
        size = int(R * 0.36)
        step = 360.0 / k                       # spread evenly, whatever the count — no lopsided gaps
        for i, it in enumerate(shown):
            ang = math.radians(-90 + step * i)
            x, y = cx + ring * math.cos(ang), cy + ring * math.sin(ang)
            pm = self.icon_item(it, size)
            dpr = pm.devicePixelRatio() or 1.0
            pw, ph = pm.width() / dpr, pm.height() / dpr
            f = mini / max(pw, ph, 1e-6)       # keep the aspect ratio — never stretch into a square
            pw, ph = pw * f, ph * f
            p.drawPixmap(QRectF(x - pw / 2, y - ph / 2, pw, ph), pm, QRectF(pm.rect()))
        f = QFont(self.storm.cfg["theme"]["font"])
        f.setPixelSize(max(8, int(R * 0.2 * sc)))
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor(226, 232, 240, 220))
        p.drawText(QRectF(cx - R * 0.3, cy - R * 0.16, R * 0.6, R * 0.32), Qt.AlignCenter, str(len(kids)))

    def _paint_core(self, p: QPainter, cx: float, cy: float, R: float, accent: QColor):
        font = self.storm.cfg["theme"]["font"]
        box = QRectF(cx - R * 0.8, cy - R * 0.62, R * 1.6, R * 1.24)
        h = self.hover if (self.hover is not None and self.hover.kind != "core") else None
        title = sub = None
        if self.drag is not None:
            title, sub = "Move", "drop on a free cell"
        elif h is not None:
            if h.kind == "exit":
                title, sub = "Exit Storm", "back to Windows"
            elif h.kind == "group":
                n = len(h.item.get("items", []))
                title = h.item.get("name", "Group")
                sub = (f"{n} apps · close" if self.expanded is h.item else f"{n} apps · open")
            else:
                title = h.item.get("name", "")
                n = len(h.hwnds)
                sub = "open" if n == 1 else f"{n} windows" if n else "launch"
        elif self.hover is not None and self.hover.kind == "core":
            title, sub = "Storm", "menu"
        elif self.msg is not None:
            title, sub = self.msg
        f1 = QFont(font)
        f2 = QFont(font)
        if title is not None:
            f1.setPixelSize(max(10, int(R * 0.235)))
            f1.setWeight(QFont.DemiBold)
            f2.setPixelSize(max(8, int(R * 0.18)))
            fm = QFontMetrics(f1)
            tb = QRectF(cx - R * 0.78, cy - R * 0.52, R * 1.56, R * 0.6)
            br = fm.boundingRect(tb.toRect(), Qt.AlignHCenter | Qt.AlignBottom | Qt.TextWordWrap, title)
            if br.height() > tb.height() + 1:
                title = fm.elidedText(title, Qt.ElideRight, int(tb.width() * 1.8))
            p.setFont(f1)
            p.setPen(QColor(241, 245, 249))
            p.drawText(tb, Qt.AlignHCenter | Qt.AlignBottom | Qt.TextWordWrap, title)
            p.setFont(f2)
            p.setPen(QColor("#fca5a5") if (h is not None and h.kind == "exit") else accent)
            p.drawText(QRectF(box.left() - R * 0.1, cy + R * 0.12, box.width() + R * 0.2, R * 0.3),
                       Qt.AlignCenter, QFontMetrics(f2).elidedText(sub or "", Qt.ElideRight, int(box.width() + R * 0.2)))
            return
        now = QDateTime.currentDateTime()
        t = now.toString("h:mm AP").split(" ")[0]
        f1.setPixelSize(max(12, int(R * 0.44)))
        f1.setWeight(QFont.Light)
        p.setFont(f1)
        p.setPen(QColor(241, 245, 249))
        wx = self.storm.cfg["weather"].get("last")
        ty = cy - R * 0.42 if wx else cy - R * 0.28
        p.drawText(QRectF(box.left(), ty, box.width(), R * 0.56), Qt.AlignCenter, t)
        if wx:
            f2.setPixelSize(max(8, int(R * 0.19)))
            p.setFont(f2)
            p.setPen(QColor(203, 213, 225))
            line = f"{round(wx['temp'])}°  {wx['desc']}"
            p.drawText(QRectF(box.left() - R * 0.1, cy + R * 0.14, box.width() + R * 0.2, R * 0.28), Qt.AlignCenter,
                       QFontMetrics(f2).elidedText(line, Qt.ElideRight, int(box.width() + R * 0.2)))
        if self.storm.cfg["weather"]["live"]:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(74, 222, 128, 230))
            p.drawEllipse(QPointF(cx, cy + R * 0.58), 2.6, 2.6)

    # -- hit testing ---------------------------------------------------------------------------
    def cell_at(self, pos) -> Cell | None:
        pt = QPointF(pos)
        R = self.R()
        groups = [self.petals] if self.petals else []
        groups.append(sorted(self.cells, key=lambda c: c.kind != "group"))
        for cells in groups:
            for c in cells:
                ctr = self.hex_to_px(c.q, c.r)
                d = pt - ctr
                if abs(d.x()) <= R and abs(d.y()) <= R and hex_path(ctr.x(), ctr.y(), R).contains(pt):
                    return c
        return None

    def top_at(self, h: tuple[int, int]) -> Cell | None:
        for c in self.cells:
            if c.hex == h:
                return c
        return None

    # -- editing -------------------------------------------------------------------------------
    def expand(self, g: dict | None):
        self.expanded = g
        self.expand_t = 0.0
        self._build_petals()
        self._apply_states()
        self._calc_bounds()
        self.update()

    def collapse(self):
        if self.expanded is not None:
            self.expand(None)

    def _detach(self, it: dict, source):
        if source == "top":
            if it in self.items():
                self.items().remove(it)
        elif isinstance(source, dict):
            if it in source.get("items", []):
                source["items"].remove(it)

    def _tidy_groups(self):
        """Empty groups disappear (a group keeps even a single app until you take it out)."""
        items = self.items()
        for g in [it for it in items if is_group(it)]:
            if not g.get("items"):
                items.remove(g)
                if self.expanded is g:
                    self.expanded = None

    def _drop_plan(self, d: Cell, h: tuple[int, int]) -> tuple[str, Cell | None]:
        """What dropping cell d on hex h would do: move | group | add | swap | none."""
        o = self.top_at(h)
        if o is not None and o.kind == "run":
            o = None
        if h == (0, 0) or (o is not None and o.kind == "core"):
            return "none", o
        if o is d:
            return "none", o
        if d.kind == "exit":
            return ("move" if o is None else "swap"), o
        if o is None:
            return "move", o
        if o.kind == "exit":
            return ("swap" if d.kind in ("pin", "group") else "none"), o
        if d.kind == "group":
            return "swap", o
        if o.kind == "group":
            return ("none" if (d.kind == "petal" and d.parent is o.item) else "add"), o
        if o.kind == "pin":
            return "group", o
        return "none", o

    def drop(self, d: Cell, h: tuple[int, int]):
        verdict, o = self._drop_plan(d, h)
        if verdict == "none":
            return
        hv = self.storm.cfg["hive"]
        items = self.items()
        if d.kind == "exit":
            old = list(hv["exit_hex"])
            if verdict == "swap" and o is not None and o.item is not None:
                o.item["hex"] = old
            hv["exit_hex"] = list(h)
            return self._commit()
        if d.kind == "run":
            it = {k: v for k, v in d.item.items()}
            source = None
        elif d.kind == "petal":
            it, source = d.item, d.parent
        else:
            it, source = d.item, "top"
        if verdict == "swap":
            if o.kind == "exit":
                hv["exit_hex"], it["hex"] = list(it["hex"]), list(h)
            else:
                o.item["hex"], it["hex"] = list(it["hex"]), list(h)
        elif verdict == "move":
            self._detach(it, source)
            it["hex"] = list(h)
            items.append(it)
        elif verdict == "add":
            self._detach(it, source)
            it.pop("hex", None)
            o.item.setdefault("items", []).append(it)
        elif verdict == "group":
            self._detach(it, source)
            other = o.item
            gh = list(other["hex"])
            idx = items.index(other)
            other.pop("hex", None)
            it.pop("hex", None)
            items[idx] = {"type": "group", "name": "Group", "hex": gh, "items": [other, it]}
            self.flash("New group", "right-click it to rename")
        self._commit()

    def _commit(self):
        self._tidy_groups()
        self.collapse() if self.expanded is None or self.expanded not in self.items() else self._build_petals()
        self.rebuild()
        self.storm.save()
        QTimer.singleShot(50, self.storm.poll)

    def place_new(self, it: dict, near: tuple[int, int] = (0, 0)) -> dict:
        it["hex"] = list(self.nearest_free(near, self.taken()))
        self.items().append(it)
        return it

    def container_of(self, it: dict):
        if it in self.items():
            return "top"
        for g in self.items():
            if is_group(g) and it in g.get("items", []):
                return g
        return None

    def remove_item(self, it: dict):
        self._detach(it, self.container_of(it))
        self._commit()

    def take_out(self, it: dict):
        g = self.container_of(it)
        if isinstance(g, dict):
            g["items"].remove(it)
            self.place_new(it, tuple(g["hex"]))
            self._commit()

    def move_to_group(self, it: dict, g: dict | None):
        src = self.container_of(it)
        if g is None:   # brand-new group in this app's cell (or next to its group)
            if src == "top":
                h = list(it["hex"])
                idx = self.items().index(it)
                it.pop("hex", None)
                self.items()[idx] = {"type": "group", "name": "Group", "hex": h, "items": [it]}
            else:
                self._detach(it, src)
                new = {"type": "group", "name": "Group", "items": [it]}
                self.place_new(new, tuple(src["hex"]) if isinstance(src, dict) else (0, 0))
            self.rebuild()
            self.storm.save()
            self.flash("New group", "drag apps onto it")
            return
        self._detach(it, src)
        it.pop("hex", None)
        g.setdefault("items", []).append(it)
        self._commit()

    def ungroup(self, g: dict):
        items = self.items()
        if g not in items:
            return
        kids = list(g.get("items", []))
        h = tuple(g["hex"])
        items.remove(g)
        taken = self.taken()
        for i, it in enumerate(kids):
            spot = h if i == 0 else self.nearest_free(h, taken)
            it["hex"] = list(spot)
            taken[spot] = it
            items.append(it)
        if self.expanded is g:
            self.expanded = None
        self._commit()

    def rename_group(self, g: dict):
        name, ok = QInputDialog.getText(None, "Rename group", "Group name:", text=g.get("name", "Group"))
        if ok and name.strip():
            g["name"] = name.strip()
            self.storm.save()
            self.update()

    def delete_group(self, g: dict):
        n = len(g.get("items", []))
        if QMessageBox.question(None, "Storm", f"Remove the group “{g.get('name', 'Group')}” and its {n} apps "
                                f"from the Hive?\n(The programs themselves aren't touched.)") == QMessageBox.Yes:
            if g in self.items():
                self.items().remove(g)
            if self.expanded is g:
                self.expanded = None
            self._commit()

    # -- multi-select ----------------------------------------------------------------------------
    SELECTABLE = ("pin", "group", "run", "petal")

    def sel_cells(self) -> list[Cell]:
        return [c for c in self.cells + self.petals if c.key in self.selected and c.kind in self.SELECTABLE]

    def clear_selection(self):
        if self.selected:
            self.selected.clear()
            self.update()

    def select_all(self):
        self.selected = {c.key for c in self.cells if c.kind in ("pin", "group")}
        self.update()

    def _band_select(self):
        r = self._band.normalized()
        hit = {c.key for c in self.cells + self.petals
               if c.kind in self.SELECTABLE and r.contains(self.center_of(c))}
        self.selected = self._band_base | hit

    def _apps_in(self, cells: list[Cell], target: Cell | None = None) -> list[tuple[dict, object]]:
        """Every app the selection carries, as (item, where it lives now). Groups contribute their apps."""
        out = []
        for c in cells:
            if c.kind == "group":
                if target is not None and c.item is target.item:
                    continue
                out += [(it, c.item) for it in c.item.get("items", [])]
            elif c.kind == "pin":
                if target is not None and c.item is target.item:
                    continue
                out.append((c.item, "top"))
            elif c.kind == "petal":
                if target is not None and target.kind == "group" and c.parent is target.item:
                    continue
                out.append((c.item, c.parent))
            elif c.kind == "run":
                out.append(({k: v for k, v in c.item.items()}, None))
        return out

    def _multi_plan(self, anchor: Cell, cells: list[Cell], h: tuple[int, int]):
        """(verdict, target cell, {key: destination hex}) for dropping a whole selection."""
        keys = {c.key for c in cells}
        o = self.top_at(h)
        if o is not None and (o.kind == "run" or o.key in keys):
            o = None
        if h == (0, 0):
            return "none", o, {}
        if o is not None and o.kind == "group":
            return ("add" if self._apps_in(cells, o) else "none"), o, {}
        if o is not None and o.kind == "pin":
            return ("group" if self._apps_in(cells, o) else "none"), o, {}
        if o is not None:
            return "none", o, {}
        dq, dr = h[0] - anchor.q, h[1] - anchor.r
        taken = self.taken()
        for c in cells:
            if c.kind in ("pin", "group"):
                taken.pop(c.hex, None)
        dests = {}
        for c in sorted(cells, key=lambda c: hex_dist(c.hex, anchor.hex)):
            want = (c.q + dq, c.r + dr)
            spot = want if want not in taken else self.nearest_free(want, taken)
            taken[spot] = c
            dests[c.key] = spot
        return "move", None, dests

    def drop_many(self, anchor: Cell, h: tuple[int, int]):
        cells = self.sel_cells()
        verdict, o, dests = self._multi_plan(anchor, cells, h)
        if verdict == "none":
            return
        items = self.items()
        if verdict == "move":
            for c in cells:
                spot = list(dests[c.key])
                if c.kind in ("pin", "group"):
                    c.item["hex"] = spot
                elif c.kind == "petal":
                    self._detach(c.item, c.parent)
                    c.item["hex"] = spot
                    items.append(c.item)
                elif c.kind == "run":
                    it = {k: v for k, v in c.item.items()}
                    it["hex"] = spot
                    items.append(it)
                    self.selected.add(self.key_of(it))
            self.expanded = None
        else:
            apps = self._apps_in(cells, o)
            for it, src in apps:
                self._detach(it, src)
                it.pop("hex", None)
            for c in cells:   # selected groups have been emptied into the target
                if c.kind == "group" and c.item is not o.item and c.item in items:
                    items.remove(c.item)
            moved = [it for it, _ in apps]
            if verdict == "add":
                o.item.setdefault("items", []).extend(moved)
                self.flash(o.item.get("name", "Group"), f"+{len(moved)} apps")
            else:
                idx = items.index(o.item)
                gh = list(o.item["hex"])
                o.item.pop("hex", None)
                items[idx] = {"type": "group", "name": "Group", "hex": gh, "items": [o.item] + moved}
                self.flash("New group", f"{len(moved) + 1} apps · right-click to rename")
            self.selected.clear()
        self._commit()

    def group_selected(self):
        """Put every selected app into one new group (placed where the first selected hexagon was)."""
        cells = self.sel_cells()
        apps = self._apps_in(cells)
        if not apps:
            return
        first = next((c for c in cells if c.kind in ("pin", "group")), None)
        spot = first.hex if first is not None else None
        for it, src in apps:
            self._detach(it, src)
            it.pop("hex", None)
        for c in cells:
            if c.kind == "group" and c.item in self.items():
                self.items().remove(c.item)
        g = {"type": "group", "name": "Group", "items": [it for it, _ in apps]}
        if spot is not None and spot not in self.taken():
            g["hex"] = list(spot)
            self.items().append(g)
        else:
            self.place_new(g, spot or (0, 0))
        self.selected.clear()
        self.flash("New group", f"{len(apps)} apps · right-click to rename")
        self._commit()

    def move_selected_to(self, g: dict):
        apps = [(it, src) for it, src in self._apps_in(self.sel_cells()) if src is not g]
        for it, src in apps:
            self._detach(it, src)
            it.pop("hex", None)
        for c in self.sel_cells():
            if c.kind == "group" and c.item is not g and not c.item.get("items") and c.item in self.items():
                self.items().remove(c.item)
        g.setdefault("items", []).extend(it for it, _ in apps)
        self.selected.clear()
        self.flash(g.get("name", "Group"), f"+{len(apps)} apps")
        self._commit()

    def take_selected_out(self):
        for c in self.sel_cells():
            if c.kind == "petal" and c.item in c.parent.get("items", []):
                c.parent["items"].remove(c.item)
                self.place_new(c.item, tuple(c.parent["hex"]))
        self.expanded = None
        self._commit()

    def remove_selected(self):
        cells = [c for c in self.sel_cells() if c.kind != "run"]
        if not cells:
            return
        n = sum(len(c.item.get("items", [])) if c.kind == "group" else 1 for c in cells)
        if n > 1 and QMessageBox.question(None, "Storm", f"Remove {len(cells)} selected hexagons ({n} apps) from "
                                          f"the Hive?\n(The programs themselves aren't touched.)") != QMessageBox.Yes:
            return
        for c in cells:
            if c.kind == "petal":
                self._detach(c.item, c.parent)
            elif c.item in self.items():
                self.items().remove(c.item)
        self.selected.clear()
        self._commit()

    def _selection_menu(self, m: QMenu):
        cells = self.sel_cells()
        n = len(cells)
        m.addAction(f"Group {n} selected", self.group_selected)
        gm = m.addMenu(f"Move {n} selected to group")
        for g in [g for g in self.items() if is_group(g)]:
            gm.addAction(g.get("name", "Group"), lambda g=g: self.move_selected_to(g))
        if any(c.kind == "petal" for c in cells):
            m.addAction("Take selected out of their group", self.take_selected_out)
        m.addAction(f"Remove {n} selected from hive…", self.remove_selected)
        m.addSeparator()
        m.addAction("Select all", self.select_all)
        m.addAction("Clear selection", self.clear_selection)

    # -- mouse -----------------------------------------------------------------------------------
    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._band_start is not None and e.buttons() & Qt.LeftButton:
            if self._band is None and (pos - self._band_start).manhattanLength() > 5:
                self._band = QRectF(self._band_start, pos)
            if self._band is not None:
                self._band = QRectF(self._band_start, pos).normalized()
                self._band_select()
                return
        if self._press is not None and e.buttons() & Qt.LeftButton:
            if self.drag is None and self._press.kind in ("pin", "group", "run", "exit", "petal") and \
                    (pos.toPoint() - self._press_pos).manhattanLength() > 10:
                self.drag = self._press
                if self.drag.kind == "group":
                    self.collapse()
            if self.drag is not None:
                self.drag_pos = pos
                return
        c = self.cell_at(pos.toPoint())
        if c is not self.hover:
            self.hover = c
            self.setCursor(Qt.PointingHandCursor if c else Qt.ArrowCursor)
            tip = ""
            if c is not None and c.titles:
                tip = "\n".join("• " + t[:80] for t in c.titles[:8])
            elif c is not None and c.kind == "group":
                tip = c.item.get("name", "Group") + "\n" + "\n".join(
                    "• " + it.get("name", "") for it in c.item.get("items", [])[:12])
            self.setToolTip(tip)

    def leaveEvent(self, e):
        self.hover = None

    def mousePressEvent(self, e):
        c = self.cell_at(e.position().toPoint())
        if c is None:
            if e.button() == Qt.LeftButton:   # empty space: start a selection box (or a plain click)
                self._band_start = e.position()
                self._band = None
                add = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)
                self._band_base = set(self.selected) if add else set()
            return
        if e.button() == Qt.LeftButton:
            self._press = c
            self._press_pos = e.position().toPoint()

    def mouseReleaseEvent(self, e):
        pos = e.position()
        c = self.cell_at(pos.toPoint())
        if e.button() == Qt.MiddleButton and c is not None and c.hwnds:
            for h in c.hwnds:
                self.storm.win.close(h)
            return
        if e.button() == Qt.LeftButton and self._band_start is not None:
            was_band = self._band is not None
            self._band_start, self._band = None, None
            if was_band:
                if self.selected:
                    self.flash(f"{len(self.sel_cells())} selected", "drag to move · right-click for more", 4)
                self.update()
                return
            # plain click on empty space
            if self.selected:
                self.clear_selection()
            elif self.expanded is not None:
                self.collapse()
            else:
                self.storm.hive_background_click()
            return
        if e.button() != Qt.LeftButton or self._press is None:
            return
        pressed, self._press = self._press, None
        if self.drag is not None:
            d, self.drag = self.drag, None
            if d.key in self.selected and len(self.sel_cells()) > 1:
                self.drop_many(d, self.px_to_hex(pos))
            else:
                self.drop(d, self.px_to_hex(pos))
            self.update()
            return
        if c is not pressed:
            return
        if e.modifiers() & Qt.ControlModifier and c.kind in self.SELECTABLE:   # Ctrl+click: toggle selection
            self.selected ^= {c.key}
            self.update()
            return
        if self.selected:
            self.clear_selection()
        col = QColor("#f87171") if c.kind == "exit" else QColor(self.storm.cfg["theme"]["accent"])
        self.ripples.append([self.hex_to_px(c.q, c.r), 0.0, col])
        if c.kind == "group":
            self.collapse() if self.expanded is c.item else self.expand(c.item)
            return
        if c.kind == "petal":
            self.collapse()
        self.storm.hive_click(c, shift=bool(e.modifiers() & Qt.ShiftModifier))

    def mouseDoubleClickEvent(self, e):
        c = self.cell_at(e.position().toPoint())
        if c is not None and c.kind == "core" and e.button() == Qt.LeftButton:
            self.storm._core_timer.stop()
            self._press = None
            self.storm.show_tray_popup()
            return
        self.mousePressEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self.selected:
            self.clear_selection()
        elif e.key() == Qt.Key_Escape and self.expanded is not None:
            self.collapse()
        elif e.key() == Qt.Key_Delete and self.selected:
            self.remove_selected()
        elif e.key() == Qt.Key_A and e.modifiers() & Qt.ControlModifier:
            self.select_all()
        elif e.key() == Qt.Key_G and e.modifiers() & Qt.ControlModifier and self.selected:
            self.group_selected()
        else:
            super().keyPressEvent(e)

    # -- drop files from Explorer straight onto a grid cell -------------------------------------
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        e.acceptProposedAction()

    def dropEvent(self, e):
        h = self.px_to_hex(e.position())
        new = []
        for url in e.mimeData().urls():
            target = url.toLocalFile() or url.toString()
            if url.isLocalFile() and target.lower().endswith(".lnk"):
                item = item_from_lnk(Path(target))
            else:
                item = {"name": Path(target).stem if url.isLocalFile() else url.host() or target, "target": target}
            new.append(item)
        if not new:
            return
        o = self.top_at(h)
        if o is not None and o.kind == "group":
            o.item.setdefault("items", []).extend(new)
        else:
            taken = self.taken()
            for i, it in enumerate(new):
                spot = h if (i == 0 and h not in taken) else self.nearest_free(h, taken)
                it["hex"] = list(spot)
                taken[spot] = it
                self.items().append(it)
        e.acceptProposedAction()
        self._commit()

    # -- right-click ----------------------------------------------------------------------------
    def contextMenuEvent(self, e):
        c = self.cell_at(e.pos())
        s = self.storm
        if c is None or c.kind == "core":
            s.build_menu(self).exec(e.globalPos())
            return
        m = QMenu(self)
        if c.key in self.selected and len(self.sel_cells()) > 1:
            self._selection_menu(m)
            m.exec(e.globalPos())
            return
        if c.kind == "exit":
            m.addAction("Exit Storm", s.quit)
            m.addAction("(drag to move this hexagon)").setEnabled(False)
            m.exec(e.globalPos())
            return
        if c.kind == "group":
            g = c.item
            m.addAction("Close group" if self.expanded is g else "Open group",
                        lambda: self.collapse() if self.expanded is g else self.expand(g))
            m.addAction("Rename group…", lambda: self.rename_group(g))
            m.addAction("Ungroup (spread apps onto the grid)", lambda: self.ungroup(g))
            m.addSeparator()
            m.addAction(f"Remove group and its {len(g.get('items', []))} apps…", lambda: self.delete_group(g))
            m.exec(e.globalPos())
            return
        fm = QFontMetrics(m.font())
        for h, t in zip(c.hwnds, c.titles):
            m.addAction(fm.elidedText(t, Qt.ElideRight, 320), lambda h=h: s.focus_window(h, dismiss=True))
        if c.hwnds:
            m.addSeparator()
        m.addAction("Open new window" if c.hwnds else "Open", lambda: s.launch_item(c.item, dismiss=True))
        if c.kind == "run":
            m.addAction("Pin to hive (here)", lambda: self._pin_run(c))
        else:
            it = c.item
            m.addAction("Rename…", lambda: s.rename_pin(it))
            m.addAction("Change icon…", lambda: s.change_pin_icon(it))
            gm = m.addMenu("Move to group")
            gm.addAction("New group", lambda: self.move_to_group(it, None))
            here = self.container_of(it)
            for g in [g for g in self.items() if is_group(g) and g is not here]:
                gm.addAction(g.get("name", "Group"), lambda g=g: self.move_to_group(it, g))
            if c.kind == "petal":
                m.addAction("Take out of group", lambda: self.take_out(it))
            a = m.addAction("Show in Background apps (double-click core)", lambda: s.toggle_tray_app(it))
            a.setCheckable(True)
            a.setChecked((it.get("name") or "").lower() in (n.lower() for n in s.cfg["tray"].get("apps", [])))
            m.addAction("Remove from hive", lambda: self.remove_item(it))
        if c.hwnds:
            m.addSeparator()
            m.addAction("Close window" if len(c.hwnds) == 1 else f"Close all {len(c.hwnds)} windows",
                        lambda: [s.win.close(h) for h in c.hwnds])
        m.exec(e.globalPos())

    def _pin_run(self, c: Cell):
        it = {k: v for k, v in c.item.items()}
        it["hex"] = [c.q, c.r]
        self.items().append(it)
        self._commit()


class HiveOverlay(QWidget):
    """Full-screen dimmed layer that lifts the Hive above your apps (Ctrl+Alt+Space / bottom edge)."""

    def __init__(self, storm: "Storm"):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        self.storm = storm
        self.setWindowTitle("Storm Hive")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        self.fade = 0.0
        self._t = QTimer(self, timeout=self._step)

    def open(self):
        self.fade = 0.0
        self._t.start(16)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def _step(self):
        self.fade = min(1.0, self.fade + 0.12)
        self.update()
        if self.fade >= 1.0:
            self._t.stop()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(4, 8, 16, int(165 * self.fade)))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Escape, Qt.Key_Space):
            self.storm.dismiss_hive()

    def mousePressEvent(self, e):
        self.storm.dismiss_hive()


class StartMenuImporter(QObject):
    """Scans the Start Menu (+ Store apps via PowerShell Get-StartApps) on a worker thread."""
    done = Signal(list)

    def __init__(self):
        super().__init__()
        self._busy = False

    def run(self):
        if self._busy:
            return
        self._busy = True
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        found: list = []
        try:
            found = scan_start_menu()
        except Exception as e:
            log(f"Start Menu scan failed: {e}")
        if IS_WIN:
            try:
                r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                    "-Command", STARTAPPS_PS], capture_output=True, timeout=120,
                                   creationflags=0x08000000)   # CREATE_NO_WINDOW
                data = json.loads(r.stdout.decode("utf-8", "replace").strip() or "[]")
                if isinstance(data, dict):
                    data = [data]
                have = {it["name"].lower() for _, it in found}
                found += items_from_startapps(data, have)
            except Exception as e:
                log(f"Get-StartApps failed: {e}")
        self._busy = False
        self.done.emit(found)


# --------------------------------------------------------------------------------------
# Background-apps popup (double-click the core) — Storm's version of the tray by the clock
# --------------------------------------------------------------------------------------
class TrayRow(QWidget):
    H = 40

    def __init__(self, popup: "TrayPopup", entry: dict):
        super().__init__(popup.body)
        self.popup, self.e = popup, entry
        self.setFixedHeight(self.H)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover)
        self._hover = False
        self._over_x = False
        self.pix = popup.icon_for_entry(entry)
        self.setToolTip(f"{entry['name']}\n{entry.get('exe', '')}")

    def x_rect(self) -> QRectF:
        return QRectF(self.width() - 34, (self.H - 26) / 2, 26, 26)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        accent = QColor(self.popup.storm.cfg["theme"]["accent"])
        if self._hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 1, -2, -1), 9, 9)
        p.drawPixmap(QRectF(10, (self.H - 22) / 2, 22, 22), self.pix, QRectF(self.pix.rect()))
        font = self.popup.storm.cfg["theme"]["font"]
        f = QFont(font)
        f.setPixelSize(13)
        p.setFont(f)
        p.setPen(QColor(226, 232, 240))
        fm = QFontMetrics(f)
        p.drawText(QRectF(42, 4, self.width() - 90, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(self.e["name"], Qt.ElideRight, self.width() - 90))
        f2 = QFont(font)
        f2.setPixelSize(10)
        p.setFont(f2)
        st = self.e["status"]
        p.setPen(accent if "window" in st else QColor(148, 163, 184))
        if self.e.get("quitting"):
            p.setPen(QColor("#fca5a5"))
            st = "quitting…"
        p.drawText(QRectF(42, 21, self.width() - 90, 14), Qt.AlignLeft | Qt.AlignVCenter, st)
        if self._hover:
            r = self.x_rect()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(248, 113, 113, 70 if self._over_x else 22))
            p.drawEllipse(r)
            p.setPen(QPen(QColor("#fecaca") if self._over_x else QColor(203, 213, 225), 1.6, Qt.SolidLine, Qt.RoundCap))
            c = r.center()
            d = 4.5
            p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
            p.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() + d, c.y() - d))

    def event(self, e):
        if e.type() in (e.Type.HoverEnter, e.Type.HoverLeave):
            self._hover = e.type() == e.Type.HoverEnter
            self.update()
        return super().event(e)

    def mouseMoveEvent(self, e):
        over = self.x_rect().contains(e.position())
        if over != self._over_x:
            self._over_x = over
            self.setToolTip("Quit" if over else f"{self.e['name']}\n{self.e.get('exe', '')}")
            self.update()

    def mouseReleaseEvent(self, e):
        s = self.popup.storm
        if e.button() == Qt.LeftButton:
            if self.x_rect().contains(e.position()):
                s.tray_quit(self.e)
                self.update()
            else:
                self.popup.close()
                s.tray_open(self.e)
        elif e.button() == Qt.MiddleButton:
            s.tray_quit(self.e)

    def contextMenuEvent(self, e):
        s = self.popup.storm
        m = QMenu(self)
        m.addAction("Open", lambda: (self.popup.close(), s.tray_open(self.e)))
        m.addAction("Quit", lambda: s.tray_quit(self.e))
        m.addAction("Force quit now", lambda: s.tray_quit(self.e, force=True))
        m.addSeparator()
        if self.e.get("exe"):
            m.addAction("Open file location", lambda: s.reveal(self.e["exe"]))
        if self.e["kind"] == "tray":
            if not any(winbase(i.get("target", "")) == winbase(self.e["exe"]) for i in s.hive.flat_apps()):
                m.addAction("Pin to Hive", lambda: s.pin_to_hive(
                    {"name": self.e["name"], "target": self.e["exe"], "match": [winbase(self.e["exe"])]}))
            m.addAction("Hide from this list", lambda: s.tray_hide(self.e))
        else:
            m.addAction("Remove from this list", lambda: s.tray_hide(self.e))
        m.exec(e.globalPos())


class TrayPopup(QFrame):
    """Little panel that pops out of the core: everything running in the background."""
    W = 300

    def __init__(self, storm: "Storm"):
        super().__init__(None, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.storm = storm
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setObjectName("tray")
        self.setFixedWidth(self.W)
        self.entries: list[dict] = []
        self._pix: dict[str, QPixmap] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel("BACKGROUND APPS", self)
        self.title.setObjectName("title")
        refresh = QToolButton(self)
        refresh.setObjectName("hbtn")
        refresh.setText("⟳")
        refresh.setToolTip("Refresh")
        refresh.clicked.connect(self.refresh)
        size = QToolButton(self)
        size.setObjectName("hbtn")
        size.setText("⤢")
        size.setToolTip("Display size")
        size.clicked.connect(lambda: self.storm.build_scale_menu(self).exec(
            size.mapToGlobal(QPoint(0, size.height()))))
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(size)
        head.addWidget(refresh)
        root.addLayout(head)
        self.body = QWidget(self)
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(1)
        root.addWidget(self.body)
        self.empty = QLabel("Nothing is running in the background.", self)
        self.empty.setObjectName("muted")
        root.addWidget(self.empty)
        foot = QHBoxLayout()
        foot.setSpacing(5)
        for label, tip, fn in (("Quick settings", "Wi-Fi, sound, battery (Win+A)", lambda: storm.win.press_keys(0x5B, 0x41)),
                               ("Notifications", "Notification center (Win+N)", lambda: storm.win.press_keys(0x5B, 0x4E)),
                               ("Task Manager", "Everything that's running", lambda: storm.launch("taskmgr.exe"))):
            b = QPushButton(label, self)
            b.setObjectName("chip")
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, fn=fn: (self.close(), fn()))
            foot.addWidget(b)
        root.addLayout(foot)
        self._timer = QTimer(self, timeout=self.refresh)
        self.restyle()

    def restyle(self):
        a = QColor(self.storm.cfg["theme"]["accent"])
        font = self.storm.cfg["theme"]["font"]
        self.setStyleSheet(f"""
            QLabel#title {{ color:{a.name()}; font-family:'{font}'; font-weight:600; letter-spacing:2px; font-size:8.5pt; }}
            QLabel#muted {{ color:#94a3b8; font-family:'{font}'; font-size:9pt; padding:8px 4px; }}
            QToolButton#hbtn {{ color:#94a3b8; background:transparent; border:none; border-radius:6px;
                                padding:1px 7px; font-size:11pt; }}
            QToolButton#hbtn:hover {{ background: rgba(255,255,255,0.10); color:#fff; }}
            QPushButton#chip {{ color:#e2e8f0; background: rgba(255,255,255,0.06); font-family:'{font}';
                                border: 1px solid rgba(255,255,255,0.09); border-radius: 9px; padding: 5px 6px;
                                font-size:8.5pt; }}
            QPushButton#chip:hover {{ background: rgba({a.red()},{a.green()},{a.blue()},0.20); border-color:{a.name()}; }}
        """)

    def icon_for_entry(self, e: dict) -> QPixmap:
        k = e["key"]
        if k not in self._pix:
            pm = QPixmap()
            if e.get("png"):
                pm.loadFromData(bytes(e["png"]))
            if pm.isNull() and e["kind"] == "app":
                pm = icon_for(e["item"], 22, QColor(self.storm.cfg["theme"]["accent"]))
            if pm.isNull() and e.get("exe"):
                pm = file_icon(e["exe"]) or QPixmap()
            if pm.isNull():
                pm = glyph_pixmap("E8FC", 22, QColor(self.storm.cfg["theme"]["accent"]), e["name"])
            self._pix[k] = pm
        return self._pix[k]

    def refresh(self):
        quitting = {e["key"] for e in self.entries if e.get("quitting")}
        self.entries = self.storm.tray_entries()
        for e in self.entries:
            e["quitting"] = e["key"] in quitting
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for e in self.entries:
            self.rows.addWidget(TrayRow(self, e))
        self.title.setText(f"BACKGROUND APPS  ·  {len(self.entries)}" if self.entries else "BACKGROUND APPS")
        self.empty.setVisible(not self.entries)
        self.body.setVisible(bool(self.entries))
        self.adjustSize()

    def open_at(self, anchor: QPoint):
        self.refresh()
        scr = self.storm.screen.geometry()
        x = min(max(anchor.x() - self.width() // 2, scr.left() + 8), scr.right() - self.width() - 8)
        y = anchor.y()
        if y + self.height() > scr.bottom() - 8:
            y = max(scr.top() + 8, anchor.y() - self.height() - 2 * int(self.storm.hive.R()) - 20)
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._timer.start(2000)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(QColor(10, 14, 24, 242))
        p.setPen(QPen(QColor(255, 255, 255, 34), 1))
        p.drawRoundedRect(r, 14, 14)


# --------------------------------------------------------------------------------------
# Desktop surface
# --------------------------------------------------------------------------------------
class Desktop(QWidget):
    def __init__(self, storm: "Storm"):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnBottomHint)
        self.storm = storm
        self.setWindowTitle("Storm Desktop")
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.sky = StormSky()
        self.sky.configure(storm.cfg["storm"])
        self._static: QPixmap | None = None
        self._movie: QMovie | None = None
        self._frame: QImage | None = None
        self._player = None
        self._sink = None
        self._slides: list[Path] = []
        self._slide_i = 0
        self._slide_timer = QTimer(self, timeout=self._next_slide)
        self._anim = QTimer(self, timeout=self._tick)
        self._anim.setTimerType(Qt.PreciseTimer)
        self._elapsed = QElapsedTimer()
        self._paused = False
        self._frame_n = 0
        self._refresh_back = True
        self.full_frames = False      # True while the scene repaints every frame (the Hive piggybacks on it)
        self._mode_timer = QTimer(self, timeout=self.update_time_mode)
        self._mode_timer.start(60 * 1000)
        self.update_time_mode()
        self.controller: StormController | None = None   # built by Storm once weather exists

    def nativeEvent(self, event_type, message):
        if IS_WIN and bytes(event_type) == b"windows_generic_MSG":
            try:
                hk = self.storm.win.hotkey_id(message)
                if hk == Win32.HOTKEY_EXIT:
                    QTimer.singleShot(0, self.storm.quit)
                    return True, 0
                if hk == Win32.HOTKEY_HIVE:
                    QTimer.singleShot(0, self.storm.toggle_hive)
                    return True, 0
                self.storm.win.pin_bottom_from_msg(message)
            except Exception:
                pass
        return False, 0

    # -- time of day for "auto" skies
    def update_time_mode(self):
        wx = self.storm.cfg["weather"].get("last") or {}
        sr = QDateTime.fromString(wx.get("sunrise") or "", Qt.ISODate)
        ss = QDateTime.fromString(wx.get("sunset") or "", Qt.ISODate)
        self.sky.set_auto_mode(time_mode(QDateTime.currentDateTime(), sr, ss))
        self.update()

    # -- wallpaper media
    def has_media(self) -> bool:
        return bool(self._movie or self._player or self._static is not None)

    def _stop_media(self):
        self._slide_timer.stop()
        if self._movie:
            self._movie.stop()
            self._movie.deleteLater()
        if self._player:
            self._player.stop()
            self._player.deleteLater()
        self._movie = self._player = self._sink = None
        self._static = self._frame = None

    def load_background(self):
        self._stop_media()
        raw = self.storm.cfg["background"].get("path", "")
        p = Path(expand(raw)) if raw else None
        if p and p.is_dir():
            exts = IMAGE_EXT | ANIM_EXT | (VIDEO_EXT if HAS_VIDEO else set())
            self._slides = sorted(x for x in p.iterdir() if x.suffix.lower() in exts)
            if self._slides:
                self._slide_i = 0
                self._show_media(self._slides[0])
                secs = max(5, int(self.storm.cfg["background"].get("slideshow_seconds", 300)))
                self._slide_timer.start(secs * 1000)
        elif p and p.is_file():
            self._show_media(p)
        self._update_anim()
        self.update()

    def _next_slide(self):
        if not self._slides:
            return
        self._slide_i = (self._slide_i + 1) % len(self._slides)
        for m in (self._movie, self._player):
            if m:
                m.stop()
        self._movie = self._player = None
        self._static = self._frame = None
        self._show_media(self._slides[self._slide_i])

    def _show_media(self, p: Path) -> bool:
        ext = p.suffix.lower()
        if ext in ANIM_EXT:
            m = QMovie(str(p))
            if m.isValid():
                m.setCacheMode(QMovie.CacheAll)
                m.frameChanged.connect(lambda _=None: self.update())
                m.start()
                self._movie = m
                return True
        if ext in VIDEO_EXT and HAS_VIDEO:
            self._player = QMediaPlayer(self)
            self._sink = QVideoSink(self)
            self._player.setVideoSink(self._sink)
            self._sink.videoFrameChanged.connect(self._on_video_frame)
            self._player.setLoops(QMediaPlayer.Infinite)
            self._player.setSource(QUrl.fromLocalFile(str(p)))
            self._player.play()
            return True
        pm = QPixmap(str(p))
        if not pm.isNull():
            self._static = pm
            return True
        log(f"Could not load background: {p}")
        return False

    def _on_video_frame(self, frame):
        img = frame.toImage()
        if not img.isNull():
            self._frame = img
            if not self._anim.isActive():
                self.update()

    # -- animation
    def storm_visible(self) -> bool:
        return not self.has_media() or bool(self.storm.cfg["storm"].get("overlay"))

    def _update_anim(self):
        run = self.storm_visible() and not self._paused
        if run and not self._anim.isActive():
            self._elapsed.restart()
            fps = max(10, min(60, int(self.storm.cfg["storm"].get("fps", 30))))
            self._anim.start(int(1000 / fps))
        elif not run and self._anim.isActive():
            self._anim.stop()

    def _tick(self):
        dt = min(0.1, self._elapsed.restart() / 1000.0)
        self.sky.step(dt)
        # Full-rate repaints only while something actually moves every frame (rain, snow, lightning,
        # video/GIF wallpaper). A calm sky only changes when its cached layer refreshes (~12 fps).
        self.full_frames = self.has_media() or self.sky.animated()
        stale = self.sky.back_stale()
        if not self.full_frames and not stale:
            return
        self._refresh_back = self._refresh_back or stale
        self._frame_n += 1
        ctl = self.controller
        if ctl is not None and ctl.isVisible() and self._frame_n % 4:
            self.update(QRegion(self.rect()).subtracted(QRegion(ctl.geometry())))
        else:
            self.update()

    def storm_changed(self):
        self.sky.configure(self.storm.cfg["storm"])
        self._update_anim()
        self.update()
        self.storm.save_soon()

    def set_paused(self, paused: bool):
        if paused == self._paused:
            return
        self._paused = paused
        if self._movie:
            self._movie.setPaused(paused)
        if self._player:
            self._player.pause() if paused else self._player.play()
        self._update_anim()

    # -- painting
    def _fit(self, sw: float, sh: float):
        W, H = self.width(), self.height()
        mode = self.storm.cfg["background"].get("mode", "fill")
        full = QRectF(0, 0, sw, sh)
        if mode == "stretch":
            return QRectF(0, 0, W, H), full
        if mode == "fit":
            s = min(W / sw, H / sh)
            return QRectF((W - sw * s) / 2, (H - sh * s) / 2, sw * s, sh * s), full
        if mode == "center":
            return QRectF((W - sw) / 2, (H - sh) / 2, sw, sh), full
        s = max(W / sw, H / sh)
        cw, ch = W / s, H / s
        return QRectF(0, 0, W, H), QRectF((sw - cw) / 2, (sh - ch) / 2, cw, ch)

    def paintEvent(self, ev):
        p = QPainter(self)
        accent = QColor(self.storm.cfg["theme"]["accent"])
        img = self._frame or (self._movie.currentPixmap() if self._movie else None) or self._static
        storm_on = self.storm_visible()
        if (img is None or img.isNull()) and self.sky.can_cache():
            # fast path: one 1:1 blit of the cached sky/cloud(/fog) layer, then only what moves per frame
            p.drawPixmap(0, 0, self.sky.back_layer(accent, self.devicePixelRatioF(), self._refresh_back))
            self._refresh_back = False
            self.sky.paint_front(p, fog=not self.sky.fog_cached)
            return
        p.fillRect(ev.rect(), QColor("#070b14"))
        if img is not None and not img.isNull():
            p.setRenderHint(QPainter.SmoothPixmapTransform, self._static is not None)
            dst, src = self._fit(img.width(), img.height())
            if isinstance(img, QImage):
                p.drawImage(dst, img, src)
            else:
                p.drawPixmap(dst, img, src)
            if storm_on:
                self.sky.paint_back(p, draw_sky=False, accent=accent)
        else:
            self.sky.paint_back(p, draw_sky=True, accent=accent)
        dim = float(self.storm.cfg["background"].get("dim", 0))
        if dim > 0 and self.has_media():
            p.fillRect(self.rect(), QColor(0, 0, 0, int(255 * min(dim, 0.9))))
        if storm_on:
            self.sky.paint_front(p)

    def resizeEvent(self, e):
        self.sky.resize(self.width(), self.height())
        if self.controller is not None:
            if self.controller.isVisible():
                self.controller.place()
            if self.controller.chip.isVisible():
                self.controller.chip.move_clamped(self.controller.chip.pos())
        self.storm.center_hive()
        super().resizeEvent(e)

    # -- drop files to pin them; right-click for the Storm menu
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            target = url.toLocalFile() or url.toString()
            if url.isLocalFile() and target.lower().endswith(".lnk"):
                item = item_from_lnk(Path(target))
            else:
                name = Path(target).stem if url.isLocalFile() else url.host() or target
                item = {"name": name, "target": target}
            self.storm.pin_to_hive(item)
        e.acceptProposedAction()

    def contextMenuEvent(self, e):
        self.storm.build_menu(self).exec(e.globalPos())

    def choose_bg(self):
        f, _ = QFileDialog.getOpenFileName(
            self, "Choose wallpaper", "",
            "Wallpapers (*.png *.jpg *.jpeg *.bmp *.webp *.gif *.mp4 *.webm *.mkv *.mov *.avi *.wmv);;All files (*)")
        if f:
            self.set_bg(f)

    def choose_bg_folder(self):
        f = QFileDialog.getExistingDirectory(self, "Choose slideshow folder")
        if f:
            self.set_bg(f)

    def set_bg(self, path):
        self.storm.cfg["background"]["path"] = path
        self.storm.save()
        self.load_background()

    def set_fit(self, mode):
        self.storm.cfg["background"]["mode"] = mode
        self.storm.save()
        self.update()


# --------------------------------------------------------------------------------------
# Controller
# --------------------------------------------------------------------------------------
class Storm:
    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def __init__(self, app: QApplication):
        self.app = app
        self.cfg = load_config()
        self.save()
        self.win = Win32()
        self._restored = False
        self.last_active: int | None = None
        self._exe_cache: dict[int, str] = {}
        self._save_timer = QTimer(singleShot=True, timeout=self.save)
        self._edge_dwell = 0.0
        self._edge_armed = True
        self._alive: set[int] = set()
        self._core_menu_at = QPoint()
        self._core_timer = QTimer(singleShot=True,
                                  timeout=lambda: self.build_menu(self.hive).exec(self._core_menu_at))

        self.tray = None   # TrayPopup, built on first use
        self.importer = StartMenuImporter()
        self.importer.done.connect(self.on_imported)
        self.weather = WeatherService(self)
        self.weather.updated.connect(self.on_weather)
        self.weather.failed.connect(self.on_weather_failed)

        self.desktop = Desktop(self)
        self.overlay = HiveOverlay(self)
        self.hive = Hive(self, self.desktop)
        self.desktop.controller = StormController(self.desktop)
        self.layout_windows()
        self.desktop.show()
        self.desktop.load_background()
        self.hive.show()
        self._restore_controller()

        if self.cfg["weather"]["live"] and self.cfg["weather"].get("last"):
            self.apply_weather(self.cfg["weather"]["last"])
        self.weather.start()

        if IS_WIN:
            dhwnd = int(self.desktop.winId())
            self.win.send_to_bottom(dhwnd)
            self.win.saved_work_area = self.win.get_work_area()
            self.win.take_over()
            self.apply_work_area()
            self.win.register_hotkey(dhwnd)
            self._spawn_watchdog()

        self._poll = QTimer(timeout=self.poll)
        self._poll.start(500)
        # a second launch (taskbar pin, Storm.lnk, run_storm.bat) talks to this one instead of starting again
        self._server = QLocalServer()
        QLocalServer.removeServer(INSTANCE_NAME)
        if self._server.listen(INSTANCE_NAME):
            self._server.newConnection.connect(self._on_instance_message)
        if not self.cfg["hive"].get("start_menu_imported"):
            QTimer.singleShot(2500, self.import_start_menu)   # first run: every Start Menu program
        self._tray_icon = None
        self._make_tray_icon()
        self._guard = QTimer(timeout=self.win.keep_hidden)
        self._guard.start(1500)
        self._edge = QTimer(timeout=self.edge_tick)
        self._edge.start(100)
        self._watched_screen = None
        self._watch_screen()
        app.primaryScreenChanged.connect(lambda _: self._screens_changed())
        app.screenAdded.connect(lambda _: self._screens_changed())
        app.screenRemoved.connect(lambda _: self._screens_changed())
        app.aboutToQuit.connect(self.restore)
        self._sync_autostart()
        self.truly_link = None
        self._truly_pump = None
        self._setup_truly_link()
        self._truly_watch = None
        if self.cfg["truly"].get("open_on_start", True):
            QTimer.singleShot(3000, self.open_truly)

    def _make_tray_icon(self):
        """Storm's own icon by the Windows clock, so it shows Storm is running whenever the taskbar is visible."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = self.app.windowIcon()
        if icon.isNull():
            icon = QIcon(bolt_pixmap(64, QColor("#7dd3fc")))
        t = QSystemTrayIcon(icon, self.app)
        t.setToolTip("Storm is running")
        m = QMenu()
        m.addAction("Show the Hive", self.summon_hive)
        m.addMenu(self.build_layout_menu(m))
        m.addAction("Reload Storm", self.reload)
        m.addSeparator()
        m.addAction("Exit Storm", self.quit)
        self._tray_menu = m
        t.setContextMenu(m)
        t.activated.connect(self._on_tray_icon)
        t.show()
        self._tray_icon = t

    def _on_tray_icon(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.summon_hive()

    def _on_instance_message(self):
        while self._server.hasPendingConnections():
            c = self._server.nextPendingConnection()

            def read(c=c):
                if bytes(c.readAll()).strip() == b"hive":
                    self.summon_hive()
                c.disconnectFromServer()
            c.readyRead.connect(read)

    # -- geometry ---------------------------------------------------------------------------
    @property
    def screen(self):
        # always the *current* primary screen — a cached QScreen dies when monitors/resolution change,
        # which left Storm stuck at the old (4K) size on a 1080p display
        return self.app.primaryScreen()

    def _watch_screen(self):
        scr = self.screen
        if scr is None or scr is self._watched_screen:
            return
        self._watched_screen = scr
        scr.geometryChanged.connect(lambda _: self._screens_changed())
        scr.logicalDotsPerInchChanged.connect(lambda _: self._screens_changed())

    def _screens_changed(self):
        # let Windows finish rearranging displays, then refit everything to the new primary screen
        QTimer.singleShot(400, self._refit_to_screen)

    def _refit_to_screen(self):
        scr = self.screen
        if scr is None:
            return
        self._watch_screen()
        for w in (self.desktop, self.overlay):
            h = w.windowHandle()
            if h is not None and h.screen() is not scr:
                h.setScreen(scr)
        self.layout_windows()
        self.apply_work_area()
        self.hive.update()
        g = scr.geometry()
        log(f"{QDateTime.currentDateTime().toString(Qt.ISODate)} screen -> {g.width()}x{g.height()} @ {scr.devicePixelRatio():g}x")

    def center_hive(self):
        hive = getattr(self, "hive", None)
        if hive is None or hive.parentWidget() is None:
            return
        hive.setGeometry(hive.parentWidget().rect())   # the hive spans the screen; its core is the center

    def layout_windows(self):
        g = self.screen.geometry()
        self.desktop.setGeometry(g)
        self.overlay.setGeometry(g)
        self.center_hive()

    def _phys(self, r: QRect):
        dpr = self.screen.devicePixelRatio()
        return (int(r.x() * dpr), int(r.y() * dpr), int(r.width() * dpr), int(r.height() * dpr))

    def apply_work_area(self):
        if not IS_WIN:
            return
        if self.win.taskbar_out and self.win.saved_work_area:
            self.win.set_work_area(self.win.saved_work_area)   # real taskbar is showing: leave room for it
        else:
            x, y, w, h = self._phys(self.screen.geometry())
            self.win.set_work_area((x, y, x + w, y + h))       # no taskbar: use the whole screen

    def set_taskbar(self, show: bool):
        if IS_WIN and show != self.win.taskbar_out:
            self.win.reveal_taskbar(show)
            self.apply_work_area()
            log(f"{QDateTime.currentDateTime().toString(Qt.ISODate)} taskbar {'shown (a window is maximized)' if show else 'hidden'}")
            QTimer.singleShot(250, self._refit)

    def _refit(self):
        self.win.refit_maximized(list(self._alive), self.win.get_work_area())

    def _toggle_taskbar_rule(self):
        b = self.cfg["behavior"]
        b["taskbar_when_maximized"] = not b.get("taskbar_when_maximized", True)
        if not b["taskbar_when_maximized"]:
            self.set_taskbar(False)
        self.save()
        self.poll()

    def _spawn_watchdog(self):
        hw = ",".join(str(h) for h in self.win.hidden)
        wa = ",".join(str(v) for v in self.win.saved_work_area) if self.win.saved_work_area else ""
        if FROZEN:
            cmd = [sys.executable]
        else:
            exe = Path(sys.executable)
            pyw = exe.with_name("pythonw.exe")
            cmd = [str(pyw if pyw.exists() else exe), str(Path(__file__).resolve())]
        cmd += ["--watchdog", str(os.getpid()), "--hwnds", hw]
        if wa:
            cmd += ["--workarea", wa]
        try:
            subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200, close_fds=True)
        except Exception as e:
            log(f"watchdog failed to start: {e}")

    # -- periodic ---------------------------------------------------------------------------
    def _ours(self) -> set[int]:
        return {int(self.desktop.winId()), int(self.overlay.winId())}

    def poll(self):
        ours = self._ours()
        fg = self.win.foreground()
        if fg and fg not in ours:
            self.last_active = fg
        windows = self.win.list_windows(ours)
        alive = {h for h, _ in windows}
        self._alive = alive
        for h in list(self._exe_cache):
            if h not in alive:
                del self._exe_cache[h]
        for h in alive:
            if h not in self._exe_cache:
                self._exe_cache[h] = self.win.exe_path(h) or ""
        active = self.last_active if self.last_active and not self.win.is_minimized(self.last_active) else None
        self.hive.refresh(windows, active, self._exe_cache)
        # the real Windows taskbar comes back whenever any window is maximized
        maxed = IS_WIN and any(self.win.is_maximized(h) and not self.win.is_minimized(h) for h in alive)
        if IS_WIN:
            self.set_taskbar(bool(maxed) and self.cfg["behavior"].get("taskbar_when_maximized", True))
        if IS_WIN and self.cfg["behavior"]["pause_when_covered"]:
            other = bool(fg and fg not in ours)
            g = self._phys(self.screen.geometry())
            inset = (g[0] + 8, g[1] + 8, g[2] - 16, g[3] - 16)
            covered = other and not self.win.is_minimized(fg) and \
                (self.win.is_maximized(fg) or self.win.covers(fg, inset))
            self.desktop.set_paused(covered)
            if not self.overlay.isVisible():
                self.hive.set_running(not covered)

    def edge_tick(self):
        if not self.cfg["hive"].get("hot_edge", True) or self.overlay.isVisible() or self.win.taskbar_out:
            self._edge_dwell = 0.0
            return
        cur = QCursor.pos()
        g = self.screen.geometry()
        at = cur.y() >= g.bottom() - 1 and g.left() + g.width() * 0.2 < cur.x() < g.right() - g.width() * 0.2
        if not at:
            self._edge_dwell, self._edge_armed = 0.0, True
            return
        self._edge_dwell += 0.1
        if self._edge_dwell >= 0.35 and self._edge_armed:
            fg = self.win.foreground()
            if IS_WIN and fg and fg not in self._ours() and self.win.covers(fg, self._phys(g)):
                return   # a fullscreen game/video owns the screen — don't interrupt it
            self._edge_armed = False
            self.summon_hive()

    # -- the hive over apps -----------------------------------------------------------------
    def summon_hive(self):
        if self.overlay.isVisible():
            return
        self.overlay.setGeometry(self.screen.geometry())
        self.overlay.open()
        self.hive.setParent(self.overlay)
        self.center_hive()
        self.hive.show()
        self.hive.set_running(True)
        self.hive.play_spawn()

    def dismiss_hive(self):
        if not self.overlay.isVisible():
            return
        self.hive.setParent(self.desktop)
        self.center_hive()
        self.hive.show()
        self.hive.lower()
        self.overlay.hide()

    def toggle_hive(self):
        self.dismiss_hive() if self.overlay.isVisible() else self.summon_hive()

    def hive_background_click(self):
        if self.overlay.isVisible():
            self.dismiss_hive()

    # -- windows & launching ----------------------------------------------------------------
    def focus_window(self, hwnd: int, dismiss: bool = False):
        if dismiss:
            self.dismiss_hive()
        self.win.activate(hwnd)
        self.last_active = hwnd
        QTimer.singleShot(150, self.poll)

    def toggle_window(self, hwnd: int):
        if hwnd == self.last_active and not self.win.is_minimized(hwnd):
            self.win.minimize(hwnd)
            self.last_active = None
            QTimer.singleShot(150, self.poll)
        else:
            self.focus_window(hwnd)

    def hive_click(self, c: Cell, shift: bool = False):
        overlay = self.overlay.isVisible()
        if c.kind == "core":   # wait a moment: a double-click opens Background apps instead
            self._core_menu_at = QCursor.pos()
            self._core_timer.start(QApplication.doubleClickInterval())
            return
        if c.kind == "exit":
            self.quit()
            return
        hs = c.hwnds
        if overlay:
            self.dismiss_hive()
        if shift or not hs:
            self.launch_item(c.item)
        elif overlay:   # summoned on purpose: always bring the app forward
            nxt = hs[(hs.index(self.last_active) + 1) % len(hs)] if (self.last_active in hs and len(hs) > 1) else \
                (self.last_active if self.last_active in hs else hs[0])
            self.focus_window(nxt)
        elif len(hs) == 1:
            self.toggle_window(hs[0])
        elif self.last_active in hs:
            self.focus_window(hs[(hs.index(self.last_active) + 1) % len(hs)])
        else:
            self.focus_window(hs[0])

    def launch_item(self, item: dict, dismiss: bool = False):
        if dismiss:
            self.dismiss_hive()
        target = expand(item.get("target", ""))
        fb = item.get("fallback") or {}
        looks_like_path = bool(re.match(r"^[a-zA-Z]:[\\/]|^\\\\", target))
        cwd = item.get("cwd") or ""
        if looks_like_path and not Path(target).exists() and fb.get("target"):
            self.launch(fb["target"], fb.get("args", ""), fb.get("cwd", cwd))
        else:
            self.launch(item.get("target", ""), item.get("args", ""), cwd)

    def launch(self, target: str, args: str = "", cwd: str = ""):
        target = expand(target).strip()
        if not target:
            return
        if target.startswith("storm:"):
            self.command(target[6:])
            return
        try:
            if IS_WIN:
                cwd = expand(cwd)
                if cwd and Path(cwd).is_dir():      # many project apps expect to start in their own folder
                    os.startfile(target, "open", args or "", cwd)
                elif args:
                    os.startfile(target, "open", args)
                else:
                    os.startfile(target)
            elif "://" in target or ":" in target.split("/")[0]:
                QDesktopServices.openUrl(QUrl(target))
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(target))
        except OSError as e:
            QMessageBox.warning(None, "Storm", f"Couldn't open:\n{target}\n\n{e}")

    def command(self, name: str):
        if name == "exit":
            self.quit()
        elif name == "config":
            self.save()
            self.launch(str(CONFIG_PATH))
        elif name == "reload":
            self.reload()
        elif name == "hive":
            self.toggle_hive()
        elif name == "controller":
            self.set_controller_visible(True)
        elif name == "start":
            self.win.press_keys(0x5B)
        elif name == "run":
            self.launch("shell:::{2559a1f3-21d7-11d4-bdaf-00c04f60b9f0}")
        elif name == "terminal":
            self.launch("wt.exe" if shutil.which("wt.exe") else ("cmd.exe" if IS_WIN else "x-terminal-emulator"))
        else:
            QMessageBox.information(None, "Storm", f"Unknown Storm command: storm:{name}")

    # -- hive editing -----------------------------------------------------------------------
    def pin_to_hive(self, item: dict):
        item.pop("pos", None)
        self.hive.place_new(item)
        self.hive._commit()

    def unpin(self, item: dict):
        self.hive.remove_item(item)

    def rename_pin(self, item: dict):
        name, ok = QInputDialog.getText(None, "Rename", "Name:", text=item.get("name", ""))
        if ok and name.strip():
            item["name"] = name.strip()
            self.hive.rebuild()
            self.save()

    def change_pin_icon(self, item: dict):
        f, _ = QFileDialog.getOpenFileName(None, "Choose icon", str(APP_DIR),
                                           "Icons (*.png *.ico *.svg *.jpg *.exe)")
        if f:
            item["icon"] = f
            self.hive._pix.clear()
            self.hive.rebuild()
            self.save()

    def reimport_pins(self):
        pins = import_taskbar_pins()
        if not pins:
            QMessageBox.information(None, "Storm", "No pinned taskbar shortcuts were found.")
            return
        have = {(p.get("name") or "").lower() for p in self.hive.flat_apps()}
        for p in pins:
            if p["name"].lower() not in have:
                self.hive.place_new(p)
        self.hive._commit()

    # -- background apps (double-click the core) ---------------------------------------------
    def show_tray_popup(self):
        if self.tray is None:
            self.tray = TrayPopup(self)
        o = self.hive.mapToGlobal(self.hive.origin().toPoint())
        self.tray.open_at(QPoint(o.x(), o.y() + int(self.hive.R()) + 10))

    def tray_entries(self) -> list[dict]:
        tc = self.cfg["tray"]
        names = {n.lower() for n in tc.get("apps", [])}
        apps = [it for it in self.hive.flat_apps() if (it.get("name") or "").lower() in names]
        own = {os.getpid()}
        try:
            return build_tray_entries(self.win.processes(), self.win.all_windows(), read_tray_registry(),
                                      apps, tc.get("hidden", []), own)
        except Exception as e:
            log(f"background apps: {e}")
            return []

    def tray_open(self, e: dict):
        relaunch = {n.lower() for n in self.cfg["tray"].get("relaunch", [])}
        if e["kind"] == "app" and e["name"].lower() in relaunch:
            self.launch_item(e["item"])           # e.g. Dusk: launching it again brings its panel back
            return
        w = main_window(e)
        if w is not None:
            self.win.show_window(w["hwnd"])
            self.last_active = w["hwnd"]
        elif e["kind"] == "app":
            self.launch_item(e["item"])
        elif e.get("exe"):
            self.launch(e["exe"])                 # most tray apps open their window when started again
        QTimer.singleShot(300, self.poll)

    def tray_quit(self, e: dict, force: bool = False):
        """Ask nicely (close its windows); if it's still running 3 s later and hasn't put up a
        dialog (like "save changes?"), end the process."""
        pids = list(e["pids"])
        if force:
            for pid in pids:
                self.win.terminate(pid)
            self._after_quit()
            return
        e["quitting"] = True
        for w in e["windows"]:
            if not w["tool"] or e["kind"] == "app":
                self.win.close(w["hwnd"])
        before = {w["hwnd"] for w in e["windows"] if w["visible"]}

        def finish():
            alive = [pid for pid in pids if self.win.pid_alive(pid)]
            if alive:
                dialog = [w for w in self.win.all_windows()
                          if w["pid"] in alive and w["visible"] and not w["tool"] and w["hwnd"] not in before]
                if dialog:
                    log(f"{e['name']} is asking something before it quits; left it running")
                    self.win.show_window(dialog[0]["hwnd"])
                else:
                    for pid in alive:
                        self.win.terminate(pid)
            self._after_quit()
        QTimer.singleShot(3000, finish)

    def _after_quit(self):
        QTimer.singleShot(400, self.poll)
        if self.tray is not None and self.tray.isVisible():
            QTimer.singleShot(500, self.tray.refresh)

    def tray_hide(self, e: dict):
        tc = self.cfg["tray"]
        if e["kind"] == "app":
            tc["apps"] = [n for n in tc.get("apps", []) if n.lower() != e["name"].lower()]
        else:
            tc.setdefault("hidden", []).append(winbase(e["exe"]))
        self.save()
        if self.tray is not None:
            self.tray.refresh()

    def toggle_tray_app(self, item: dict):
        tc = self.cfg["tray"]
        name = item.get("name", "")
        names = tc.setdefault("apps", [])
        if name.lower() in (n.lower() for n in names):
            tc["apps"] = [n for n in names if n.lower() != name.lower()]
        else:
            names.append(name)
        self.save()

    # -- Start Menu import ------------------------------------------------------------------
    def import_start_menu(self):
        self.hive.flash("Importing…", "reading the Start Menu", 60)
        self.importer.run()

    def on_imported(self, found: list):
        hv = self.cfg["hive"]
        hv["start_menu_imported"] = True
        flat = self.hive.flat_apps()
        have = {(it.get("name") or "").lower() for it in flat}
        have |= {str(it.get("target", "")).lower() for it in flat}
        by_cat: dict[str, list] = {}
        for cat, it in found:
            if it["name"].lower() in have or str(it.get("target", "")).lower() in have:
                continue
            have.add(it["name"].lower())
            by_cat.setdefault(cat, []).append(it)
        order = [c for c, _ in CATEGORIES] + ["Apps"]
        added = groups = 0
        for cat in sorted(by_cat, key=lambda c: order.index(c) if c in order else 99):
            new = sorted(by_cat[cat], key=lambda i: i["name"].lower())
            g = next((x for x in self.hive.items() if is_group(x) and x.get("name") == cat), None)
            if g is None:
                g = self.hive.place_new({"type": "group", "name": cat, "items": []})
                groups += 1
            g.setdefault("items", []).extend(new)
            added += len(new)
        self.hive._commit()
        self.hive.play_spawn()
        if added:
            self.hive.flash(f"Added {added} programs", f"in {len(by_cat)} groups", 8)
        else:
            self.hive.flash("Start Menu", "nothing new to add", 5)
        log(f"Start Menu import: {added} programs, {groups} new groups")

    def _hive_opt(self, key: str):
        self.cfg["hive"][key] = not self.cfg["hive"].get(key, True)
        self.save()
        self.poll()

    def _hive_size(self, s: int):
        self.cfg["hive"]["cell"] = s
        self.hive._pix.clear()
        self.hive.rebuild()
        self.hive.play_spawn()
        self.save()

    # -- saved layouts ----------------------------------------------------------------------
    def build_layout_menu(self, parent) -> QMenu:
        m = QMenu("Layouts", parent)
        m.aboutToShow.connect(lambda: self._fill_layout_menu(m))
        self._fill_layout_menu(m)
        return m

    def _fill_layout_menu(self, m: QMenu):
        m.clear()
        m.addAction("Save current layout…", self.save_layout_dialog)
        names = layout_names()
        if names:
            m.addSeparator()
            for name in names:
                sub = m.addMenu(name)
                sub.addAction("Load this layout", lambda n=name: self.load_layout(n))
                sub.addAction("Save current layout over it", lambda n=name: self.save_layout_as(n))
        if _layout_path(UNDO_LAYOUT).exists():
            m.addSeparator()
            m.addAction("Undo last load", lambda: self.load_layout(UNDO_LAYOUT, keep_undo=False))
        m.addSeparator()
        m.addAction("Open layouts folder", self._open_layouts_folder)

    def save_layout_dialog(self):
        name, ok = QInputDialog.getText(None, "Save layout", "Name for this layout:",
                                        text=time.strftime("Layout %Y-%m-%d"))
        if ok and name.strip():
            self.save_layout_as(name.strip())

    def save_layout_as(self, name: str):
        try:
            path = save_layout(name, self.cfg["hive"])
        except OSError as e:
            log(f"couldn't save layout {name!r}: {e}")
            QMessageBox.warning(None, "Storm", f"Couldn't save the layout:\n{e}")
            return
        log(f"saved layout {path.stem!r}")
        self.hive.flash("Layout saved", path.stem, 5)

    def load_layout(self, name: str, keep_undo: bool = True):
        hive = read_layout(name)
        if hive is None:
            QMessageBox.warning(None, "Storm", f"Couldn't read the layout “{name}”.")
            return
        if keep_undo:
            try:
                save_layout(UNDO_LAYOUT, self.cfg["hive"])
            except OSError as e:
                log(f"couldn't keep the current layout before loading: {e}")
        for k in LAYOUT_KEYS:
            if k in hive:
                self.cfg["hive"][k] = json.loads(json.dumps(hive[k]))
        self.cfg["hive"]["start_menu_imported"] = True
        self.hive._pix.clear()
        self.hive.rebuild()
        self.hive.play_spawn()
        self.save()
        log(f"loaded layout {name!r}")
        self.hive.flash("Layout loaded", name, 5)

    def _open_layouts_folder(self):
        try:
            LAYOUTS_DIR.mkdir(exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(LAYOUTS_DIR)))

    # -- weather ----------------------------------------------------------------------------
    def set_live(self, on: bool):
        self.cfg["weather"]["live"] = bool(on)
        if on:
            last = self.cfg["weather"].get("last")
            if last:
                self.apply_weather(last)
            self.weather.fetch()
        self.desktop.controller.sync()
        self.hive.update()
        self.save()

    def manual_change(self):
        """Any hand-tuning (preset, slider, sky) takes the scene off live weather."""
        if self.cfg["weather"]["live"]:
            self.cfg["weather"]["live"] = False
            self.desktop.controller.live_btn.setChecked(False)
            self.desktop.controller.chip.update()

    def apply_weather(self, info: dict):
        self.cfg["storm"].update(weather_to_storm(info.get("raw") or {}))
        self.desktop.update_time_mode()
        self.desktop.controller.sync()
        self.desktop.storm_changed()

    def on_weather(self, info: dict):
        self.cfg["weather"]["last"] = info
        self.desktop.update_time_mode()
        if self.cfg["weather"]["live"]:
            self.apply_weather(info)
        self.desktop.controller.show_weather(info)
        self.hive.update()
        self.save_soon()

    def on_weather_failed(self, msg: str):
        self.desktop.controller.show_weather(self.cfg["weather"].get("last"),
                                             status="Weather offline — retrying in 10 min")

    # -- menus ------------------------------------------------------------------------------
    def build_menu(self, parent) -> QMenu:
        m = QMenu(parent)
        m.addAction("Background apps…  (double-click the core)", self.show_tray_popup)
        m.addSeparator()
        a = m.addAction("⛅  Live weather (Mukilteo)", lambda: self.set_live(not self.cfg["weather"]["live"]))
        a.setCheckable(True)
        a.setChecked(self.cfg["weather"]["live"])
        c = self.desktop.controller
        shown = c.isVisible() or c.chip.isVisible()
        a = m.addAction("Storm controller", lambda: self.set_controller_visible(not shown))
        a.setCheckable(True)
        a.setChecked(shown)
        wp = m.addMenu("Wallpaper")
        wp.addAction("Live weather scene (no wallpaper)", lambda: self.desktop.set_bg(""))
        wp.addAction("Choose image / GIF / video…", self.desktop.choose_bg)
        wp.addAction("Choose folder (slideshow)…", self.desktop.choose_bg_folder)
        fit = wp.addMenu("Fit")
        grp = QActionGroup(fit)
        for mode in ("fill", "fit", "stretch", "center"):
            a = fit.addAction(mode.capitalize(), lambda mode=mode: self.desktop.set_fit(mode))
            a.setCheckable(True)
            a.setChecked(self.cfg["background"]["mode"] == mode)
            grp.addAction(a)
        hv = m.addMenu("Hive")
        a = hv.addAction("Show open apps that aren't pinned", lambda: self._hive_opt("show_running"))
        a.setCheckable(True)
        a.setChecked(self.cfg["hive"].get("show_running", True))
        a = hv.addAction("Summon by pushing the mouse into the bottom edge", lambda: self._hive_opt("hot_edge"))
        a.setCheckable(True)
        a.setChecked(self.cfg["hive"].get("hot_edge", True))
        sz = hv.addMenu("Cell size")
        for s in (40, 46, 50, 56, 62):
            a = sz.addAction(f"{s}px", lambda s=s: self._hive_size(s))
            a.setCheckable(True)
            a.setChecked(int(self.cfg["hive"]["cell"]) == s)
        hv.addAction("Import Start Menu programs (adds new ones)", self.import_start_menu)
        hv.addAction("Re-import Windows taskbar pins", self.reimport_pins)
        hv.addMenu(self.build_layout_menu(hv))
        hv.addAction("New empty group", lambda: (self.hive.place_new({"type": "group", "name": "Group", "items": []}),
                                                 self.hive.rebuild(), self.save()))
        m.addMenu(self.build_scale_menu(m))
        a = m.addAction("Show Windows taskbar when a window is maximized", self._toggle_taskbar_rule)
        a.setCheckable(True)
        a.setChecked(self.cfg["behavior"].get("taskbar_when_maximized", True))
        m.addSeparator()
        m.addAction("Windows Start menu", lambda: self.command("start"))
        m.addAction("Run…", lambda: self.command("run"))
        m.addAction("File Explorer", lambda: self.launch("explorer.exe"))
        m.addAction("Settings", lambda: self.launch("ms-settings:"))
        m.addAction("Task Manager", lambda: self.launch("taskmgr.exe"))
        m.addSeparator()
        if IS_WIN:
            a = m.addAction("Start Storm with Windows", self.toggle_autostart)
            a.setCheckable(True)
            a.setChecked(self.autostart_enabled())
        m.addAction("Edit storm.json", lambda: self.command("config"))
        m.addAction("Reload Storm", self.reload)
        m.addSeparator()
        m.addAction("Exit Storm", self.quit)
        return m

    def build_scale_menu(self, parent) -> QMenu:
        m = QMenu("Display size", parent)
        mode = self.cfg["behavior"].get("ui_scale", "auto")
        now = UI_SCALE
        info = m.addAction(f"Now {round(now * 100)}%  ·  Storm restarts to apply")
        info.setEnabled(False)
        m.addSeparator()
        a = m.addAction("Auto (fit to this screen)", lambda: self.set_ui_scale("auto"))
        a.setCheckable(True)
        a.setChecked(not isinstance(mode, (int, float)))
        m.addAction("Smaller  (−5%)", lambda: self.set_ui_scale(round(now - 0.05, 2)))
        m.addAction("Larger  (+5%)", lambda: self.set_ui_scale(round(now + 0.05, 2)))
        m.addSeparator()
        grp = QActionGroup(m)
        for v in (0.75, 0.8, 0.85, 0.9, 0.95, 1.0, 1.1, 1.25):
            a = m.addAction(f"{round(v * 100)}%", lambda v=v: self.set_ui_scale(v))
            a.setCheckable(True)
            a.setChecked(isinstance(mode, (int, float)) and abs(float(mode) - v) < 0.001)
            grp.addAction(a)
        return m

    def set_ui_scale(self, value):
        if value != "auto":
            value = max(0.5, min(2.0, float(value)))
        if value == self.cfg["behavior"].get("ui_scale", "auto") and value == "auto":
            return
        self.cfg["behavior"]["ui_scale"] = value
        self.save()
        log(f"ui scale set to {value}; restarting Storm")
        self.restart_storm()

    def restart_storm(self):
        if FROZEN:
            cmd = [sys.executable]
        else:
            exe = Path(sys.executable)
            pyw = exe.with_name("pythonw.exe")
            cmd = [str(pyw if pyw.exists() else exe), str(Path(__file__).resolve())]
        cmd += ["--wait-pid", str(os.getpid())]
        env = dict(os.environ)
        if env.pop("STORM_OWNS_SCALE", None):
            env.pop("QT_SCALE_FACTOR", None)
        try:
            subprocess.Popen(cmd, env=env, cwd=str(APP_DIR), close_fds=True,
                             creationflags=(0x00000008 | 0x00000200) if IS_WIN else 0)
        except Exception as e:
            log(f"restart failed: {e}")
            return
        self.quit()

    def _restore_controller(self):
        c = self.desktop.controller
        cc = self.cfg["controller"]
        if not cc.get("visible", True):
            c.hide()
            c.chip.hide()
        elif cc.get("minimized"):
            c.set_minimized(True, save=False)
        else:
            c.place()
            c.show()
            c.raise_()

    def set_controller_visible(self, visible: bool):
        self.cfg["controller"]["visible"] = visible
        c = self.desktop.controller
        if visible:
            self.cfg["controller"]["minimized"] = False
            c.set_minimized(False, save=False)
        else:
            c.hide()
            c.chip.hide()
        self.save()

    # -- autostart --------------------------------------------------------------------------
    def _autostart_cmd(self) -> str:
        if FROZEN:
            return f'"{sys.executable}"'
        pyw = Path(sys.executable).with_name("pythonw.exe")
        return f'"{pyw if pyw.exists() else sys.executable}" "{Path(__file__).resolve()}"'

    def _autostart_value(self) -> str | None:
        if not IS_WIN:
            return None
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY) as k:
                return str(winreg.QueryValueEx(k, "Storm")[0])
        except OSError:
            return None

    def autostart_enabled(self) -> bool:
        return self._autostart_value() is not None

    def _sync_autostart(self):
        """Make Windows' sign-in list match behavior.start_with_windows (on by default), pointing at this copy of
        Storm, so moving the Storm folder or replacing the exe keeps start-with-Windows working."""
        if not IS_WIN:
            return
        want = bool(self.cfg["behavior"].get("start_with_windows", True))
        cur = self._autostart_value()
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                if want and cur != self._autostart_cmd():
                    winreg.SetValueEx(k, "Storm", 0, winreg.REG_SZ, self._autostart_cmd())
                    log(f"start with Windows: on ({self._autostart_cmd()})")
                elif not want and cur is not None:
                    winreg.DeleteValue(k, "Storm")
                    log("start with Windows: off")
        except OSError as e:
            log(f"start with Windows: couldn't update ({e})")

    def set_autostart(self, on: bool):
        self.cfg["behavior"]["start_with_windows"] = bool(on)
        self._sync_autostart()
        self.save()

    def toggle_autostart(self):
        self.set_autostart(not self.autostart_enabled())

    # -- Truly (Ian's assistant) ------------------------------------------------------------
    def truly_exe(self) -> Path:
        p = (self.cfg["truly"].get("path") or "").strip()
        return Path(expand(p)) if p else APP_DIR.parent / "Truly" / "Truly.exe"

    def _truly_pids(self) -> set[int]:
        exe = str(self.truly_exe()).lower()
        return {pid for pid, path in self.win.processes().items()
                if path.lower() == exe or winbase(path) == "truly.exe"}

    def open_truly(self):
        """Storm's start: open Truly, minimized and without taking focus, unless she's already running."""
        if not IS_WIN:
            return
        exe = self.truly_exe()
        if not exe.is_file():
            log(f"Truly: not opened, {exe} wasn't found (set truly.path in storm.json)")
            return
        if self._truly_pids():
            log("Truly: already running")
            return
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 7 if self.cfg["truly"].get("minimized", True) else 1   # SW_SHOWMINNOACTIVE
            subprocess.Popen([str(exe)], cwd=str(exe.parent), startupinfo=si, close_fds=True,
                             creationflags=0x08000000)    # CREATE_NO_WINDOW: no console box flashes up
        except OSError as e:
            log(f"Truly: couldn't open {exe}: {e}")
            return
        log(f"Truly: opened {exe}")
        if self.cfg["truly"].get("minimized", True):
            # Truly opens her window from a helper process a few seconds later; minimize it when it shows up.
            self._truly_seen: dict[int, int] = {}
            self._truly_left = 120          # x 0.5 s: give her a minute to start
            self._truly_watch = QTimer(timeout=self._minimize_truly)
            self._truly_watch.start(500)

    def _minimize_truly(self):
        self._truly_left -= 1
        pids = self._truly_pids()
        for w in self.win.all_windows():
            if w["pid"] in pids and w["visible"] and not w["tool"] and not w["owned"] and w["w"] > 200:
                n = self._truly_seen.get(w["hwnd"], 0)
                if not w["iconic"] and n < 2:          # twice at most: if Ian opens her himself, leave it
                    self.win.minimize_quietly(w["hwnd"])
                    self._truly_seen[w["hwnd"]] = n + 1
                    log(f"Truly: minimized her window ({w['title']})")
                    self._truly_left = min(self._truly_left, 8)   # then watch 4 s more for a re-show
                elif w["hwnd"] not in self._truly_seen:
                    self._truly_seen[w["hwnd"]] = 2
        if self._truly_left <= 0:
            self._truly_watch.stop()
            QTimer.singleShot(400, self.poll)

    def _setup_truly_link(self):
        if not self.cfg["truly"].get("connect", True):
            return
        try:
            folder = str(self.truly_exe().parent) if self.cfg["truly"].get("path") else ""
            link = tl.Link(
                "storm", "Storm",
                "Ian's Windows desktop: the Hive app launcher, open apps, and the live weather scene. "
                "Truly can open, switch to and close apps, manage Hive pins, and change the weather scene.",
                47650, self.truly_actions(), app_dir=APP_DIR, maker="Storm Desktop",
                uses_internet=True,        # live weather comes from Open-Meteo
                start=None,                # Storm is Ian's desktop: Truly uses it only while it's running
                truly_dir=folder, on_quit=self._truly_quit, log=log)
            if link.install() and link.serve():
                self.truly_link = link
                self._truly_pump = QTimer(timeout=link.pump)
                self._truly_pump.start(40)
        except Exception as e:
            log(f"Truly connection failed: {e!r}")

    def _truly_quit(self, reason: str):
        return False, "Storm is Ian's desktop, so it stays open. If Ian asks to close it, use exit_storm."

    # The commands Truly may use. Effects: look = reads only; make = adds something new; change = alters
    # something that exists (including what's on screen); remove = closes, removes or unpins something.
    def truly_actions(self) -> list:
        A, Arg = tl.Action, tl.Arg
        app = {"name": Arg("text", True, "the app's name as it shows in the Hive, e.g. \"Media Maker\"")}
        presets = ", ".join(STORM_PRESETS)
        return [
            A("status", "Says how Storm is doing: open apps, live weather, the scene, and start-with-Windows.",
              "look", self._t_status, timeout_s=5),
            A("list_apps", "Lists the apps pinned in the Hive, by group, and which are open right now.",
              "look", self._t_list_apps, timeout_s=5),
            A("list_open_windows", "Lists every open app window Storm can see, with its program.",
              "look", self._t_list_windows, timeout_s=5),
            A("get_weather", "Gives the latest real weather Storm has for Mukilteo, and what the scene shows.",
              "look", self._t_weather, timeout_s=5),
            A("open_app", "Opens an app from the Hive (a new window if it's already open and new_window is yes).",
              "make", self._t_open, {**app, "new_window": Arg("yes_no", False, "open another window even if "
                                                               "it's already open", False)}),
            A("switch_to_app", "Brings an open app's window to the front.", "change", self._t_switch, dict(app)),
            A("minimize_app", "Minimizes an open app's windows.", "change", self._t_minimize, dict(app)),
            A("close_app", "Asks an app's windows to close, like middle-clicking its hexagon. The app may ask "
              "to save first; unsaved work could be lost if it doesn't.", "remove", self._t_close, dict(app)),
            A("show_hive", "Brings the Hive up over Ian's windows.", "change", self._t_show_hive, timeout_s=5),
            A("hide_hive", "Puts the Hive back behind Ian's windows.", "change", self._t_hide_hive, timeout_s=5),
            A("set_weather", "Changes the desktop weather scene to a preset. This turns live weather off.",
              "change", self._t_set_weather, {"preset": Arg("text", True, f"one of: {presets}")}),
            A("live_weather", "Turns live weather on or off (on: the scene follows the real weather, checked "
              "hourly online).", "change", self._t_live, {"on": Arg("yes_no", True, "yes for live weather")}),
            A("show_controller", "Shows or hides the Storm Controller weather panel.", "change",
              self._t_controller, {"show": Arg("yes_no", True, "yes to show it, no to hide it")}),
            A("pin_app", "Adds a new app hexagon to the Hive.", "make", self._t_pin,
              {"name": Arg("text", True, "the name to show under the hexagon"),
               "target": Arg("text", True, "the program's full path, e.g. C:/Program Files/App/App.exe "
                                           "(or a file, folder or web address)"),
               "args": Arg("text", False, "command-line arguments, if the app needs any")}),
            A("rename_app", "Renames an app's hexagon in the Hive.", "change", self._t_rename,
              {**app, "new_name": Arg("text", True, "the new name")}),
            A("unpin_app", "Removes an app's hexagon from the Hive (the app itself stays installed).",
              "remove", self._t_unpin, dict(app)),
            A("start_with_windows", "Turns starting Storm when Ian signs in to Windows on or off.", "change",
              self._t_autostart, {"on": Arg("yes_no", True, "yes to start Storm with Windows")}, timeout_s=5),
            A("reload_storm", "Reloads Storm's settings and redraws the Hive.", "change", self._t_reload),
            A("exit_storm", "Closes Storm and gives Ian the normal Windows taskbar and desktop back. Truly "
              "can't start Storm again; Ian opens it himself.", "change", self._t_exit, timeout_s=5),
        ]

    # helpers
    def _t_find(self, name: str) -> dict:
        apps = self.hive.flat_apps()
        n = name.strip().lower()
        for test in (lambda a: a == n, lambda a: a.startswith(n), lambda a: n in a):
            hits = [it for it in apps if test((it.get("name") or "").lower())]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                exact = [it for it in hits if (it.get("name") or "").lower() == n]
                if exact:
                    return exact[0]
                raise tl.Failed(f"more than one app matches '{name}': " +
                                ", ".join(it.get("name", "?") for it in hits[:8]))
        raise tl.Failed(f"there's no app called '{name}' in the Hive (list_apps shows them all)")

    def _t_windows_of(self, it: dict) -> list[tuple[int, str]]:
        self.poll()
        hs, ts = self.hive.state.get(id(it), ([], []))
        return list(zip(hs, ts))

    def _t_group_of(self, it: dict) -> str:
        g = self.hive.container_of(it)
        return g.get("name", "Group") if isinstance(g, dict) else ""

    # look
    def _t_status(self, a):
        self.poll()
        apps = self.hive.flat_apps()
        open_apps = [it.get("name", "?") for it in apps if self.hive.state.get(id(it), ([], []))[0]]
        st = self.cfg["storm"]
        live = self.cfg["weather"]["live"]
        c = self.desktop.controller
        lines = [
            f"Storm is running. {len(apps)} apps are pinned in the Hive; open now: "
            f"{', '.join(open_apps) if open_apps else 'none of them'}.",
            f"Live weather is {'on' if live else 'off'}; the scene shows {self._t_scene(st)}.",
            f"The Hive is {'up over the windows' if self.overlay.isVisible() else 'on the desktop'}; "
            f"the Storm Controller is {'showing' if (c.isVisible() or c.chip.isVisible()) else 'hidden'}.",
            f"Start with Windows is {'on' if self.autostart_enabled() else 'off'}.",
        ]
        return f"Storm is running; {len(open_apps)} Hive apps open", "\n".join(lines)

    @staticmethod
    def _t_scene(st: dict) -> str:
        amt = float(st.get("rain", 0))
        what = "no precipitation" if amt < 0.05 else \
            f"{'light' if amt < 0.35 else 'heavy' if amt > 0.7 else 'steady'} {st.get('precip', 'rain')}"
        bits = [what, f"{round(float(st.get('clouds', 0)) * 100)}% clouds"]
        if float(st.get("lightning", 0)) > 0.05:
            bits.append("lightning")
        if float(st.get("fog", 0)) > 0.5:
            bits.append("fog")
        return f"a {st.get('sky', 'auto')} sky with " + ", ".join(bits)

    def _t_list_apps(self, a):
        self.poll()
        lines = []
        for it in self.hive.items():
            if is_group(it):
                lines.append(f"Group \"{it.get('name', 'Group')}\":")
                for sub in it.get("items", []):
                    lines.append("  " + self._t_app_line(sub))
            else:
                lines.append(self._t_app_line(it))
        n = len(self.hive.flat_apps())
        return f"{n} apps in the Hive", "\n".join(lines) or "The Hive is empty."

    def _t_app_line(self, it: dict) -> str:
        hs, ts = self.hive.state.get(id(it), ([], []))
        state = f"open ({len(hs)} window{'s' if len(hs) != 1 else ''}: {'; '.join(t[:60] for t in ts[:3])})" \
            if hs else "closed"
        return f"{it.get('name', '?')} - {state} - {it.get('target', '')}"

    def _t_list_windows(self, a):
        wins = self.win.list_windows(self._ours())
        lines = []
        for h, title in wins:
            exe = winbase(self._exe_cache.get(h) or self.win.exe_path(h) or "")
            flags = " (minimized)" if self.win.is_minimized(h) else ""
            lines.append(f"{title[:80]} - {exe or '?'}{flags}")
        return f"{len(wins)} windows open", "\n".join(lines) or "No app windows are open."

    def _t_weather(self, a):
        w = self.cfg["weather"]
        last = w.get("last")
        scene = f"The desktop scene shows {self._t_scene(self.cfg['storm'])} (live weather {'on' if w['live'] else 'off'})."
        if not last:
            return "No weather reading yet", "Storm hasn't got a weather reading yet. " + scene
        when = QDateTime.fromString(last.get("fetched", ""), Qt.ISODate)
        u = last.get("unit", "°F")
        txt = (f"{w.get('place', 'Mukilteo, WA')}: {round(last['temp'])}{u}, {last['desc']}, wind "
               f"{round(last.get('wind_mph', 0))} mph from the {last.get('wind_compass', '?')}. "
               f"Checked {when.toString('h:mm AP, ddd MMM d') if when.isValid() else 'at an unknown time'}. ")
        return f"{round(last['temp'])}{u}, {last['desc']}", txt + scene

    # make / change / remove
    def _t_open(self, a):
        it = self._t_find(a["name"])
        wins = self._t_windows_of(it)
        if wins and not a.get("new_window"):
            self.focus_window(wins[0][0])
            return f"{it['name']} was already open", f"{it['name']} was already open; brought it to the front."
        self.launch_item(it)
        return f"Opened {it['name']}", f"Opened {it['name']} ({it.get('target', '')})."

    def _t_switch(self, a):
        it = self._t_find(a["name"])
        wins = self._t_windows_of(it)
        if not wins:
            raise tl.Failed(f"{it['name']} isn't open (open_app opens it)")
        self.dismiss_hive()
        self.focus_window(wins[0][0])
        return f"Switched to {it['name']}", f"Brought {it['name']} to the front ({wins[0][1]})."

    def _t_minimize(self, a):
        it = self._t_find(a["name"])
        wins = self._t_windows_of(it)
        if not wins:
            raise tl.Failed(f"{it['name']} isn't open")
        for h, _ in wins:
            self.win.minimize(h)
        QTimer.singleShot(150, self.poll)
        return f"Minimized {it['name']}", f"Minimized {len(wins)} {it['name']} window(s). switch_to_app brings it back."

    def _t_close(self, a):
        it = self._t_find(a["name"])
        wins = self._t_windows_of(it)
        if not wins:
            return f"{it['name']} wasn't open", f"{it['name']} wasn't open, so nothing was closed."
        for h, _ in wins:
            self.win.close(h)
        QTimer.singleShot(400, self.poll)
        return (f"Asked {it['name']} to close",
                f"Asked {len(wins)} {it['name']} window(s) to close: {'; '.join(t for _, t in wins)[:300]}. "
                "If the app asks about saving, Ian answers it. open_app opens it again.")

    def _t_show_hive(self, a):
        self.summon_hive()
        return "Brought up the Hive", "The Hive is up over Ian's windows. hide_hive puts it back."

    def _t_hide_hive(self, a):
        self.dismiss_hive()
        return "Put the Hive away", "The Hive is back on the desktop behind the windows."

    def _t_set_weather(self, a):
        want = a["preset"].strip().lower()
        name = next((n for n in STORM_PRESETS if n.lower() == want), None) or \
            next((n for n in STORM_PRESETS if want in n.lower()), None)
        if not name:
            raise tl.Failed(f"there's no '{a['preset']}' preset; the presets are {', '.join(STORM_PRESETS)}")
        was_live = self.cfg["weather"]["live"]
        self.desktop.controller.apply_preset(name)
        self.save_soon()
        tail = " Live weather is now off (live_weather turns it back on)." if was_live else ""
        return f"Weather scene: {name}", f"The desktop now shows {name}.{tail}"

    def _t_live(self, a):
        self.set_live(bool(a["on"]))
        return (f"Live weather {'on' if a['on'] else 'off'}",
                "The scene now follows the real weather in Mukilteo, checked hourly." if a["on"] else
                "Live weather is off; the scene stays as it is now.")

    def _t_controller(self, a):
        self.set_controller_visible(bool(a["show"]))
        return f"Storm Controller {'shown' if a['show'] else 'hidden'}", \
            f"The Storm Controller is now {'showing' if a['show'] else 'hidden'}."

    def _t_pin(self, a):
        name, target = a["name"].strip(), a["target"].strip().strip('"')
        if any((it.get("name") or "").lower() == name.lower() for it in self.hive.flat_apps()):
            raise tl.Failed(f"there's already an app called '{name}' in the Hive")
        looks_like_path = bool(re.match(r"^[a-zA-Z]:[\\/]|^\\\\", target))
        if looks_like_path and not Path(expand(target)).exists():
            raise tl.Failed(f"{target} doesn't exist on this PC")
        item = {"name": name, "target": target.replace("/", "\\") if looks_like_path else target, "icon": ""}
        if a.get("args"):
            item["args"] = a["args"]
        if looks_like_path and target.lower().endswith(".exe"):
            item["match"] = [winbase(target.replace("/", "\\"))]
            item["cwd"] = str(Path(target).parent)
        self.pin_to_hive(item)
        return f"Pinned {name}", f"Added {name} to the Hive ({item['target']}). unpin_app removes it."

    def _t_rename(self, a):
        it = self._t_find(a["name"])
        new = a["new_name"].strip()
        if not new:
            raise tl.Failed("the new name is empty")
        old = it.get("name", "")
        it["name"] = new
        self.hive.rebuild()
        self.save()
        return f"Renamed {old} to {new}", f"Renamed the {old} hexagon to {new}. rename_app can change it back."

    def _t_unpin(self, a):
        it = self._t_find(a["name"])
        group = self._t_group_of(it)
        self.unpin(it)
        how = f"pin_app with name \"{it.get('name')}\" and target \"{it.get('target', '')}\""
        return (f"Unpinned {it.get('name')}",
                f"Removed {it.get('name')} from the Hive{f' (it was in the group {group})' if group else ''}. "
                f"The app is still installed. To put it back: {how}.")

    def _t_autostart(self, a):
        self.set_autostart(bool(a["on"]))
        return f"Start with Windows {'on' if a['on'] else 'off'}", \
            f"Storm will {'now' if a['on'] else 'no longer'} start when Ian signs in to Windows."

    def _t_reload(self, a):
        QTimer.singleShot(50, self.reload)
        return "Reloading Storm", "Storm is reloading its settings and redrawing the Hive."

    def _t_exit(self, a):
        QTimer.singleShot(600, self.quit)
        return "Closing Storm", "Storm is closing and the normal Windows taskbar and desktop are coming back."

    # -- lifecycle --------------------------------------------------------------------------
    def save_soon(self):
        self._save_timer.start(700)

    def save(self):
        try:
            save_config(self.cfg)
        except OSError as e:
            log(f"save failed: {e}")

    def reload(self):
        self.cfg = load_config()
        self.desktop.sky._sky = None
        self.desktop.sky.configure(self.cfg["storm"])
        self.desktop.update_time_mode()
        self.desktop.controller.restyle()
        self.desktop.controller.sync()
        self.desktop.load_background()
        self.hive._pix.clear()
        self.hive.rebuild()
        self.hive.play_spawn()
        self._restore_controller()
        self.weather.fetch()

    def restore(self):
        if self._restored:
            return
        self._restored = True
        self.win.restore()

    def quit(self):
        self.save()
        if self.truly_link is not None:
            self.truly_link.stop()
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.restore()
        self.overlay.hide()
        self.desktop.hide()
        self.app.quit()


UI_SCALE = 1.0


def _primary_logical_height() -> float | None:
    """Height of the primary screen in Windows-scaled (logical) pixels, read before Qt starts."""
    if not IS_WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32
        class DEVMODEW(ctypes.Structure):
            _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                        ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                        ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                        ("dmPosX", ctypes.c_long), ("dmPosY", ctypes.c_long),
                        ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                        ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                        ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                        ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
                        ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                        ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                        ("pad", ctypes.c_byte * 64)]
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW) - 64
        if not u32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):   # ENUM_CURRENT_SETTINGS
            return None
        phys_h = dm.dmPelsHeight
        dpi = 96
        try:   # per-monitor DPI for this thread only, so Qt's own DPI setup is untouched
            u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            old = u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            hmon = u32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
            x, y = ctypes.c_uint(), ctypes.c_uint()
            if ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(hmon), 0, ctypes.byref(x), ctypes.byref(y)) == 0:
                dpi = y.value or 96
            if old:
                u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
        except Exception:
            pass
        log(f"primary display {dm.dmPelsWidth}x{phys_h} at {round(dpi / 96 * 100)}% Windows scaling")
        return phys_h * 96.0 / dpi
    except Exception as e:
        log(f"display probe failed: {e}")
        return None


def _apply_ui_scale():
    """Scale all of Storm to the screen so it fills a 1080p display the same way it fills 4K.
    storm.json -> behavior.ui_scale: "auto" (default) or a number like 0.8;
                  behavior.ui_design_height: screens shorter than this (logical px) shrink Storm (1200)."""
    if os.environ.get("QT_SCALE_FACTOR"):
        return
    beh = {}
    try:
        beh = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("behavior", {})
    except Exception:
        pass
    mode = beh.get("ui_scale", "auto")
    if isinstance(mode, (int, float)):
        f = float(mode)
    else:
        lh = _primary_logical_height()
        if not lh:
            return
        f = min(1.0, lh / float(beh.get("ui_design_height", 1200)))   # auto only ever shrinks
    f = max(0.5, min(2.0, f))
    global UI_SCALE
    UI_SCALE = f
    log(f"ui scale {f:.3f} (mode {mode})")
    if abs(f - 1.0) > 0.005:
        os.environ["QT_SCALE_FACTOR"] = f"{f:.3f}"
        os.environ["STORM_OWNS_SCALE"] = "1"


def _wait_for_pid(pid: int, timeout_ms: int = 15000):
    """Restart helper: let the old Storm exit (and release its lock) before this one starts."""
    try:
        if IS_WIN:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
            if h:
                ctypes.windll.kernel32.WaitForSingleObject(h, timeout_ms)
                ctypes.windll.kernel32.CloseHandle(h)
        else:
            import time
            end = time.time() + timeout_ms / 1000
            while time.time() < end:
                os.kill(pid, 0)
                time.sleep(0.1)
    except Exception:
        pass


def main():
    argv = sys.argv
    if "--watchdog" in argv:
        run_watchdog(argv)
        return
    if "--restore" in argv:
        run_emergency_restore()
        return

    def hook(t, v, tb):
        log("".join(traceback.format_exception(t, v, tb)))
        sys.__excepthook__(t, v, tb)
    sys.excepthook = hook

    if "--wait-pid" in argv:
        try:
            _wait_for_pid(int(argv[argv.index("--wait-pid") + 1]))
        except (ValueError, IndexError):
            pass
    if os.environ.pop("STORM_OWNS_SCALE", None):
        os.environ.pop("QT_SCALE_FACTOR", None)   # inherited from the Storm we replaced
    _apply_ui_scale()
    app = QApplication(argv)
    app.setApplicationName("Storm")
    app.setQuitOnLastWindowClosed(False)
    ico = APP_DIR / "assets" / "storm.ico"
    app.setWindowIcon(QIcon(str(ico)) if ico.exists() else QIcon(bolt_pixmap(64, QColor("#7dd3fc"))))
    if IS_WIN:   # Storm's own identity, so it never groups with other Python apps on the taskbar
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Storm.Desktop")
        except Exception:
            pass

    lock = QLockFile(os.path.join(tempfile.gettempdir(), "storm-shell.lock"))
    if not lock.tryLock(100):
        # Already running (e.g. the taskbar pin was clicked): ask that Storm to bring up the Hive.
        sock = QLocalSocket()
        sock.connectToServer(INSTANCE_NAME)
        if sock.waitForConnected(1500):
            sock.write(b"hive")
            sock.flush()
            sock.waitForBytesWritten(1000)
            sock.disconnectFromServer()
        else:
            QMessageBox.information(None, "Storm", "Storm is already running.")
        return

    global GLYPH_FONT
    fams = set(QFontDatabase.families())
    GLYPH_FONT = next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in fams), None)

    storm = Storm(app)
    try:
        sys.exit(app.exec())
    finally:
        storm.restore()


if __name__ == "__main__":
    main()
