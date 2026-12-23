"""Sleek Skydive-style compact icon floating HUD for Skyglide."""

from __future__ import annotations

import asyncio
import ctypes
import queue
import threading
import tkinter as tk
from typing import Any, Optional

from core.agent import DEFAULT_MODEL, RunSummary, SkyglideAgent
from core.executor import enable_dpi_awareness, get_screen_size
from core.overlay import VirtualCursorOverlay
from core.safety import STOP_EVENT

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WDA_EXCLUDEFROMCAPTURE = 0x00000011

_BG = "#111318"
_SURFACE = "#1A1D24"
_BORDER = "#2B313C"
_TEXT = "#EEF2F7"
_MUTED = "#7D8798"
_ACCENT = "#00E0FF"
_GREEN = "#22C55E"
_RED = "#FF4D6A"
_AMBER = "#FBBF24"


def _short_action(actions: list[dict[str, Any]]) -> str:
    if not actions:
        return "✓?"
    first = actions[0].get("type", "?")
    if len(actions) == 1:
        return str(first)
    return f"{first} ×{len(actions)}"


class SkyglideHUD:
    """Compact always-on-top pill bar excluded from DXGI screen capture."""

    def __init__(
        self,
        default_model: str = DEFAULT_MODEL,
        max_steps: int = 30,
        action_delay_ms: float = 90.0,
        show_cursor: bool = True,
    ) -> None:
        enable_dpi_awareness()
        self.model = default_model
        self.max_steps = max_steps
        self.action_delay_ms = action_delay_ms
        self.show_cursor = show_cursor

        self._events: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        self._worker: Optional[threading.Thread] = None
        self._running = False
        self._log_expanded = False
        self._drag_offset = (0, 0)

        self.root = tk.Tk()
        self.root.title("Skyglide")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.94)
        self.root.configure(bg=_BORDER)

        self._width = 560
        self._collapsed_h = 56
        self._expanded_h = 186
        sw, sh = get_screen_size()
        x = max(16, (sw - self._width) // 2)
        y = max(16, sh - self._collapsed_h - 80)
        self.root.geometry(f"{self._width}x{self._collapsed_h}+{x}+{y}")

        self._build_ui()
        self._apply_win32_attrs()
        # Share the single Tk interpreter with VirtualCursorOverlay (zero Tcl crash).
        self._overlay = VirtualCursorOverlay(enabled=self.show_cursor, master=self.root)
        self.root.after(40, self._poll_events)

    def _apply_win32_attrs(self) -> None:
        try:
            self.root.update_idletasks()
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_TOPMOST | WS_EX_TOOLWINDOW)
            try:
                user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass
        except Exception:
            pass

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=_BG, padx=8, pady=5)
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        # Single compact icon pill row
        bar = tk.Frame(outer, bg=_BG)
        bar.pack(fill="x")

        # Drag handle + live glowing status dot
        self.dot_canvas = tk.Canvas(bar, width=16, height=28, bg=_BG, highlightthickness=0, cursor="fleur")
        self.dot_canvas.pack(side="left", padx=(0, 4))
        self.dot = self.dot_canvas.create_oval(3, 9, 13, 19, fill=_MUTED, outline="")
        self.dot_canvas.bind("<ButtonPress-1>", self._start_drag)
        self.dot_canvas.bind("<B1-Motion>", self._on_drag)

        # Input box (small base width prevents clipping rightmost buttons under high DPI)
        self.entry = tk.Entry(
            bar,
            width=12,
            bg=_SURFACE,
            fg=_TEXT,
            insertbackground=_ACCENT,
            relief="flat",
            font=("Segoe UI", 10),
            bd=4,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=1)
        self.entry.bind("<Return>", lambda _e: self._on_run())
        self.entry.focus_set()

        # Icon buttons: model toggle, run, stop, log toggle, close
        self.model_btn = tk.Button(
            bar,
            text=self._model_icon(),
            command=self._toggle_model,
            bg=_SURFACE,
            fg=_AMBER,
            activebackground=_BORDER,
            activeforeground=_TEXT,
            relief="flat",
            font=("Segoe UI Emoji", 10),
            width=2,
            cursor="hand2",
            bd=0,
        )
        self.model_btn.pack(side="left", padx=(5, 0), ipady=2)

        self.run_btn = tk.Button(
            bar,
            text="▶",
            command=self._on_run,
            bg=_ACCENT,
            fg="#090B10",
            activebackground="#4CE8FF",
            activeforeground="#090B10",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            width=3,
            cursor="hand2",
            bd=0,
        )
        self.run_btn.pack(side="left", padx=(4, 0), ipady=3)

        self.stop_btn = tk.Button(
            bar,
            text="■",
            command=self._on_stop,
            bg=_SURFACE,
            fg=_RED,
            activebackground=_RED,
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            width=3,
            state="disabled",
            cursor="hand2",
            bd=0,
        )
        self.stop_btn.pack(side="left", padx=(4, 0), ipady=3)

        self.log_btn = tk.Button(
            bar,
            text="▾",
            command=self._toggle_log,
            bg=_BG,
            fg=_MUTED,
            activebackground=_SURFACE,
            activeforeground=_TEXT,
            relief="flat",
            font=("Segoe UI", 10),
            width=2,
            cursor="hand2",
            bd=0,
        )
        self.log_btn.pack(side="left", padx=(3, 0))

        close_btn = tk.Button(
            bar,
            text="✕",
            command=self._on_close,
            bg=_SURFACE,
            fg=_RED,
            activebackground=_RED,
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            width=2,
            cursor="hand2",
            bd=0,
        )
        close_btn.pack(side="left", padx=(3, 0), ipady=2)

        # Ultra-thin status ticker line
        self.status_var = tk.StringVar(value="就绪 · ⚡ Live · 双击 Esc 急停")
        status_lbl = tk.Label(
            outer,
            textvariable=self.status_var,
            bg=_BG,
            fg=_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            cursor="fleur",
        )
        status_lbl.pack(fill="x", padx=(20, 4), pady=(1, 0))
        status_lbl.bind("<ButtonPress-1>", self._start_drag)
        status_lbl.bind("<B1-Motion>", self._on_drag)

        # Collapsible log drawer (collapsed by default)
        self.log_frame = tk.Frame(outer, bg=_SURFACE, bd=0)
        self.log_text = tk.Text(
            self.log_frame,
            bg=_SURFACE,
            fg="#B8C2D4",
            relief="flat",
            font=("Consolas", 8),
            wrap="word",
            padx=6,
            pady=4,
            state="disabled",
            highlightthickness=0,
        )
        self.log_text.pack(fill="both", expand=True)

    def _model_icon(self) -> str:
        return "⚡" if "live" in self.model.lower() else "🎯"

    def _toggle_model(self) -> None:
        if self._running:
            return
        if "live" in self.model.lower():
            self.model = "gemini-4-hydrogen"
            self.status_var.set("🎯 精准模式 (gemini-4-hydrogen)")
        else:
            self.model = "gemini-4-live"
            self.status_var.set("⚡ 极速模式 (gemini-4-live)")
        self.model_btn.configure(text=self._model_icon())

    def _start_drag(self, event: tk.Event[Any]) -> None:
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag(self, event: tk.Event[Any]) -> None:
        self.root.geometry(f"+{event.x_root - self._drag_offset[0]}+{event.y_root - self._drag_offset[1]}")

    def _toggle_log(self) -> None:
        self._log_expanded = not self._log_expanded
        x, y = self.root.winfo_x(), self.root.winfo_y()
        if self._log_expanded:
            self.log_frame.pack(fill="both", expand=True, pady=(4, 0))
            self.log_btn.configure(text="▴")
            self.root.geometry(f"{self._width}x{self._expanded_h}+{x}+{y}")
        else:
            self.log_frame.pack_forget()
            self.log_btn.configure(text="▾")
            self.root.geometry(f"{self._width}x{self._collapsed_h}+{x}+{y}")

    def _set_dot(self, color: str) -> None:
        self.dot_canvas.itemconfig(self.dot, fill=color)

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_run(self) -> None:
        if self._running:
            return
        goal = self.entry.get().strip()
        if not goal:
            self.status_var.set("请先输入指令")
            return
        model = self.model
        self._running = True
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self._set_dot(_AMBER)
        self.status_var.set(f"连接中 · {self._model_icon()} {model}")
        self._append_log(f"▶ {goal} ({model})")

        def _worker() -> None:
            agent: Optional[SkyglideAgent] = None
            try:
                agent = SkyglideAgent(
                    model=model,
                    transport="auto",
                    max_steps=self.max_steps,
                    action_interval_ms=self.action_delay_ms,
                    show_cursor=self.show_cursor,
                    overlay=self._overlay,
                    on_event=lambda ev: self._events.put(ev),
                    verbose=True,
                )
                summary = asyncio.run(agent.run(goal))
                self._events.put({"type": "done", "summary": summary})
            except Exception as exc:
                self._events.put({"type": "error", "message": str(exc)})
            finally:
                if agent is not None:
                    agent.close()

        self._worker = threading.Thread(target=_worker, name="SkyglideAgentWorker", daemon=True)
        self._worker.start()

    def _on_stop(self) -> None:
        if not self._running:
            return
        STOP_EVENT.set()
        self.status_var.set("急停中…")
        self._set_dot(_RED)

    def _on_close(self) -> None:
        STOP_EVENT.set()
        self._overlay.stop()
        self.root.destroy()

    def _poll_events(self) -> None:
        while True:
            try:
                ev = self._events.get_nowait()
            except queue.Empty:
                break
            etype = ev.get("type")
            if etype == "status":
                self.status_var.set(str(ev.get("text", "")))
                state = ev.get("state", "running")
                self._set_dot(
                    _GREEN if state == "done" else (_RED if state in ("error", "aborted") else _AMBER)
                )
            elif etype == "plan":
                total = ev.get("total", 0)
                steps = ev.get("steps") or []
                self.status_var.set(f"主线已拆解 · 共 {total} 步")
                self._append_log("主线: " + " → ".join(f"S{i+1}:{t}" for i, t in enumerate(steps)))
            elif etype == "step":
                st = ev.get("state", "running")
                self.status_var.set(str(ev.get("text", "")))
                if st == "cache":
                    self._set_dot(_GREEN)
                    self._append_log(f"⚡ {ev.get('text', '')}")
                elif st == "recover":
                    self._set_dot(_AMBER)
                    self._append_log(f"↻ {ev.get('text', '')}")
                elif st == "verify":
                    self._set_dot(_ACCENT)
                else:
                    self._set_dot(_ACCENT)
            elif etype == "round":
                r = ev["round"]
                llm_ms = ev["llm_ms"]
                actions = ev.get("actions") or []
                step_label = ev.get("step", f"#{r}")
                self._set_dot(_ACCENT)
                short = _short_action(actions)
                self.status_var.set(f"{step_label} · {llm_ms/1000:.1f}s · {short}")
                self._append_log(f"[#{r} {step_label}] LLM {llm_ms:.0f}ms | {actions}")
            elif etype == "metrics":
                exec_ms = ev.get("exec_ms", 0.0)
                screen_ms = ev.get("screen_ms", 0.0)
                roi_tag = " | ROI" if ev.get("roi") else ""
                self._set_dot(_AMBER)
                self._append_log(f"    exec {exec_ms:.0f}ms | diff {screen_ms:.0f}ms{roi_tag}")
            elif etype == "done":
                summary: RunSummary = ev["summary"]
                self._running = False
                self.run_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                if summary.completed:
                    self._set_dot(_GREEN)
                    label = "✓ 已完成"
                elif summary.aborted:
                    self._set_dot(_RED)
                    label = "■ 已急停"
                else:
                    self._set_dot(_AMBER)
                    label = "! 未完成"
                cache_part = f" · ⚡{summary.cache_hits}" if summary.cache_hits else ""
                step_part = (
                    f" · {summary.steps_done}/{summary.steps_total}"
                    if summary.steps_total
                    else ""
                )
                msg = f"{label}{step_part}{cache_part} · {summary.total_ms/1000:.1f}s"
                self.status_var.set(msg)
                self._append_log(msg)
            elif etype == "error":
                self._running = False
                self.run_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                self._set_dot(_RED)
                err = str(ev.get("message", "未知错误"))
                self.status_var.set(f"✖ {err[:48]}")
                self._append_log(f"✖ {err}")

        self.root.after(40, self._poll_events)

    def run(self) -> None:
        self.root.mainloop()
