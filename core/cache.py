"""Dual-layer local cache for Skyglide V0.2 (launch commands & UI control coords)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional

DEFAULT_CACHE_PATH = Path(__file__).resolve().parent.parent / ".cache" / "skyglide_cache.json"

# Minimal Win32 API for foreground process name (zero extra dependencies).
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def get_foreground_process_name() -> str:
    """Return lowercased executable name of the active foreground window."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "unknown"
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return "unknown"
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return "unknown"
        try:
            buf_len = wintypes.DWORD(260)
            buf = ctypes.create_unicode_buffer(buf_len.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                return Path(buf.value).name.lower()
            return "unknown"
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return "unknown"


# Win32 window restore/focus constants.
_SW_RESTORE = 9

# Common Chinese/English app names -> Windows executable names.
_APP_EXE_ALIASES: dict[str, list[str]] = {
    "ppt": ["powerpnt.exe"],
    "powerpoint": ["powerpnt.exe"],
    "powerpnt": ["powerpnt.exe"],
    "word": ["winword.exe"],
    "winword": ["winword.exe"],
    "excel": ["excel.exe"],
    "notepad": ["notepad.exe"],
    "记事本": ["notepad.exe"],
    "chrome": ["chrome.exe"],
    "edge": ["msedge.exe"],
    "msedge": ["msedge.exe"],
    "calc": ["calculatorapp.exe", "calc.exe"],
    "计算器": ["calculatorapp.exe", "calc.exe"],
    "explorer": ["explorer.exe"],
    "资源管理器": ["explorer.exe"],
}


def resolve_app_exes(*hints: Optional[str]) -> list[str]:
    """Infer candidate Windows executable names from step cache_key/title/expect."""
    found: list[str] = []
    for hint in hints:
        if not hint:
            continue
        low = hint.lower()
        for token, exes in _APP_EXE_ALIASES.items():
            if token in low:
                for exe in exes:
                    if exe not in found:
                        found.append(exe)
    return found


def focus_window_by_exe(exe_names: list[str]) -> Optional[str]:
    """Find a visible top-level window matching any exe in `exe_names` and bring it to front.

    Returns the matched executable name if found & focused, else None.
    """
    if not exe_names:
        return None
    targets = {e.lower() for e in exe_names}
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    matched: list[tuple[int, str]] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) <= 0:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return True
        try:
            buf_len = wintypes.DWORD(260)
            buf = ctypes.create_unicode_buffer(buf_len.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                name = Path(buf.value).name.lower()
                if name in targets:
                    matched.append((hwnd, name))
                    return False
        finally:
            kernel32.CloseHandle(handle)
        return True

    try:
        user32.EnumWindows(enum_proc_type(_callback), 0)
    except Exception:
        return None

    if not matched:
        return None

    hwnd, exe = matched[0]
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    return exe


class SkyglideCache:
    """JSON-backed cache for app launch sequences and UI control coordinates.

    Only stores lightweight metadata (commands & normalized coordinates); never
    stores screenshots or API keys. Entries are invalidated immediately when
    post-action verification reports no screen change or semantic mismatch.
    """

    def __init__(self, path: Path | str = DEFAULT_CACHE_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {"apps": {}, "controls": {}}
        self.load()

    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._data = {"apps": {}, "controls": {}}
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {
                        "apps": dict(raw.get("apps") or {}),
                        "controls": dict(raw.get("controls") or {}),
                    }
            except Exception:
                self._data = {"apps": {}, "controls": {}}

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".tmp")
            tmp_path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, self.path)

    # ------------------------------------------------------------------
    # Layer 1: Application launch command cache
    # ------------------------------------------------------------------
    @staticmethod
    def _norm_app_key(app_name: str) -> str:
        return app_name.strip().lower().replace(" ", "")

    def get_app_launch(self, app_name: str) -> Optional[list[dict[str, Any]]]:
        key = self._norm_app_key(app_name)
        if not key:
            return None
        with self._lock:
            entry = self._data["apps"].get(key)
            if not entry:
                return None
            actions = entry.get("actions")
            if isinstance(actions, list) and actions:
                return [dict(a) for a in actions]
        return None

    def set_app_launch(self, app_name: str, actions: list[dict[str, Any]]) -> None:
        key = self._norm_app_key(app_name)
        if not key or not actions:
            return
        with self._lock:
            prev = self._data["apps"].get(key, {})
            self._data["apps"][key] = {
                "actions": [dict(a) for a in actions],
                "hits": int(prev.get("hits", 0)) + 1,
                "last_ok": time.time(),
            }
        self.save()

    def invalidate_app_launch(self, app_name: str) -> None:
        key = self._norm_app_key(app_name)
        with self._lock:
            removed = self._data["apps"].pop(key, None) is not None
        if removed:
            self.save()

    # ------------------------------------------------------------------
    # Layer 2: UI control coordinate cache
    # ------------------------------------------------------------------
    @staticmethod
    def _control_key(process_name: str, screen_w: int, screen_h: int, control_key: str) -> str:
        proc = (process_name or "unknown").strip().lower()
        ctrl = control_key.strip().lower()
        return f"{proc}|{screen_w}x{screen_h}|{ctrl}"

    def get_control(
        self,
        process_name: str,
        screen_w: int,
        screen_h: int,
        control_key: str,
    ) -> Optional[tuple[float, float]]:
        if not control_key:
            return None
        k = self._control_key(process_name, screen_w, screen_h, control_key)
        with self._lock:
            entry = self._data["controls"].get(k)
            if not entry:
                return None
            try:
                return float(entry["x"]), float(entry["y"])
            except (KeyError, TypeError, ValueError):
                return None

    def set_control(
        self,
        process_name: str,
        screen_w: int,
        screen_h: int,
        control_key: str,
        x: float,
        y: float,
    ) -> None:
        if not control_key:
            return
        k = self._control_key(process_name, screen_w, screen_h, control_key)
        with self._lock:
            prev = self._data["controls"].get(k, {})
            self._data["controls"][k] = {
                "x": round(float(x), 1),
                "y": round(float(y), 1),
                "hits": int(prev.get("hits", 0)) + 1,
                "last_ok": time.time(),
            }
        self.save()

    def invalidate_control(
        self,
        process_name: str,
        screen_w: int,
        screen_h: int,
        control_key: str,
    ) -> None:
        if not control_key:
            return
        k = self._control_key(process_name, screen_w, screen_h, control_key)
        with self._lock:
            removed = self._data["controls"].pop(k, None) is not None
        if removed:
            self.save()
