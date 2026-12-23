"""Click-through Win32 virtual cursor overlay for visualizing AI clicks."""

from __future__ import annotations

import ctypes
import queue
import threading
import time
import tkinter as tk
from typing import Optional

# Win32 extended window styles for an invisible-to-input, non-activating HUD.
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

# Hide overlay from DXGI screen capture so it won't cause false frame diffs.
WDA_EXCLUDEFROMCAPTURE = 0x00000011

_TRANSPARENT_COLOR = "#010101"
_WIN_SIZE = 128
_HALF = _WIN_SIZE // 2


class VirtualCursorOverlay:
    """Lightweight floating click-through cursor indicator with click ripples."""

    def __init__(self, enabled: bool = True, master: Optional[tk.Misc] = None) -> None:
        self.enabled = enabled
        self._master = master
        self._queue: queue.SimpleQueue[tuple[str, int, int, str]] = queue.SimpleQueue()
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()
        self._ready = threading.Event()
        self._toplevel: Optional[tk.Toplevel] = None
        self._after_id: Optional[str] = None

    def start(self) -> None:
        if not self.enabled:
            return
        if self._master is not None:
            if self._toplevel is None:
                self._stop_flag.clear()
                self._start_attached(self._master)
            return
        if self._thread is not None:
            return
        self._stop_flag.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_tk, name="SkyglideCursorOverlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)

    def stop(self) -> None:
        if self._master is not None:
            self._stop_flag.set()
            if self._toplevel is not None:
                win = self._toplevel
                after_id = self._after_id
                self._toplevel = None
                self._after_id = None
                try:
                    self._master.after(0, lambda: self._destroy_attached(win, after_id))
                except Exception:
                    pass
            return
        if self._thread is None:
            return
        self._stop_flag.set()
        self._queue.put(("quit", 0, 0, ""))
        self._thread.join(timeout=1.0)
        self._thread = None

    @staticmethod
    def _destroy_attached(win: tk.Toplevel, after_id: Optional[str]) -> None:
        if after_id is not None:
            try:
                win.after_cancel(after_id)
            except Exception:
                pass
        try:
            win.destroy()
        except Exception:
            pass

    def _start_attached(self, master: tk.Misc) -> None:
        """Create cursor overlay as a Toplevel sharing the HUD's Tk interpreter."""
        created = threading.Event()

        def _create() -> None:
            win = tk.Toplevel(master)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.attributes("-transparentcolor", _TRANSPARENT_COLOR)
            win.configure(bg=_TRANSPARENT_COLOR)
            win.geometry(f"{_WIN_SIZE}x{_WIN_SIZE}+-200+-200")
            self._toplevel = win

            canvas, outer_halo, center_dot, ripple, badge = self._build_canvas(win)
            self._apply_win32_styles(win)
            created.set()

            ripple_start: Optional[float] = None
            ripple_duration = 0.65

            def _tick() -> None:
                nonlocal ripple_start
                if self._stop_flag.is_set() or self._toplevel is not win:
                    return
                while True:
                    try:
                        kind, px, py, label = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if kind == "quit":
                        return
                    win.geometry(f"{_WIN_SIZE}x{_WIN_SIZE}+{px - _HALF}+{py - _HALF}")
                    if kind == "click":
                        ripple_start = time.perf_counter()
                        canvas.itemconfig(outer_halo, outline="#FF2E63", width=3)
                        canvas.itemconfig(center_dot, fill="#FFEB3B", outline="#111111")
                        canvas.itemconfig(ripple, state="normal")
                        canvas.itemconfig(badge, text=label, state="normal")

                if ripple_start is not None:
                    progress = (time.perf_counter() - ripple_start) / ripple_duration
                    if progress >= 1.0:
                        canvas.itemconfig(ripple, state="hidden")
                        canvas.itemconfig(badge, state="hidden")
                        canvas.itemconfig(outer_halo, outline="#00F0FF", width=3)
                        canvas.itemconfig(center_dot, fill="#00F0FF", outline="#FFFFFF")
                        ripple_start = None
                    else:
                        r = 14 + progress * 44
                        w = max(2, int(round(5 * (1.0 - progress))))
                        canvas.coords(ripple, _HALF - r, _HALF - r, _HALF + r, _HALF + r)
                        canvas.itemconfig(ripple, width=w)

                self._after_id = win.after(16, _tick)

            self._after_id = win.after(16, _tick)

        try:
            master.after(0, _create)
            created.wait(timeout=1.5)
        except Exception:
            pass

    @staticmethod
    def _build_canvas(win: tk.Misc) -> tuple[tk.Canvas, int, int, int, int]:
        canvas = tk.Canvas(
            win,
            width=_WIN_SIZE,
            height=_WIN_SIZE,
            bg=_TRANSPARENT_COLOR,
            highlightthickness=0,
            bd=0,
        )
        canvas.pack()
        # High-visibility outer ring (readable on both white PPT and dark terminal).
        outer_halo = canvas.create_oval(
            _HALF - 18, _HALF - 18, _HALF + 18, _HALF + 18,
            outline="#00F0FF", width=3,
        )
        # Expanding bright coral ripple on clicks / drags.
        ripple = canvas.create_oval(
            _HALF - 14, _HALF - 14, _HALF + 14, _HALF + 14,
            outline="#FF2E63", width=4, state="hidden",
        )
        # Bold pointer arrow anchored right at (_HALF, _HALF).
        center_dot = canvas.create_polygon(
            _HALF, _HALF,
            _HALF, _HALF + 28,
            _HALF + 8, _HALF + 21,
            _HALF + 14, _HALF + 32,
            _HALF + 19, _HALF + 29,
            _HALF + 13, _HALF + 18,
            _HALF + 22, _HALF + 18,
            fill="#00F0FF", outline="#FFFFFF", width=2,
        )
        badge = canvas.create_text(
            _HALF + 24, _HALF - 20,
            text="", fill="#FF2E63", font=("Segoe UI", 10, "bold"), state="hidden",
        )
        return canvas, outer_halo, center_dot, ripple, badge

    def show_move(self, px: int, py: int) -> None:
        if self.enabled:
            self._queue.put(("move", int(px), int(py), ""))

    def show_click(self, px: int, py: int, label: str = "L") -> None:
        if self.enabled:
            self._queue.put(("click", int(px), int(py), label))

    @staticmethod
    def _apply_win32_styles(root: tk.Tk) -> None:
        try:
            root.update_idletasks()
            user32 = ctypes.windll.user32
            # tk.Tk().winfo_id() returns the client HWND; parent is the top-level HWND.
            hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            new_style = (
                ex_style
                | WS_EX_LAYERED
                | WS_EX_TRANSPARENT
                | WS_EX_TOPMOST
                | WS_EX_TOOLWINDOW
                | WS_EX_NOACTIVATE
            )
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
            # Exclude from dxcam capture on Windows 10 2004+ / Windows 11.
            try:
                user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass
        except Exception:
            pass

    def _run_tk(self) -> None:
        try:
            root = tk.Tk()
        except Exception:
            self._ready.set()
            return

        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", _TRANSPARENT_COLOR)
        root.configure(bg=_TRANSPARENT_COLOR)
        root.geometry(f"{_WIN_SIZE}x{_WIN_SIZE}+-200+-200")

        canvas = tk.Canvas(
            root,
            width=_WIN_SIZE,
            height=_WIN_SIZE,
            bg=_TRANSPARENT_COLOR,
            highlightthickness=0,
            bd=0,
        )
        canvas.pack()

        # Subtle static cursor crosshair + center dot (always visible at last point).
        outer_halo = canvas.create_oval(
            _HALF - 11, _HALF - 11, _HALF + 11, _HALF + 11,
            outline="#00E5FF", width=2,
        )
        center_dot = canvas.create_oval(
            _HALF - 4, _HALF - 4, _HALF + 4, _HALF + 4,
            fill="#FF3B5C", outline="#FFFFFF", width=1,
        )
        # Expanding ripple ring shown on click events.
        ripple = canvas.create_oval(
            _HALF - 12, _HALF - 12, _HALF + 12, _HALF + 12,
            outline="#FF3B5C", width=3, state="hidden",
        )
        badge = canvas.create_text(
            _HALF + 16, _HALF - 16,
            text="", fill="#FF3B5C", font=("Segoe UI", 10, "bold"), state="hidden",
        )

        self._apply_win32_styles(root)
        self._ready.set()

        ripple_start: Optional[float] = None
        ripple_duration = 0.45

        def _tick() -> None:
            nonlocal ripple_start
            if self._stop_flag.is_set():
                root.quit()
                return

            while True:
                try:
                    kind, px, py, label = self._queue.get_nowait()
                except queue.Empty:
                    break
                if kind == "quit":
                    root.quit()
                    return
                root.geometry(f"{_WIN_SIZE}x{_WIN_SIZE}+{px - _HALF}+{py - _HALF}")
                if kind == "click":
                    ripple_start = time.perf_counter()
                    canvas.itemconfig(outer_halo, outline="#FF3B5C")
                    canvas.itemconfig(center_dot, fill="#FFEB3B")
                    canvas.itemconfig(ripple, state="normal")
                    canvas.itemconfig(badge, text=label, state="normal")

            if ripple_start is not None:
                progress = (time.perf_counter() - ripple_start) / ripple_duration
                if progress >= 1.0:
                    canvas.itemconfig(ripple, state="hidden")
                    canvas.itemconfig(badge, state="hidden")
                    canvas.itemconfig(outer_halo, outline="#00E5FF")
                    canvas.itemconfig(center_dot, fill="#FF3B5C")
                    ripple_start = None
                else:
                    r = 10 + progress * 34
                    w = max(1, int(round(4 * (1.0 - progress))))
                    canvas.coords(ripple, _HALF - r, _HALF - r, _HALF + r, _HALF + r)
                    canvas.itemconfig(ripple, width=w)

            root.after(16, _tick)

        root.after(16, _tick)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            try:
                root.destroy()
            except Exception:
                pass
            del canvas, outer_halo, center_dot, ripple, badge, _tick, root
