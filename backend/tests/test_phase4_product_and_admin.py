"""Phase 4 后端测试：空白简历个人资料预填、后台审计日志、AI 任务搜索与轨迹钻取。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.admin import router as admin_router
from app.core.database import Base, get_db
from app.core.exceptions import register_exception_handlers
from app.core.security import get_current_admin
from app.models.admin_audit import AdminAuditLog
from app.models.ai_task import AiTask
from app.models.ai_trace import AiAgentTrace
from app.models.info_fragment import InfoFragment
from app.models.user import User
from app.schemas.resume import ResumeCreate
from app.services.resume_service import create_resume


def _make_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # 仅在当前测试内存库上创建表与索引：将 BigInteger 主键按 INTEGER 建表以支持 SQLite 自增
    from sqlalchemy.schema import CreateIndex, CreateTable

    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            ddl = str(CreateTable(table).compile(dialect=engine.dialect))
            # SQLite 只有 INTEGER PRIMARY KEY 才会自动分配 rowid
            ddl = ddl.replace("BIGINT NOT NULL,", "INTEGER NOT NULL,")
            conn.exec_driver_sql(ddl)
            for idx in table.indexes:
                conn.exec_driver_sql(str(CreateIndex(idx).compile(dialect=engine.dialect)))

    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _seed_user(db, *, username: str, email: str, role: str = "user") -> User:
    user = User(
        username=username,
        email=email,
        password_hash="hashed",
        role=role,
        status="active",
        flow_points=Decimal("100.00"),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _make_admin_client(db, admin_user: User) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(admin_router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_admin] = lambda: admin_user
    return TestClient(app)


def test_create_resume_prefills_default_basic_fragment_instead_of_elliot():
    db = _make_session()
    try:
        user = _seed_user(db, username="linzhixing", email="lin@vitaflow.dev")
        frag = InfoFragment(
            user_id=user.id,
            kind="basic",
            title="默认基础资料",
            payload={
                "name": "林知行",
                "title": "全栈工程师",
                "email": "lin.pro@vitaflow.dev",
                "phone": "13900001234",
                "location": "上海",
            },
            is_default=True,
        )
        db.add(frag)
        db.commit()

        resume = create_resume(
            db,
            user.id,
            ResumeCreate(title="我的新简历", template_id="modern", language="zh-CN"),
            prefill_basics=True,
        )
        basics = resume.resume_data["basics"]
        assert basics["name"] == "林知行"
        assert basics["email"] == "lin.pro@vitaflow.dev"
        assert basics["phone"] == "13900001234"
        assert basics["location"] == "上海"
        assert basics["title"] == "全栈工程师"
    finally:
        db.close()


def test_create_resume_clears_elliot_placeholders_when_no_info_fragment():
    db = _make_session()
    try:
        user = _seed_user(db, username="陈思远", email="alice@vitaflow.dev")
        resume = create_resume(
            db,
            user.id,
            ResumeCreate(
                title="空白简历",
                template_id="classic",
                language="zh-CN",
                resume_data={
                    "basics": {
                        "name": "Elliot",
                        "email": "zhangsan@example.com",
                        "phone": "13800000000",
                        "title": "全栈开发工程师",
                    }
                },
            ),
            prefill_basics=True,
        )
        basics = resume.resume_data["basics"]
        assert basics["name"] == "陈思远"
        assert basics["email"] == "alice@vitaflow.dev"
        assert basics["phone"] == ""
    finally:
        db.close()


def test_create_resume_preserves_explicit_real_basics():
    db = _make_session()
    try:
        user = _seed_user(db, username="王小明", email="bob@vitaflow.dev")
        resume = create_resume(
            db,
            user.id,
            ResumeCreate(
                title="导入简历",
                template_id="modern",
                language="zh-CN",
                resume_data={
                    "basics": {
                        "name": "周明远",
                        "email": "zhou@company.cn",
                        "phone": "13711112222",
                        "title": "算法工程师",
                    }
                },
            ),
            prefill_basics=True,
        )
        basics = resume.resume_data["basics"]
        assert basics["name"] == "周明远"
        assert basics["email"] == "zhou@company.cn"
        assert basics["phone"] == "13711112222"
    finally:
        db.close()


def test_admin_audit_logs_recorded_on_mutations_and_filterable():
    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        target = _seed_user(db, username="member_one", email="member1@vitaflow.dev", role="user")
        client = _make_admin_client(db, admin)

        res1 = client.patch(f"/api/admin/users/{target.id}/status", json={"status": "disabled"})
        assert res1.status_code == 200

        res2 = client.patch(
            f"/api/admin/users/{target.id}/flow-points",
            json={"points_delta": 50, "description": "活动补偿"},
        )
        assert res2.status_code == 200

        res3 = client.put(
            "/api/admin/settings",
            json={
                "signup_gift_points": 200,
                "ai_records_hint": "测试提示",
                "feedback_notify_email": "ops@vitaflow.dev",
                "redeem_daily_attempt_limit": 8,
                "user_agreement": "<p>协议正文</p>",
            },
        )
        assert res3.status_code == 200

        # 按对象类型筛选
        logs_res = client.get("/api/admin/audit-logs", params={"target_type": "user"})
        assert logs_res.status_code == 200
        payload = logs_res.json()["data"]
        assert payload["total"] == 2
        actions = {item["action"] for item in payload["items"]}
        assert actions == {"user.status_update", "user.points_adjust"}
        status_log = next(item for item in payload["items"] if item["action"] == "user.status_update")
        assert status_log["admin_username"] == "root_admin"
        assert status_log["before_data"] == {"status": "active"}
        assert status_log["after_data"] == {"status": "disabled"}

        # 关键字搜索
        search_res = client.get("/api/admin/audit-logs", params={"keyword": "系统设置"})
        assert search_res.status_code == 200
        search_data = search_res.json()["data"]
        assert search_data["total"] == 1
        assert search_data["items"][0]["action"] == "settings.update"

        # 用户列表支持按数字用户 ID 精准下钻
        user_lookup = client.get("/api/admin/users", params={"keyword": str(target.id)})
        assert user_lookup.status_code == 200
        user_items = user_lookup.json()["data"]["items"]
        assert len(user_items) == 1
        assert user_items[0]["id"] == target.id

        assert db.query(AdminAuditLog).count() == 3
    finally:
        db.close()


def test_admin_ai_tasks_search_and_trace_detail():
    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        user_a = _seed_user(db, username="alice_ai", email="alice@ai.test", role="user")
        user_b = _seed_user(db, username="bob_ai", email="bob@ai.test", role="user")

        task_a = AiTask(
            id=8801,
            user_id=user_a.id,
            resume_id=101,
            turn_id=77701,
            turn_slot=0,
            task_type="ai_chat",
            feature="optimize",
            status="success",
            model_name="provider/model-fast",
            points_used=Decimal("1.50"),
            tokens_used=1200,
            create_time=datetime.now(),
            update_time=datetime.now(),
        )
        task_b = AiTask(
            id=8802,
            user_id=user_b.id,
            resume_id=102,
            turn_id=77702,
            turn_slot=0,
            task_type="generate_resume",
            status="failed",
            error_message="upstream rate limit 429",
            model_name="provider/model-pro",
            points_used=Decimal("0.00"),
            tokens_used=0,
            create_time=datetime.now(),
            update_time=datetime.now(),
        )
        db.add_all([task_a, task_b])
        db.commit()
        db.refresh(task_a)
        db.refresh(task_b)

        trace = AiAgentTrace(
            id=1,
            trace_id="trace-uuid-77701",
            turn_id=77701,
            session_id=501,
            user_id=user_a.id,
            resume_id=101,
            outcome="completed",
            model="provider/model-fast",
            prompt_versions={"rules": "v4", "skill": "optimize@2"},
            events=[
                {"type": "tool_call", "tool": "get_resume_context", "ok": True, "duration_ms": 42},
                {"type": "tool_call", "tool": "propose_change", "ok": True, "duration_ms": 88},
            ],
            event_count=2,
        )
        db.add(trace)
        db.commit()

        client = _make_admin_client(db, admin)

        # 按邮箱搜索
        by_email = client.get("/api/admin/ai-tasks", params={"keyword": "alice@ai.test", "range": "all"})
        assert by_email.status_code == 200
        assert by_email.json()["data"]["total"] == 1
        assert by_email.json()["data"]["items"][0]["id"] == task_a.id
        assert by_email.json()["data"]["items"][0]["turn_id"] == 77701

        # 按任务 ID 搜索
        by_task_id = client.get("/api/admin/ai-tasks", params={"keyword": str(task_b.id), "range": "all"})
        assert by_task_id.status_code == 200
        assert by_task_id.json()["data"]["total"] == 1
        assert by_task_id.json()["data"]["items"][0]["id"] == task_b.id

        # 按报错关键字搜索
        by_err = client.get("/api/admin/ai-tasks", params={"keyword": "429", "range": "all"})
        assert by_err.status_code == 200
        assert by_err.json()["data"]["total"] == 1
        assert by_err.json()["data"]["items"][0]["id"] == task_b.id

        # 查有轨迹的任务
        trace_res = client.get(f"/api/admin/ai-tasks/{task_a.id}/trace")
        assert trace_res.status_code == 200
        trace_payload = trace_res.json()["data"]
        assert trace_payload["task_id"] == task_a.id
        assert trace_payload["trace"]["trace_id"] == "trace-uuid-77701"
        assert trace_payload["trace"]["event_count"] == 2
        assert len(trace_payload["trace"]["events"]) == 2

        # 查无轨迹的任务
        no_trace_res = client.get(f"/api/admin/ai-tasks/{task_b.id}/trace")
        assert no_trace_res.status_code == 200
        assert no_trace_res.json()["data"]["trace"] is None

        # 不存在的任务 404
        missing_res = client.get("/api/admin/ai-tasks/999999/trace")
        assert missing_res.status_code == 404
    finally:
        db.close()


def test_admin_audit_logs_and_trace_reject_unauthenticated_and_non_admin():
    """验证未登录 (401) 与普通用户 (403) 均无法访问新增管理端接口。"""
    from app.core.security import create_access_token

    db = _make_session()
    try:
        normal_user = _seed_user(db, username="regular_user", email="regular@vitaflow.dev", role="user")
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(admin_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: db
        client = TestClient(app)

        # 1. 未登录 -> 401
        assert client.get("/api/admin/audit-logs").status_code == 401
        assert client.get("/api/admin/ai-tasks/1/trace").status_code == 401

        # 2. 普通用户携带合法 JWT -> 403
        token = create_access_token(str(normal_user.id), token_version=normal_user.token_version)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/admin/audit-logs", headers=headers).status_code == 403
        assert client.get("/api/admin/ai-tasks/1/trace", headers=headers).status_code == 403
    finally:
        db.close()


def test_grant_all_and_revoke_preserve_admin_identity_across_expunge_all():
    """P0-1 回归：分批发放/撤回会执行 db.commit() + db.expunge_all()，审计不得因 detached admin 崩 500。"""
    from unittest.mock import patch
    from app.services.admin_audit_service import record_admin_audit

    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        _seed_user(db, username="u1", email="u1@vitaflow.dev", role="user")
        _seed_user(db, username="u2", email="u2@vitaflow.dev", role="user")
        admin_id = admin.id

        with (
            patch("app.api.admin.points._acquire_points_lock", return_value="lock-tok"),
            patch("app.api.admin.points._release_points_lock"),
        ):
            client = _make_admin_client(db, admin)
            grant_res = client.post(
                "/api/admin/users/flow-points/grant-all",
                json={"points": 15, "description": "节假日福利", "batch_size": 1, "request_id": "p0-reg-1"},
            )
            assert grant_res.status_code == 200
            batch_no = grant_res.json()["data"]["batch_no"]

            # 模拟下一请求重新查出的 attached admin
            fresh_admin = db.get(User, admin_id)
            assert fresh_admin is not None
            client2 = _make_admin_client(db, fresh_admin)
            revoke_res = client2.post(
                f"/api/admin/users/flow-points/grant-all/{batch_no}/revoke",
                json={"description": "误发撤回", "batch_size": 1},
            )
            assert revoke_res.status_code == 200

        logs = db.query(AdminAuditLog).order_by(AdminAuditLog.id.asc()).all()
        assert [log.action for log in logs] == ["points.grant_all", "points.grant_all_revoke"]
        for log in logs:
            assert log.admin_id == admin_id
            assert log.admin_username == "root_admin"

        # 直接传入已 expire + expunge（detached）的 User 也不应抛出 DetachedInstanceError
        detached_admin = db.get(User, admin_id)
        db.commit()
        db.expunge(detached_admin)
        entry = record_admin_audit(db, detached_admin, "settings.update", "settings", commit=True)
        assert entry is not None
        assert entry.admin_id == admin_id
    finally:
        db.close()


def test_admin_audit_service_imports_escape_like_from_core():
    """P1-6 回归：admin_audit_service 不再反向依赖 app.api.admin.common。"""
    from app.core import sql_utils
    from app.services import admin_audit_service

    assert admin_audit_service.escape_like is sql_utils.escape_like
    assert admin_audit_service.escape_like.__module__ == "app.core.sql_utils"


def test_record_admin_audit_does_not_swallow_outer_integrity_error():
    """P1-7 回归：业务外层 DML 的 IntegrityError 必须原样抛给调用方，不得被审计保存点吞掉。"""
    import pytest
    from sqlalchemy.exc import IntegrityError
    from app.models.ai_config import FlowPointRedeemCode
    from app.services.admin_audit_service import record_admin_audit

    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        db.add(FlowPointRedeemCode(code="DUPCODE1", batch_no="B1", points=Decimal("10.00"), total_count=1, created_by=admin.id))
        db.commit()

        db.add(FlowPointRedeemCode(code="DUPCODE1", batch_no="B2", points=Decimal("10.00"), total_count=1, created_by=admin.id))
        with pytest.raises(IntegrityError):
            record_admin_audit(db, admin, "redeem_code.update", "redeem_code", target_id="DUPCODE1")
        db.rollback()
        # 回滚后 session 仍可正常使用
        assert db.query(FlowPointRedeemCode).count() == 1
    finally:
        db.close()


def test_admin_search_handles_unicode_digits_and_int64_overflow():
    """P1-9 回归：Unicode 数字（如 '²'）与超大数字字符串不得触发 500。"""
    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        client = _make_admin_client(db, admin)
        for bad_kw in ("²", "١٢٣", "99999999999999999999999999"):
            u_res = client.get("/api/admin/users", params={"keyword": bad_kw})
            assert u_res.status_code == 200
            t_res = client.get("/api/admin/ai-tasks", params={"keyword": bad_kw, "range": "all"})
            assert t_res.status_code == 200
    finally:
        db.close()


def test_ai_task_trace_strict_turn_and_user_isolation():
    """P2-29 回归：task.turn_id 非空时不得回落到 ±120s 误配别的回合，也不得跨用户匹配。"""
    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        user_a = _seed_user(db, username="alice_t", email="alice_t@ai.test", role="user")
        user_b = _seed_user(db, username="bob_t", email="bob_t@ai.test", role="user")
        now = datetime.now()

        task_with_turn = AiTask(
            id=9901,
            user_id=user_a.id,
            resume_id=201,
            turn_id=50001,
            turn_slot=0,
            task_type="ai_chat",
            status="success",
            points_used=Decimal("1.00"),
            tokens_used=100,
            create_time=now,
            update_time=now,
        )
        legacy_task = AiTask(
            id=9902,
            user_id=user_a.id,
            resume_id=201,
            turn_id=None,
            turn_slot=0,
            task_type="ai_chat",
            status="success",
            points_used=Decimal("1.00"),
            tokens_used=100,
            create_time=now,
            update_time=now,
        )
        db.add_all([task_with_turn, legacy_task])
        # 同用户另一回合的轨迹 + 另一用户同 turn_id 的轨迹
        db.add_all(
            [
                AiAgentTrace(
                    id=101,
                    trace_id="trace-other-turn",
                    turn_id=50002,
                    user_id=user_a.id,
                    resume_id=201,
                    outcome="ok",
                    events=[],
                    event_count=0,
                    create_time=now,
                ),
                AiAgentTrace(
                    id=102,
                    trace_id="trace-other-user",
                    turn_id=50001,
                    user_id=user_b.id,
                    resume_id=201,
                    outcome="ok",
                    events=[],
                    event_count=0,
                    create_time=now,
                ),
            ]
        )
        db.commit()

        client = _make_admin_client(db, admin)
        # 1. 有 turn_id 但无本人同 turn_id 轨迹 -> None（不能回落匹配 50002，也不能跨用户匹配 user_b）
        res1 = client.get(f"/api/admin/ai-tasks/{task_with_turn.id}/trace")
        assert res1.status_code == 200
        assert res1.json()["data"]["trace"] is None

        # 2. 无 turn_id 的非对话或异常任务不再做时间窗模糊匹配，始终返回 None
        res2 = client.get(f"/api/admin/ai-tasks/{legacy_task.id}/trace")
        assert res2.status_code == 200
        assert res2.json()["data"]["trace"] is None

        # 3. 即使库里有 turn_id=None 的孤立轨迹，也不做模糊猜测
        db.add(
            AiAgentTrace(
                id=103,
                trace_id="trace-legacy-null",
                turn_id=None,
                user_id=user_a.id,
                resume_id=201,
                outcome="ok",
                events=[],
                event_count=0,
                create_time=now,
            )
        )
        db.commit()
        res3 = client.get(f"/api/admin/ai-tasks/{legacy_task.id}/trace")
        assert res3.status_code == 200
        assert res3.json()["data"]["trace"] is None
    finally:
        db.close()


def test_admin_ai_tasks_meta_and_extended_filters():
    """后台 AI 任务元数据接口与新筛选维度（abnormal / feature / billing_status / billing_mode / model_ref）。"""
    from app.models.ai_config import AiModelConfig

    db = _make_session()
    try:
        admin = _seed_user(db, username="admin", email="admin@meta.test", role="admin")
        user = _seed_user(db, username="alice", email="alice@meta.test")
        db.add(
            AiModelConfig(
                id=1,
                name="DeepSeek 展示名",
                model_ref="deepseek/deepseek-chat",
                is_active=True,
                is_chat_selectable=True,
            )
        )
        now = datetime.now()
        db.add_all(
            [
                AiTask(
                    id=9101,
                    user_id=user.id,
                    turn_id=8101,
                    turn_slot=0,
                    task_type="ai_chat",
                    feature="diagnose",
                    status="success",
                    billing_status="billed",
                    model_name="deepseek/deepseek-chat",
                    input_data={"model": "deepseek/deepseek-chat", "model_name": "DeepSeek 展示名", "billing_mode": "platform"},
                    points_used=Decimal("2.50"),
                    tokens_used=1000,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9102,
                    user_id=user.id,
                    turn_id=8102,
                    turn_slot=0,
                    task_type="ai_chat",
                    feature="match",
                    status="success",
                    billing_status="unbilled",
                    model_name="deepseek/deepseek-chat",
                    input_data={"model": "deepseek/deepseek-chat", "billing_mode": "platform"},
                    points_used=Decimal("0.00"),
                    tokens_used=800,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9103,
                    user_id=user.id,
                    turn_id=8103,
                    turn_slot=0,
                    task_type="ai_chat",
                    feature="chat",
                    status="success",
                    billing_status="none",
                    model_name="byok-u2/gpt-4o",
                    input_data={"model": "byok-u2/gpt-4o", "billing_mode": "byok"},
                    points_used=Decimal("0.00"),
                    tokens_used=500,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9104,
                    user_id=user.id,
                    task_type="chat_summary",
                    status="failed",
                    billing_status="refunded",
                    model_name="deepseek/deepseek-chat",
                    error_message="summary timeout",
                    input_data={"model": "deepseek/deepseek-chat", "billing_mode": "platform"},
                    points_used=Decimal("0.00"),
                    tokens_used=0,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9105,
                    user_id=user.id,
                    task_type="chat_summary",
                    status="success",
                    billing_status="none",
                    model_name="自带 · gpt-4o",
                    input_data={"model": "gpt-4o", "byok": True},
                    points_used=Decimal("0.00"),
                    tokens_used=300,
                    create_time=now,
                    update_time=now,
                ),
            ]
        )
        db.commit()

        client = _make_admin_client(db, admin)

        # 1. AI 任务元数据接口只包含当前在用 4 类任务，不再出现旧类型
        meta_res = client.get("/api/admin/ai-tasks/meta")
        assert meta_res.status_code == 200
        meta = meta_res.json()["data"]
        task_keys = [item["key"] for item in meta["task_types"]]
        assert task_keys == ["ai_chat", "generate_resume", "import_resume", "chat_summary"]
        assert "resume_score" not in task_keys

        # 2. 操作审计元数据接口
        audit_meta = client.get("/api/admin/audit-logs/meta")
        assert audit_meta.status_code == 200
        assert any(item["key"] == "ai_task" for item in audit_meta.json()["data"]["target_types"])

        # 3. abnormal=true 同时命中执行失败（9104）与已交付未结算（9102）
        abn = client.get("/api/admin/ai-tasks", params={"abnormal": "true", "range": "all"}).json()["data"]
        assert {item["id"] for item in abn["items"]} == {9102, 9104}

        # 4. 按 feature 与 billing_status / billing_mode 筛选
        by_feat = client.get("/api/admin/ai-tasks", params={"task_type": "ai_chat", "feature": "diagnose", "range": "all"}).json()["data"]
        assert [item["id"] for item in by_feat["items"]] == [9101]
        assert by_feat["items"][0]["billing_status"] == "billed"
        assert by_feat["items"][0]["billing_mode"] == "platform"
        assert by_feat["items"][0]["task_label"] == "对话 · 简历诊断"

        by_byok = client.get("/api/admin/ai-tasks", params={"billing_mode": "byok", "range": "all"}).json()["data"]
        assert {item["id"] for item in by_byok["items"]} == {9103, 9105}

        by_platform = client.get("/api/admin/ai-tasks", params={"billing_mode": "platform", "range": "all"}).json()["data"]
        assert {item["id"] for item in by_platform["items"]} == {9101, 9102, 9104}

        # 5. 按 model_ref 筛选能准确命中 ai_chat（含首尾空白兼容）
        by_model = client.get("/api/admin/ai-tasks", params={"model": " deepseek/deepseek-chat ", "range": "all"}).json()["data"]
        assert {item["id"] for item in by_model["items"]} == {9101, 9102, 9104}

        # 6. include_internal=false 过滤系统内部任务 chat_summary
        no_internal = client.get("/api/admin/ai-tasks", params={"include_internal": "false", "range": "all"}).json()["data"]
        assert 9104 not in {item["id"] for item in no_internal["items"]}

        # 7. CSV 导出包含中文类型、计费来源与计费状态
        csv_res = client.get("/api/admin/ai-tasks/export", params={"range": "all"})
        assert csv_res.status_code == 200
        assert "计费来源,状态,计费状态" in csv_res.text
        assert "简历对话,简历诊断" in csv_res.text
        assert "自带模型" in csv_res.text
    finally:
        db.close()


def test_dashboard_avg_cost_excludes_byok_and_one_shot_rejects_chat():
    """看板均摊成本分母剔除 BYOK，且一次性建任务入口拒绝 ai_chat。"""
    from types import SimpleNamespace
    import pytest
    from app.core.exceptions import AppException
    from app.models.ai_config import AiModelConfig
    from app.services.admin_dashboard_service import build_dashboard_payload
    from app.services.ai_task_service import create_feature_task

    db = _make_session()
    try:
        user = _seed_user(db, username="cost_user", email="cost@test.local")
        db.add(
            AiModelConfig(
                id=10,
                name="Priced Model",
                model_ref="deepseek/deepseek-chat",
                is_active=True,
                is_chat_selectable=True,
                chat_points_per_million_input_tokens=Decimal("2160"),   # $1 / 1M input
                chat_points_per_million_output_tokens=Decimal("2160"),  # $1 / 1M output
            )
        )
        now = datetime.now()
        db.add_all(
            [
                AiTask(
                    id=9201,
                    user_id=user.id,
                    task_type="ai_chat",
                    feature="chat",
                    status="success",
                    billing_status="billed",
                    model_name="deepseek/deepseek-chat",
                    input_data={
                        "model": "deepseek/deepseek-chat",
                        "billing_mode": "platform",
                        "token_usage": {"input_tokens": 500_000, "output_tokens": 500_000, "total_tokens": 1_000_000},
                    },
                    points_used=Decimal("2160.00"),
                    tokens_used=1_000_000,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9202,
                    user_id=user.id,
                    task_type="ai_chat",
                    feature="chat",
                    status="success",
                    billing_status="none",
                    model_name="byok-u1/gpt-4o",
                    input_data={
                        "model": "byok-u1/gpt-4o",
                        "billing_mode": "byok",
                        "token_usage": {"input_tokens": 1_000_000, "output_tokens": 0, "total_tokens": 1_000_000},
                    },
                    points_used=Decimal("0.00"),
                    tokens_used=1_000_000,
                    create_time=now,
                    update_time=now,
                ),
            ]
        )
        db.commit()

        payload = build_dashboard_payload(db, window="7d")
        econ = payload["economics"]
        assert econ["cost_usd"] == 1.0
        assert econ["priced_calls"] == 1
        assert econ["unpriced_calls"] == 0
        # 仅 1 次平台调用（另 1 次为 BYOK），单次均摊成本应为 $1.0 而非 $0.5。
        assert econ["avg_cost_per_call_usd"] == 1.0

        with pytest.raises(AppException) as exc_info:
            create_feature_task(db, user, "ai_chat", payload=SimpleNamespace(model_dump=lambda: {}))
        assert exc_info.value.code == 400
    finally:
        db.close()


def test_list_chat_messages_enriches_assistant_billing_by_turn_id():
    """历史对话列表按 turn_id 批量聚合每轮真实扣点与 Token（平台扣点 + BYOK）。"""
    from app.models.ai_chat import AiChatMessage, AiChatSession
    from app.services.ai_chat.sessions import list_chat_messages

    db = _make_session()
    try:
        user = _seed_user(db, username="chat_bill", email="chat_bill@test.local")
        session = AiChatSession(id=501, user_id=user.id, resume_id=88, title="测试会话")
        db.add(session)
        now = datetime.now()
        db.add_all(
            [
                AiChatMessage(id=601, session_id=501, user_id=user.id, resume_id=88, role="user", content="诊断简历", create_time=now, update_time=now),
                AiChatMessage(id=602, session_id=501, user_id=user.id, resume_id=88, role="assistant", content="诊断完成", turn_id=601, create_time=now, update_time=now),
                AiChatMessage(id=603, session_id=501, user_id=user.id, resume_id=88, role="user", content="再润色一下", create_time=now, update_time=now),
                AiChatMessage(id=604, session_id=501, user_id=user.id, resume_id=88, role="assistant", content="润色完成", turn_id=603, create_time=now, update_time=now),
                AiChatMessage(id=605, session_id=501, user_id=user.id, resume_id=88, role="user", content="未结算回合", create_time=now, update_time=now),
                AiChatMessage(id=606, session_id=501, user_id=user.id, resume_id=88, role="assistant", content="内容已交付但扣费待补", turn_id=605, create_time=now, update_time=now),
                AiTask(
                    id=9301,
                    user_id=user.id,
                    resume_id=88,
                    turn_id=601,
                    turn_slot=0,
                    task_type="ai_chat",
                    status="success",
                    billing_status="billed",
                    model_name="deepseek/deepseek-chat",
                    input_data={
                        "model": "deepseek/deepseek-chat",
                        "billing_mode": "platform",
                        "token_usage": {"input_tokens": 3000, "output_tokens": 1200, "total_tokens": 4200},
                    },
                    points_used=Decimal("3.45"),
                    tokens_used=4200,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9302,
                    user_id=user.id,
                    resume_id=88,
                    turn_id=603,
                    turn_slot=0,
                    task_type="ai_chat",
                    status="success",
                    billing_status="none",
                    model_name="byok-u1/gpt-4o",
                    input_data={
                        "model": "byok-u1/gpt-4o",
                        "billing_mode": "byok",
                        "token_usage": {"input_tokens": 2000, "output_tokens": 800, "total_tokens": 2800},
                    },
                    points_used=Decimal("0.00"),
                    tokens_used=2800,
                    create_time=now,
                    update_time=now,
                ),
                AiTask(
                    id=9303,
                    user_id=user.id,
                    resume_id=88,
                    turn_id=605,
                    turn_slot=0,
                    task_type="ai_chat",
                    status="success",
                    billing_status="failed",
                    model_name="deepseek/deepseek-chat",
                    input_data={
                        "model": "deepseek/deepseek-chat",
                        "billing_mode": "platform",
                        "token_usage": {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500},
                    },
                    points_used=Decimal("0.00"),
                    tokens_used=1500,
                    create_time=now,
                    update_time=now,
                ),
            ]
        )
        db.commit()

        msgs = list_chat_messages(db, user.id, 88, session_id=501)
        by_id = {m.id: m for m in msgs}
        assert by_id[601].billing is None
        assert by_id[602].billing is not None
        assert by_id[602].billing.points_used == 3.45
        assert by_id[602].billing.input_tokens == 3000
        assert by_id[602].billing.output_tokens == 1200
        assert by_id[602].billing.billing_mode == "platform"
        assert by_id[604].billing is not None
        assert by_id[604].billing.points_used == 0.0
        assert by_id[604].billing.billing_mode == "byok"
        # 扣费失败（billing_status=failed）不得伪装成「消耗 0 点」。
        assert by_id[606].billing is None

        # 上下文构造热路径传 include_billing=False 时跳过聚合，全部为 None。
        no_billing_msgs = list_chat_messages(db, user.id, 88, session_id=501, include_billing=False)
        assert all(m.billing is None for m in no_billing_msgs)
    finally:
        db.close()


def test_send_feedback_email_audits_email_only_after_smtp_succeeds():
    """P2-34 回归：SMTP 失败时不写 feedback.send_email 假审计；成功后再写。"""
    from unittest.mock import patch
    from app.core.exceptions import AppException
    from app.models.ai_config import UserFeedback

    db = _make_session()
    try:
        admin = _seed_user(db, username="root_admin", email="admin@vitaflow.dev", role="admin")
        user = _seed_user(db, username="fb_user", email="fb@vitaflow.dev", role="user")
        fb = UserFeedback(user_id=user.id, category="bug", content="导出空白", status="open")
        db.add(fb)
        db.commit()
        db.refresh(fb)
        client = _make_admin_client(db, admin)

        with patch("app.api.admin.feedbacks.send_feedback_result_email", side_effect=AppException("SMTP 超时", 502)):
            fail_res = client.post(
                f"/api/admin/feedbacks/{fb.id}/send-email",
                json={"status": "resolved", "admin_reply": "已修复"},
            )
            assert fail_res.status_code == 502

        actions_after_fail = [row.action for row in db.query(AdminAuditLog).all()]
        assert "feedback.update" in actions_after_fail
        assert "feedback.send_email" not in actions_after_fail

        with patch("app.api.admin.feedbacks.send_feedback_result_email"):
            ok_res = client.post(
                f"/api/admin/feedbacks/{fb.id}/send-email",
                json={"status": "resolved", "admin_reply": "已修复"},
            )
            assert ok_res.status_code == 200

        actions_after_ok = [row.action for row in db.query(AdminAuditLog).all()]
        assert "feedback.send_email" in actions_after_ok
    finally:
        db.close()


def test_sse_stream_error_redacts_unexpected_exception_in_non_debug():
    """P1-8 回归：非调试模式下流式异常不泄露底层错误字符串，AppException 透传业务提示。"""
    import json
    from unittest.mock import patch
    from app.api.ai import _format_sse_stream_error
    from app.core.config import settings
    from app.core.exceptions import AppException

    def parse_sse_error(frame: str) -> dict:
        assert frame.startswith("event: error\ndata: ")
        assert frame.endswith("\n\n")
        data_line = frame.splitlines()[1]
        return json.loads(data_line[len("data: "):])

    app_line = parse_sse_error(_format_sse_stream_error(AppException("余额不足", 402), context="test"))
    assert app_line == {"type": "error", "message": "余额不足", "code": 402}

    with patch.object(type(settings), "debug_enabled", property(lambda _self: False)):
        prod_line = parse_sse_error(
            _format_sse_stream_error(
                RuntimeError("mysql://root:secret@host/db failed"),
                context="test",
                fallback_message="AI 对话处理失败，请稍后重试",
            )
        )
        assert prod_line == {"type": "error", "message": "AI 对话处理失败，请稍后重试"}
        assert "secret" not in prod_line["message"]

    with patch.object(type(settings), "debug_enabled", property(lambda _self: True)):
        dev_line = parse_sse_error(
            _format_sse_stream_error(
                RuntimeError("upstream timeout"),
                context="test",
                fallback_message="AI 对话处理失败，请稍后重试",
            )
        )
        assert "upstream timeout" in dev_line["message"]


def test_sse_format_sanitizes_event_type_and_keepalive_relays_downstream():
    """回归：SSE 编码拒绝含换行符的 event 类型、转义 Unicode 行分隔符，且下游保活不中断上游流。"""
    import asyncio
    from app.api.ai.common import SSE_KEEPALIVE_FRAME, _format_sse_event, _with_sse_keepalive

    injected = _format_sse_event({"type": "delta\ndata: fake", "text": "a\u2028b\u2029c"})
    assert not injected.startswith("event:")
    assert injected.startswith("data: ")
    assert "\u2028" not in injected and "\u2029" not in injected
    assert "\\u2028" in injected and "\\u2029" in injected

    closed = False

    async def slow_upstream():
        nonlocal closed
        try:
            await asyncio.sleep(0.05)
            yield _format_sse_event({"type": "result", "data": {"ok": True}})
        finally:
            closed = True

    async def collect():
        return [frame async for frame in _with_sse_keepalive(slow_upstream(), interval_seconds=0.015)]

    frames = asyncio.run(collect())
    assert closed is True
    assert SSE_KEEPALIVE_FRAME in frames
    assert frames[-1].startswith("event: result\ndata: ")
