"""Tests for token-aware synchronous chat-context compaction (同步滚动摘要压缩).

All DB access goes through lightweight session stand-ins; the one-shot LLM call
and task ledger helpers are patched (local venv cannot load _sqlite3).
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.models.ai_chat import AiChatMessage, AiChatSession
from app.models.ai_task import AiTask
from app.services import ai_chat_service
from app.services.ai_chat.compaction import (
    DEFAULT_HARD_LIMIT_TOKENS,
    DEFAULT_KEEP_RECENT_TOKENS,
    DEFAULT_TRIGGER_TOKENS,
    SINGLE_MESSAGE_MAX_TOKENS,
    SYNC_COMPACT_TIMEOUT_SECONDS,
    CompactionBudget,
    FormattedHistoryItem,
    clip_history_text,
    compact_chat_context_sync,
    compute_compaction_budget,
    format_history_item,
    needs_sync_compaction,
    plan_compaction_batch,
    plan_sync_compaction,
    select_context_history,
)
from app.services.ai_chat_service import build_ai_service_context


class _DbStub:
    """Scalar-only stand-in for build_ai_service_context."""

    def __init__(self, pending=None):
        self._pending = pending

    def scalar(self, *args, **kwargs):
        return self._pending


class _FakeSyncCompactionDb:
    """Stateful stand-in for synchronous compaction DB queries and CAS updates."""

    def __init__(
        self,
        session_obj: AiChatSession,
        rows: list[AiChatMessage],
        *,
        cas_rowcount: int = 1,
        message_exists: bool = True,
    ):
        self._session = session_obj
        self._rows = list(rows)
        self._tasks: dict[int, SimpleNamespace] = {}
        self._cas_rowcount = cas_rowcount
        self._message_exists = message_exists
        self.commits = 0
        self.rollbacks = 0
        self.execute_calls = 0

    def register_task(self, task):
        self._tasks[task.id] = task
        return task

    def get(self, model, pk):
        if model is AiChatSession:
            return self._session if self._session.id == pk else None
        if model is AiTask:
            return self._tasks.get(pk)
        return None

    def scalars(self, *args, **kwargs):
        # 模拟按 id ASC 读取 id > summary_message_id 的未压缩消息。
        after = self._session.summary_message_id or 0
        return [row for row in self._rows if row.id > after]

    def scalar(self, *args, **kwargs):
        # 校验被压缩消息是否仍存在（防并发清空/重生成）。
        return 1 if self._message_exists else None

    def execute(self, *args, **kwargs):
        self.execute_calls += 1
        return SimpleNamespace(rowcount=self._cas_rowcount)

    def add(self, _obj):
        pass

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _session(**kwargs) -> AiChatSession:
    defaults = dict(
        id=1,
        user_id=7,
        resume_id=3,
        title="t",
        context_summary=None,
        summary_message_id=None,
    )
    defaults.update(kwargs)
    return AiChatSession(**defaults)


def _msg(
    msg_id: int,
    role: str,
    content: str,
    *,
    action_status: str = "none",
    suggestions: list[str] | None = None,
    attachments: list[dict] | None = None,
) -> AiChatMessage:
    return AiChatMessage(
        id=msg_id,
        session_id=1,
        user_id=7,
        resume_id=3,
        role=role,
        content=content,
        action_status=action_status,
        suggestions=suggestions or [],
        attachments=attachments or [],
    )


def _alternating_rows(count: int, *, char_len: int = 20) -> list[AiChatMessage]:
    rows = []
    for i in range(1, count + 1):
        role = "user" if i % 2 == 1 else "assistant"
        prefix = f"消息{i}："
        body = prefix + "字" * max(0, char_len - len(prefix))
        rows.append(_msg(i, role, body))
    return rows


class CompactionBudgetTest(unittest.TestCase):
    def test_defaults_when_context_window_unknown(self):
        budget = compute_compaction_budget(12)
        self.assertEqual(budget.trigger_tokens, DEFAULT_TRIGGER_TOKENS)
        self.assertEqual(budget.keep_recent_tokens, DEFAULT_KEEP_RECENT_TOKENS)
        self.assertEqual(budget.hard_limit_tokens, DEFAULT_HARD_LIMIT_TOKENS)
        self.assertEqual(budget.trigger_messages, 24)
        self.assertEqual(budget.min_keep_messages, 4)
        self.assertEqual(budget.keep_max_messages, 12)

    def test_large_window_keeps_default_thresholds(self):
        budget = compute_compaction_budget(12, context_window=128_000, base_tokens=7_000)
        self.assertEqual(budget.trigger_tokens, DEFAULT_TRIGGER_TOKENS)
        self.assertEqual(budget.keep_recent_tokens, DEFAULT_KEEP_RECENT_TOKENS)
        self.assertEqual(budget.hard_limit_tokens, DEFAULT_HARD_LIMIT_TOKENS)

    def test_small_window_tightens_thresholds_automatically(self):
        # 16,384 - 7,000 - 4,096 = 5,288 可用余量 → trigger = 5,288 * 0.6 = 3,172
        budget = compute_compaction_budget(12, context_window=16_384, base_tokens=7_000)
        self.assertEqual(budget.hard_limit_tokens, 5_288)
        self.assertEqual(budget.trigger_tokens, 3_172)
        self.assertLess(budget.keep_recent_tokens, budget.trigger_tokens)
        self.assertLessEqual(budget.trigger_tokens, budget.hard_limit_tokens)

    def test_tiny_window_preserves_buffer_between_trigger_and_hard_limit(self):
        # 8,192 - 2,500 - 4,096 = 1,596 可用余量 → trigger 应小于 hard_limit 留出缓冲带
        budget = compute_compaction_budget(12, context_window=8_192, base_tokens=2_500)
        self.assertEqual(budget.hard_limit_tokens, 1_596)
        self.assertLess(budget.trigger_tokens, budget.hard_limit_tokens)
        self.assertLess(budget.keep_recent_tokens, budget.trigger_tokens)


class ClipAndFormatTest(unittest.TestCase):
    def test_clip_history_text_preserves_head_and_tail_for_huge_message(self):
        huge = "头部标记" + ("汉" * 5_000) + "尾部标记"
        clipped = clip_history_text(huge)
        self.assertTrue(clipped.startswith("头部标记"))
        self.assertTrue(clipped.endswith("尾部标记"))
        self.assertIn("中间省略约", clipped)
        # 截断后总 token 应落回单条上限内
        item = format_history_item(_msg(1, "user", huge))
        self.assertLessEqual(item.tokens, SINGLE_MESSAGE_MAX_TOKENS)

    def test_format_history_item_attaches_decision_and_image_tags(self):
        user_item = format_history_item(
            _msg(1, "user", "帮我看这两张截图", attachments=[{"url": "/a.png"}, {"url": "/b.png"}])
        )
        self.assertIn("[附带 2 张图片]", user_item.content)

        rejected_item = format_history_item(
            _msg(
                2,
                "assistant",
                "我调整了项目经历",
                action_status="rejected",
                suggestions=["已修改：项目经历"],
            )
        )
        self.assertIn("[简历修改提案：用户已拒绝 — 已修改：项目经历]", rejected_item.content)

        applied_item = format_history_item(
            _msg(
                3,
                "assistant",
                "已补充技能",
                action_status="applied",
                suggestions=["已修改：专业技能"],
            )
        )
        self.assertIn("[简历修改提案：已应用 — 已修改：专业技能]", applied_item.content)

    def test_format_history_item_strips_thinking_tags_on_assistant_only(self):
        assistant_item = format_history_item(
            _msg(1, "assistant", "<think>内部推理过程</think>正式回复内容")
        )
        self.assertEqual(assistant_item.content, "正式回复内容")

        user_item = format_history_item(
            _msg(2, "user", "<think>用户自己写的标签</think>保留原文")
        )
        self.assertIn("用户自己写的标签", user_item.content)


class PlanCompactionTest(unittest.TestCase):
    def test_does_not_trigger_below_token_and_message_limits(self):
        budget = compute_compaction_budget(12)
        # 20 条短消息：未超 12,000 tokens 也未超 12+12=24 条
        items = [format_history_item(m) for m in _alternating_rows(20, char_len=100)]
        self.assertEqual(plan_compaction_batch(items, budget), [])

    def test_triggers_on_message_count_guardrail_and_aligns_user_turn(self):
        budget = compute_compaction_budget(12)
        # 25 条短消息：超过 trigger_messages=24，保留最新 12 条（#14..#25），对齐 user 边界后压最旧部分
        items = [format_history_item(m) for m in _alternating_rows(25, char_len=80)]
        batch = plan_compaction_batch(items, budget)
        self.assertTrue(len(batch) >= 12)
        # 第一条保留下来的消息应对齐到 user 开头
        first_kept = items[len(batch)]
        self.assertEqual(first_kept.role, "user")

    def test_triggers_on_tokens_and_batches_oldest_first_without_dropping_head(self):
        budget = CompactionBudget(
            trigger_tokens=1_000,
            keep_recent_tokens=300,
            hard_limit_tokens=2_000,
            trigger_messages=40,
            min_keep_messages=4,
            keep_max_messages=12,
        )
        # 构造 50 条老消息（模拟积压），单批最多 40 条且从最旧 #1 开始，绝不跳头
        items = [format_history_item(m) for m in _alternating_rows(50, char_len=120)]
        batch = plan_compaction_batch(items, budget)
        self.assertEqual(batch[0].id, 1)
        self.assertLessEqual(len(batch), 40)
        self.assertLess(batch[-1].id, 47)

    def test_min_compact_threshold_avoids_spin_loop_for_tiny_candidates(self):
        budget = CompactionBudget(
            trigger_tokens=2_000,
            keep_recent_tokens=1_500,
            hard_limit_tokens=5_000,
            trigger_messages=24,
            min_keep_messages=4,
            keep_max_messages=12,
        )
        # 仅 2 条短老消息（~100 tokens）+ 4 条较长新消息（共 ~2,400 tokens > trigger 但 <= hard_limit）
        rows = [
            _msg(1, "user", "你好" * 20),
            _msg(2, "assistant", "你好" * 20),
            _msg(3, "user", "长" * 600),
            _msg(4, "assistant", "长" * 600),
            _msg(5, "user", "长" * 600),
            _msg(6, "assistant", "长" * 600),
        ]
        items = [format_history_item(m) for m in rows]
        self.assertEqual(plan_compaction_batch(items, budget), [])


class SelectContextHistoryTest(unittest.TestCase):
    def test_keeps_all_uncompacted_messages_without_dropping_head_under_hard_limit(self):
        budget = compute_compaction_budget(12)
        # 20 条未压缩消息在压缩触发前应全部发送（消除 13..20 盲区并保前缀缓存）
        rows = _alternating_rows(20, char_len=50)
        selected = select_context_history(rows, budget)
        self.assertEqual(len(selected), 20)
        self.assertIn("消息1：", selected[0]["content"])
        self.assertIn("消息20：", selected[-1]["content"])

    def test_degrades_by_hard_limit_from_newest_backwards(self):
        budget = CompactionBudget(
            trigger_tokens=400,
            keep_recent_tokens=200,
            hard_limit_tokens=500,
            trigger_messages=24,
            min_keep_messages=4,
            keep_max_messages=12,
        )
        rows = _alternating_rows(10, char_len=150)
        selected = select_context_history(rows, budget)
        # 超出 500 tokens 硬顶时，只保留最新的若干条且包含最后一条
        self.assertLess(len(selected), 10)
        self.assertIn("消息10：", selected[-1]["content"])


class ContextSummaryInjectionTest(unittest.TestCase):
    def _resume_stub(self):
        return SimpleNamespace(id=3, title="后端简历", resume_data={"basics": {"title": "后端工程师"}})

    def test_context_injects_summary_and_passes_watermark_and_before_id(self):
        history = [SimpleNamespace(role="user", content="上一轮消息")]
        with patch(
            "app.services.ai_chat_service.list_chat_messages", return_value=history
        ) as mock_list:
            context = build_ai_service_context(
                _DbStub(pending=None),
                SimpleNamespace(id=7),
                self._resume_stub(),
                limit=12,
                summary="目标与JD要点：Go 后端，薪资 25k",
                summary_message_id=99,
                before_id=120,
            )

        self.assertEqual(context["context_summary"], "目标与JD要点：Go 后端，薪资 25k")
        self.assertEqual(mock_list.call_args.kwargs.get("after_id"), 99)
        self.assertEqual(mock_list.call_args.kwargs.get("before_id"), 120)
        self.assertFalse(mock_list.call_args.kwargs.get("sign_attachments", True))
        self.assertEqual(context["history"], [{"role": "user", "content": "上一轮消息"}])

    def test_context_summary_defaults_to_empty(self):
        with patch("app.services.ai_chat_service.list_chat_messages", return_value=[]):
            context = build_ai_service_context(_DbStub(pending=None), SimpleNamespace(id=7), self._resume_stub())
        self.assertEqual(context["context_summary"], "")


class SyncCompactionExecutionTest(unittest.TestCase):
    def _small_budget(self) -> CompactionBudget:
        return CompactionBudget(
            trigger_tokens=500,
            keep_recent_tokens=200,
            hard_limit_tokens=1_500,
            trigger_messages=8,
            min_keep_messages=4,
            keep_max_messages=6,
        )

    def _run_sync(
        self,
        fake_db: _FakeSyncCompactionDb,
        session_obj: AiChatSession,
        *,
        result=({"summary": "目标与JD要点：Go 后端"}, [{"input_tokens": 120, "output_tokens": 40}]),
        raise_error=None,
        model_override: dict | None = None,
    ):
        finished: list[dict] = []
        captured_calls: list[dict] = []

        async def fake_task_result(
            task_type,
            input_payload,
            *,
            model_ref=None,
            model_override=None,
            read_timeout_seconds=None,
            **_kw,
        ):
            captured_calls.append(
                {
                    "task_type": task_type,
                    "input_payload": input_payload,
                    "model_ref": model_ref,
                    "model_override": model_override,
                    "read_timeout_seconds": read_timeout_seconds,
                }
            )
            if raise_error:
                raise raise_error
            return result

        task_counter = {"n": 50}

        def fake_create_task(*_args, **_kwargs):
            task_counter["n"] += 1
            return fake_db.register_task(SimpleNamespace(id=task_counter["n"], task_type="chat_summary"))

        with (
            patch("app.services.ai_chat.compaction.create_ai_task", side_effect=fake_create_task) as mock_create,
            patch("app.services.ai_chat.compaction.ai_service_task_result", side_effect=fake_task_result),
            patch(
                "app.services.ai_chat.compaction.finish_ai_task",
                side_effect=lambda db, t, status, **kw: finished.append({"status": status, "kwargs": kw, "task": t}),
            ),
        ):
            ran = asyncio.run(
                compact_chat_context_sync(
                    fake_db,
                    session_obj,
                    self._small_budget(),
                    model_ref="deepseek/deepseek-v4",
                    model_override=model_override,
                )
            )
        return ran, mock_create, captured_calls, finished

    def test_sync_compacts_oldest_messages_with_20s_timeout_and_updates_session(self):
        session_obj = _session()
        rows = _alternating_rows(12, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)

        ran, mock_create, calls, finished = self._run_sync(fake_db, session_obj)

        self.assertTrue(ran)
        self.assertEqual(len(calls), 1)
        self.assertGreater(calls[0]["read_timeout_seconds"], 0)
        self.assertLessEqual(calls[0]["read_timeout_seconds"], SYNC_COMPACT_TIMEOUT_SECONDS)
        self.assertEqual(calls[0]["task_type"], "chat_summary")
        self.assertEqual(session_obj.context_summary, "目标与JD要点：Go 后端")
        self.assertIsNotNone(session_obj.summary_message_id)
        self.assertGreaterEqual(session_obj.summary_message_id, 6)
        self.assertEqual(mock_create.call_args.args[2], "chat_summary")
        self.assertEqual(finished[0]["status"], "success")
        self.assertFalse(finished[0]["kwargs"].get("settle", True))
        self.assertEqual(finished[0]["kwargs"]["token_usage"]["total_tokens"], 160)

    def test_empty_summary_preserves_previous_summary_while_advancing_watermark(self):
        session_obj = _session(context_summary="旧记忆：禁止修改第一段经历", summary_message_id=2)
        rows = _alternating_rows(14, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)

        ran, _mock_create, _calls, finished = self._run_sync(
            fake_db,
            session_obj,
            result=({"summary": ""}, [{"input_tokens": 50, "output_tokens": 5}]),
        )

        self.assertTrue(ran)
        # 绝不能被空串清空旧记忆
        self.assertEqual(session_obj.context_summary, "旧记忆：禁止修改第一段经历")
        self.assertGreater(session_obj.summary_message_id, 2)
        self.assertEqual(finished[0]["status"], "success")

    def test_failure_degrades_gracefully_and_keeps_watermark(self):
        session_obj = _session(context_summary="旧摘要", summary_message_id=2)
        rows = _alternating_rows(14, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)

        ran, _mock_create, _calls, finished = self._run_sync(
            fake_db,
            session_obj,
            raise_error=RuntimeError("模型超时"),
        )

        self.assertFalse(ran)
        self.assertEqual(session_obj.summary_message_id, 2)
        self.assertEqual(session_obj.context_summary, "旧摘要")
        self.assertEqual(finished[0]["status"], "failed")
        self.assertIn("模型超时", finished[0]["kwargs"].get("error_message") or "")

    def test_discards_stale_summary_when_session_cleared_or_cas_missed(self):
        # 情况 1：压缩期间消息被清空（正常跳过，不计入 AI 故障率）
        session_cleared = _session()
        fake_db_cleared = _FakeSyncCompactionDb(session_cleared, _alternating_rows(12, char_len=60), message_exists=False)
        ran1, _, _, finished1 = self._run_sync(fake_db_cleared, session_cleared)
        self.assertFalse(ran1)
        self.assertIsNone(session_cleared.context_summary)
        self.assertIsNone(session_cleared.summary_message_id)
        self.assertEqual(finished1[0]["status"], "success")
        self.assertTrue(finished1[0]["kwargs"]["output_data"].get("skipped"))
        self.assertEqual(finished1[0]["kwargs"]["output_data"].get("reason"), "messages_cleared")

        # 情况 2：CAS rowcount == 0（其他回合先写入了）
        session_cas = _session()
        fake_db_cas = _FakeSyncCompactionDb(session_cas, _alternating_rows(12, char_len=60), cas_rowcount=0)
        ran2, _, _, finished2 = self._run_sync(fake_db_cas, session_cas)
        self.assertFalse(ran2)
        self.assertIsNone(session_cas.context_summary)
        self.assertIsNone(session_cas.summary_message_id)
        self.assertEqual(finished2[0]["status"], "success")
        self.assertTrue(finished2[0]["kwargs"]["output_data"].get("skipped"))
        self.assertEqual(finished2[0]["kwargs"]["output_data"].get("reason"), "watermark_conflict")

    def test_cas_commit_uses_refresh_after_finish_ai_task_without_dirtying_session(self):
        session_obj = _session()
        rows = _alternating_rows(12, char_len=60)
        order: list[str] = []

        class _RefreshTrackingDb(_FakeSyncCompactionDb):
            def refresh(self, obj):
                order.append("refresh")
                # 模拟数据库已由并发清空重置：refresh 读取权威值，不能被脏写覆盖
                obj.context_summary = "目标与JD要点：Go 后端"
                obj.summary_message_id = 8

        fake_db = _RefreshTrackingDb(session_obj, rows)

        def fake_finish(db, t, status, **kw):
            # 在 finish_ai_task 提交瞬间，session 绝不能在 CAS commit 后被提前改脏
            self.assertIsNone(session_obj.context_summary)
            self.assertIsNone(session_obj.summary_message_id)
            order.append("finish_ai_task")

        with (
            patch(
                "app.services.ai_chat.compaction.create_ai_task",
                return_value=fake_db.register_task(SimpleNamespace(id=61, task_type="chat_summary")),
            ),
            patch(
                "app.services.ai_chat.compaction.ai_service_task_result",
                new=AsyncMock(return_value=({"summary": "目标与JD要点：Go 后端"}, [{"input_tokens": 10, "output_tokens": 5}])),
            ),
            patch("app.services.ai_chat.compaction.finish_ai_task", side_effect=fake_finish),
        ):
            ran = asyncio.run(
                compact_chat_context_sync(
                    fake_db,
                    session_obj,
                    self._small_budget(),
                    model_ref="deepseek/deepseek-v4",
                )
            )
        self.assertTrue(ran)
        self.assertEqual(order, ["finish_ai_task", "refresh"])
        self.assertEqual(session_obj.summary_message_id, 8)

    def test_wall_clock_timeout_aborts_slow_compaction_and_degrades(self):
        session_obj = _session()
        rows = _alternating_rows(12, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)
        finished: list[dict] = []

        async def slow_task_result(*_args, **_kwargs):
            await asyncio.sleep(1.0)
            return {"summary": "迟到的摘要"}, []

        with (
            patch(
                "app.services.ai_chat.compaction.create_ai_task",
                return_value=fake_db.register_task(SimpleNamespace(id=71, task_type="chat_summary")),
            ),
            patch("app.services.ai_chat.compaction.ai_service_task_result", side_effect=slow_task_result),
            patch(
                "app.services.ai_chat.compaction.finish_ai_task",
                side_effect=lambda db, t, status, **kw: finished.append({"status": status, "kwargs": kw}),
            ),
        ):
            ran = asyncio.run(
                compact_chat_context_sync(
                    fake_db,
                    session_obj,
                    self._small_budget(),
                    model_ref="deepseek/deepseek-v4",
                    timeout_seconds=0.15,
                )
            )
        self.assertFalse(ran)
        self.assertIsNone(session_obj.summary_message_id)
        self.assertEqual(finished[0]["status"], "failed")
        self.assertIn("超时", finished[0]["kwargs"].get("error_message") or "")

    def test_byok_error_message_redacts_api_key_and_base_url(self):
        session_obj = _session()
        rows = _alternating_rows(12, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)
        byok_override = {
            "provider": "byok-user",
            "model": "gpt-4o-mini",
            "base_url": "https://private-proxy.example.net/v1",
            "api_key": "custom-non-sk-token-987654",
        }

        ran, _mock_create, _calls, finished = self._run_sync(
            fake_db,
            session_obj,
            raise_error=RuntimeError(
                "HTTP 401 from https://private-proxy.example.net/v1 rejected token custom-non-sk-token-987654"
            ),
            model_override=byok_override,
        )
        self.assertFalse(ran)
        self.assertEqual(finished[0]["status"], "failed")
        err_msg = finished[0]["kwargs"].get("error_message") or ""
        self.assertNotIn("custom-non-sk-token-987654", err_msg)
        self.assertNotIn("private-proxy.example.net", err_msg)
        self.assertIn("[REDACTED]", err_msg)

    def test_multi_batch_compaction_runs_two_batches_in_order(self):
        session_obj = _session()
        # 构造 90 条消息，单批最多 40 条，应连续压缩 2 批并推进两轮 watermark
        rows = _alternating_rows(90, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)
        ran, _mock_create, calls, finished = self._run_sync(fake_db, session_obj)
        self.assertTrue(ran)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(finished), 2)
        self.assertGreaterEqual(session_obj.summary_message_id, 78)

    def test_byok_compaction_forwards_model_override_and_redacts_secrets_in_task(self):
        session_obj = _session()
        rows = _alternating_rows(12, char_len=60)
        fake_db = _FakeSyncCompactionDb(session_obj, rows)
        byok_override = {
            "provider": "byok-user",
            "model": "gpt-4o-mini",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-secret-user-key-999",
            "context_window": 32_000,
        }

        ran, mock_create, calls, finished = self._run_sync(
            fake_db,
            session_obj,
            model_override=byok_override,
        )

        self.assertTrue(ran)
        self.assertEqual(len(calls), 1)
        # BYOK 压缩走自带模型，不传平台 model_ref
        self.assertIsNone(calls[0]["model_ref"])
        self.assertEqual(calls[0]["model_override"], byok_override)
        # 任务表记录脱敏后的模型名，绝不落明文密钥或接入地址
        self.assertEqual(mock_create.call_args.kwargs.get("model_name"), "byok/gpt-4o-mini")
        input_data = mock_create.call_args.kwargs.get("input_data") or {}
        self.assertTrue(input_data.get("byok"))
        self.assertEqual(input_data.get("model"), "byok/gpt-4o-mini")
        self.assertNotIn("sk-secret-user-key-999", str(input_data))
        self.assertNotIn("api.example.com", str(input_data))
        self.assertEqual(finished[0]["status"], "success")

    def test_stream_emits_compacting_phase_before_calling_chat_model(self):
        session_obj = _session()
        user = SimpleNamespace(id=7)
        resume = SimpleNamespace(id=3, title="简历", resume_data={})
        user_msg = SimpleNamespace(id=99, content="继续优化项目", attachments=[])
        byok_override = {
            "model": "gpt-4o-mini",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-1",
            "context_window": 16_384,
        }
        planned = (None, [FormattedHistoryItem(id=10, role="user", content="旧消息", tokens=100)])

        async def fake_compact(_db, sess, *_args, **_kwargs):
            sess.context_summary = "摘" * 1_500
            sess.summary_message_id = 10
            return True

        async def fake_chat_events(*_args, **_kwargs):
            yield {"type": "delta", "text": "好的"}
            yield {"type": "result", "data": {}}

        async def run():
            with (
                patch.object(ai_chat_service, "plan_sync_compaction", return_value=planned),
                patch.object(ai_chat_service, "compact_chat_context_sync", new=AsyncMock(side_effect=fake_compact)) as mock_compact,
                patch.object(
                    ai_chat_service,
                    "build_ai_service_context",
                    return_value={"resume": {}, "history": [], "pending_change": {}},
                ) as mock_ctx,
                patch.object(ai_chat_service, "owned_object_names", return_value=set()),
                patch.object(ai_chat_service, "ai_service_chat_events", side_effect=fake_chat_events),
                patch.object(
                    ai_chat_service,
                    "_save_assistant_message",
                    return_value=SimpleNamespace(model_dump=lambda mode="json": {"id": 100, "content": "好的"}),
                ),
            ):
                events = [
                    e
                    async for e in ai_chat_service._stream_ai_service_reply(
                        db=None,
                        user=user,
                        resume=resume,
                        session=session_obj,
                        user_message=user_msg,
                        model_config=None,
                        model_override=byok_override,
                    )
                ]
                return events, mock_compact, mock_ctx

        events, mock_compact, mock_ctx = asyncio.run(run())
        self.assertEqual(events[0], {"type": "phase", "phase": "compacting", "text": "正在整理对话记忆"})
        mock_compact.assert_awaited_once()
        self.assertEqual(mock_compact.call_args.kwargs.get("before_id"), 99)
        self.assertEqual(mock_compact.call_args.kwargs.get("model_override"), byok_override)
        self.assertEqual(mock_compact.call_args.kwargs.get("initial_plan"), planned)
        # 压缩生成新摘要后，传给 build_ai_service_context 的 budget 硬顶应扣除新摘要开销
        pre_budget = mock_compact.call_args.args[2]
        post_budget = mock_ctx.call_args.kwargs.get("budget")
        self.assertLess(post_budget.hard_limit_tokens, pre_budget.hard_limit_tokens)


if __name__ == "__main__":
    unittest.main()
