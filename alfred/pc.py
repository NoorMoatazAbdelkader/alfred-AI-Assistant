"""Live readings of this PC: processor, memory, graphics card, drives."""
import ctypes
import logging
import shutil
import string
from ctypes import byref, c_uint, c_ulonglong, c_void_p, wintypes

_kernel = ctypes.windll.kernel32
_kernel.GetTickCount64.restype = c_ulonglong


class _Memory(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, c_ulonglong) for name in ("total", "free", "page_total", "page_free", "virtual_total", "virtual_free", "extended")]


class _Pair(ctypes.Structure):
    _fields_ = [("gpu", c_uint), ("memory", c_uint)]


class _CardMemory(ctypes.Structure):
    _fields_ = [("total", c_ulonglong), ("free", c_ulonglong), ("used", c_ulonglong)]


class Pc:
    def __init__(self):
        self._card = None
        try:  # comes with the NVIDIA driver; without it the graphics card is left out
            self._nvml = ctypes.WinDLL("nvml.dll")
            card = c_void_p()
            if self._nvml.nvmlInit_v2() == 0 and self._nvml.nvmlDeviceGetHandleByIndex_v2(0, byref(card)) == 0:
                self._card = card
        except OSError:
            logging.info("No NVIDIA driver")
        self._last = self._times()
        self._cpu = 0

    @staticmethod
    def _times():
        idle, system, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        _kernel.GetSystemTimes(byref(idle), byref(system), byref(user))
        idle, system, user = ((t.dwHighDateTime << 32) + t.dwLowDateTime for t in (idle, system, user))
        return idle, system + user  # Windows counts the idle time inside the system time

    def read(self):
        """Percent since the last call for the processor; everything else as it is now. Sizes are in bytes."""
        times = self._times()
        idle, total = times[0] - self._last[0], times[1] - self._last[1]
        if total > 1_000_000:  # at least 0.1 s, or the number jumps around
            self._cpu, self._last = max(0, min(100, round(100 * (1 - idle / total)))), times
        memory = _Memory(size=ctypes.sizeof(_Memory))
        _kernel.GlobalMemoryStatusEx(byref(memory))
        found = {"cpu": self._cpu, "ram": [memory.total - memory.free, memory.total],
                 "on": _kernel.GetTickCount64() // 1000, "drives": []}
        for letter in string.ascii_uppercase:
            if _kernel.GetDriveTypeW(f"{letter}:\\") == 3:  # built-in drives only
                try:
                    use = shutil.disk_usage(f"{letter}:\\")
                    found["drives"].append([letter, use.free, use.total])
                except OSError:
                    pass  # a locked drive
        if self._card:
            busy, card, heat = _Pair(), _CardMemory(), c_uint()
            if self._nvml.nvmlDeviceGetUtilizationRates(self._card, byref(busy)) == 0:
                found["gpu"] = busy.gpu
            if self._nvml.nvmlDeviceGetMemoryInfo(self._card, byref(card)) == 0:
                found["vram"] = [card.used, card.total]
            if self._nvml.nvmlDeviceGetTemperature(self._card, 0, byref(heat)) == 0:
                found["heat"] = heat.value
        return found

    def summary(self):
        r, gb = self.read(), 1024 ** 3
        lines = [f"Processor: {r['cpu']} percent busy", f"Memory: {r['ram'][0] / gb:.1f} of {r['ram'][1] / gb:.1f} GB used"]
        if "gpu" in r:
            lines.append(f"Graphics card: {r['gpu']} percent busy" + (f", {r['heat']} degrees Celsius" if "heat" in r else ""))
        if "vram" in r:
            lines.append(f"Graphics memory: {r['vram'][0] / gb:.1f} of {r['vram'][1] / gb:.1f} GB used")
        lines += [f"Drive {letter}: {free / gb:.0f} of {total / gb:.0f} GB free" for letter, free, total in r["drives"]]
        return "\n".join(lines + [f"On for {r['on'] // 3600} hours {r['on'] % 3600 // 60} minutes"])
