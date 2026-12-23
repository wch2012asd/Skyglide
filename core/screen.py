"""Fast DXGI screen capture, dynamic frame-diff debouncing, and JPEG encoding."""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np
from PIL import Image

try:
    import dxcam
except ImportError as exc:  # pragma: no cover - runtime dependency check
    dxcam = None  # type: ignore[assignment]
    _DXCAM_IMPORT_ERROR = exc
else:
    _DXCAM_IMPORT_ERROR = None


@dataclass(slots=True)
class CaptureResult:
    """Encoded screenshot payload (full or ROI crop) and timing diagnostics."""

    jpeg_bytes: bytes
    width: int
    height: int
    debounce_ms: float
    encode_ms: float
    changed: bool
    timed_out: bool
    is_roi: bool = False
    roi_bbox: tuple[float, float, float, float] = (0.0, 0.0, 1000.0, 1000.0)
    roi_area_ratio: float = 1.0


def map_roi_to_full(
    lx: float,
    ly: float,
    roi_bbox: tuple[float, float, float, float],
) -> tuple[float, float]:
    """Map local 0..1000 coordinates inside an ROI crop back to full-screen 0..1000."""
    x1, y1, x2, y2 = roi_bbox
    fx = x1 + (max(0.0, min(1000.0, float(lx))) / 1000.0) * max(0.0, x2 - x1)
    fy = y1 + (max(0.0, min(1000.0, float(ly))) / 1000.0) * max(0.0, y2 - y1)
    return max(0.0, min(1000.0, fx)), max(0.0, min(1000.0, fy))


class FastScreen:
    """Low-latency DXGI screen grabber with frame-diff stability debouncing."""

    def __init__(
        self,
        max_width: int = 1280,
        jpeg_quality: int = 75,
        output_idx: int = 0,
        stable_ms: float = 250.0,
        max_wait_ms: float = 1200.0,
        poll_interval_ms: float = 20.0,
        change_threshold: float = 2.5,
        stable_threshold: float = 1.0,
        thumb_target_width: int = 160,
        verbose: bool = True,
    ) -> None:
        if dxcam is None:
            raise RuntimeError(
                "未安装 dxcam，请先执行: pip install -r requirements.txt"
            ) from _DXCAM_IMPORT_ERROR

        self.max_width = max_width
        self.jpeg_quality = jpeg_quality
        self.stable_s = stable_ms / 1000.0
        self.max_wait_s = max_wait_ms / 1000.0
        self.poll_interval_s = poll_interval_ms / 1000.0
        self.change_threshold = change_threshold
        self.stable_threshold = stable_threshold
        self.thumb_target_width = thumb_target_width
        self.verbose = verbose

        self._camera = dxcam.create(output_idx=output_idx, output_color="RGB")
        self._last_frame: Optional[np.ndarray] = None
        self._lock = threading.Lock()

    def close(self) -> None:
        """Release underlying DXGI camera resources."""
        with self._lock:
            if self._camera is not None:
                try:
                    self._camera.release()
                except Exception:
                    pass
                self._camera = None

    def grab_frame(self, retries: int = 20, retry_delay_s: float = 0.01) -> np.ndarray:
        """Grab a fresh RGB frame via DXGI, tolerating occasional None frames.

        DXGI Desktop Duplication returns None when no desktop region changed
        since the previous grab; when a cached frame exists we return it
        immediately, otherwise we retry until the first frame arrives.
        """
        with self._lock:
            if self._camera is None:
                raise RuntimeError("FastScreen 已被关闭，无法继续抓屏。")

            for attempt in range(retries):
                frame = self._camera.grab()
                if frame is not None:
                    self._last_frame = frame
                    return frame
                if self._last_frame is not None:
                    return self._last_frame
                if attempt < retries - 1:
                    time.sleep(retry_delay_s)

            raise RuntimeError("DXGI 抓屏连续返回 None，请确认屏幕处于解锁/激活状态。")

    def _downsample_gray(self, frame: np.ndarray) -> np.ndarray:
        """Fast strided grayscale thumbnail for sub-millisecond frame diffing."""
        step = max(1, frame.shape[1] // self.thumb_target_width)
        small = frame[::step, ::step, :3]
        # Fast integer-friendly RGB -> luma approximation as float32
        return (
            0.299 * small[:, :, 0]
            + 0.587 * small[:, :, 1]
            + 0.114 * small[:, :, 2]
        ).astype(np.float32)

    @staticmethod
    def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
        return float(np.mean(np.abs(a - b)))

    @staticmethod
    def compute_roi_bbox(
        baseline_thumb: np.ndarray,
        curr_thumb: np.ndarray,
        full_w: int,
        full_h: int,
        pixel_threshold: float = 12.0,
        padding_px: int = 48,
        max_area_ratio: float = 0.35,
    ) -> tuple[bool, tuple[int, int, int, int], tuple[float, float, float, float], float]:
        """Compute changed dirty-region bounding box in pixel & normalized 0..1000 coords.

        Returns `(use_roi, (px1, py1, px2, py2), (nx1, ny1, nx2, ny2), area_ratio)`.
        """
        diff = np.abs(curr_thumb - baseline_thumb)
        ys, xs = np.where(diff > pixel_threshold)
        if xs.size == 0 or ys.size == 0:
            return False, (0, 0, full_w, full_h), (0.0, 0.0, 1000.0, 1000.0), 0.0

        th, tw = baseline_thumb.shape[:2]
        scale_x = full_w / max(1, tw)
        scale_y = full_h / max(1, th)

        px1 = max(0, int(xs.min() * scale_x) - padding_px)
        py1 = max(0, int(ys.min() * scale_y) - padding_px)
        px2 = min(full_w, int((xs.max() + 1) * scale_x) + padding_px)
        py2 = min(full_h, int((ys.max() + 1) * scale_y) + padding_px)

        area_ratio = ((px2 - px1) * (py2 - py1)) / max(1.0, float(full_w * full_h))
        nx1 = (px1 / max(1, full_w)) * 1000.0
        ny1 = (py1 / max(1, full_h)) * 1000.0
        nx2 = (px2 / max(1, full_w)) * 1000.0
        ny2 = (py2 / max(1, full_h)) * 1000.0

        use_roi = area_ratio < max_area_ratio
        return use_roi, (px1, py1, px2, py2), (nx1, ny1, nx2, ny2), area_ratio

    def encode_jpeg(
        self,
        frame: np.ndarray,
        crop_box: Optional[tuple[int, int, int, int]] = None,
    ) -> tuple[bytes, int, int, float]:
        """Optionally crop to ROI, resize proportionally to max_width, and encode JPEG."""
        t0 = time.perf_counter()
        image = Image.fromarray(frame, mode="RGB")
        if crop_box is not None:
            image = image.crop(crop_box)
        orig_w, orig_h = image.size
        if orig_w > self.max_width:
            scale = self.max_width / orig_w
            new_w = self.max_width
            new_h = max(1, int(round(orig_h * scale)))
            image = image.resize((new_w, new_h), Image.Resampling.BILINEAR)
        else:
            new_w, new_h = orig_w, orig_h

        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=self.jpeg_quality, optimize=False)
        encode_ms = (time.perf_counter() - t0) * 1000.0
        return buf.getvalue(), new_w, new_h, encode_ms

    def capture_now(self) -> CaptureResult:
        """Capture the current frame immediately without debouncing."""
        frame = self.grab_frame()
        jpeg_bytes, w, h, encode_ms = self.encode_jpeg(frame)
        if self.verbose:
            print(
                f"[Screen] 首帧抓取: {w}x{h} ({len(jpeg_bytes) / 1024:.1f} KB, "
                f"编码 {encode_ms:.0f}ms)"
            )
        return CaptureResult(
            jpeg_bytes=jpeg_bytes,
            width=w,
            height=h,
            debounce_ms=0.0,
            encode_ms=encode_ms,
            changed=True,
            timed_out=False,
        )

    def snapshot_baseline(self) -> np.ndarray:
        """Capture a downsampled baseline thumbnail before executing actions."""
        frame = self.grab_frame()
        return self._downsample_gray(frame)

    def wait_and_capture(
        self,
        baseline_thumb: Optional[np.ndarray] = None,
        stop_event: Optional[threading.Event] = None,
        prefer_roi: bool = False,
        roi_max_area_ratio: float = 0.35,
    ) -> CaptureResult:
        """Wait for screen change + stability debounce, then encode full or ROI frame.

        Stop conditions:
        1. `stop_event` is set -> return immediately with latest frame.
        2. Frame changed relative to `baseline_thumb` AND stayed stable
           (frame-to-frame diff <= `stable_threshold`) for >= `stable_ms`.
        3. Hard timeout `max_wait_ms` (1.2s) elapsed.
        """
        t_start = time.perf_counter()
        if baseline_thumb is None:
            baseline_thumb = self._downsample_gray(self.grab_frame())

        prev_thumb = baseline_thumb
        saw_change = False
        stable_since: Optional[float] = None
        timed_out = False
        latest_frame = self._last_frame
        latest_thumb = baseline_thumb

        while True:
            if stop_event is not None and stop_event.is_set():
                break

            now = time.perf_counter()
            elapsed = now - t_start
            if elapsed >= self.max_wait_s:
                timed_out = True
                break

            frame = self.grab_frame()
            latest_frame = frame
            curr_thumb = self._downsample_gray(frame)
            latest_thumb = curr_thumb

            if not saw_change:
                diff_from_base = self._mean_abs_diff(curr_thumb, baseline_thumb)
                if diff_from_base >= self.change_threshold:
                    saw_change = True
                    stable_since = now
            else:
                diff_from_prev = self._mean_abs_diff(curr_thumb, prev_thumb)
                if diff_from_prev <= self.stable_threshold:
                    if stable_since is None:
                        stable_since = now
                    elif (now - stable_since) >= self.stable_s:
                        break
                else:
                    stable_since = None

            prev_thumb = curr_thumb
            remaining = self.max_wait_s - (time.perf_counter() - t_start)
            if remaining <= 0:
                timed_out = True
                break
            time.sleep(min(self.poll_interval_s, remaining))

        debounce_ms = (time.perf_counter() - t_start) * 1000.0
        if latest_frame is None:
            latest_frame = self.grab_frame()
            latest_thumb = self._downsample_gray(latest_frame)

        full_h, full_w = latest_frame.shape[:2]
        is_roi = False
        roi_bbox = (0.0, 0.0, 1000.0, 1000.0)
        area_ratio = 1.0
        crop_box: Optional[tuple[int, int, int, int]] = None

        if prefer_roi and saw_change:
            use_roi, px_box, norm_box, ratio = self.compute_roi_bbox(
                baseline_thumb,
                latest_thumb,
                full_w=full_w,
                full_h=full_h,
                max_area_ratio=roi_max_area_ratio,
            )
            area_ratio = ratio
            if use_roi:
                is_roi = True
                crop_box = px_box
                roi_bbox = norm_box

        jpeg_bytes, w, h, encode_ms = self.encode_jpeg(latest_frame, crop_box=crop_box)
        if self.verbose:
            reason = (
                "变化后稳定"
                if saw_change and not timed_out
                else ("超时强制采样" if timed_out else "急停中断")
            )
            tag = f"ROI {area_ratio*100:.0f}%" if is_roi else "全屏"
            print(
                f"[Screen] 防抖耗时: {debounce_ms:.0f}ms ({reason}) | {tag} "
                f"{w}x{h} ({len(jpeg_bytes) / 1024:.1f} KB, 编码 {encode_ms:.0f}ms)"
            )

        return CaptureResult(
            jpeg_bytes=jpeg_bytes,
            width=w,
            height=h,
            debounce_ms=debounce_ms,
            encode_ms=encode_ms,
            changed=saw_change,
            timed_out=timed_out,
            is_roi=is_roi,
            roi_bbox=roi_bbox,
            roi_area_ratio=area_ratio,
        )
