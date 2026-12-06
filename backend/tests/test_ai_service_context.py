import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.models.resume import Resume
from app.services.ai_chat_service import build_ai_service_context


class _PendingStub:
    id = 42
    suggestions = ["建议一", "建议二"]
    base_revision = None
    base_resume_data = None
    optimized_resume_data = {
        "basics": {"name": "张三", "title": "高级后端工程师"},
        "skills": [{"name": "Python"}],
        "work": [{"company": "某厂"}],
        "custom_sections": [{"id": "sec1", "title": "荣誉"}],
    }


class _DbStub:
    """Minimal session stand-in: only needs scalar() to return the pending change."""

    def __init__(self, pending=None) -> None:
        self._pending = pending

    def scalar(self, *args, **kwargs):
        return self._pending


class AiServiceContextBuildTest(unittest.TestCase):
    """Verify build_ai_service_context assembles the injected context from MySQL.

    Pure unit test: list_chat_messages is patched and the session is a stub, so no
    SQLite/MySQL is required (the local venv cannot load _sqlite3).
    """

    def _resume(self) -> Resume:
        return Resume(
            id=7,
            user_id=1,
            title="后端工程师简历",
            resume_data={
                "basics": {"name": "张三", "title": "后端工程师"},
                "skills": [{"name": "Python"}],
                "work": [{"company": "某厂"}],
                "custom_sections": [{"id": "sec1", "title": "荣誉"}],
            },
            template_config={},
        )

    def _history(self, *items: tuple[str, str]) -> list[SimpleNamespace]:
        return [SimpleNamespace(role=role, content=text) for role, text in items]

    def test_context_includes_resume_snapshot_history_and_pending(self) -> None:
        resume = self._resume()
        history = self._history(("user", "帮我看看简历"), ("assistant", "好的，你希望重点优化什么？"))
        with patch(
            "app.services.ai_chat_service.list_chat_messages", return_value=history
        ) as mock_list:
            context = build_ai_service_context(_DbStub(pending=None), SimpleNamespace(id=1), resume)

        # 简历全文随上下文下发（Agent 不必再读一次），字段清单单独给一行一模块
        self.assertEqual(context["resume"]["id"], 7)
        self.assertEqual(context["resume"]["title"], "后端工程师简历")
        self.assertEqual(context["resume"]["data"]["basics"]["name"], "张三")
        self.assertIn("work", context["resume"]["data"])
        self.assertIn("work:", context["resume_fields"])
        self.assertIn("highlights", context["resume_fields"])
        self.assertNotIn("resume_schema", context)
        # Recent history, clipped to the configured limit
        self.assertEqual(
            context["history"],
            [
                {"role": "user", "content": "帮我看看简历"},
                {"role": "assistant", "content": "好的，你希望重点优化什么？"},
            ],
        )
        # Pending change summary shape, none outstanding
        self.assertEqual(context["pending_change"], {"exists": False, "message_id": None, "summary": []})
        mock_list.assert_called_once()

    def test_context_includes_outstanding_pending_change(self) -> None:
        resume = self._resume()
        with patch("app.services.ai_chat_service.list_chat_messages", return_value=[]):
            context = build_ai_service_context(_DbStub(pending=_PendingStub()), SimpleNamespace(id=1), resume)

        self.assertTrue(context["pending_change"]["exists"])
        self.assertEqual(context["pending_change"]["message_id"], 42)
        self.assertEqual(context["pending_change"]["summary"], ["已修改：基本信息（求职方向）"])
        self.assertEqual(
            context["pending_change"]["draft_diff"],
            {"basics": {"title": "高级后端工程师"}},
        )

    def test_context_keeps_uncompacted_history_without_dropping_head_and_forwards_before_id(self) -> None:
        resume = self._resume()
        history = self._history(
            ("user", "第一轮"),
            ("assistant", "回复一"),
            ("user", "第二轮"),
            ("assistant", "回复二"),
            ("user", "第三轮"),
        )
        with patch("app.services.ai_chat_service.list_chat_messages", return_value=history) as mock_list:
            context = build_ai_service_context(
                _DbStub(pending=None), SimpleNamespace(id=1), resume, limit=2, before_id=50
            )

        # 未超硬顶时不踢头，避免触发压缩前出现记忆盲区；并透传 before_id 排除当前提问。
        self.assertEqual(len(context["history"]), 5)
        self.assertEqual(context["history"][0], {"role": "user", "content": "第一轮"})
        self.assertEqual(context["history"][-1], {"role": "user", "content": "第三轮"})
        self.assertEqual(mock_list.call_args.kwargs.get("before_id"), 50)

    def test_pending_change_context_includes_rebased_draft_diff_and_omits_when_fully_overridden(self) -> None:
        """待确认暂存下发局部 draft_diff；期间手改后自动 rebase，全撞车归零则不下发。"""
        base_data = {
            "basics": {"name": "张三", "location": "广州"},
            "summary": {"content": "旧简介"},
        }
        pending_msg = SimpleNamespace(
            id=88,
            suggestions=["已修改：基本信息（所在城市）", "已修改：个人简介内容"],
            optimized_resume_data={
                "basics": {"name": "张三", "location": "深圳"},
                "summary": {"content": "AI 新简介"},
            },
            base_revision=1,
            base_resume_data=base_data,
        )
        # 用户手改了 location 为北京（撞车），没改 summary（保留 AI 改动）
        resume = SimpleNamespace(
            id=1,
            title="后端简历",
            revision=2,
            resume_data={"basics": {"name": "张三", "location": "北京"}, "summary": {"content": "旧简介"}},
        )
        with patch("app.services.ai_chat_service.list_chat_messages", return_value=[]):
            ctx = build_ai_service_context(_DbStub(pending=pending_msg), SimpleNamespace(id=1), resume)

        self.assertTrue(ctx["pending_change"]["exists"])
        self.assertEqual(ctx["pending_change"]["draft_diff"], {"summary": {"content": "AI 新简介"}})

        # 若用户把 summary 也手改了（全部撞车归零），不再注入待确认修改
        resume_all_edited = SimpleNamespace(
            id=1,
            title="后端简历",
            revision=3,
            resume_data={"basics": {"name": "张三", "location": "北京"}, "summary": {"content": "用户新简介"}},
        )
        with patch("app.services.ai_chat_service.list_chat_messages", return_value=[]):
            ctx_empty = build_ai_service_context(_DbStub(pending=pending_msg), SimpleNamespace(id=1), resume_all_edited)
        self.assertFalse(ctx_empty["pending_change"]["exists"])
        self.assertEqual(ctx_empty["pending_change"]["summary"], [])


if __name__ == "__main__":
    unittest.main()
