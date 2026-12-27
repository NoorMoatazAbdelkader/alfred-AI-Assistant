"""Thin wrappers over the Windows calls the actions need."""
import ctypes
import json
import subprocess
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]


def recycle(path):
    # ALLOWUNDO | NOCONFIRMATION | WANTNUKEWARNING: Windows itself asks if the item cannot go to the bin.
    op = SHFILEOPSTRUCTW(wFunc=3, pFrom=f"{path}\0", fFlags=0x40 | 0x10 | 0x4000)
    code = shell32.SHFileOperationW(ctypes.byref(op))
    if code or op.fAnyOperationsAborted or Path(path).exists():
        raise OSError(f"Windows did not move it to the Recycle Bin (code {code}).")


def start_apps():
    """[(name, app id)] of everything in the Start menu."""
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
        capture_output=True, encoding="utf-8", timeout=30, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    return [(app["Name"], app["AppID"]) for app in json.loads(out.stdout)]


def _exe_name(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return Path(buffer.value).stem if ok else ""
    finally:
        kernel32.CloseHandle(handle)


def list_windows():
    """[(hwnd, title, program)] of the visible windows of other programs."""
    found = []

    def visit(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        cloaked = wintypes.DWORD()
        dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
        helper = user32.GetWindowLongW(hwnd, -20) & 0x80  # WS_EX_TOOLWINDOW: not in the taskbar
        if length and user32.IsWindowVisible(hwnd) and not cloaked.value and not helper:
            title = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title, length + 1)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != kernel32.GetCurrentProcessId() and title.value != "Program Manager":
                found.append((hwnd, title.value, _exe_name(pid.value)))
        return True

    user32.EnumWindows(EnumProc(visit), 0)
    return found


def press(key):
    user32.keybd_event(key, 0, 0, 0)
    user32.keybd_event(key, 0, 2, 0)


def control_window(hwnd, what):
    if what == "close":
        user32.PostMessageW(hwnd, 0x10, 0, 0)  # WM_CLOSE: the app may still ask to save
    elif what in ("minimize", "maximize"):
        user32.ShowWindow(hwnd, 6 if what == "minimize" else 3)
    else:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
        press(0x12)  # Alt: Windows only lets a program that just had input change the front window
        user32.SetForegroundWindow(hwnd)


MEDIA_KEYS = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1,
              "volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD}
