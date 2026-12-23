"""Skyglide V0.1 CLI entry point."""

from __future__ import annotations

import argparse
import asyncio
import sys

# Enable per-monitor DPI awareness before any screen or coordinate call.
from core.executor import enable_dpi_awareness

enable_dpi_awareness()

from core.agent import DEFAULT_MODEL, RunSummary, SkyglideAgent


def _print_summary(summary: RunSummary) -> None:
    print("\n================ 运行耗时统计 ================")
    status = (
        "已完成"
        if summary.completed
        else ("已急停中断" if summary.aborted else "未完成/达到上限")
    )
    print(f"目标: {summary.goal}")
    print(
        f"状态: {status} | 主线: {summary.steps_done}/{summary.steps_total} | "
        f"缓存命中: {summary.cache_hits} | 总轮次: {len(summary.rounds)} | "
        f"总耗时: {summary.total_ms:.0f}ms"
    )

    if summary.rounds:
        avg_llm = sum(r.llm_ms for r in summary.rounds) / len(summary.rounds)
        avg_exec = sum(r.exec_ms for r in summary.rounds) / len(summary.rounds)
        avg_screen = sum(r.screen_ms for r in summary.rounds) / len(summary.rounds)
        total_actions = sum(r.action_count for r in summary.rounds)
        print(
            f"总动作数: {total_actions} | 平均每轮 -> "
            f"LLM 推理: {avg_llm:.0f}ms | "
            f"本地执行: {avg_exec:.0f}ms | "
            f"画面防抖: {avg_screen:.0f}ms"
        )
    print("==============================================")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="skyglide",
        description="Skyglide V0.1 - 极速 Windows 桌面操控引擎（Gemini Live API）",
    )
    parser.add_argument(
        "goal",
        nargs="?",
        help="要执行的文本目标；若省略则进入交互式输入。",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Gemini 模型名称（默认: {DEFAULT_MODEL}，也可用 SKYGLIDE_MODEL 覆盖）",
    )
    parser.add_argument(
        "--transport",
        choices=["auto", "interactions", "live"],
        default="auto",
        help="通信通道：auto（自动选择）、interactions（gemini-4-hydrogen 推荐）、live（Live API 模型如 gemini-4-live）",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=30,
        help="最大执行轮次（默认: 30）",
    )
    parser.add_argument(
        "--action-delay",
        type=float,
        default=40.0,
        help="批处理动作间隔毫秒数（建议 30~50，默认: 40）",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="减少每轮调试日志输出",
    )
    parser.add_argument(
        "--no-cursor",
        action="store_true",
        help="关闭透明虚拟鼠标点击波纹覆盖层",
    )
    parser.add_argument(
        "--ui",
        action="store_true",
        help="启动类似 Skydive 的置顶悬浮输入与状态窗口",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.ui:
        from core.hud import SkyglideHUD

        hud = SkyglideHUD(
            default_model=args.model,
            max_steps=args.max_steps,
            action_delay_ms=args.action_delay,
            show_cursor=not args.no_cursor,
        )
        hud.run()
        return 0

    goal = (args.goal or "").strip()
    if not goal:
        try:
            goal = input("请输入桌面操控目标: ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
    if not goal:
        print("目标不能为空。")
        return 1

    agent: SkyglideAgent | None = None
    try:
        agent = SkyglideAgent(
            model=args.model,
            transport=args.transport,
            max_steps=args.max_steps,
            action_interval_ms=args.action_delay,
            show_cursor=not args.no_cursor,
            verbose=not args.quiet,
        )
        summary = asyncio.run(agent.run(goal))
        _print_summary(summary)
        return 0 if summary.completed else 1
    except KeyboardInterrupt:
        print("\n[Main] 用户中断退出。")
        return 130
    except Exception as exc:
        print(f"\n[Main] 启动/运行失败: {exc}", file=sys.stderr)
        return 1
    finally:
        if agent is not None:
            agent.close()


if __name__ == "__main__":
    raise SystemExit(main())
