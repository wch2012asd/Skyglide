"""Mainline atomic task planner and step state machine for Skyglide V0.2."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Literal, Optional

StepStatus = Literal["pending", "active", "recovering", "done", "failed"]
StepKind = Literal["launch", "ui_action", "draw", "verify"]

PLANNER_SYSTEM_PROMPT = """你是 Skyglide 的主线任务拆解器（Planner）。
请把用户的 Windows 桌面操控目标拆解成一条有序、极简、可逐项验证的原子步骤 JSON 数组。

严格规则：
1. 每一步必须是“1 个可以单独在画面上验证结果”的原子目标（不要把多个独立对象合并成一步）。
   - 例如“画圆、三角形、正方形并各加动画”必须拆成：
     打开 PowerPoint → 新建空白演示文稿 → 画圆形 → 画三角形 → 画正方形 →
     给圆形加动画(1) → 给三角形加动画(2) → 给正方形加动画(3) → 最终验收。
2. 如果目标简单（如“打开记事本并输入 Hello”），保持紧凑（2~3 步）。
3. 最后一步必须是 `kind: "verify"` 的最终全屏验收步骤。
4. 只返回合法 JSON 对象：`{"steps": [...]}`，每个步骤字段：
   - `id`: "S1", "S2", ...
   - `title`: 简短中文标题（≤10 字，用于悬浮窗展示）
   - `kind`: "launch" | "ui_action" | "draw" | "verify"
   - `expect`: 一句话描述完成后的可见画面证据（如“出现空白幻灯片”或“出现动画编号 2”）
   - `cache_key`: 可选的稳定复用键（如 "app:powerpnt"、"ppt:anim:appear"、"app:notepad"），无则 null
"""


@dataclass(slots=True)
class PlanStep:
    """Single atomic step on the task mainline."""

    id: str
    title: str
    kind: StepKind
    expect: str
    cache_key: Optional[str] = None
    status: StepStatus = "pending"
    attempts: int = 0
    max_attempts: int = 6
    note: str = ""


class TaskPlan:
    """Local state machine that owns completion authority over the mainline."""

    def __init__(self, goal: str, steps: list[PlanStep]) -> None:
        self.goal = goal
        self.steps = steps

    @property
    def total(self) -> int:
        return len(self.steps)

    @property
    def done_count(self) -> int:
        return sum(1 for s in self.steps if s.status == "done")

    def current_step(self) -> Optional[tuple[int, PlanStep]]:
        for idx, step in enumerate(self.steps, start=1):
            if step.status != "done":
                return idx, step
        return None

    def all_done(self) -> bool:
        return all(s.status == "done" for s in self.steps)

    def format_compact(self) -> str:
        lines: list[str] = []
        for s in self.steps:
            mark = (
                "✓"
                if s.status == "done"
                else ("↻" if s.status == "recovering" else ("▶" if s.status == "active" else "○"))
            )
            lines.append(f"{mark} {s.id} [{s.kind}] {s.title} (期望: {s.expect})")
        return "\n".join(lines)


def parse_plan_json(goal: str, raw_text: str) -> TaskPlan:
    """Parse planner LLM output safely into a TaskPlan with a guaranteed verify step."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()

    parsed_steps: list[PlanStep] = []
    try:
        data = json.loads(cleaned)
        raw_items = data.get("steps", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for i, item in enumerate(raw_items, start=1):
            if not isinstance(item, dict):
                continue
            kind_raw = str(item.get("kind", "ui_action")).strip().lower()
            kind: StepKind = (
                kind_raw if kind_raw in ("launch", "ui_action", "draw", "verify") else "ui_action"
            )
            title = str(item.get("title", f"步骤 {i}")).strip()[:20]
            expect = str(item.get("expect", "画面出现预期变化")).strip()
            cache_key_raw = item.get("cache_key")
            cache_key = str(cache_key_raw).strip() if cache_key_raw else None
            parsed_steps.append(
                PlanStep(
                    id=str(item.get("id") or f"S{i}"),
                    title=title,
                    kind=kind,
                    expect=expect,
                    cache_key=cache_key,
                )
            )
    except Exception:
        parsed_steps = []

    if not parsed_steps:
        parsed_steps = [
            PlanStep(id="S1", title="执行目标", kind="ui_action", expect=goal),
        ]

    if parsed_steps[-1].kind != "verify":
        parsed_steps.append(
            PlanStep(
                id=f"S{len(parsed_steps) + 1}",
                title="最终验收",
                kind="verify",
                expect=f"确认画面完全达成：{goal}",
            )
        )

    return TaskPlan(goal=goal, steps=parsed_steps)


async def create_task_plan(
    client: Any,
    goal: str,
    model: str = "gemini-4-hydrogen",
) -> TaskPlan:
    """Call the planner model once (text-only, low thinking) to decompose `goal`."""
    interaction = await client.aio.interactions.create(
        model=model,
        system_instruction=PLANNER_SYSTEM_PROMPT,
        input=[{"type": "text", "text": f"用户目标：{goal}"}],
        generation_config={"thinking_level": "low"},
    )
    text_out = getattr(interaction, "output_text", None) or ""
    if not text_out:
        parts: list[str] = []
        for s in getattr(interaction, "steps", None) or []:
            t = getattr(s, "text", None)
            if t:
                parts.append(t)
        text_out = "\n".join(parts)
    return parse_plan_json(goal, text_out)
