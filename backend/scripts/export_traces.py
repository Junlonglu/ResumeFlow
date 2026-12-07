"""把 ai_agent_traces 摊平成事件流 JSONL（docs/ai/ai-trajectory.md 的 P0 / P1' 导出）。

表里一行是一个回合、events 是一个数组；训练/评估管道要的是一行一个事件。
这个脚本只做这一件事，不读简历、不读消息表 —— L1 轨迹本身不含 PII。

用法（在 backend 目录下）：
    .venv/Scripts/python.exe scripts/export_traces.py --out traces.jsonl
    .venv/Scripts/python.exe scripts/export_traces.py --since 2026-11-01 --limit 1000
    .venv/Scripts/python.exe scripts/export_traces.py --skill diagnose --task-success false --bucket reason_code
    .venv/Scripts/python.exe scripts/export_traces.py --bucket skill_source
    .venv/Scripts/python.exe scripts/export_traces.py            # 打到 stdout
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable, Iterator
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# 允许 `python scripts/export_traces.py` 直接跑（把 backend 加进模块路径）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.database import SessionLocal  # noqa: E402
from app.models.ai_trace import AiAgentTrace  # noqa: E402


def _parse_since(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:  # 明确报错好过静默导出全部
        raise SystemExit(f"--since 需要 ISO 日期，例如 2026-11-01 或 2026-11-01T09:00:00（收到 {value!r}）") from exc


def _row_skill_entries(
    row: AiAgentTrace,
    events: list[dict[str, Any]] | None = None,
) -> list[tuple[str, str]]:
    """提取本回合实际生效的 (skill_id, source) 列表（slash = 斜杠/卡片注入，auto = 模型自主 use_skill 成功）。

    仅统计成功加载且带规范英文 skill_id 的技能（tool_result.ok is True），排除猜错技能名等失败调用；
    同一回合若同一技能已通过斜杠注入，不再重复计入 auto。
    """
    entries: list[tuple[str, str]] = []
    seen_skills: set[str] = set()
    ev_list = events if events is not None else [ev for ev in (row.events or []) if isinstance(ev, dict)]

    versions = row.prompt_versions if isinstance(row.prompt_versions, dict) else {}
    slash_skill = versions.get("skill")
    if isinstance(slash_skill, str) and slash_skill.strip():
        sid = slash_skill.strip()
        seen_skills.add(sid)
        entries.append((sid, "slash"))
    else:
        for event in ev_list:
            if event.get("type") == "turn_start":
                skill_obj = event.get("skill")
                if isinstance(skill_obj, dict) and isinstance(skill_obj.get("id"), str) and skill_obj["id"].strip():
                    sid = skill_obj["id"].strip()
                    seen_skills.add(sid)
                    entries.append((sid, "slash"))
                    break

    for ev in ev_list:
        if ev.get("type") != "tool_result" or ev.get("name") != "use_skill" or ev.get("ok") is not True:
            continue
        raw_skill_id = ev.get("skill_id")
        if isinstance(raw_skill_id, str) and raw_skill_id.strip():
            sid = raw_skill_id.strip()
            if sid not in seen_skills:
                seen_skills.add(sid)
                entries.append((sid, "auto"))

    return entries


def _matching_skill_entries(
    entries: list[tuple[str, str]],
    skill: str | None,
    skill_source: str | None,
) -> list[tuple[str, str]] | None:
    """按 skill / skill_source 过滤技能项；返回命中的子集（无技能回合返回 []），不匹配返回 None。"""
    if skill is None and skill_source is None:
        return entries
    if skill == "none" or skill_source == "none":
        if skill not in (None, "none") or skill_source not in (None, "none"):
            return None
        return [] if not entries else None
    matched = [
        (sid, src)
        for sid, src in entries
        if (skill is None or sid == skill) and (skill_source is None or src == skill_source)
    ]
    return matched or None


_EXPLICIT_FEEDBACK_ACTIONS = frozenset({"thumbs_up", "thumbs_down", "feedback_cleared"})


def _is_explicit_feedback(ev: dict[str, Any]) -> bool:
    return ev.get("source") == "explicit" or str(ev.get("action") or "") in _EXPLICIT_FEEDBACK_ACTIONS


def _final_explicit_feedback(events: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """把同一回合的多次显式赞/踩/选原因/取消操作折叠成最终态，避免重复计数或计入已取消反馈。"""
    action: str | None = None
    reason: str | None = None
    for ev in events:
        if ev.get("type") != "feedback" or not _is_explicit_feedback(ev):
            continue
        ev_action = str(ev.get("action") or "")
        if ev_action == "thumbs_up":
            action, reason = "thumbs_up", None
        elif ev_action == "thumbs_down":
            ev_reason = ev.get("reason")
            action = "thumbs_down"
            reason = str(ev_reason) if isinstance(ev_reason, str) and ev_reason else None
        elif ev_action == "feedback_cleared":
            action, reason = None, None
    return action, reason


def _row_task_success(
    row: AiAgentTrace,
    events: list[dict[str, Any]] | None = None,
) -> str:
    """推导回合任务成败（true / false / unknown），综合决策/重生终态、显式赞踩终态与 turn_end.task_success。"""
    ev_list = events if events is not None else [ev for ev in (row.events or []) if isinstance(ev, dict)]
    for ev in reversed(ev_list):
        if ev.get("type") != "feedback" or _is_explicit_feedback(ev):
            continue
        action = str(ev.get("action") or "")
        if action == "applied":
            return "true"
        if action in ("rejected", "regenerated"):
            return "false"

    explicit_action, _ = _final_explicit_feedback(ev_list)
    if explicit_action == "thumbs_down":
        return "false"

    turn_end_val: Any = None
    has_turn_end = False
    for ev in reversed(ev_list):
        if ev.get("type") == "turn_end" and "task_success" in ev:
            has_turn_end = True
            turn_end_val = ev.get("task_success")
            break
    if has_turn_end:
        if turn_end_val is False:
            return "false"
        if turn_end_val is True:
            return "true"
        if explicit_action == "thumbs_up":
            return "true"
        return "unknown"

    if row.outcome == "failed":
        return "false"
    # 与 ai-service/src/agent.ts 口径对齐：use_skill 不计入业务工具失败率，单独由 reason_code 观测。
    tool_results = [ev for ev in ev_list if ev.get("type") == "tool_result" and ev.get("name") != "use_skill"]
    if tool_results and all(ev.get("ok") is False for ev in tool_results):
        return "false"
    if explicit_action == "thumbs_up":
        return "true"
    return "unknown"


def _row_bucket_keys(
    row: AiAgentTrace,
    bucket: str,
    *,
    events: list[dict[str, Any]] | None = None,
    skill_entries: list[tuple[str, str]] | None = None,
    task_success_val: str | None = None,
) -> list[str]:
    ev_list = events if events is not None else [ev for ev in (row.events or []) if isinstance(ev, dict)]
    if bucket == "skill":
        entries = skill_entries if skill_entries is not None else _row_skill_entries(row, ev_list)
        return [sid for sid, _ in entries] or ["none"]
    if bucket == "skill_source":
        entries = skill_entries if skill_entries is not None else _row_skill_entries(row, ev_list)
        return [f"{sid}:{src}" for sid, src in entries] or ["none"]
    if bucket == "task_success":
        return [task_success_val if task_success_val is not None else _row_task_success(row, ev_list)]
    if bucket == "reason_code":
        codes = [
            str(ev.get("reason_code") or "none")
            for ev in ev_list
            if ev.get("type") == "tool_result" and ev.get("ok") is False
        ]
        return codes or ["no_tool_failure"]
    if bucket == "feedback":
        actions = [
            f"{ev.get('action')}:{ev.get('reason')}" if ev.get("reason") else str(ev.get("action"))
            for ev in ev_list
            if ev.get("type") == "feedback" and ev.get("action") and not _is_explicit_feedback(ev)
        ]
        explicit_action, explicit_reason = _final_explicit_feedback(ev_list)
        if explicit_action:
            actions.append(f"{explicit_action}:{explicit_reason}" if explicit_reason else explicit_action)
        return actions or ["none"]
    return []


def iter_filtered_rows(
    rows: Iterable[AiAgentTrace],
    *,
    skill: str | None = None,
    skill_source: str | None = None,
    task_success: str | None = None,
    bucket: str | None = None,
    limit: int = 0,
    counts: Counter[str] | None = None,
) -> Iterator[AiAgentTrace]:
    """流式过滤轨迹并在达到 limit 时提前停止，确保分桶计数与导出行严格一致。"""
    emitted = 0
    need_skills = skill is not None or skill_source is not None or bucket in ("skill", "skill_source")
    for row in rows:
        events = [ev for ev in (row.events or []) if isinstance(ev, dict)]
        matched_entries: list[tuple[str, str]] | None = None
        if need_skills:
            entries = _row_skill_entries(row, events)
            matched_entries = _matching_skill_entries(entries, skill, skill_source)
            if matched_entries is None:
                continue
        ts_val: str | None = None
        if task_success is not None or bucket == "task_success":
            ts_val = _row_task_success(row, events)
            if task_success is not None and ts_val != task_success:
                continue
        if bucket and counts is not None:
            for key in _row_bucket_keys(
                row,
                bucket,
                events=events,
                skill_entries=matched_entries,
                task_success_val=ts_val,
            ):
                counts[key] += 1
        yield row
        emitted += 1
        if limit > 0 and emitted >= limit:
            break


def filter_and_bucket_rows(
    rows: Iterable[AiAgentTrace],
    *,
    skill: str | None = None,
    skill_source: str | None = None,
    task_success: str | None = None,
    bucket: str | None = None,
    limit: int = 0,
) -> tuple[list[AiAgentTrace], Counter[str]]:
    counts: Counter[str] = Counter()
    matched = list(
        iter_filtered_rows(
            rows,
            skill=skill,
            skill_source=skill_source,
            task_success=task_success,
            bucket=bucket,
            limit=limit,
            counts=counts,
        )
    )
    return matched, counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 L1 agent 轨迹为事件流 JSONL")
    parser.add_argument("--since", help="只导出该时间之后创建的轨迹（ISO 日期/时间）")
    parser.add_argument("--limit", type=int, default=0, help="最多导出多少个回合（0 = 不限）")
    parser.add_argument("--skill", help="按有效技能 id 过滤（含斜杠触发与自主 use_skill；无技能回合传 none）")
    parser.add_argument(
        "--skill-source",
        choices=("slash", "auto", "none"),
        help="按技能触发来源过滤（slash = 斜杠/卡片，auto = 模型自主 use_skill，none = 未使用技能）",
    )
    parser.add_argument(
        "--task-success",
        choices=("true", "false", "unknown"),
        help="按回合级任务成败过滤（综合 feedback 与 turn_end.task_success）",
    )
    parser.add_argument(
        "--bucket",
        choices=("skill", "skill_source", "task_success", "reason_code", "feedback"),
        help="按指定维度统计分桶计数并输出到 stderr（不污染 stdout JSONL）",
    )
    parser.add_argument("--out", help="输出文件；省略则写 stdout")
    args = parser.parse_args(argv)
    if args.limit < 0:
        raise SystemExit(f"--limit 不能为负数（收到 {args.limit}）")
    if args.skill is not None:
        args.skill = args.skill.strip()
        if not args.skill:
            raise SystemExit("--skill 不能为空字符串")

    since = _parse_since(args.since) if args.since else None
    bucket_counts: Counter[str] = Counter()
    turns = 0
    events_written = 0
    with SessionLocal() as db:
        stmt = select(AiAgentTrace).order_by(AiAgentTrace.id)
        if since is not None:
            stmt = stmt.where(AiAgentTrace.create_time >= since)
        if args.limit > 0 and args.skill is None and args.skill_source is None and args.task_success is None:
            stmt = stmt.limit(args.limit)
        row_stream = db.scalars(stmt).yield_per(500)
        # 延后到数据库游标就绪后再打开输出文件，避免连库失败先清空已有目标文件。
        sink = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout
        try:
            for row in iter_filtered_rows(
                row_stream,
                skill=args.skill,
                skill_source=args.skill_source,
                task_success=args.task_success,
                bucket=args.bucket,
                limit=args.limit,
                counts=bucket_counts,
            ):
                turns += 1
                for event in row.events or []:
                    if not isinstance(event, dict):
                        continue
                    item: dict[str, Any] = dict(event)
                    # 早期行可能没在事件里重复 trace_id；导出层补上，消费端只认这一处。
                    item.setdefault("trace_id", row.trace_id)
                    # 回合关联键跟着每一行走，省得消费端再回表 join。
                    item.setdefault("turn_id", row.turn_id)
                    item.setdefault("session_id", row.session_id)
                    item.setdefault("resume_id", row.resume_id)
                    item.setdefault("outcome", row.outcome)
                    sink.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
                    events_written += 1
        finally:
            if args.out:
                sink.close()

    # 统计只打到 stderr，保证 stdout 是干净的 JSONL（可直接管道给训练脚本）。
    print(f"[export-traces] turns={turns} events={events_written}", file=sys.stderr)
    if args.bucket:
        summary = " ".join(f"{k}={v}" for k, v in bucket_counts.most_common())
        print(f"[export-traces] bucket({args.bucket}): {summary or 'empty'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
