"""Win32 native input injection, DPI awareness, and batched action execution."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading
import time
from typing import Any, Mapping, Optional, Sequence

try:
    from core.overlay import VirtualCursorOverlay
except Exception:  # pragma: no cover - optional visual overlay
    VirtualCursorOverlay = None  # type: ignore[assignment,misc]

try:
    import pyperclip
except ImportError as exc:  # pragma: no cover - runtime dependency check
    pyperclip = None  # type: ignore[assignment]
    _PYPERCLIP_IMPORT_ERROR = exc
else:
    _PYPERCLIP_IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# Win32 constants & SendInput structures
# ---------------------------------------------------------------------------
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

WHEEL_DELTA = 120
SM_CXSCREEN = 0
SM_CYSCREEN = 1

_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


# Virtual key code map (lowercased canonical names + common aliases)
_VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "super": 0x5B,
    "meta": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    ";": 0xBA,
    "semicolon": 0xBA,
    "=": 0xBB,
    "equal": 0xBB,
    ",": 0xBC,
    "comma": 0xBC,
    "-": 0xBD,
    "minus": 0xBD,
    ".": 0xBE,
    "period": 0xBE,
    "/": 0xBF,
    "slash": 0xBF,
    "`": 0xC0,
    "grave": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}

# Add F1-F24
for _i in range(1, 25):
    _VK_MAP[f"f{_i}"] = 0x6F + _i

_EXTENDED_VKS = {
    0x21,  # PGUP
    0x22,  # PGDN
    0x23,  # END
    0x24,  # HOME
    0x25,  # LEFT
    0x26,  # UP
    0x27,  # RIGHT
    0x28,  # DOWN
    0x2D,  # INS
    0x2E,  # DEL
    0x5B,  # LWIN
    0x5C,  # RWIN
    0xA3,  # RCTRL
    0xA5,  # RALT
}

_DPI_INITIALIZED = False


def enable_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness so coordinates match physical pixels."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        # May already be set in the current process (E_ACCESSDENIED).
        pass
    except AttributeError:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    _DPI_INITIALIZED = True


def get_screen_size() -> tuple[int, int]:
    """Return physical primary monitor resolution (width, height)."""
    enable_dpi_awareness()
    user32 = ctypes.windll.user32
    w = int(user32.GetSystemMetrics(SM_CXSCREEN))
    h = int(user32.GetSystemMetrics(SM_CYSCREEN))
    return w, h


def _send_inputs(*inputs: _INPUT) -> None:
    if not inputs:
        return
    arr = (_INPUT * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise RuntimeError(f"SendInput 仅注入了 {sent}/{len(inputs)} 个事件。")


def _resolve_vk(key_name: str) -> int:
    k = key_name.strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1:
        ch = k.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
        vk_scan = ctypes.windll.user32.VkKeyScanW(ord(k))
        if vk_scan != -1:
            return vk_scan & 0xFF
    raise ValueError(f"不支持的按键名称: {key_name!r}")


def _key_input(vk: int, key_up: bool = False) -> _INPUT:
    flags = 0
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    scan = int(ctypes.windll.user32.MapVirtualKeyW(vk, 0)) & 0xFFFF
    return _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )


class ActionExecutor:
    """Executes batched desktop actions with native Win32 SendInput."""

    def __init__(
        self,
        action_interval_ms: float = 90.0,
        paste_settle_ms: float = 40.0,
        smooth_move_ms: float = 160.0,
        overlay: Optional[Any] = None,
        verbose: bool = True,
    ) -> None:
        if pyperclip is None:
            raise RuntimeError(
                "未安装 pyperclip，请先执行: pip install -r requirements.txt"
            ) from _PYPERCLIP_IMPORT_ERROR

        enable_dpi_awareness()
        self.screen_w, self.screen_h = get_screen_size()
        self.action_interval_s = max(0.0, action_interval_ms / 1000.0)
        self.paste_settle_s = max(0.01, paste_settle_ms / 1000.0)
        self.smooth_move_s = max(0.0, smooth_move_ms / 1000.0)
        self.overlay = overlay
        self.verbose = verbose
        self._last_norm_pos: tuple[float, float] = (500.0, 500.0)

    def _norm_to_px(self, x: float, y: float) -> tuple[int, int]:
        """Convert 0..1000 normalized coordinates to clamped physical pixels."""
        nx = max(0.0, min(1000.0, float(x)))
        ny = max(0.0, min(1000.0, float(y)))
        px = int(round((nx / 1000.0) * max(1, self.screen_w - 1)))
        py = int(round((ny / 1000.0) * max(1, self.screen_h - 1)))
        return px, py

    def _px_to_abs(self, px: int, py: int) -> tuple[int, int]:
        abs_x = int(round(px * 65535 / max(1, self.screen_w - 1)))
        abs_y = int(round(py * 65535 / max(1, self.screen_h - 1)))
        return abs_x, abs_y

    def _move_to_instant(self, x: float, y: float) -> tuple[int, int]:
        px, py = self._norm_to_px(x, y)
        abs_x, abs_y = self._px_to_abs(px, py)
        _send_inputs(
            _INPUT(
                type=INPUT_MOUSE,
                union=_INPUT_UNION(
                    mi=_MOUSEINPUT(
                        dx=abs_x,
                        dy=abs_y,
                        mouseData=0,
                        dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            )
        )
        self._last_norm_pos = (float(x), float(y))
        return px, py

    def _move_to(self, x: float, y: float) -> tuple[int, int]:
        """Smooth ease-out cursor glide so users can easily follow AI pointer movement."""
        tx, ty = float(x), float(y)
        sx, sy = self._last_norm_pos
        dist = ((tx - sx) ** 2 + (ty - sy) ** 2) ** 0.5
        if self.smooth_move_s <= 0.0 or dist < 12.0:
            px, py = self._move_to_instant(tx, ty)
            if self.overlay is not None:
                self.overlay.show_move(px, py)
            return px, py

        steps = min(14, max(6, int(dist / 35.0)))
        step_delay = self.smooth_move_s / steps
        px, py = 0, 0
        for i in range(1, steps + 1):
            t = i / steps
            eased = 1.0 - (1.0 - t) ** 3  # smooth cubic ease-out
            cx = sx + (tx - sx) * eased
            cy = sy + (ty - sy) * eased
            px, py = self._move_to_instant(cx, cy)
            if self.overlay is not None:
                self.overlay.show_move(px, py)
            if i < steps:
                time.sleep(step_delay)
        return px, py

    def _mouse_click(self, x: float, y: float, button: str = "left") -> None:
        px, py = self._move_to(x, y)
        b = button.lower()
        if self.overlay is not None:
            label = "R" if b == "right" else ("M" if b == "middle" else "L")
            self.overlay.show_click(px, py, label)
        if b == "right":
            down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        elif b == "middle":
            down_flag, up_flag = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        else:
            down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        _send_inputs(
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, down_flag, 0, 0))),
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, up_flag, 0, 0))),
        )

    def _mouse_double_click(self, x: float, y: float) -> None:
        px, py = self._move_to(x, y)
        if self.overlay is not None:
            self.overlay.show_click(px, py, "2x")
        _send_inputs(
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, 0))),
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, 0))),
        )
        time.sleep(0.035)
        _send_inputs(
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, 0))),
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, 0))),
        )

    def _drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        button: str = "left",
        duration_ms: float = 340.0,
        steps: int = 18,
    ) -> None:
        px1, py1 = self._move_to(x1, y1)
        b = button.lower()
        if b == "right":
            down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        elif b == "middle":
            down_flag, up_flag = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        else:
            down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

        if self.overlay is not None:
            self.overlay.show_click(px1, py1, "drag")

        _send_inputs(
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, down_flag, 0, 0)))
        )
        step_count = max(2, int(steps))
        step_delay = max(0.005, (float(duration_ms) / 1000.0) / step_count)
        for i in range(1, step_count + 1):
            t = i / step_count
            nx = float(x1) + (float(x2) - float(x1)) * t
            ny = float(y1) + (float(y2) - float(y1)) * t
            px, py = self._move_to_instant(nx, ny)
            if self.overlay is not None:
                self.overlay.show_move(px, py)
            time.sleep(step_delay)

        _send_inputs(
            _INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, up_flag, 0, 0)))
        )

    def _scroll(self, dy: float, x: float | None = None, y: float | None = None) -> None:
        if x is not None and y is not None:
            px, py = self._move_to(x, y)
            if self.overlay is not None:
                self.overlay.show_move(px, py)
        # Positive dy scrolls up; negative scrolls down.
        wheel_amount = int(round(float(dy) * WHEEL_DELTA))
        if wheel_amount == 0:
            return
        _send_inputs(
            _INPUT(
                type=INPUT_MOUSE,
                union=_INPUT_UNION(
                    mi=_MOUSEINPUT(
                        dx=0,
                        dy=0,
                        mouseData=wheel_amount & 0xFFFFFFFF,
                        dwFlags=MOUSEEVENTF_WHEEL,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            )
        )

    def _press_key(self, key_name: str) -> None:
        vk = _resolve_vk(key_name)
        _send_inputs(_key_input(vk, key_up=False))
        time.sleep(0.01)
        _send_inputs(_key_input(vk, key_up=True))

    def _hotkey(self, keys: Sequence[str]) -> None:
        normalized = [str(k).strip().lower() for k in keys if str(k).strip()]
        vks = [_resolve_vk(k) for k in normalized]
        if not vks:
            return
        # Send modifiers/keys down separately with a short gap so WinUI3 / UWP
        # apps (e.g. Windows 11 Notepad) never miss modifier state on a hotkey.
        for vk in vks:
            _send_inputs(_key_input(vk, key_up=False))
            time.sleep(0.02)
        time.sleep(0.02)
        for vk in reversed(vks):
            _send_inputs(_key_input(vk, key_up=True))
            time.sleep(0.01)
        # System launcher hotkeys (e.g. Win+R / Win) take a moment to steal focus.
        if any(k in ("win", "lwin", "rwin", "super", "meta") for k in normalized):
            time.sleep(0.25)

    def _type_via_clipboard(self, text: str) -> None:
        """Instant text input using clipboard + Ctrl+V (never key-by-key)."""
        if not text:
            return
        pyperclip.copy(text)
        time.sleep(0.03)
        self._hotkey(["lctrl", "v"])
        time.sleep(self.paste_settle_s)

    def execute_one(self, action: Mapping[str, Any]) -> None:
        """Execute a single normalized action dict."""
        kind = str(action.get("type", "")).strip().lower()
        if kind == "click":
            self._mouse_click(action["x"], action["y"], button=str(action.get("button", "left")))
        elif kind == "double_click":
            self._mouse_double_click(action["x"], action["y"])
        elif kind == "right_click":
            self._mouse_click(action["x"], action["y"], button="right")
        elif kind == "type":
            self._type_via_clipboard(str(action.get("text", "")))
        elif kind == "key":
            self._press_key(str(action.get("key", "")))
        elif kind == "hotkey":
            raw_keys = action.get("keys", [])
            if isinstance(raw_keys, str):
                keys = [part.strip() for part in raw_keys.split("+") if part.strip()]
            else:
                keys = [str(k) for k in raw_keys]
            self._hotkey(keys)
        elif kind == "scroll":
            dy = action.get("dy", action.get("amount", 0))
            self._scroll(dy=dy, x=action.get("x"), y=action.get("y"))
        elif kind == "drag":
            x1 = action.get("x1", action.get("x"))
            y1 = action.get("y1", action.get("y"))
            x2 = action.get("x2", action.get("to_x"))
            y2 = action.get("y2", action.get("to_y"))
            if x1 is None or y1 is None or x2 is None or y2 is None:
                raise ValueError(f"drag 动作缺少坐标参数 (需要 x1, y1, x2, y2): {action!r}")
            self._drag(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                button=str(action.get("button", "left")),
                duration_ms=float(action.get("duration_ms", 340.0)),
            )
        else:
            raise ValueError(f"未知的动作类型: {kind!r} (action={action!r})")

    def execute_batch(
        self,
        actions: Sequence[Mapping[str, Any]],
        stop_event: threading.Event | None = None,
    ) -> tuple[int, float, bool]:
        """Execute actions in sequence at 30-50ms intervals, respecting stop_event.

        Returns `(executed_count, elapsed_ms, aborted)`.
        """
        t0 = time.perf_counter()
        executed = 0
        aborted = False

        for idx, action in enumerate(actions):
            if stop_event is not None and stop_event.is_set():
                aborted = True
                break
            self.execute_one(action)
            executed += 1
            if idx < len(actions) - 1 and self.action_interval_s > 0:
                if stop_event is not None and stop_event.wait(self.action_interval_s):
                    aborted = True
                    break

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if self.verbose:
            suffix = " (已急停中断)" if aborted else ""
            print(f"[Exec] 批量执行 {executed}/{len(actions)} 步: {elapsed_ms:.0f}ms{suffix}")
        return executed, elapsed_ms, aborted
