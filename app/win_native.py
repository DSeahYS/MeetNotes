from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

SPI_GETWORKAREA = 0x0030
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ERROR_ALREADY_EXISTS = 183

_HOTKEY_ID = 0x4D4E

_SPECIAL_VKS: dict[str, int] = {
    "SPACE": 0x20,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "BACKSPACE": 0x08,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PAGEUP": 0x21,
    "PGDN": 0x22,
    "PAGEDOWN": 0x22,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
}

_MOD_MAP: dict[str, int] = {
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "SHIFT": MOD_SHIFT,
    "ALT": MOD_ALT,
    "WIN": MOD_WIN,
    "META": MOD_WIN,
    "SUPER": MOD_WIN,
}


def is_windows() -> bool:
    return sys.platform == "win32"


if is_windows():
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    _shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
    _shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long

    _user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.LoadImageW.restype = wintypes.HANDLE

    _user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.SendMessageW.restype = wintypes.LPARAM

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

    _user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowDisplayAffinity.restype = wintypes.BOOL

    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND

    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL

    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL

    _user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    _user32.SystemParametersInfoW.restype = wintypes.BOOL

    _user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    _user32.RegisterHotKey.restype = wintypes.BOOL

    _user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wintypes.BOOL

    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = wintypes.BOOL

    _user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostThreadMessageW.restype = wintypes.BOOL

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL

    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL
    _kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def is_stealth_supported() -> bool:
    return is_windows()


def set_app_user_model_id(app_id: str) -> bool:
    if not is_windows() or not app_id:
        return False
    try:
        return int(_shell32.SetCurrentProcessExplicitAppUserModelID(app_id)) == 0
    except Exception:
        return False


def set_window_icon(hwnd: int, icon_path: Path) -> bool:
    if not is_windows() or not hwnd:
        return False
    path = Path(icon_path)
    if not path.is_file():
        return False
    try:
        sm_w = max(16, int(_user32.GetSystemMetrics(SM_CXSMICON) or 16))
        sm_h = max(16, int(_user32.GetSystemMetrics(SM_CYSMICON) or 16))
        bg_w = max(32, int(_user32.GetSystemMetrics(SM_CXICON) or 32))
        bg_h = max(32, int(_user32.GetSystemMetrics(SM_CYICON) or 32))
        h_small = _user32.LoadImageW(None, str(path), IMAGE_ICON, sm_w, sm_h, LR_LOADFROMFILE)
        h_big = _user32.LoadImageW(None, str(path), IMAGE_ICON, bg_w, bg_h, LR_LOADFROMFILE)
        target = wintypes.HWND(int(hwnd))
        if h_small:
            _user32.SendMessageW(target, WM_SETICON, ICON_SMALL, wintypes.LPARAM(int(h_small)))
        if h_big:
            _user32.SendMessageW(target, WM_SETICON, ICON_BIG, wintypes.LPARAM(int(h_big)))
        return bool(h_small or h_big)
    except Exception:
        return False


def set_window_capture_excluded(hwnd: int, excluded: bool) -> tuple[bool, str]:
    if not is_windows():
        return False, "Window capture exclusion is only supported on Windows"
    if not hwnd:
        return False, "Invalid window handle"
    affinity = WDA_EXCLUDEFROMCAPTURE if excluded else WDA_NONE
    ctypes.set_last_error(0)
    ok = bool(_user32.SetWindowDisplayAffinity(wintypes.HWND(int(hwnd)), wintypes.DWORD(affinity)))
    if not ok:
        err = ctypes.get_last_error()
        return False, f"SetWindowDisplayAffinity failed (error {err})"
    return True, ""


def get_window_hwnd(window: object, fallback_title: str = "") -> int:
    if not is_windows() or window is None:
        return 0
    try:
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None)
        if handle is not None:
            to_int64 = getattr(handle, "ToInt64", None)
            if callable(to_int64):
                hwnd = int(to_int64())
                if hwnd:
                    return hwnd
            hwnd = int(handle)
            if hwnd:
                return hwnd
    except Exception:
        pass
    title = fallback_title or str(getattr(window, "title", "") or "")
    if title:
        hwnd = _user32.FindWindowW(None, title)
        if hwnd:
            return int(hwnd)
    return 0


def get_work_area() -> tuple[int, int, int, int]:
    if not is_windows():
        return (0, 0, 1920, 1080)
    rect = wintypes.RECT()
    if _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    return (0, 0, 1920, 1080)


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not is_windows() or not hwnd:
        return None
    rect = wintypes.RECT()
    if _user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rect)):
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    return None


def move_window_no_resize(hwnd: int, x: int, y: int) -> bool:
    if not is_windows() or not hwnd:
        return False
    return bool(
        _user32.SetWindowPos(
            wintypes.HWND(int(hwnd)),
            None,
            int(x),
            int(y),
            0,
            0,
            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
        )
    )


def resize_window_anchor_bottom(hwnd: int, width: int, height: int) -> bool:
    if not is_windows() or not hwnd:
        return False
    rect = get_window_rect(hwnd)
    if rect is None:
        return False
    left, top, _right, bottom = rect
    _, work_top, _, work_bottom = get_work_area()
    new_h = max(44, int(height))
    new_y = bottom - new_h
    if new_y < work_top:
        new_y = work_top
    if new_y + new_h > work_bottom:
        new_y = max(work_top, work_bottom - new_h)
    return bool(
        _user32.SetWindowPos(
            wintypes.HWND(int(hwnd)),
            None,
            int(left),
            int(new_y),
            int(width),
            new_h,
            SWP_NOZORDER | SWP_NOACTIVATE,
        )
    )


def parse_hotkey(combo: str) -> tuple[int, int]:
    if not combo or not combo.strip():
        raise ValueError("Hotkey cannot be empty")
    mods = 0
    vk = 0
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    for part in parts:
        upper = part.upper()
        if upper in _MOD_MAP:
            mods |= _MOD_MAP[upper]
        elif upper in _SPECIAL_VKS:
            if vk:
                raise ValueError(f"Multiple keys in hotkey: {combo}")
            vk = _SPECIAL_VKS[upper]
        elif upper.startswith("F") and upper[1:].isdigit():
            fn = int(upper[1:])
            if not (1 <= fn <= 24):
                raise ValueError(f"Invalid function key in hotkey: {combo}")
            if vk:
                raise ValueError(f"Multiple keys in hotkey: {combo}")
            vk = 0x6F + fn
        elif len(upper) == 1 and ("A" <= upper <= "Z" or "0" <= upper <= "9"):
            if vk:
                raise ValueError(f"Multiple keys in hotkey: {combo}")
            vk = ord(upper)
        else:
            raise ValueError(f"Unsupported hotkey token '{part}' in '{combo}'")
    if not vk:
        raise ValueError(f"No main key found in hotkey '{combo}'")
    return mods | MOD_NOREPEAT, vk


class GlobalHotkeyListener:
    def __init__(self, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._tid: int = 0
        self._hotkey: str = ""
        self._registered: bool = False
        self._error: str = ""
        self._lock = threading.Lock()

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "registered": self._registered,
                "hotkey": self._hotkey,
                "error": self._error,
            }

    def start(self, hotkey: str) -> dict[str, object]:
        self.stop()
        combo = (hotkey or "").strip()
        if not combo:
            with self._lock:
                self._hotkey = ""
                self._registered = False
                self._error = ""
            return self.status()
        if not is_windows():
            with self._lock:
                self._hotkey = combo
                self._registered = False
                self._error = "Global hotkeys are only supported on Windows"
            return self.status()
        try:
            mods, vk = parse_hotkey(combo)
        except ValueError as exc:
            with self._lock:
                self._hotkey = combo
                self._registered = False
                self._error = str(exc)
            return self.status()

        ready = threading.Event()

        def _pump() -> None:
            tid = int(_kernel32.GetCurrentThreadId())
            ctypes.set_last_error(0)
            ok = bool(_user32.RegisterHotKey(None, _HOTKEY_ID, wintypes.UINT(mods), wintypes.UINT(vk)))
            err = ""
            if not ok:
                code = ctypes.get_last_error()
                err = f"RegisterHotKey failed for {combo} (error {code})"
            with self._lock:
                self._tid = tid
                self._hotkey = combo
                self._registered = ok
                self._error = err
            ready.set()
            if not ok:
                return
            try:
                msg = wintypes.MSG()
                while True:
                    res = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if res <= 0:
                        break
                    if msg.message == WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                        try:
                            self._on_trigger()
                        except Exception:
                            pass
            finally:
                _user32.UnregisterHotKey(None, _HOTKEY_ID)
                with self._lock:
                    if self._tid == tid:
                        self._registered = False
                        self._tid = 0

        thread = threading.Thread(target=_pump, name="meetnotes-hotkey", daemon=True)
        with self._lock:
            self._thread = thread
        thread.start()
        ready.wait(timeout=2.0)
        return self.status()

    def stop(self) -> None:
        with self._lock:
            tid = self._tid
            thread = self._thread
            self._thread = None
        if is_windows() and tid:
            _user32.PostThreadMessageW(wintypes.DWORD(tid), WM_QUIT, 0, 0)
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        with self._lock:
            self._registered = False
            self._tid = 0


def copy_text_to_clipboard(text: str) -> tuple[bool, str]:
    if not is_windows():
        return False, "Clipboard API is only implemented on Windows"
    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    if not _user32.OpenClipboard(None):
        return False, f"OpenClipboard failed (error {ctypes.get_last_error()})"
    hmem = None
    try:
        _user32.EmptyClipboard()
        hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            return False, "GlobalAlloc failed"
        ptr = _kernel32.GlobalLock(hmem)
        if not ptr:
            return False, "GlobalLock failed"
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            _kernel32.GlobalUnlock(hmem)
        if not _user32.SetClipboardData(CF_UNICODETEXT, hmem):
            return False, f"SetClipboardData failed (error {ctypes.get_last_error()})"
        hmem = None
        return True, ""
    finally:
        if hmem:
            _kernel32.GlobalFree(hmem)
        _user32.CloseClipboard()


def open_in_explorer(path: Path) -> None:
    target = Path(path).resolve()
    if is_windows():
        if target.is_file():
            subprocess.Popen(["explorer", f"/select,{target}"])
        else:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))
    else:
        raise OSError("open_in_explorer is only supported on Windows")


def get_startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return Path.home() / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/MeetNotes.lnk"
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "MeetNotes.lnk"


def set_launch_on_startup(enabled: bool, project_root: Path) -> tuple[bool, str]:
    shortcut = get_startup_shortcut_path()
    if not enabled:
        try:
            if shortcut.exists():
                shortcut.unlink()
            return True, ""
        except OSError as exc:
            return False, str(exc)

    if not is_windows():
        return False, "Startup shortcut is only supported on Windows"

    pythonw = project_root / ".venv" / "Scripts" / "pythonw.exe"
    launcher = project_root / "launch.pyw"
    icon = project_root / "data" / "meetnotes.ico"
    shortcut.parent.mkdir(parents=True, exist_ok=True)

    def _ps_quote(value: str) -> str:
        return value.replace("'", "''")

    lines = [
        "$WshShell = New-Object -ComObject WScript.Shell",
        f"$Shortcut = $WshShell.CreateShortcut('{_ps_quote(str(shortcut))}')",
        f"$Shortcut.TargetPath = '{_ps_quote(str(pythonw))}'",
        f"$Shortcut.Arguments = '\"{_ps_quote(str(launcher))}\"'",
        f"$Shortcut.WorkingDirectory = '{_ps_quote(str(project_root))}'",
    ]
    if icon.exists():
        lines.append(f"$Shortcut.IconLocation = '{_ps_quote(str(icon))}'")
    lines.append("$Shortcut.Save()")

    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(lines)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "Failed to create startup shortcut").strip()
    return True, ""


class SingleInstanceMutex:
    def __init__(self, name: str = "Local\\MeetNotesDesktopSingleInstance") -> None:
        self._name = name
        self._handle: int | None = None
        self.already_running = False

    def acquire(self) -> bool:
        if not is_windows():
            return True
        ctypes.set_last_error(0)
        handle = _kernel32.CreateMutexW(None, False, self._name)
        err = ctypes.get_last_error()
        if not handle:
            return True
        self._handle = int(handle)
        if err == ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        return True

    def release(self) -> None:
        if is_windows() and self._handle:
            _kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            self._handle = None
