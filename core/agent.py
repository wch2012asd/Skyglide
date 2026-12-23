"""Skyglide V0.2 mainline agent: Planner + Dual-layer Cache + Single-Step Loop + ROI Verify."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import json
import os
import threading
import time
from typing import Any, Callable, Literal, Optional

from google import genai
from google.genai import types

from core.cache import (
    SkyglideCache,
    focus_window_by_exe,
    get_foreground_process_name,
    resolve_app_exes,
)
from core.executor import ActionExecutor
from core.logger import RunLogger
from core.overlay import VirtualCursorOverlay
from core.planner import PlanStep, TaskPlan, create_task_plan
from core.safety import STOP_EVENT, EmergencyStopListener
from core.screen import CaptureResult, FastScreen

DEFAULT_MODEL = "gemini-4-hydrogen"
TransportMode = Literal["auto", "interactions", "live"]

ACTOR_SYSTEM_PROMPT = """你是 Skyglide V0.2 的原子步骤执行器（Actor）。
引擎已经把任务拆解成主线步骤 `[S1..SN]`，并严格掌握完成权限。
你当前**只需要完成指定的当前主线步骤 `Si`**，不要提前跨步骤盲猜！

严格规则：
1. 所有坐标使用 **0~1000 归一化坐标系**（左上角 0,0，右下角 1000,1000）。
2. **严禁盲猜长脚本**：
   - 普通点击/拖拽步骤：**每次只输出 1 个原子动作**（最多在点击后跟 1 个确定性键，如 `click` 后按 `enter`）。
   - 启动应用（`launch`）步骤：允许 `Win+R` → `type("程序名")` → `key("enter")`（最多 3 步）。
   - 画图形请使用 `drag`（`x1, y1, x2, y2`）。
3. 如果当前步骤已经明显完成（无需再操作），请将 `actions` 设为空数组 `[]` 且 `step_done=true`。
4. 如果你点击的是某个稳定 UI 控件（例如工具栏“形状”、“动画”、“出现”），可在 `cache_key` 填入简短稳定标识（如 `ppt:tab:animations`），方便下次直接缓存加速。
5. 直接调用 `execute_step`，不要输出多余解释。"""

VERIFY_SYSTEM_PROMPT = """你是 Skyglide V0.2 的视觉验收器（Verifier）。
请严格对照“期望结果”检查当前截图（可能是变化区域 ROI 局部图或全屏图）。
只返回合法 JSON：`{"passed": true/false, "reason": "不超过20字的客观证据"}`。
规则：
- 若期望要求多个对象或编号（如 3 个图形 + 动画编号 1、2、3），必须亲眼数清全部出现才算 `passed: true`。
- 拿不准、只看到部分、或者明显点偏时，一律返回 `passed: false` 并说明缺什么。"""

STEP_TOOL_INTERACTION: dict[str, Any] = {
    "type": "function",
    "name": "execute_step",
    "description": "执行当前主线步骤所需的单个原子键鼠动作。",
    "parameters": {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "description": "要执行的原子动作（普通步骤 1 个；launch 步骤最多 3 个；已完成可为空）。",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {
                            "type": "string",
                            "enum": [
                                "click",
                                "double_click",
                                "right_click",
                                "drag",
                                "type",
                                "key",
                                "hotkey",
                                "scroll",
                            ],
                        },
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "x1": {"type": "number"},
                        "y1": {"type": "number"},
                        "x2": {"type": "number"},
                        "y2": {"type": "number"},
                        "button": {"type": "string"},
                        "text": {"type": "string"},
                        "key": {"type": "string"},
                        "keys": {"type": "array", "items": {"type": "string"}},
                        "dy": {"type": "number"},
                    },
                    "required": ["type"],
                },
            },
            "intent": {
                "type": "string",
                "description": "一句话说明本动作的目的。",
            },
            "cache_key": {
                "type": "string",
                "description": "可选：稳定控件或应用启动缓存键。",
            },
            "step_done": {
                "type": "boolean",
                "description": "若当前步骤已达成无需再动作，设为 true。",
            },
        },
        "required": ["actions", "intent", "step_done"],
    },
}

STEP_TOOL_LIVE = types.FunctionDeclaration(
    name="execute_step",
    description="执行当前主线步骤所需的单个原子键鼠动作。",
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "actions": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "type": types.Schema(
                            type=types.Type.STRING,
                            enum=[
                                "click",
                                "double_click",
                                "right_click",
                                "drag",
                                "type",
                                "key",
                                "hotkey",
                                "scroll",
                            ],
                        ),
                        "x": types.Schema(type=types.Type.NUMBER),
                        "y": types.Schema(type=types.Type.NUMBER),
                        "x1": types.Schema(type=types.Type.NUMBER),
                        "y1": types.Schema(type=types.Type.NUMBER),
                        "x2": types.Schema(type=types.Type.NUMBER),
                        "y2": types.Schema(type=types.Type.NUMBER),
                        "button": types.Schema(type=types.Type.STRING),
                        "text": types.Schema(type=types.Type.STRING),
                        "key": types.Schema(type=types.Type.STRING),
                        "keys": types.Schema(
                            type=types.Type.ARRAY,
                            items=types.Schema(type=types.Type.STRING),
                        ),
                        "dy": types.Schema(type=types.Type.NUMBER),
                    },
                    required=["type"],
                ),
            ),
            "intent": types.Schema(type=types.Type.STRING),
            "cache_key": types.Schema(type=types.Type.STRING),
            "step_done": types.Schema(type=types.Type.BOOLEAN),
        },
        required=["actions", "intent", "step_done"],
    ),
)


@dataclass(slots=True)
class RoundMetric:
    """Per-round latency metrics."""

    round_idx: int
    llm_ms: float
    exec_ms: float
    screen_ms: float
    action_count: int
    done: bool = False
    cache_hit: bool = False
    roi_used: bool = False


@dataclass(slots=True)
class RunSummary:
    """Overall run statistics returned after agent exits."""

    goal: str
    completed: bool
    aborted: bool
    total_ms: float
    cache_hits: int = 0
    steps_done: int = 0
    steps_total: int = 0
    rounds: list[RoundMetric] = field(default_factory=list)


def get_api_key() -> str:
    """Read GEMINI_API_KEY from environment with a friendly error message."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "未检测到环境变量 GEMINI_API_KEY。\n"
            "请在终端中先设置后再运行：\n"
            '  PowerShell: $env:GEMINI_API_KEY="你的密钥"\n'
            '  CMD:        set GEMINI_API_KEY=你的密钥'
        )
    return api_key


def _extract_json_dict(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


class SkyglideAgent:
    """Skyglide V0.2 agent: mainline planner, dual-layer cache, ROI verify & recover."""

    def __init__(
        self,
        model: Optional[str] = None,
        transport: TransportMode = "auto",
        max_steps: int = 35,
        action_interval_ms: float = 90.0,
        max_width: int = 1280,
        jpeg_quality: int = 75,
        stable_ms: float = 250.0,
        max_wait_ms: float = 1200.0,
        show_cursor: bool = True,
        overlay: Optional[VirtualCursorOverlay] = None,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
        stop_event: threading.Event = STOP_EVENT,
        verbose: bool = True,
    ) -> None:
        self.api_key = get_api_key()
        self.model = (model or os.environ.get("SKYGLIDE_MODEL") or DEFAULT_MODEL).strip()
        self.planner_model = "gemini-4-hydrogen"
        self.transport = self._resolve_transport(transport, self.model)
        self.max_steps = max_steps
        self.stop_event = stop_event
        self.on_event = on_event
        self.verbose = verbose

        self.cache = SkyglideCache()
        self.logger = RunLogger(verbose=verbose)
        self.overlay = overlay if overlay is not None else VirtualCursorOverlay(enabled=show_cursor)
        self.screen = FastScreen(
            max_width=max_width,
            jpeg_quality=jpeg_quality,
            stable_ms=stable_ms,
            max_wait_ms=max_wait_ms,
            verbose=verbose,
        )
        self.executor = ActionExecutor(
            action_interval_ms=action_interval_ms,
            overlay=self.overlay,
            verbose=verbose,
        )
        self.client = genai.Client(
            api_key=self.api_key,
            http_options={"api_version": "v1beta"},
        )

    @staticmethod
    def _resolve_transport(transport: TransportMode, model: str) -> Literal["interactions", "live"]:
        if transport in ("interactions", "live"):
            return transport
        return "live" if "live" in model.lower() else "interactions"

    def _log(self, msg: str) -> None:
        self.logger.log(msg)

    def close(self) -> None:
        self.overlay.stop()
        self.screen.close()
        self.logger.close()

    def _emit(self, event: dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:
                pass

    async def _watch_stop_event(self, main_task: asyncio.Task[Any]) -> None:
        while not main_task.done():
            if self.stop_event.is_set():
                main_task.cancel()
                return
            await asyncio.sleep(0.03)

    async def _decide_step_interactions(
        self,
        prompt: str,
        capture: CaptureResult,
    ) -> tuple[list[dict[str, Any]], str, Optional[str], bool, float]:
        t0 = time.perf_counter()
        img_b64 = base64.b64encode(capture.jpeg_bytes).decode("ascii")
        interaction = await self.client.aio.interactions.create(
            model=self.model,
            system_instruction=ACTOR_SYSTEM_PROMPT,
            input=[
                {"type": "text", "text": prompt},
                {"type": "image", "mime_type": "image/jpeg", "data": img_b64},
            ],
            tools=[STEP_TOOL_INTERACTION],
            generation_config={"thinking_level": "low"},
        )
        llm_ms = (time.perf_counter() - t0) * 1000.0
        steps = list(getattr(interaction, "steps", None) or [])
        tool_calls = [s for s in steps if getattr(s, "type", None) == "function_call"]
        if not tool_calls:
            return [], "", None, False, llm_ms
        fc = tool_calls[0]
        raw_args = getattr(fc, "arguments", None)
        args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else dict(raw_args or {})
        actions = list(args.get("actions") or [])
        intent = str(args.get("intent", "")).strip()
        cache_key = str(args["cache_key"]).strip() if args.get("cache_key") else None
        step_done = bool(args.get("step_done", False))
        return actions, intent, cache_key, step_done, llm_ms

    async def _decide_step_live(
        self,
        session: Any,
        prompt: str,
        capture: CaptureResult,
    ) -> tuple[list[dict[str, Any]], str, Optional[str], bool, float]:
        t0 = time.perf_counter()
        await session.send_realtime_input(
            video=types.Blob(data=capture.jpeg_bytes, mime_type="image/jpeg")
        )
        await session.send_realtime_input(text=prompt)
        async for response in session.receive():
            if self.stop_event.is_set():
                return [], "", None, False, (time.perf_counter() - t0) * 1000.0
            tc = response.tool_call
            if tc and tc.function_calls:
                fc = tc.function_calls[0]
                args = dict(fc.args or {})
                actions = list(args.get("actions") or [])
                intent = str(args.get("intent", "")).strip()
                cache_key = str(args["cache_key"]).strip() if args.get("cache_key") else None
                step_done = bool(args.get("step_done", False))
                await session.send_tool_response(
                    function_responses=[
                        types.FunctionResponse(
                            id=fc.id,
                            name=fc.name,
                            response={"status": "received"},
                        )
                    ]
                )
                return actions, intent, cache_key, step_done, (time.perf_counter() - t0) * 1000.0
        return [], "", None, False, (time.perf_counter() - t0) * 1000.0

    async def _verify_semantic(
        self,
        step: PlanStep,
        capture: CaptureResult,
    ) -> tuple[bool, str, float]:
        """Verify step outcome using ROI crop (when small) or full screen."""
        t0 = time.perf_counter()
        img_b64 = base64.b64encode(capture.jpeg_bytes).decode("ascii")
        scope = "变化区域局部图(ROI)" if capture.is_roi else "当前全屏截图"
        prompt = (
            f"当前步骤: {step.id} {step.title}\n"
            f"期望结果: {step.expect}\n"
            f"图片范围: {scope}\n"
            "请判断当前画面是否已经满足期望结果。"
        )
        interaction = await self.client.aio.interactions.create(
            model=self.planner_model,
            system_instruction=VERIFY_SYSTEM_PROMPT,
            input=[
                {"type": "text", "text": prompt},
                {"type": "image", "mime_type": "image/jpeg", "data": img_b64},
            ],
            generation_config={"thinking_level": "low"},
        )
        llm_ms = (time.perf_counter() - t0) * 1000.0
        raw_text = getattr(interaction, "output_text", None) or ""
        data = _extract_json_dict(raw_text)
        passed = bool(data.get("passed", False))
        reason = str(data.get("reason", raw_text[:30])).strip()
        return passed, reason, llm_ms

    def _clamp_actions(self, step: PlanStep, actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Hard guard against runaway multi-step scripts."""
        if not actions:
            return []
        if step.kind == "launch":
            return actions[:3]
        # Allow at most 1 draw/click action (+ optional immediate key like enter).
        if len(actions) == 1:
            return actions
        first_type = str(actions[0].get("type", "")).lower()
        second_type = str(actions[1].get("type", "")).lower()
        if first_type == "click" and second_type in ("type", "key"):
            return actions[:2]
        return actions[:1]

    async def _try_cache(
        self,
        step: PlanStep,
        proc_name: str,
        round_idx: int,
        summary: RunSummary,
    ) -> Optional[bool]:
        """Try executing `step` directly from cache (0ms LLM wait).

        Returns `True` if cache succeeded, `False` if invalidated, `None` on miss.
        """
        cache_key = step.cache_key
        if not cache_key:
            return None

        cached_actions: Optional[list[dict[str, Any]]] = None
        is_app = False
        if step.kind == "launch":
            cached_actions = self.cache.get_app_launch(cache_key)
            is_app = True
        elif step.kind == "ui_action":
            pos = self.cache.get_control(
                proc_name, self.executor.screen_w, self.executor.screen_h, cache_key
            )
            if pos is not None:
                cached_actions = [{"type": "click", "x": pos[0], "y": pos[1], "button": "left"}]

        if not cached_actions:
            return None

        if self.verbose:
            self._log(f"[Cache] ⚡ 命中 {cache_key} -> {cached_actions}")
        self._emit({
            "type": "step",
            "index": step.id,
            "total": summary.steps_total,
            "title": step.title,
            "state": "cache",
            "text": f"{step.id}/{summary.steps_total} · ⚡缓存 · {step.title}",
        })

        baseline = await asyncio.to_thread(self.screen.snapshot_baseline)
        executed, exec_ms, aborted = await asyncio.to_thread(
            self.executor.execute_batch, cached_actions, self.stop_event
        )
        if aborted or self.stop_event.is_set():
            summary.aborted = True
            return False

        # Cold-start apps: poll real OS window list instead of slow 7s LLM verify.
        if is_app:
            candidate_exes = resolve_app_exes(step.cache_key, step.title, step.expect)
            if candidate_exes:
                focused: Optional[str] = None
                deadline = time.perf_counter() + 5.5
                while time.perf_counter() < deadline and not self.stop_event.is_set():
                    focused = await asyncio.to_thread(focus_window_by_exe, candidate_exes)
                    if focused is not None:
                        break
                    await asyncio.sleep(0.2)
                if focused is not None:
                    await asyncio.sleep(0.45)
                    summary.cache_hits += 1
                    self._log(f"[Launch Cache] ✓ 检测到并前置 {focused} 窗口 (0ms LLM 验收)")
                    return True
            await asyncio.sleep(1.0)

        capture = await asyncio.to_thread(
            self.screen.wait_and_capture, baseline, self.stop_event, not is_app
        )
        summary.rounds.append(
            RoundMetric(
                round_idx=round_idx,
                llm_ms=0.0,
                exec_ms=exec_ms,
                screen_ms=capture.debounce_ms,
                action_count=executed,
                done=capture.changed,
                cache_hit=True,
                roi_used=capture.is_roi,
            )
        )
        self._emit({
            "type": "metrics",
            "round": round_idx,
            "exec_ms": exec_ms,
            "screen_ms": capture.debounce_ms,
            "roi": capture.is_roi,
        })

        if capture.changed:
            if is_app:
                passed, reason, v_ms = await self._verify_semantic(step, capture)
                self._log(f"[Cache Verify] ({v_ms:.0f}ms) passed={passed} | {reason}")
                if not passed:
                    self.cache.invalidate_app_launch(cache_key)
                    return False
            summary.cache_hits += 1
            return True

        # Cache invalidated immediately on no screen change!
        self._log(f"[Cache] 失效淘汰: {cache_key} (画面无变化)")
        if is_app:
            self.cache.invalidate_app_launch(cache_key)
        else:
            self.cache.invalidate_control(
                proc_name, self.executor.screen_w, self.executor.screen_h, cache_key
            )
        return False

    async def _run_mainline(self, goal: str, summary: RunSummary, live_session: Any = None) -> None:
        # 1. Decompose goal into atomic mainline steps (1 fast text-only call).
        self._log("[Planner] 正在拆解原子步骤…")
        self._emit({"type": "status", "state": "running", "text": "拆解任务主线…"})
        t_plan = time.perf_counter()
        plan: TaskPlan = await create_task_plan(self.client, goal, model=self.planner_model)
        plan_ms = (time.perf_counter() - t_plan) * 1000.0
        summary.steps_total = plan.total

        self._log(f"[Planner] 完成 ({plan_ms:.0f}ms)，共 {plan.total} 步:\n{plan.format_compact()}")
        self._emit({"type": "plan", "total": plan.total, "steps": [s.title for s in plan.steps]})

        round_idx = 0
        while not self.stop_event.is_set() and round_idx < self.max_steps:
            current = plan.current_step()
            if current is None:
                summary.completed = True
                break

            step_num, step = current
            step.status = "active" if step.status == "pending" else step.status
            proc_name = get_foreground_process_name()

            # 1.5 For launch steps, check OS windows FIRST so we never re-launch an already-open app!
            if step.kind == "launch":
                candidate_exes = resolve_app_exes(step.cache_key, step.title, step.expect)
                if candidate_exes:
                    focused = await asyncio.to_thread(focus_window_by_exe, candidate_exes)
                    if focused is not None:
                        await asyncio.sleep(0.35)
                        step.status = "done"
                        step.note = ""
                        summary.steps_done = plan.done_count
                        summary.cache_hits += 1
                        self._log(f"[Launch] ⚡ 检测到 {focused} 已打开，直接前置窗口并跳过启动！")
                        self._emit({
                            "type": "step",
                            "index": step.id,
                            "total": plan.total,
                            "title": step.title,
                            "state": "cache",
                            "text": f"{step.id}/{plan.total} · ⚡已打开 · {focused}",
                        })
                        continue

            # 2. Try local cache first for launch / repeated UI actions.
            if step.status == "active" and step.kind in ("launch", "ui_action"):
                round_idx += 1
                hit_ok = await self._try_cache(step, proc_name, round_idx, summary)
                if self.stop_event.is_set():
                    summary.aborted = True
                    return
                if hit_ok is True:
                    step.status = "done"
                    summary.steps_done = plan.done_count
                    continue
                if hit_ok is False:
                    step.status = "recovering"
                    step.note = "缓存动作执行后画面无变化，请重新全屏定位。"

            # 3. Verify step (full-screen check).
            if step.kind == "verify":
                round_idx += 1
                capture = await asyncio.to_thread(self.screen.capture_now)
                self._emit({
                    "type": "step",
                    "index": step.id,
                    "total": plan.total,
                    "title": step.title,
                    "state": "verify",
                    "text": f"{step.id}/{plan.total} · 验收中…",
                })
                passed, reason, llm_ms = await self._verify_semantic(step, capture)
                if self.verbose:
                    print(f"\n--- {step.id} 验收 ({llm_ms:.0f}ms): passed={passed} | {reason} ---")
                summary.rounds.append(
                    RoundMetric(
                        round_idx=round_idx,
                        llm_ms=llm_ms,
                        exec_ms=0.0,
                        screen_ms=0.0,
                        action_count=0,
                        done=passed,
                    )
                )
                if passed:
                    step.status = "done"
                    summary.steps_done = plan.done_count
                    summary.completed = True
                    return
                # Final verification caught missing items -> recover using previous step or retry.
                step.attempts += 1
                step.status = "recovering"
                step.note = reason
                if step.attempts >= step.max_attempts:
                    print(f"[Mainline] 最终验收连续未通过 ({reason})，结束。")
                    return
                # Reopen the last non-verify step for targeted fix instead of quitting early.
                for prev in reversed(plan.steps[:-1]):
                    if prev.kind in ("draw", "ui_action"):
                        prev.status = "recovering"
                        prev.note = f"最终验收发现：{reason}。请补完或修正。"
                        prev.attempts = 0
                        break
                continue

            # 4. Actor single-step decision (full screen for accurate localization).
            round_idx += 1
            full_cap = await asyncio.to_thread(self.screen.capture_now)
            recover_line = f"\n[纠偏提示] {step.note}" if step.note else ""
            actor_prompt = (
                f"总目标：{goal}\n"
                f"主线进度：\n{plan.format_compact()}\n\n"
                f"当前步骤：{step.id} [{step.kind}] {step.title}\n"
                f"完成标准：{step.expect}{recover_line}\n"
                "请只针对当前步骤调用 execute_step（每次只发 1 个原子动作，不要盲猜后续步骤）。"
            )

            self._emit({
                "type": "step",
                "index": step.id,
                "total": plan.total,
                "title": step.title,
                "state": "recover" if step.status == "recovering" else "running",
                "text": (
                    f"{step.id}/{plan.total} · "
                    f"{'↻ 纠偏' if step.status == 'recovering' else step.title}"
                ),
            })

            if live_session is not None:
                raw_actions, intent, cache_key, step_done, llm_ms = await self._decide_step_live(
                    live_session, actor_prompt, full_cap
                )
            else:
                raw_actions, intent, cache_key, step_done, llm_ms = await self._decide_step_interactions(
                    actor_prompt, full_cap
                )

            if self.stop_event.is_set():
                summary.aborted = True
                return

            actions = self._clamp_actions(step, raw_actions)
            self._log(
                f"\n--- 第 {round_idx} 轮 [{step.id}/{plan.total} {step.title}] ---\n"
                f"[LLM] 推理耗时: {llm_ms:.0f}ms | 意图: {intent or '-'} | step_done={step_done}\n"
                f"[Plan] {actions}"
            )
            self._emit({
                "type": "round",
                "round": round_idx,
                "llm_ms": llm_ms,
                "actions": actions,
                "done": step_done,
                "step": f"{step.id}/{plan.total} {step.title}",
            })

            # If actor claims current step is already satisfied, verify with full screen first!
            if step_done and not actions:
                passed, reason, v_ms = await self._verify_semantic(step, full_cap)
                self._log(f"[Verify] ({v_ms:.0f}ms) passed={passed} | {reason}")
                if passed:
                    step.status = "done"
                    step.note = ""
                    summary.steps_done = plan.done_count
                else:
                    step.attempts += 1
                    step.status = "recovering"
                    step.note = f"画面未满足期望：{reason}"
                continue

            if not actions:
                step.attempts += 1
                step.status = "recovering"
                step.note = "未返回可执行动作，请重新观察画面。"
                continue

            baseline = await asyncio.to_thread(self.screen.snapshot_baseline)
            executed, exec_ms, aborted = await asyncio.to_thread(
                self.executor.execute_batch, actions, self.stop_event
            )
            if aborted or self.stop_event.is_set():
                summary.aborted = True
                return

            # Cold-start apps (e.g. PowerPoint): poll real OS window instead of slow LLM verify!
            if step.kind == "launch":
                candidate_exes = resolve_app_exes(step.cache_key, step.title, step.expect)
                if candidate_exes:
                    focused: Optional[str] = None
                    deadline = time.perf_counter() + 5.5
                    while time.perf_counter() < deadline and not self.stop_event.is_set():
                        focused = await asyncio.to_thread(focus_window_by_exe, candidate_exes)
                        if focused is not None:
                            break
                        await asyncio.sleep(0.2)
                    if focused is not None:
                        await asyncio.sleep(0.45)
                        step.status = "done"
                        step.note = ""
                        summary.steps_done = plan.done_count
                        effective_key = cache_key or step.cache_key
                        if effective_key:
                            self.cache.set_app_launch(effective_key, actions)
                        self._log(f"[Launch] ✓ 检测到并前置 {focused} 窗口 (0ms LLM 验收)")
                        continue
                await asyncio.sleep(1.2)

            # 5. Fast local verify + ROI dirty-region capture.
            prefer_roi = step.kind not in ("launch",)
            capture = await asyncio.to_thread(
                self.screen.wait_and_capture, baseline, self.stop_event, prefer_roi
            )
            has_drag = any(str(a.get("type", "")).lower() == "drag" for a in actions)
            summary.rounds.append(
                RoundMetric(
                    round_idx=round_idx,
                    llm_ms=llm_ms,
                    exec_ms=exec_ms,
                    screen_ms=capture.debounce_ms,
                    action_count=executed,
                    done=False,
                    roi_used=capture.is_roi,
                )
            )
            self._log(
                f"[Exec] 批量执行 {executed}/{len(actions)} 步: {exec_ms:.0f}ms | "
                f"[Screen] 防抖: {capture.debounce_ms:.0f}ms | "
                f"{'ROI ' + f'{capture.roi_area_ratio*100:.0f}%' if capture.is_roi else '全屏'} "
                f"{capture.width}x{capture.height} ({len(capture.jpeg_bytes)/1024:.1f} KB)"
            )
            self._emit({
                "type": "metrics",
                "round": round_idx,
                "exec_ms": exec_ms,
                "screen_ms": capture.debounce_ms,
                "roi": capture.is_roi,
            })

            # On draw steps, clicking a toolbar shape icon is a preparatory sub-step
            # (it may barely change pixels on the canvas). Continue without burning a failure!
            is_draw_prep = step.kind == "draw" and not has_drag and not step_done
            if not capture.changed:
                if is_draw_prep:
                    step.note = "已执行前置点击（可能已选中形状工具），请继续在画布拖拽绘制或确认。"
                    self._log("[SubStep] 绘制前置动作完成，继续下一步")
                    continue
                step.attempts += 1
                step.status = "recovering"
                step.note = "执行后画面几乎无变化，可能点偏或焦点错误，请重新确认位置。"
                self._log(f"[Verify] 画面无变化 -> 纠偏 ({step.attempts}/{step.max_attempts})")
                if step.attempts >= step.max_attempts:
                    step.status = "failed"
                    self._log(f"[Mainline] 步骤 {step.id} 重试上限已达。")
                    return
                continue

            if is_draw_prep:
                step.note = "已点击形状图标/菜单，请根据最新画面继续拖拽绘制出目标图形。"
                self._log("[SubStep] 形状/菜单已响应，继续绘制")
                continue

            # 6. Always semantically verify launch, draw (after drag), ui_action, and recovery steps!
            need_semantic = (
                step.kind in ("launch", "draw", "ui_action", "verify")
                or step.status == "recovering"
                or step_done
            )
            if need_semantic:
                passed, reason, v_ms = await self._verify_semantic(step, capture)
                tag = f"ROI {capture.roi_area_ratio*100:.0f}%" if capture.is_roi else "全屏"
                self._log(f"[Verify] {tag} ({v_ms:.0f}ms) passed={passed} | {reason}")
                if not passed:
                    step.attempts += 1
                    step.status = "recovering"
                    step.note = f"上一步执行偏离：{reason}"
                    if step.attempts >= step.max_attempts:
                        step.status = "failed"
                        self._log(f"[Mainline] 步骤 {step.id} 偏离重试上限已达。")
                        return
                    continue

            # Step succeeded -> mark done & persist verified cache entry!
            step.status = "done"
            step.note = ""
            summary.steps_done = plan.done_count
            effective_key = cache_key or step.cache_key
            if effective_key:
                if step.kind == "launch":
                    self.cache.set_app_launch(effective_key, actions)
                elif step.kind == "ui_action" and len(actions) == 1:
                    a0 = actions[0]
                    if str(a0.get("type", "")).lower() == "click" and "x" in a0 and "y" in a0:
                        self.cache.set_control(
                            proc_name,
                            self.executor.screen_w,
                            self.executor.screen_h,
                            effective_key,
                            float(a0["x"]),
                            float(a0["y"]),
                        )

        if not summary.completed and round_idx >= self.max_steps:
            print(f"[Agent] 已达到最大步数上限 ({self.max_steps})。")

    async def run(self, goal: str) -> RunSummary:
        summary = RunSummary(goal=goal, completed=False, aborted=False, total_ms=0.0)
        run_start = time.perf_counter()

        log_path = self.logger.open()
        listener = EmergencyStopListener(window_s=0.5, stop_event=self.stop_event)
        listener.reset()
        listener.start()
        self.overlay.start()

        current_task = asyncio.current_task()
        watcher_task: Optional[asyncio.Task[Any]] = None
        if current_task is not None:
            watcher_task = asyncio.create_task(self._watch_stop_event(current_task))

        self._log(
            f"[Agent] 启动 Skyglide V0.2 | Actor: {self.model} ({self.transport}) | "
            f"Planner/Verify: {self.planner_model} | 屏幕: {self.executor.screen_w}x{self.executor.screen_h} | "
            f"急停: 0.5s 内连按两次 Esc\n[Log] 保存至: {log_path}"
        )
        self._emit({
            "type": "status",
            "state": "running",
            "text": f"启动 V0.2 · {self.model}",
        })

        try:
            if self.transport == "live":
                modality = (
                    types.Modality.AUDIO
                    if "gemini-4-live" in self.model.lower()
                    else types.Modality.TEXT
                )
                config = types.LiveConnectConfig(
                    response_modalities=[modality],
                    system_instruction=types.Content(
                        parts=[types.Part(text=ACTOR_SYSTEM_PROMPT)]
                    ),
                    tools=[types.Tool(function_declarations=[STEP_TOOL_LIVE])],
                )
                async with self.client.aio.live.connect(model=self.model, config=config) as session:
                    if self.verbose:
                        print("[Agent] Gemini Live WebSocket 已连接。")
                    await self._run_mainline(goal, summary, live_session=session)
            else:
                await self._run_mainline(goal, summary, live_session=None)
        except asyncio.CancelledError:
            summary.aborted = True
        finally:
            if watcher_task is not None:
                watcher_task.cancel()
            listener.stop()
            self.overlay.stop()
            summary.total_ms = (time.perf_counter() - run_start) * 1000.0
            self._log(
                f"[Summary] 完成={summary.completed} | 急停={summary.aborted} | "
                f"主线={summary.steps_done}/{summary.steps_total} | "
                f"缓存命中={summary.cache_hits} | 总耗时={summary.total_ms:.0f}ms"
            )
            self.logger.close()

        return summary
