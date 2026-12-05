"""update_resume 服务间端点：Agent 的唯一写入入口。

四个旧写入工具（update_basics_field / update_section / propose_change /
import_info_fragments）在 Agent 侧合并成一个形状，这个端点就是那个形状的落点：
先把信息库条目并入快照，再按 id 合并模块改动，一次校验、一份待确认快照，
且不在这里落库。
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.service_ticket_support import service_headers
from app.api import ai as ai_module
from app.api.ai import router as ai_router
from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import register_exception_handlers

_RESUME_DATA = {
    "basics": {"name": "张三", "title": "后端工程师", "location": "广州", "phone": "13800138000"},
    "summary": {"content": "五年前端经验"},
    "work": [
        {"id": "work_1", "company": "A 公司", "position": "后端", "start_date": "2020.07"},
        {"id": "work_2", "company": "B 公司", "position": "前端", "start_date": "2021.07"},
    ],
}


def _make_client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(ai_router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: SimpleNamespace()
    return TestClient(app)


def _patch(resume_data=None, imported=None, revision=1, prev_pending=None):
    resume = SimpleNamespace(resume_data=resume_data or _RESUME_DATA, revision=revision)
    stack = [
        patch.object(ai_module, "get_resume", return_value=resume),
        patch("app.api.ai.service_callbacks.latest_pending_message", return_value=prev_pending),
    ]
    if imported is not None:
        stack.append(patch.object(ai_module, "import_info_fragments", return_value=imported))
    return stack


class UpdateResumeEndpointTest(unittest.TestCase):
    def setUp(self):
        self._original_token = settings.ai_service_token
        settings.ai_service_token = "test-token"

    def tearDown(self):
        settings.ai_service_token = self._original_token

    def _headers(self):
        return service_headers(1, 2)

    def test_rejects_missing_token(self):
        resp = _make_client().post(
            "/api/ai/service/tool/update-resume",
            json={"user_id": 1, "resume_id": 2, "updates": [{"section": "work", "proposed": []}]},
        )
        self.assertEqual(resp.status_code, 401)

    def test_merges_by_id_and_returns_pending_snapshot(self):
        stack = _patch()
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "updates": [
                        {"section": "work", "proposed": [{"id": "work_1", "position": "实习生"}]},
                        {"section": "summary", "proposed": {"content": "三句话简介"}},
                    ],
                },
                headers=self._headers(),
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        work = data["optimized_resume_data"]["work"]
        self.assertEqual(work[0]["position"], "实习生")
        self.assertEqual(work[1]["company"], "B 公司", "siblings stay untouched")
        self.assertEqual(data["optimized_resume_data"]["summary"]["content"], "三句话简介")
        self.assertTrue(data["suggestions"], "变更摘要不能为空")
        self.assertEqual(data["base_revision"], 1)

    def test_basics_is_just_another_section(self):
        stack = _patch()
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "updates": [{"section": "basics", "proposed": {"location": "深圳"}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["optimized_resume_data"]["basics"]["location"], "深圳")
        self.assertEqual(data["optimized_resume_data"]["basics"]["name"], "张三", "field-level merge")

    def test_imports_from_library_then_applies_section_changes(self):
        imported_data = {
            **_RESUME_DATA,
            "projects": [{"id": "project_1", "name": "VitaFlow", "role": "全栈"}],
        }
        stack = _patch(imported=(imported_data, ["项目经历（VitaFlow）"], []))
        with stack[0], stack[1], stack[2] as mock_import:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "from_library": [3],
                    "updates": [{"section": "summary", "proposed": {"content": "新的简介"}}],
                },
                headers=self._headers(),
            )
        mock_import.assert_called_once()
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["optimized_resume_data"]["projects"][0]["name"], "VitaFlow")
        self.assertEqual(data["optimized_resume_data"]["summary"]["content"], "新的简介")
        self.assertTrue(any(label.startswith("导入信息库：") for label in data["suggestions"]))

    def test_empty_request_is_a_business_failure(self):
        stack = _patch()
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={"user_id": 1, "resume_id": 2, "session_id": 11},
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertFalse(data["ok"])
        self.assertEqual(data["category"], "business")

    def test_unknown_section_is_rejected(self):
        stack = _patch()
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "updates": [{"section": "not_a_section", "proposed": {"x": 1}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertFalse(data["ok"])
        self.assertIn("不支持修改的简历模块", data["reason"])

    def test_missing_session_id_is_rejected_instead_of_falling_back(self):
        stack = _patch()
        with stack[0], stack[1] as mock_pending:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "updates": [{"section": "summary", "proposed": {"content": "新的简介"}}],
                },
                headers=self._headers(),
            )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("session_id", resp.json()["message"])
        mock_pending.assert_not_called()

    def test_cross_turn_pending_stacks_and_rebases_on_manual_edit(self):
        """上一轮改了工作经历和城市；期间用户手改了城市为北京；本轮再改简介时保留用户手改城市与上轮工作改动。"""
        prev_pending = SimpleNamespace(
            optimized_resume_data={
                **_RESUME_DATA,
                "basics": {**_RESUME_DATA["basics"], "location": "深圳"},
                "work": [
                    {"id": "work_1", "company": "A 公司", "position": "高级后端", "start_date": "2020.07"},
                    {"id": "work_2", "company": "B 公司", "position": "前端", "start_date": "2021.07"},
                ],
            },
            base_revision=1,
            base_resume_data=_RESUME_DATA,
        )
        edited_resume = {
            **_RESUME_DATA,
            "basics": {**_RESUME_DATA["basics"], "location": "北京"},
        }
        stack = _patch(resume_data=edited_resume, revision=2, prev_pending=prev_pending)
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 42,
                    "updates": [{"section": "summary", "proposed": {"content": "新版简介"}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["optimized_resume_data"]["basics"]["location"], "北京", "用户手改胜出")
        self.assertEqual(data["optimized_resume_data"]["work"][0]["position"], "高级后端", "未冲突的上轮工作改动保留")
        self.assertEqual(data["optimized_resume_data"]["summary"]["content"], "新版简介")
        self.assertEqual(data["base_revision"], 2)

    def test_reset_pending_discards_previous_turn_draft(self):
        prev_pending = SimpleNamespace(
            optimized_resume_data={
                **_RESUME_DATA,
                "basics": {**_RESUME_DATA["basics"], "location": "深圳"},
            },
            base_revision=1,
            base_resume_data=_RESUME_DATA,
        )
        stack = _patch(prev_pending=prev_pending)
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "reset_pending": True,
                    "updates": [{"section": "summary", "proposed": {"content": "只改简介"}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["optimized_resume_data"]["basics"]["location"], "广州", "丢弃上轮未应用改动")
        self.assertEqual(data["optimized_resume_data"]["summary"]["content"], "只改简介")

    def test_reverting_pending_change_back_to_original_returns_reverted(self):
        prev_pending = SimpleNamespace(
            optimized_resume_data={
                **_RESUME_DATA,
                "basics": {**_RESUME_DATA["basics"], "location": "深圳"},
            },
            base_revision=1,
            base_resume_data=_RESUME_DATA,
        )
        stack = _patch(prev_pending=prev_pending)
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "updates": [{"section": "basics", "proposed": {"location": "广州"}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertTrue(data["reverted"])

    def test_second_call_stacks_on_the_pending_snapshot(self):
        """RF-019：模型一轮里调两次，第二次要叠在第一次的结果上。"""
        pending = {
            **_RESUME_DATA,
            "work": [
                {"id": "work_1", "company": "A 公司", "position": "实习生", "start_date": "2020.07"},
                {"id": "work_2", "company": "B 公司", "position": "前端", "start_date": "2021.07"},
            ],
        }
        stack = _patch()
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "base_resume_data": pending,
                    "updates": [{"section": "basics", "proposed": {"location": "深圳"}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["optimized_resume_data"]["work"][0]["position"], "实习生", "第一次改动不能丢")
        self.assertEqual(data["optimized_resume_data"]["basics"]["location"], "深圳")
        self.assertEqual(data["base_resume_data"], _RESUME_DATA)

    def test_second_call_rebases_when_resume_changed_between_calls(self):
        """同轮两次调用之间若用户手改保存了简历，第二次应先对最新简历 rebase 再叠加，避免覆盖手改。"""
        first_draft = {
            **_RESUME_DATA,
            "work": [
                {"id": "work_1", "company": "A 公司", "position": "高级后端", "start_date": "2020.07"},
                {"id": "work_2", "company": "B 公司", "position": "前端", "start_date": "2021.07"},
            ],
        }
        edited_resume = {
            **_RESUME_DATA,
            "basics": {**_RESUME_DATA["basics"], "location": "北京"},
        }
        stack = _patch(resume_data=edited_resume, revision=2)
        with stack[0], stack[1]:
            resp = _make_client().post(
                "/api/ai/service/tool/update-resume",
                json={
                    "user_id": 1,
                    "resume_id": 2,
                    "session_id": 11,
                    "base_resume_data": first_draft,
                    "origin_revision": 1,
                    "origin_resume_data": _RESUME_DATA,
                    "updates": [{"section": "summary", "proposed": {"content": "新版简介"}}],
                },
                headers=self._headers(),
            )
        data = resp.json()["data"]
        self.assertTrue(data["ok"])
        self.assertEqual(data["optimized_resume_data"]["basics"]["location"], "北京", "期间手改不能丢")
        self.assertEqual(data["optimized_resume_data"]["work"][0]["position"], "高级后端", "首次改动保留")
        self.assertEqual(data["optimized_resume_data"]["summary"]["content"], "新版简介")
        self.assertEqual(data["base_revision"], 2)
        self.assertEqual(data["base_resume_data"], edited_resume)


class PendingStackingLifecycleDbTest(unittest.TestCase):
    """用内存 SQLite 验证跨轮双通道继承、应用时三方 rebase 与重新生成恢复前轮 pending。"""

    def _session(self):
        from app.models.ai_chat import AiChatMessage, AiChatSession
        from app.models.resume import Resume, ResumeVersion
        from app.models.user import User
        from tests.sqlite_support import sqlite_session

        return sqlite_session(
            User.__table__,
            Resume.__table__,
            ResumeVersion.__table__,
            AiChatSession.__table__,
            AiChatMessage.__table__,
            auto_id_models=(AiChatMessage, ResumeVersion),
        )

    def _seed(self, db):
        from app.models.ai_chat import AiChatSession
        from app.models.resume import Resume
        from app.models.user import User

        user = User(id=1, email="u@test.com", username="u", password_hash="x", role="user")
        resume = Resume(
            id=10,
            user_id=1,
            title="后端简历",
            template_id="tech",
            template_config={},
            revision=5,
            resume_data={
                "basics": {"name": "张三", "location": "广州"},
                "projects": [{"id": "project_1", "name": "商城", "highlights": ["旧项目"]}],
                "work": [{"id": "work_1", "company": "A 公司", "highlights": ["旧实习"]}],
            },
        )
        session = AiChatSession(id=20, user_id=1, resume_id=10, title="测试会话")
        db.add_all([user, resume, session])
        db.commit()
        return user, resume, session

    def test_inherits_fragments_and_resume_across_turns_and_supports_revert(self):
        from app.models.ai_chat import AiChatMessage
        from app.services.ai_chat_service import _save_assistant_message

        with self._session() as db:
            user, resume, session = self._seed(db)
            frag = [{"kind": "award", "title": "蓝桥杯国奖", "payload": {"name": "蓝桥杯国奖"}}]
            # 第 1 轮：仅整理出待入库信息
            m1 = _save_assistant_message(
                db, session, user, resume, "整理出一条奖项", ["蓝桥杯国奖"], None, pending_info_fragments=frag
            )
            self.assertEqual(m1.action_status, "pending")

            # 第 2 轮：仅改了简历，应自动继承第 1 轮的待入库信息
            next_data = {**resume.resume_data, "basics": {"name": "张三", "location": "深圳"}}
            m2 = _save_assistant_message(
                db, session, user, resume, "改了城市", ["已修改：基本信息（所在城市）"], next_data
            )
            self.assertEqual(m2.action_status, "pending")
            self.assertEqual(len(m2.pending_info_fragments or []), 1)
            self.assertEqual(m2.pending_info_fragments[0]["title"], "蓝桥杯国奖")
            self.assertEqual(db.get(AiChatMessage, m1.id).action_status, "superseded")

            # 第 3 轮：又只整理出一条新信息库条目，应同时继承第 2 轮的简历暂存
            frag2 = [{"kind": "project", "title": "新项目", "payload": {"name": "新项目"}}]
            m3 = _save_assistant_message(
                db, session, user, resume, "又整理一条", ["新项目"], None, pending_info_fragments=frag2
            )
            self.assertEqual(m3.optimized_resume_data["basics"]["location"], "深圳")
            self.assertEqual(len(m3.pending_info_fragments or []), 2)

            # 第 4 轮：撤销暂存（reverted=True）→ 简历改动清空，但前轮未保存的信息库提案应被继承到新待确认卡，不能连带丢失
            m4 = _save_assistant_message(db, session, user, resume, "已撤销城市", [], None, reverted=True)
            self.assertEqual(m4.action_status, "pending")
            self.assertIsNone(m4.optimized_resume_data)
            self.assertEqual(len(m4.pending_info_fragments or []), 2)
            self.assertEqual(db.get(AiChatMessage, m3.id).action_status, "superseded")

            # 第 5 轮：没有待保存信息库时撤销 → 旧 pending 变 rejected，不挂新卡片
            m4_row = db.get(AiChatMessage, m4.id)
            m4_row.pending_info_fragments = None
            m4_row.optimized_resume_data = next_data
            db.add(m4_row)
            db.commit()
            m5 = _save_assistant_message(db, session, user, resume, "已全部撤销", [], None, reverted=True)
            self.assertEqual(m5.action_status, "none")
            self.assertEqual(db.get(AiChatMessage, m4.id).action_status, "rejected")

    def test_apply_rebases_to_preserve_manual_edits_and_list_messages_shows_rebased_view(self):
        from app.models.ai_chat import AiChatMessage
        from app.services.ai_chat.changes import resolve_chat_change
        from app.services.ai_chat.sessions import list_chat_messages
        from app.services.ai_chat_service import _save_assistant_message

        with self._session() as db:
            user, resume, session = self._seed(db)
            proposed = {
                "basics": {"name": "张三", "location": "广州"},
                "projects": [{"id": "project_1", "name": "商城", "highlights": ["AI 改的项目"]}],
                "work": [{"id": "work_1", "company": "A 公司", "highlights": ["AI 改的实习"]}],
            }
            m1 = _save_assistant_message(
                db, session, user, resume, "改了项目和实习", ["已修改：项目经历", "已修改：工作经历"], proposed
            )

            # 期间用户手动改了项目经历，revision 升到 6
            resume.resume_data = {
                "basics": {"name": "张三", "location": "广州"},
                "projects": [{"id": "project_1", "name": "商城", "highlights": ["用户手改的项目"]}],
                "work": [{"id": "work_1", "company": "A 公司", "highlights": ["旧实习"]}],
            }
            resume.revision = 6
            db.add(resume)
            db.commit()

            # 列表接口返回动态 rebase 后的视图：只保留未冲突的实习改动，不把用户手改项目盖回旧值
            listed = list_chat_messages(db, user.id, resume.id, session_id=session.id, resume=resume)
            self.assertEqual(listed[-1].optimized_resume_data["projects"][0]["highlights"], ["用户手改的项目"])
            self.assertEqual(listed[-1].optimized_resume_data["work"][0]["highlights"], ["AI 改的实习"])

            # 直接点「应用」（不传 merged_resume_data）：写入时同样三方 rebase，保护手改项目，写入 AI 实习改动
            out_msg, persisted = resolve_chat_change(db, user, resume, m1.id, "apply", expect_revision=6)
            self.assertEqual(out_msg.action_status, "applied")
            self.assertEqual(persisted["projects"][0]["highlights"], ["用户手改的项目"])
            self.assertEqual(persisted["work"][0]["highlights"], ["AI 改的实习"])
            # 终态自动清空 base_resume_data
            self.assertIsNone(db.get(AiChatMessage, m1.id).base_resume_data)

    def test_regenerate_restores_immediately_preceding_superseded_pending(self):
        import asyncio
        from unittest.mock import AsyncMock
        from app.models.ai_chat import AiChatMessage
        from app.services.ai_chat_service import _regenerate_turn, _save_assistant_message

        with self._session() as db:
            user, resume, session = self._seed(db)
            u1 = AiChatMessage(session_id=session.id, user_id=user.id, resume_id=resume.id, role="user", content="改实习")
            db.add(u1)
            db.commit()
            m1 = _save_assistant_message(
                db,
                session,
                user,
                resume,
                "改了实习",
                ["已修改：工作经历"],
                {**resume.resume_data, "work": [{"id": "work_1", "company": "A 公司", "highlights": ["AI 实习"]}]},
            )
            u2 = AiChatMessage(session_id=session.id, user_id=user.id, resume_id=resume.id, role="user", content="改城市")
            db.add(u2)
            db.commit()
            m2 = _save_assistant_message(
                db,
                session,
                user,
                resume,
                "改了城市",
                ["已修改：基本信息"],
                {
                    **resume.resume_data,
                    "basics": {"name": "张三", "location": "深圳"},
                    "work": [{"id": "work_1", "company": "A 公司", "highlights": ["AI 实习"]}],
                },
            )
            self.assertEqual(db.get(AiChatMessage, m1.id).action_status, "superseded")
            self.assertEqual(db.get(AiChatMessage, m2.id).action_status, "pending")

            # 重新生成 u2：删掉 m2 时应把 m1 恢复成 pending，供新一轮继续叠加
            async def fake_stream(*_args, **_kwargs):
                yield {"type": "done"}

            async def run():
                with (
                    patch("app.services.ai_chat_service._prepare_turn_model", new=AsyncMock(return_value=(None, None, [], None))),
                    patch("app.services.ai_chat_service._stream_ai_service_reply", side_effect=fake_stream),
                ):
                    events = [e async for e in _regenerate_turn(db, user, resume, u2.id, session_id=session.id)]
                    return events

            asyncio.run(run())
            db.expire_all()
            self.assertIsNone(db.get(AiChatMessage, m2.id))
            self.assertEqual(db.get(AiChatMessage, m1.id).action_status, "pending")

    def test_streaming_edit_does_not_overwrite_manual_change_and_apply_normalizes_custom_section(self):
        """流式期间用户手改保存时，落库沿用工具采样时的 (base_revision, base_resume_data)；整包应用走 schema 规范化。"""
        from app.services.ai_chat.changes import resolve_chat_change
        from app.services.ai_chat.sessions import list_chat_messages
        from app.services.ai_chat_service import _save_assistant_message

        with self._session() as db:
            user, resume, session = self._seed(db)
            rev5_snapshot = {
                "basics": {"name": "张三", "location": "广州"},
                "projects": [{"id": "project_1", "name": "商城", "highlights": ["旧项目"]}],
                "work": [{"id": "work_1", "company": "A 公司", "highlights": ["旧实习"]}],
            }
            # 工具在 rev=5 时产出提案：新增自定义模块（未写 id 与 section_order）
            proposed_at_rev5 = {
                **rev5_snapshot,
                "custom_sections": [{"preset_type": "certifications", "title": "证书", "items": [{"name": "PMP"}]}],
            }
            # 但在流式结束前，用户把城市手改成了北京并落库（rev 升到 6）
            resume.resume_data = {**rev5_snapshot, "basics": {"name": "张三", "location": "北京"}}
            resume.revision = 6
            db.add(resume)
            db.commit()

            m1 = _save_assistant_message(
                db,
                session,
                user,
                resume,
                "新增证书模块",
                ["已修改：自定义模块"],
                proposed_at_rev5,
                base_revision=5,
                base_resume_data=rev5_snapshot,
            )

            # 整包应用：不能把流式期间手改的「北京」覆盖回「广州」，且新增自定义模块必须被规范化写进 section_order
            out_msg, persisted = resolve_chat_change(db, user, resume, m1.id, "apply", expect_revision=6)
            self.assertEqual(out_msg.action_status, "applied")
            self.assertEqual(persisted["basics"]["location"], "北京")
            self.assertEqual(persisted["custom_sections"][0]["id"], "custom_1")
            self.assertIn("custom_1", persisted["layout"]["section_order"])

            # 顺带校验：列表接口 rebase 归零时，混合消息的 suggestions 收敛为信息库标题而非残留旧简历摘要
            m2 = _save_assistant_message(
                db,
                session,
                user,
                resume,
                "再改城市并存奖项",
                ["已修改：基本信息（所在城市）"],
                {**persisted, "basics": {**persisted["basics"], "location": "上海"}},
                pending_info_fragments=[{"kind": "award", "title": "省一等奖", "payload": {"name": "省一等奖"}}],
                base_revision=7,
                base_resume_data=persisted,
            )
            resume.resume_data = {**persisted, "basics": {**persisted["basics"], "location": "杭州"}}
            resume.revision = 8
            db.add(resume)
            db.commit()

            listed = list_chat_messages(db, user.id, resume.id, session_id=session.id, resume=resume)
            latest = next(item for item in listed if item.id == m2.id)
            self.assertIsNone(latest.optimized_resume_data)
            self.assertEqual(latest.suggestions, ["省一等奖"])

    def test_regenerate_emits_resolved_message_for_restored_pending(self):
        """重新生成恢复前轮 superseded → pending 后，result 事件应携带 resolved_message 同步前端卡片状态。"""
        import asyncio
        from unittest.mock import AsyncMock
        from app.models.ai_chat import AiChatMessage
        from app.services.ai_chat_service import _regenerate_turn, _save_assistant_message

        with self._session() as db:
            user, resume, session = self._seed(db)
            u1 = AiChatMessage(session_id=session.id, user_id=user.id, resume_id=resume.id, role="user", content="改实习")
            db.add(u1)
            db.commit()
            m1 = _save_assistant_message(
                db,
                session,
                user,
                resume,
                "改了实习",
                ["已修改：工作经历"],
                {**resume.resume_data, "work": [{"id": "work_1", "company": "A 公司", "highlights": ["AI 实习"]}]},
            )
            u2 = AiChatMessage(session_id=session.id, user_id=user.id, resume_id=resume.id, role="user", content="改城市")
            db.add(u2)
            db.commit()
            _save_assistant_message(
                db,
                session,
                user,
                resume,
                "改了城市",
                ["已修改：基本信息"],
                {
                    **resume.resume_data,
                    "basics": {"name": "张三", "location": "深圳"},
                    "work": [{"id": "work_1", "company": "A 公司", "highlights": ["AI 实习"]}],
                },
            )

            async def fake_ai_events(*_args, **_kwargs):
                yield {"type": "delta", "text": "因为这样更突出成果"}
                yield {"type": "result", "data": {}}

            async def run():
                with (
                    patch("app.services.ai_chat_service._prepare_turn_model", new=AsyncMock(return_value=(None, None, [], None))),
                    patch("app.services.ai_chat_service.ai_service_chat_events", side_effect=fake_ai_events),
                    patch("app.services.ai_chat_service._schedule_chat_summary"),
                ):
                    return [e async for e in _regenerate_turn(db, user, resume, u2.id, override_content="为什么这么改？", session_id=session.id)]

            events = asyncio.run(run())
            result_event = next(e for e in events if e.get("type") == "result")
            resolved = result_event["data"].get("resolved_message")
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["id"], m1.id)
            self.assertEqual(resolved["action_status"], "pending")
