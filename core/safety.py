"""Global emergency stop listener (double-press Esc within 0.5s)."""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

try:
    from pynput import keyboard
except ImportError as exc:  # pragma: no cover - runtime dependency check
    keyboard = None  # type: ignore[assignment]
    _PYNPUT_IMPORT_ERROR = exc
else:
    _PYNPUT_IMPORT_ERROR = None


# Global event checked by the executor loop, screen debouncer, and agent loop.
STOP_EVENT = threading.Event()


class EmergencyStopListener:
    """Background daemon listener that triggers STOP_EVENT on double-tap Esc."""

    def __init__(
        self,
        window_s: float = 0.5,
        stop_event: threading.Event = STOP_EVENT,
        on_stop: Optional[Callable[[], None]] = None,
    ) -> None:
        if keyboard is None:
            raise RuntimeError(
                "未安装 pynput，请先执行: pip install -r requirements.txt"
            ) from _PYNPUT_IMPORT_ERROR

        self.window_s = window_s
        self.stop_event = stop_event
        self.on_stop = on_stop

        self._last_esc_time: float = 0.0
        self._esc_is_down: bool = False
        self._lock = threading.Lock()
        self._listener: Optional[keyboard.Listener] = None

    def reset(self) -> None:
        """Clear STOP_EVENT and previous Esc timestamp."""
        with self._lock:
            self._last_esc_time = 0.0
            self._esc_is_down = False
            self.stop_event.clear()

    def _on_press(self, key: object) -> None:
        if key != keyboard.Key.esc:
            return
        now = time.monotonic()
        trigger = False
        with self._lock:
            # Ignore OS key-repeat while Esc is held down.
            if self._esc_is_down:
                return
            self._esc_is_down = True
            if self._last_esc_time > 0.0 and (now - self._last_esc_time) <= self.window_s:
                self._last_esc_time = 0.0
                if not self.stop_event.is_set():
                    self.stop_event.set()
                    trigger = True
            else:
                self._last_esc_time = now

        if trigger:
            print("\n[Safety] 检测到连按两次 Esc，已触发全局急停！")
            if self.on_stop is not None:
                try:
                    self.on_stop()
                except Exception:
                    pass

    def _on_release(self, key: object) -> None:
        if key == keyboard.Key.esc:
            with self._lock:
                self._esc_is_down = False

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
            suppress=False,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def __enter__(self) -> "EmergencyStopListener":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
