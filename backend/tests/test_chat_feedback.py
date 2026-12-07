"""R0 轨迹归因与用户反馈（点赞/点踩、决策、重新生成）闭环单测。"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.ai import router as ai_router
from app.core.database import Base, get_db
from app.core.exceptions import register_exception_handlers
from app.core.security import get_current_user
from app.models.ai_chat import AiChatMessage, AiChatSession
from app.models.ai_trace import AiAgentTrace
from app.models.resume import Resume
from app.models.user import User
from app.schemas.ai import AiServiceTraceRequest
from app.services.ai_chat.changes import resolve_chat_change, tool_issue_category
from app.services.ai_chat_service import _regenerate_turn, submit_chat_feedback
from app.services.ai_task_service import append_trace_feedback, record_agent_trace
from scripts.export_traces import filter_and_bucket_rows


def _make_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


class ChatFeedbackAndTraceR0Test(unittest.TestCase):
    def setUp(self):
        self.SessionLocal = _make_session_factory()
        self.db = self.SessionLocal()

        self.user = User(
            id=1,
            email="u1@example.com",
            username="u1",
            password_hash="x",
            role="user",
            status="active",
        )
        self.other_user = User(
            id=2,
            email="u2@example.com",
            username="u2",
            password_hash="x",
            role="user",
            status="active",
        )
        self.resume = Resume(
            id=10,
            user_id=1,
            title="后端工程师简历",
            template_id="classic",
            template_config={},
            language="zh",
            resume_data={"basics": {"name": "张三"}},
            revision=1,
        )
        self.chat_session = AiChatSession(
            id=100,
            user_id=1,
            resume_id=10,
            title="诊断对话",
        )
        self.user_msg = AiChatMessage(
            id=1001,
            session_id=100,
            user_id=1,
            resume_id=10,
            role="user",
            content="/诊断",
        )
        self.trace_id = "trace-uuid-0001-aaaa-bbbb"
        self.assistant_msg = AiChatMessage(
            id=1002,
            session_id=100,
            user_id=1,
            resume_id=10,
            role="assistant",
            content="这里是诊断建议。",
            turn_id=1001,
            trace_id=self.trace_id,
            action_status="none",
        )
        self.trace_row = AiAgentTrace(
            trace_id=self.trace_id,
            turn_id=1001,
            session_id=100,
            user_id=1,
            resume_id=10,
            outcome="ok",
            model="deepseek/deepseek-chat",
            prompt_versions={"rules": "r1", "schema": "s1", "skill": "diagnose"},
            events=[
                {"v": 1, "seq": 0, "type": "turn_start", "trace_id": self.trace_id, "ts": 1000, "t_ms": 0},
                {
                    "v": 1,
                    "seq": 1,
                    "type": "turn_end",
                    "trace_id": self.trace_id,
                    "ts": 3000,
                    "t_ms": 2000,
                    "outcome": "ok",
                    "task_success": None,
                    "task_success_basis": "no_tool_call",
                },
            ],
            event_count=2,
            create_time=datetime.now(),
        )
        self.db.add_all([self.user, self.other_user, self.resume, self.chat_session, self.user_msg, self.assistant_msg, self.trace_row])
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _make_client(self, current_user: User | None):
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(ai_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        if current_user is not None:
            app.dependency_overrides[get_current_user] = lambda: current_user
        return TestClient(app)

    def test_empty_proposal_issue_is_classified_as_business(self):
        self.assertEqual(tool_issue_category("未提供需要修改的模块内容"), "business")
        self.assertEqual(tool_issue_category("未提供需要修改的内容"), "business")
        self.assertEqual(tool_issue_category("模型没有生成实际内容变化，未创建待确认修改。"), "business")
        self.assertEqual(tool_issue_category("第 1 条记录包含不支持的字段：foo"), "validation")

    def test_feedback_endpoint_requires_auth(self):
        client = self._make_client(None)
        resp = client.post("/api/ai/resume-chat/10/messages/1002/feedback", json={"rating": "up"})
        self.assertEqual(resp.status_code, 401)

    def test_feedback_thumbs_up_down_reason_and_clear_append_trace_events(self):
        client = self._make_client(self.user)

        # 点赞（自动忽略 reason）
        resp = client.post(
            "/api/ai/resume-chat/10/messages/1002/feedback",
            json={"rating": "up", "reason": "hallucination"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["feedback_rating"], "up")
        self.assertIsNone(data["feedback_reason"])

        # 点踩 + 结构化原因
        resp = client.post(
            "/api/ai/resume-chat/10/messages/1002/feedback",
            json={"rating": "down", "reason": "generic_copy"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertEqual(data["feedback_rating"], "down")
        self.assertEqual(data["feedback_reason"], "generic_copy")

        # 取消评价
        resp = client.post(
            "/api/ai/resume-chat/10/messages/1002/feedback",
            json={"rating": None},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertIsNone(data["feedback_rating"])
        self.assertIsNone(data["feedback_reason"])

        # 非法原因枚举返回 422
        bad = client.post(
            "/api/ai/resume-chat/10/messages/1002/feedback",
            json={"rating": "down", "reason": "free_text_with_pii"},
        )
        self.assertEqual(bad.status_code, 422)

        # 检查轨迹已按顺序追加三条 L1 feedback 事件
        trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == self.trace_id))
        assert trace is not None
        fb_events = [ev for ev in (trace.events or []) if ev.get("type") == "feedback"]
        self.assertEqual([ev["action"] for ev in fb_events], ["thumbs_up", "thumbs_down", "feedback_cleared"])
        self.assertEqual(fb_events[1]["reason"], "generic_copy")
        self.assertEqual(fb_events[1]["source"], "explicit")
        self.assertEqual(trace.event_count, len(trace.events or []))

    def test_feedback_rejects_other_user_and_user_role_message(self):
        # 其他用户无法评价
        other_client = self._make_client(self.other_user)
        resp = other_client.post("/api/ai/resume-chat/10/messages/1002/feedback", json={"rating": "up"})
        self.assertEqual(resp.status_code, 404)

        # 不能评价 user 角色消息
        own_client = self._make_client(self.user)
        resp = own_client.post("/api/ai/resume-chat/10/messages/1001/feedback", json={"rating": "up"})
        self.assertEqual(resp.status_code, 404)

    def test_decision_reject_and_apply_append_feedback_to_trace(self):
        reject_trace_id = "trace-uuid-0002-reject"
        apply_trace_id = "trace-uuid-0003-apply"
        self.db.add_all(
            [
                AiAgentTrace(
                    trace_id=reject_trace_id,
                    turn_id=1003,
                    session_id=100,
                    user_id=1,
                    resume_id=10,
                    outcome="ok",
                    model="deepseek/deepseek-chat",
                    prompt_versions={"rules": "r1", "schema": "s1", "skill": "polish"},
                    events=[
                        {"v": 1, "seq": 0, "type": "turn_start", "trace_id": reject_trace_id, "ts": 1000, "t_ms": 0},
                        {"v": 1, "seq": 1, "type": "turn_end", "trace_id": reject_trace_id, "ts": 2000, "t_ms": 1000},
                    ],
                    event_count=2,
                ),
                AiAgentTrace(
                    trace_id=apply_trace_id,
                    turn_id=1005,
                    session_id=100,
                    user_id=1,
                    resume_id=10,
                    outcome="ok",
                    model="deepseek/deepseek-chat",
                    prompt_versions={"rules": "r1", "schema": "s1", "skill": "polish"},
                    events=[
                        {"v": 1, "seq": 0, "type": "turn_start", "trace_id": apply_trace_id, "ts": 1000, "t_ms": 0},
                        {"v": 1, "seq": 1, "type": "turn_end", "trace_id": apply_trace_id, "ts": 2000, "t_ms": 1000},
                    ],
                    event_count=2,
                ),
                AiChatMessage(
                    id=1004,
                    session_id=100,
                    user_id=1,
                    resume_id=10,
                    role="assistant",
                    content="已修改姓名（将驳回）",
                    optimized_resume_data={"basics": {"name": "李四"}},
                    turn_id=1003,
                    trace_id=reject_trace_id,
                    action_status="pending",
                ),
            ]
        )
        self.db.commit()

        resolve_chat_change(self.db, self.user, self.resume, 1004, "reject")
        reject_trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == reject_trace_id))
        assert reject_trace is not None
        reject_events = [ev for ev in (reject_trace.events or []) if ev.get("type") == "feedback"]
        self.assertEqual(len(reject_events), 1)
        self.assertEqual(reject_events[0]["source"], "decision")
        self.assertEqual(reject_events[0]["action"], "rejected")

        self.db.add(
            AiChatMessage(
                id=1006,
                session_id=100,
                user_id=1,
                resume_id=10,
                role="assistant",
                content="已修改姓名（将应用）",
                optimized_resume_data={"basics": {"name": "王五"}},
                turn_id=1005,
                trace_id=apply_trace_id,
                action_status="pending",
            )
        )
        self.db.commit()

        resolve_chat_change(self.db, self.user, self.resume, 1006, "apply")
        apply_trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == apply_trace_id))
        assert apply_trace is not None
        apply_events = [ev for ev in (apply_trace.events or []) if ev.get("type") == "feedback"]
        self.assertEqual(len(apply_events), 1)
        self.assertEqual(apply_events[0]["source"], "decision")
        self.assertEqual(apply_events[0]["action"], "applied")

    def test_missing_trace_id_never_contaminates_older_turn_and_backfills_on_late_record(self):
        # 重新生成后新回复带新 trace_id=T2 与旧 turn_id=1001；若 T2 尚未落库，反馈绝不能误写到旧轨迹 T1。
        late_trace_id = "trace-uuid-0002-late-regen"
        regen_msg = AiChatMessage(
            id=1010,
            session_id=100,
            user_id=1,
            resume_id=10,
            role="assistant",
            content="重新生成后的回复",
            turn_id=1001,
            trace_id=late_trace_id,
            action_status="none",
        )
        self.db.add(regen_msg)
        self.db.commit()

        out = submit_chat_feedback(self.db, self.user, self.resume, 1010, "down", "off_target")
        self.assertEqual(out.feedback_rating, "down")
        self.assertEqual(out.feedback_reason, "off_target")

        # 旧轨迹 T1 不应被污染
        old_trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == self.trace_id))
        assert old_trace is not None
        self.assertEqual([ev for ev in (old_trace.events or []) if ev.get("type") == "feedback"], [])

        # 当 T2 稍后落库时，自动回填消息上已有的显式反馈
        record_agent_trace(
            self.db,
            AiServiceTraceRequest(
                trace_id=late_trace_id,
                turn_id=1001,
                session_id=100,
                user_id=1,
                resume_id=10,
                outcome="ok",
                model="deepseek/deepseek-chat",
                prompt_versions={"rules": "r1", "schema": "s1", "skill": "diagnose"},
                events=[
                    {"v": 1, "seq": 0, "type": "turn_start", "trace_id": late_trace_id, "ts": 5000, "t_ms": 0},
                    {"v": 1, "seq": 1, "type": "turn_end", "trace_id": late_trace_id, "ts": 6000, "t_ms": 1000},
                ],
            ),
        )
        late_trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == late_trace_id))
        assert late_trace is not None
        fb_events = [ev for ev in (late_trace.events or []) if ev.get("type") == "feedback"]
        self.assertEqual(len(fb_events), 1)
        self.assertEqual(fb_events[0]["source"], "explicit")
        self.assertEqual(fb_events[0]["action"], "thumbs_down")
        self.assertEqual(fb_events[0]["reason"], "off_target")

    def test_service_layer_feedback_strips_unknown_reason_to_protect_l1_privacy(self):
        out = submit_chat_feedback(
            self.db,
            self.user,
            self.resume,
            1002,
            "down",
            "arbitrary_pii_text",
        )
        self.assertEqual(out.feedback_rating, "down")
        self.assertIsNone(out.feedback_reason)
        trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == self.trace_id))
        assert trace is not None
        fb_events = [ev for ev in (trace.events or []) if ev.get("type") == "feedback"]
        self.assertEqual(len(fb_events), 1)
        self.assertNotIn("reason", fb_events[0])

    def test_regenerate_turn_does_not_mark_unrelated_later_turn_when_target_had_no_reply(self):
        # user_msg_a(id=2001) 当时中断无助手回复，随后 user_msg_b(id=2002) 有正常回复 assistant_b(id=2003, trace=T_B)
        trace_b_id = "trace-uuid-turn-b-unrelated"
        self.db.add_all(
            [
                AiChatMessage(id=2001, session_id=100, user_id=1, resume_id=10, role="user", content="第一次提问"),
                AiChatMessage(id=2002, session_id=100, user_id=1, resume_id=10, role="user", content="第二次提问"),
                AiChatMessage(
                    id=2003,
                    session_id=100,
                    user_id=1,
                    resume_id=10,
                    role="assistant",
                    content="第二次的正常回复",
                    turn_id=2002,
                    trace_id=trace_b_id,
                    action_status="none",
                ),
                AiAgentTrace(
                    trace_id=trace_b_id,
                    turn_id=2002,
                    session_id=100,
                    user_id=1,
                    resume_id=10,
                    outcome="ok",
                    model="deepseek/deepseek-chat",
                    prompt_versions={"rules": "r1", "schema": "s1", "skill": None},
                    events=[
                        {"v": 1, "seq": 0, "type": "turn_start", "trace_id": trace_b_id, "ts": 1000, "t_ms": 0},
                        {"v": 1, "seq": 1, "type": "turn_end", "trace_id": trace_b_id, "ts": 2000, "t_ms": 1000},
                    ],
                    event_count=2,
                ),
            ]
        )
        self.db.commit()

        async def _empty_reply(*_args, **_kwargs):
            if False:
                yield {}

        async def _run():
            with (
                patch("app.services.ai_chat_service._prepare_turn_model", new=AsyncMock(return_value=(None, None, [], None))),
                patch("app.services.ai_chat_service._stream_ai_service_reply", side_effect=_empty_reply),
            ):
                return [ev async for ev in _regenerate_turn(self.db, self.user, self.resume, 2001)]

        events = asyncio.run(_run())
        self.assertEqual(events[0]["type"], "start")
        trace_b = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == trace_b_id))
        assert trace_b is not None
        self.assertEqual([ev for ev in (trace_b.events or []) if ev.get("type") == "feedback"], [])

    def test_trace_retry_overwrite_preserves_existing_feedback_events(self):
        ok = append_trace_feedback(
            self.db,
            user_id=1,
            trace_id=self.trace_id,
            source="explicit",
            action="thumbs_down",
            reason="off_target",
        )
        self.assertTrue(ok)

        payload = AiServiceTraceRequest(
            trace_id=self.trace_id,
            turn_id=1001,
            session_id=100,
            user_id=1,
            resume_id=10,
            outcome="ok",
            model="deepseek/deepseek-chat",
            prompt_versions={"rules": "r1", "schema": "s1", "skill": "diagnose"},
            events=[
                {"v": 1, "seq": 0, "type": "turn_start", "trace_id": self.trace_id, "ts": 1000, "t_ms": 0},
                {"v": 1, "seq": 1, "type": "turn_end", "trace_id": self.trace_id, "ts": 3000, "t_ms": 2000},
            ],
        )
        count = record_agent_trace(self.db, payload)
        self.assertEqual(count, 2)

        trace = self.db.scalar(select(AiAgentTrace).where(AiAgentTrace.trace_id == self.trace_id))
        assert trace is not None
        fb_events = [ev for ev in (trace.events or []) if ev.get("type") == "feedback"]
        self.assertEqual(len(fb_events), 1)
        self.assertEqual(fb_events[0]["action"], "thumbs_down")
        self.assertEqual(fb_events[0]["reason"], "off_target")

    def test_export_traces_filters_and_buckets_by_skill_task_success_and_reason_code(self):
        rows = [
            SimpleNamespace(
                trace_id="t1",
                outcome="ok",
                prompt_versions={"skill": "polish"},
                events=[
                    {"type": "tool_result", "ok": False, "reason_code": "empty_proposal"},
                    {"type": "turn_end", "task_success": False, "task_success_basis": "all_tools_failed"},
                ],
            ),
            SimpleNamespace(
                trace_id="t2",
                outcome="ok",
                prompt_versions={"skill": "polish"},
                events=[
                    {"type": "tool_result", "ok": True},
                    {"type": "turn_end", "task_success": None, "task_success_basis": "awaiting_decision"},
                    {"type": "feedback", "source": "decision", "action": "applied"},
                ],
            ),
            SimpleNamespace(
                trace_id="t3",
                outcome="ok",
                prompt_versions={"skill": "diagnose"},
                events=[
                    {"type": "turn_end", "task_success": None, "task_success_basis": "no_tool_call"},
                    {"type": "feedback", "source": "explicit", "action": "thumbs_down"},
                    {"type": "feedback", "source": "explicit", "action": "thumbs_down", "reason": "generic_copy"},
                ],
            ),
            SimpleNamespace(
                trace_id="t4",
                outcome="ok",
                prompt_versions={"skill": "diagnose"},
                events=[
                    {"type": "turn_end", "task_success": None, "task_success_basis": "no_tool_call"},
                    {"type": "feedback", "source": "explicit", "action": "thumbs_down", "reason": "off_target"},
                    {"type": "feedback", "source": "explicit", "action": "feedback_cleared"},
                ],
            ),
        ]

        failed_polish, reason_counts = filter_and_bucket_rows(
            rows,
            skill="polish",
            task_success="false",
            bucket="reason_code",
        )
        self.assertEqual([r.trace_id for r in failed_polish], ["t1"])
        self.assertEqual(reason_counts["empty_proposal"], 1)

        applied_polish, _ = filter_and_bucket_rows(rows, skill="polish", task_success="true")
        self.assertEqual([r.trace_id for r in applied_polish], ["t2"])

        # 纯咨询点踩回合应归为 task_success="false"，已取消的点踩回合归为 "unknown"
        failed_diagnose, _ = filter_and_bucket_rows(rows, skill="diagnose", task_success="false")
        self.assertEqual([r.trace_id for r in failed_diagnose], ["t3"])
        unknown_diagnose, _ = filter_and_bucket_rows(rows, skill="diagnose", task_success="unknown")
        self.assertEqual([r.trace_id for r in unknown_diagnose], ["t4"])

        # 显式反馈按最终态折叠：点踩→选原因只计一次，取消后归 none
        _, fb_counts = filter_and_bucket_rows(rows, bucket="feedback")
        self.assertEqual(fb_counts["thumbs_down:generic_copy"], 1)
        self.assertEqual(fb_counts["thumbs_down"], 0)
        self.assertEqual(fb_counts["applied"], 1)
        self.assertEqual(fb_counts["none"], 2)

        # limit 与分桶口径一致
        limited, limited_counts = filter_and_bucket_rows(rows, bucket="skill", limit=2)
        self.assertEqual(len(limited), 2)
        self.assertEqual(sum(limited_counts.values()), 2)

    def test_feedback_survives_trace_side_channel_rollback(self):
        """旁路轨迹追写触发异常并回滚会话时，不能令已物化响应重新查库崩溃。"""
        def _boom(*args, **kwargs):
            self.db.rollback()
            return False

        with patch("app.services.ai_chat_service.append_trace_feedback", side_effect=_boom):
            out = submit_chat_feedback(self.db, self.user, self.resume, 1002, "up", None)
        self.assertEqual(out.id, 1002)
        self.assertEqual(out.feedback_rating, "up")

    def test_export_traces_rejects_negative_limit_and_blank_skill(self):
        from scripts.export_traces import main as export_main

        with self.assertRaises(SystemExit):
            export_main(["--limit", "-1"])
        with self.assertRaises(SystemExit):
            export_main(["--skill", "   "])

    def test_export_traces_merges_auto_use_skill_and_splits_skill_source(self):
        rows = [
            # 1. 模型自主 use_skill 成功（tool_result.skill_id）
            SimpleNamespace(
                trace_id="auto_match",
                outcome="ok",
                prompt_versions={"skill": None},
                events=[
                    {"type": "tool_call", "call_id": "c1", "name": "use_skill", "args_digest": {"skill": "JD匹配"}},
                    {"type": "tool_result", "call_id": "c1", "name": "use_skill", "ok": True, "skill_id": "match"},
                    {"type": "turn_end", "task_success": None},
                ],
            ),
            # 2. 模型猜错技能名导致 ok=False，既不计入技能分桶，兜底也不污染 task_success
            SimpleNamespace(
                trace_id="auto_failed",
                outcome="ok",
                prompt_versions={"skill": None},
                events=[
                    {"type": "tool_call", "call_id": "c3", "name": "use_skill", "args_digest": {"skill": "不存在"}},
                    {"type": "tool_result", "call_id": "c3", "name": "use_skill", "ok": False, "reason_code": "skill_not_found"},
                ],
            ),
            # 3. 斜杠 optimize 叠加自主 diagnose，以及重复调用 optimize（去重）
            SimpleNamespace(
                trace_id="combo",
                outcome="ok",
                prompt_versions={"skill": "optimize"},
                events=[
                    {"type": "tool_call", "call_id": "c4", "name": "use_skill", "args_digest": {"skill": "诊断"}},
                    {"type": "tool_result", "call_id": "c4", "name": "use_skill", "ok": True, "skill_id": "diagnose"},
                    {"type": "tool_call", "call_id": "c5", "name": "use_skill", "args_digest": {"skill": "优化改写"}},
                    {"type": "tool_result", "call_id": "c5", "name": "use_skill", "ok": True, "skill_id": "optimize"},
                    {"type": "turn_end", "task_success": None},
                ],
            ),
        ]

        _, skill_counts = filter_and_bucket_rows(rows, bucket="skill")
        self.assertEqual(dict(skill_counts), {"match": 1, "diagnose": 1, "optimize": 1, "none": 1})

        _, source_counts = filter_and_bucket_rows(rows, bucket="skill_source")
        self.assertEqual(
            dict(source_counts),
            {"match:auto": 1, "diagnose:auto": 1, "optimize:slash": 1, "none": 1},
        )

        # 按来源过滤后再按来源分桶：只统计命中的 auto 项，不把同行的 optimize:slash 混入
        auto_rows, auto_source_counts = filter_and_bucket_rows(rows, skill_source="auto", bucket="skill_source")
        self.assertEqual([r.trace_id for r in auto_rows], ["auto_match", "combo"])
        self.assertEqual(dict(auto_source_counts), {"match:auto": 1, "diagnose:auto": 1})

        # 精确联合过滤：diagnose + auto 命中 combo，diagnose + slash 命中 0 条
        diag_auto, _ = filter_and_bucket_rows(rows, skill="diagnose", skill_source="auto")
        self.assertEqual([r.trace_id for r in diag_auto], ["combo"])
        diag_slash, _ = filter_and_bucket_rows(rows, skill="diagnose", skill_source="slash")
        self.assertEqual(diag_slash, [])
        none_rows, ts_counts = filter_and_bucket_rows(rows, skill="none", bucket="task_success")
        self.assertEqual([r.trace_id for r in none_rows], ["auto_failed"])
        self.assertEqual(dict(ts_counts), {"unknown": 1})


if __name__ == "__main__":
    unittest.main()
