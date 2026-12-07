"""Agent 扩展能力回归测试：显式清空、条目/字段/模块排序、custom_sections 子条目合并、
元信息/模板样式待确认落库、确定性体检、跨简历与历史版本只读回调。
"""
from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import ai as ai_module
from app.api.ai import router as ai_router
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.exceptions import register_exception_handlers
from app.models.ai_chat import AiChatMessage, AiChatSession
from app.models.info_fragment import InfoFragment
from app.models.resume import Resume, ResumeVersion
from app.models.user import User
from app.services.ai_chat.changes import (
    RESUME_META_KEY,
    apply_meta_and_style_update,
    attach_base_meta,
    effective_pending_snapshot,
    merge_section_update,
    rebase_pending_snapshot,
    resolve_chat_change,
    validate_propose_change,
)
from app.services.ai_chat.diagnostics import (
    build_resume_presentation_context,
    run_resume_diagnostics,
)
from tests.service_ticket_support import service_headers


def _sample_resume_data() -> dict:
    return {
        "basics": {
            "name": "张三",
            "title": "后端工程师",
            "phone": "13800138000",
            "email": "zhangsan@test.com",
            "location": "深圳",
            "expected_salary": "25k",
            "field_config": {
                "phone": {"label": "电话", "icon": "Phone", "row": 1, "order": 1},
                "email": {"label": "邮箱", "icon": "Mail", "row": 1, "order": 2},
                "location": {"label": "地点", "icon": "MapPin", "row": 1, "order": 3},
            },
            "custom_fields": [
                {"id": "cf_1", "label": "年龄", "value": "25岁", "icon": "Info", "row": 1, "order": 4}
            ],
        },
        "summary": {"content": "三年后端开发经验"},
        "education": [
            {"id": "edu_1", "school": "甲大学", "major": "计算机", "degree": "本科", "start_date": "2018.09", "end_date": "2022.06"},
        ],
        "skills": [
            {"id": "skill_1", "name": "后端", "keywords": ["Python", "FastAPI"], "description": "熟悉 Web 服务"},
        ],
        "work": [
            {"id": "work_1", "company": "甲公司", "position": "后端开发", "start_date": "2022.07", "end_date": "2024.01", "description": "核心服务", "highlights": ["延迟降低 40%"]},
            {"id": "work_2", "company": "乙公司", "position": "高级后端", "start_date": "2024.02", "end_date": "至今", "description": "高并发网关", "highlights": ["QPS 提升 3 倍"]},
        ],
        "projects": [],
        "awards": [],
        "custom_sections": [
            {
                "id": "custom_1",
                "title": "证书认证",
                "preset_type": "certifications",
                "items": [
                    {"id": "citem_1", "name": "AWS SAA", "issuer": "AWS", "date": "2023.06"},
                    {"id": "citem_2", "name": "CKA", "issuer": "CNCF", "date": "2024.05"},
                ],
            }
        ],
        "layout": {
            "section_order": ["basics", "summary", "education", "skills", "work", "projects", "awards", "custom_1"],
            "hidden_sections": ["awards"],
            "section_titles": {"work": "工作经历", "projects": "项目经历"},
            "field_labels": {"work": {"company": "公司"}},
            "skills_options": {"show_keywords": True, "description_inline": False},
        },
    }


class AgentMergeAndOrderTest(unittest.TestCase):
    def test_explicit_clear_object_list_and_hidden_sections(self):
        base = _sample_resume_data()
        merged, suggestions, issue = validate_propose_change(
            base,
            [
                {"section": "basics", "proposed": {"expected_salary": ""}},
                {"section": "work", "proposed": [{"id": "work_1", "description": "", "highlights": []}]},
                {"section": "layout", "proposed": {"hidden_sections": []}},
            ],
        )
        self.assertEqual(issue, "")
        assert merged is not None
        self.assertEqual(merged["basics"]["expected_salary"], "")
        self.assertEqual(merged["work"][0]["description"], "")
        self.assertEqual(merged["work"][0]["highlights"], [])
        self.assertEqual(merged["layout"]["hidden_sections"], [])
        self.assertTrue(any("期望薪资" in s for s in suggestions))
        self.assertTrue(any("模块显示状态" in s for s in suggestions))

    def test_basics_field_config_deep_merge_and_custom_fields(self):
        base = _sample_resume_data()
        merged, suggestions, issue = validate_propose_change(
            base,
            [
                {
                    "section": "basics",
                    "proposed": {
                        "field_config": {"email": {"row": 2, "order": 1}},
                        "custom_fields": [
                            {"id": "cf_1", "row": 2, "order": 2},
                            {"label": "微信", "value": "wx_123", "row": 1, "order": 3},
                        ],
                    },
                }
            ],
        )
        self.assertEqual(issue, "")
        assert merged is not None
        # 未提及的 phone 保持原样，不被浅合并冲掉
        self.assertEqual(merged["basics"]["field_config"]["phone"]["row"], 1)
        self.assertEqual(merged["basics"]["field_config"]["email"]["row"], 2)
        self.assertEqual(merged["basics"]["field_config"]["email"]["icon"], "Mail")
        self.assertEqual(len(merged["basics"]["custom_fields"]), 2)
        self.assertEqual(merged["basics"]["custom_fields"][0]["value"], "25岁")
        self.assertEqual(merged["basics"]["custom_fields"][1]["label"], "微信")
        self.assertTrue(any("字段顺序与排版" in s for s in suggestions))

    def test_list_item_reorder_and_three_way_rebase(self):
        base = _sample_resume_data()
        merged, suggestions, issue = validate_propose_change(
            base,
            [{"section": "work", "proposed": [], "item_order": ["work_2", "work_1"]}],
        )
        self.assertEqual(issue, "")
        assert merged is not None
        self.assertEqual([w["id"] for w in merged["work"]], ["work_2", "work_1"])
        self.assertIn("已修改：实习/工作经历（调整条目顺序）", suggestions)

        # 用户期间手改了 summary，三方 rebase 应同时保留用户手改和 AI 的条目重排
        current = deepcopy(base)
        current["summary"]["content"] = "用户手改简介"
        rebased = rebase_pending_snapshot(base, merged, current)
        self.assertEqual(rebased["summary"]["content"], "用户手改简介")
        self.assertEqual([w["id"] for w in rebased["work"]], ["work_2", "work_1"])

    def test_custom_sections_subitem_incremental_merge_delete_and_reorder(self):
        base = _sample_resume_data()
        merged = merge_section_update(
            base,
            "custom_sections",
            [
                {
                    "id": "custom_1",
                    "items": [{"id": "citem_1", "name": "AWS Solutions Architect"}],
                    "item_order": ["citem_2", "citem_1"],
                }
            ],
        )
        subitems = merged["custom_sections"][0]["items"]
        self.assertEqual([i["id"] for i in subitems], ["citem_2", "citem_1"])
        self.assertEqual(subitems[0]["name"], "CKA")
        self.assertEqual(subitems[1]["name"], "AWS Solutions Architect")

        deleted = merge_section_update(
            merged,
            "custom_sections",
            [{"id": "custom_1", "removed_item_ids": ["citem_1"]}],
        )
        self.assertEqual([i["id"] for i in deleted["custom_sections"][0]["items"]], ["citem_2"])

        # 只改模块标题时若顺带传入空 items: []，不误删已有子条目
        renamed = merge_section_update(
            base,
            "custom_sections",
            [{"id": "custom_1", "title": "荣誉与证书", "items": []}],
        )
        self.assertEqual(renamed["custom_sections"][0]["title"], "荣誉与证书")
        self.assertEqual(len(renamed["custom_sections"][0]["items"]), 2)

        # 仅传 items: []（不伴随其它字段）仍允许显式清空
        cleared = merge_section_update(
            base,
            "custom_sections",
            [{"id": "custom_1", "items": []}],
        )
        self.assertEqual(cleared["custom_sections"][0]["items"], [])

    def test_layout_nested_merge_and_skills_options(self):
        base = _sample_resume_data()
        merged, suggestions, issue = validate_propose_change(
            base,
            [
                {
                    "section": "layout",
                    "proposed": {
                        "section_titles": {"work": "职业经历"},
                        "skills_options": {"description_inline": True},
                    },
                }
            ],
        )
        self.assertEqual(issue, "")
        assert merged is not None
        self.assertEqual(merged["layout"]["section_titles"]["work"], "职业经历")
        self.assertEqual(merged["layout"]["section_titles"]["projects"], "项目经历")
        self.assertTrue(merged["layout"]["skills_options"]["description_inline"])
        self.assertTrue(merged["layout"]["skills_options"]["show_keywords"])
        self.assertIn("已修改：技能展示方式", suggestions)


class DiagnosticsAndMetaApplyTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.db = self.Session()
        self.user = User(id=1, username="tester", email="tester@example.com", password_hash="x")
        self.other = User(id=2, username="other", email="other@example.com", password_hash="x")
        self.db.add_all([self.user, self.other])
        self.resume = Resume(
            id=10,
            user_id=1,
            title="后端工程师简历",
            language="zh-CN",
            template_id="tech",
            template_config={"template_id": "tech", "line_height": 1.6, "body_font_size": 14, "page_margin_top": 18},
            resume_data=_sample_resume_data(),
            revision=1,
        )
        self.other_resume = Resume(
            id=11,
            user_id=1,
            title="全栈简历",
            language="zh-CN",
            template_id="classic",
            template_config={"template_id": "classic"},
            resume_data=_sample_resume_data(),
            revision=1,
        )
        self.foreign_resume = Resume(
            id=12,
            user_id=2,
            title="他人简历",
            language="zh-CN",
            template_id="classic",
            template_config={"template_id": "classic"},
            resume_data=_sample_resume_data(),
            revision=1,
        )
        self.db.add_all([self.resume, self.other_resume, self.foreign_resume])
        self.db.commit()
        self._orig_token = settings.ai_service_token
        settings.ai_service_token = "test-token"

    def tearDown(self):
        settings.ai_service_token = self._orig_token
        self.db.close()
        self.engine.dispose()

    def test_meta_and_style_apply_strips_meta_and_updates_columns(self):
        draft, issue = apply_meta_and_style_update(
            deepcopy(self.resume.resume_data),
            self.resume,
            meta={"title": "Senior Backend Resume", "language": "en-US"},
            style={"template_id": "compact_matrix", "fit_one_page": True, "template_config": {"theme_color": "#1e3a8a"}},
        )
        self.assertEqual(issue, "")
        self.assertIn(RESUME_META_KEY, draft)
        self.assertEqual(draft[RESUME_META_KEY]["template_id"], "compact_matrix")
        self.assertEqual(draft[RESUME_META_KEY]["template_config"]["line_height"], 1.38)
        self.assertEqual(draft[RESUME_META_KEY]["template_config"]["theme_color"], "#1e3a8a")

        session = AiChatSession(user_id=1, resume_id=10, title="测试会话")
        self.db.add(session)
        self.db.commit()
        msg = AiChatMessage(
            session_id=session.id,
            user_id=1,
            resume_id=10,
            role="assistant",
            content="已切换模板并收紧排版",
            optimized_resume_data=draft,
            base_revision=1,
            base_resume_data=deepcopy(self.resume.resume_data),
            action_status="pending",
        )
        self.db.add(msg)
        self.db.commit()

        with patch("app.services.ai_chat.changes.delete_cached_pdfs") as mock_del_pdf:
            out, persisted = resolve_chat_change(self.db, self.user, self.resume, msg.id, "apply", expect_revision=1)
        self.assertEqual(out.action_status, "applied")
        self.assertIsNotNone(persisted)
        self.assertNotIn(RESUME_META_KEY, self.resume.resume_data)
        self.assertEqual(self.resume.title, "Senior Backend Resume")
        self.assertEqual(self.resume.language, "en")
        self.assertEqual(self.resume.template_id, "compact_matrix")
        self.assertEqual(self.resume.template_config["line_height"], 1.38)
        self.assertEqual(self.resume.template_config["theme_color"], "#1e3a8a")
        mock_del_pdf.assert_called_once_with(10)

    def test_diagnostics_detects_page_overflow_empty_section_and_mixed_dates(self):
        data = _sample_resume_data()
        data["work"][0]["start_date"] = "2022-07"
        data["work"][1]["highlights"] = ["负责日常开发维护"]
        issues = run_resume_diagnostics(data, language="zh-CN", page_count=2)
        joined = "\n".join(issues)
        self.assertIn("超出 1 页", joined)
        self.assertIn("projects", joined)
        self.assertIn("日期格式混用", joined)

        pres = build_resume_presentation_context(self.resume, {"page_count": 2})
        self.assertEqual(pres["page_count"], 2)
        self.assertEqual(pres["template_id"], "tech")
        self.assertGreaterEqual(len(pres["available_templates"]), 12)

    def test_cross_resume_search_and_versions_endpoints_enforce_user_isolation(self):
        v1_data = deepcopy(self.resume.resume_data)
        v1_data["summary"]["content"] = "旧版个人简介"
        version = ResumeVersion(
            resume_id=10,
            resume_title="后端工程师简历",
            language="zh-CN",
            resume_data=v1_data,
            template_config={"template_id": "tech"},
            reason="手动存档",
            source="manual",
            content_hash="abc",
            size_bytes=123,
            revision=0,
            create_time=datetime.now(),
        )
        self.db.add(version)
        self.db.commit()

        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(ai_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        client = TestClient(app)
        headers = service_headers(1, 10)

        # 列出当前用户的简历（不含 user=2 的 foreign_resume）
        resp = client.get("/api/ai/service/tool/resumes/search", params={"user_id": 1, "current_resume_id": 10}, headers=headers)
        self.assertEqual(resp.status_code, 200)
        ids = [item["id"] for item in resp.json()["data"]["items"]]
        self.assertIn(10, ids)
        self.assertIn(11, ids)
        self.assertNotIn(12, ids)

        # 读取同账号下另一份简历
        resp_read = client.get(
            "/api/ai/service/tool/resumes/search",
            params={"user_id": 1, "target_resume_id": 11, "current_resume_id": 10},
            headers=headers,
        )
        self.assertTrue(resp_read.json()["data"]["ok"])
        self.assertEqual(resp_read.json()["data"]["resume"]["title"], "全栈简历")

        # 越权读取他人简历返回 ok=False
        resp_denied = client.get(
            "/api/ai/service/tool/resumes/search",
            params={"user_id": 1, "target_resume_id": 12},
            headers=headers,
        )
        self.assertFalse(resp_denied.json()["data"]["ok"])

        # 查看历史版本与差异对比
        resp_vers = client.get(
            "/api/ai/service/tool/resumes/versions",
            params={"user_id": 1, "resume_id": 10},
            headers=headers,
        )
        self.assertEqual(len(resp_vers.json()["data"]["items"]), 1)

        resp_diff = client.get(
            "/api/ai/service/tool/resumes/versions",
            params={"user_id": 1, "resume_id": 10, "version_id": version.id},
            headers=headers,
        )
        diff_data = resp_diff.json()["data"]["version"]
        self.assertIn("summary", diff_data["diff_since_version"])

    def test_from_library_stacking_preserves_staged_meta_and_attaches_base_meta(self):
        session = AiChatSession(user_id=1, resume_id=10, title="叠加测试")
        self.db.add(session)
        frag = InfoFragment(
            user_id=1,
            kind="award",
            title="ACM 金牌",
            summary="ACM 金牌",
            payload={"name": "ACM 金牌", "date": "2023.10", "description": "区域赛金牌"},
            tags=["竞赛"],
            search_text="ACM 金牌 区域赛金牌",
            fingerprint="fp_acm_gold",
            enabled=True,
        )
        self.db.add(frag)
        self.db.commit()

        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(ai_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        client = TestClient(app)
        headers = service_headers(1, 10)

        # 第一步：暂存模板与样式改动
        resp1 = client.post(
            "/api/ai/service/tool/update-resume",
            json={
                "user_id": 1,
                "resume_id": 10,
                "session_id": session.id,
                "style": {"template_id": "compact_matrix", "template_config": {"theme_color": "#1e3a8a"}},
            },
            headers=headers,
        )
        d1 = resp1.json()["data"]
        self.assertTrue(d1["ok"])
        self.assertEqual(d1["optimized_resume_data"][RESUME_META_KEY]["template_id"], "compact_matrix")
        self.assertIn(RESUME_META_KEY, d1["base_resume_data"])

        # 第二步：在其上叠加 from_library，前序 _meta 必须保留而非被 normalize 清空
        resp2 = client.post(
            "/api/ai/service/tool/update-resume",
            json={
                "user_id": 1,
                "resume_id": 10,
                "session_id": session.id,
                "from_library": [frag.id],
                "base_resume_data": d1["optimized_resume_data"],
                "origin_revision": d1["base_revision"],
                "origin_resume_data": d1["base_resume_data"],
            },
            headers=headers,
        )
        d2 = resp2.json()["data"]
        self.assertTrue(d2["ok"])
        self.assertEqual(d2["optimized_resume_data"][RESUME_META_KEY]["template_id"], "compact_matrix")
        self.assertEqual(d2["optimized_resume_data"][RESUME_META_KEY]["template_config"]["theme_color"], "#1e3a8a")
        self.assertEqual(len(d2["optimized_resume_data"]["awards"]), 1)

    def test_meta_three_way_rebase_respects_manual_override_and_prunes_identical(self):
        draft, issue = apply_meta_and_style_update(
            deepcopy(self.resume.resume_data),
            self.resume,
            style={"template_id": "compact_matrix", "template_config": {"line_height": 1.38}},
        )
        self.assertEqual(issue, "")
        base_with_meta = attach_base_meta(self.resume.resume_data, self.resume, when_meta_present=draft)

        msg = SimpleNamespace(
            optimized_resume_data=draft,
            base_revision=1,
            base_resume_data=base_with_meta,
        )
        # 用户手动切换模板到 modern（revision 变为 2）：冲突项 template_id 应由用户手改胜出，
        # 未冲突的 line_height 保留 AI 提案。
        self.resume.template_id = "modern"
        self.resume.revision = 2
        eff, _ = effective_pending_snapshot(msg, self.resume)
        assert eff is not None
        self.assertNotIn("template_id", eff.get(RESUME_META_KEY, {}))
        self.assertEqual(eff[RESUME_META_KEY]["template_config"]["line_height"], 1.38)

        # 若用户把 line_height 也改成了 1.38，整个提案应自动归零为 None
        self.resume.template_config = {**(self.resume.template_config or {}), "line_height": 1.38}
        self.resume.revision = 3
        eff_zero, suggestions_zero = effective_pending_snapshot(msg, self.resume)
        self.assertIsNone(eff_zero)
        self.assertEqual(suggestions_zero, [])


if __name__ == "__main__":
    unittest.main()
