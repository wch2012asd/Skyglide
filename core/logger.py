"""Timestamped file + console logger for Skyglide debugging."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
from typing import Optional

DEFAULT_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


class RunLogger:
    """Writes structured run logs to both stdout and a UTF-8 log file."""

    def __init__(self, log_dir: Path | str = DEFAULT_LOG_DIR, verbose: bool = True) -> None:
        self.log_dir = Path(log_dir)
        self.verbose = verbose
        self._lock = threading.Lock()
        self._fh: Optional[object] = None
        self.path: Optional[Path] = None

    def open(self) -> Path:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.path = self.log_dir / f"skyglide_{stamp}.log"
        self._fh = self.path.open("w", encoding="utf-8", buffering=1)
        return self.path

    def log(self, message: str, console: Optional[bool] = None) -> None:
        show = self.verbose if console is None else console
        if show:
            print(message)
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.write(f"[{ts}] {message}\n")  # type: ignore[union-attr]
                except Exception:
                    pass

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()  # type: ignore[union-attr]
                except Exception:
                    pass
                self._fh = None
