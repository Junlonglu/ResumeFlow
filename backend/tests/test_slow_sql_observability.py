"""慢 SQL 观测与查询优化回归测试。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.admin.observability import observability_metrics
from app.api.admin.points import GRANT_ALL_BATCH_PREFIX, GRANT_ALL_REVOKE_PREFIX, flow_point_transactions
from app.api.admin.users import users as list_admin_users
from app.api.auth import login as auth_login
from app.core import metrics
from app.core.database import Base, attach_sql_monitor
from app.models.ai_config import AiModelConfig, FlowPointTransaction
from app.models.ai_task import AiTask
from app.models.export_record import ExportRecord
from app.models.resume import Resume
from app.models.user import User
from app.schemas.auth import LoginRequest
from app.services.admin_dashboard_service import _active_user_ids


def _sqlite_session(*tables):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=list(tables))
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False)()


def test_attach_sql_monitor_records_slow_query_without_leaking_params(caplog):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    attach_sql_monitor(engine)
    # 重复挂载应幂等，不重复计数
    attach_sql_monitor(engine)

    before_exec = metrics.sql_exec.snapshot()["count"]
    before_slow = metrics.sql_snapshot(1)["slow_count"]

    ticks = iter([10.0, 10.35])  # 350ms
    with (
        patch("app.core.database.time.perf_counter", side_effect=lambda: next(ticks)),
        patch("app.core.database.settings.db_slow_query_ms", 200),
        caplog.at_level(logging.WARNING, logger="app.core.database"),
    ):
        with engine.connect() as conn:
            conn.execute(text("SELECT :secret AS v"), {"secret": "super-secret-value"})

    engine.dispose()

    snapshot = metrics.sql_snapshot(200)
    assert snapshot["exec"]["count"] == before_exec + 1
    assert snapshot["slow_count"] == before_slow + 1
    assert snapshot["recent_slow"][0]["duration_ms"] >= 300.0
    assert "SELECT" in snapshot["recent_slow"][0]["sql"]
    assert "super-secret-value" not in snapshot["recent_slow"][0]["sql"]
    assert any("慢 SQL" in record.message and "super-secret-value" not in record.message for record in caplog.records)


def test_attach_sql_monitor_respects_zero_threshold(caplog):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    attach_sql_monitor(engine)

    before_slow = metrics.sql_snapshot(0)["slow_count"]
    ticks = iter([20.0, 21.0])  # 1000ms
    with (
        patch("app.core.database.time.perf_counter", side_effect=lambda: next(ticks)),
        patch("app.core.database.settings.db_slow_query_ms", 0),
        caplog.at_level(logging.WARNING, logger="app.core.database"),
    ):
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    engine.dispose()
    assert metrics.sql_snapshot(0)["slow_count"] == before_slow
    assert not any("慢 SQL" in record.message for record in caplog.records)


def test_observability_metrics_exposes_db_sql_snapshot():
    _, db = _sqlite_session(User.__table__, AiTask.__table__)
    payload = asyncio.run(observability_metrics(db))["data"]
    assert "db_sql" in payload["runtime"]
    db_sql = payload["runtime"]["db_sql"]
    assert "threshold_ms" in db_sql
    assert "exec" in db_sql
    assert "slow_count" in db_sql
    assert isinstance(db_sql["recent_slow"], list)


def test_auth_login_queries_email_directly_without_lower_function():
    """登录按 email 精确查，不能套 LOWER() 导致唯一索引失效。"""
    captured_sql: list[str] = []

    class _CaptureDb:
        def scalar(self, stmt):
            captured_sql.append(str(stmt))
            return None

    class _DummyReq:
        headers: dict[str, str] = {}
        client = None

    with (
        patch("app.api.auth.failure_count", return_value=0),
        patch("app.api.auth.record_failure", return_value=1),
        patch("app.api.auth.get_client_ip", return_value="127.0.0.1"),
    ):
        try:
            auth_login(LoginRequest(email="Alice@Example.com", password="wrong"), _DummyReq(), _CaptureDb())
        except Exception:
            pass

    assert captured_sql
    assert "lower(" not in captured_sql[0].lower()
    assert "users.email =" in captured_sql[0].lower()


def test_admin_users_resume_count_matches_for_default_and_count_sort():
    _, db = _sqlite_session(User.__table__, Resume.__table__)
    now = datetime.now()
    db.add_all(
        [
            User(id=1, username="u1", email="u1@example.com", password_hash="x", create_time=now - timedelta(hours=2)),
            User(id=2, username="u2", email="u2@example.com", password_hash="x", create_time=now - timedelta(hours=1)),
            Resume(id=10, user_id=1, title="R1", resume_data={}, template_config={}),
            Resume(id=11, user_id=1, title="R2", resume_data={}, template_config={}),
            Resume(id=12, user_id=2, title="R3", resume_data={}, template_config={}),
        ]
    )
    db.commit()

    default_items = list_admin_users(page=1, page_size=20, sort_by="create_time", sort_order="desc", db=db)["data"]["items"]
    assert [(item["id"], item["resume_count"]) for item in default_items] == [(2, 1), (1, 2)]

    by_count = list_admin_users(page=1, page_size=20, sort_by="resume_count", sort_order="desc", db=db)["data"]["items"]
    assert [(item["id"], item["resume_count"]) for item in by_count] == [(1, 2), (2, 1)]


def test_admin_points_can_revoke_uses_partial_and_full_revoke_semantics():
    _, db = _sqlite_session(
        User.__table__,
        AiTask.__table__,
        AiModelConfig.__table__,
        FlowPointTransaction.__table__,
    )
    db.add_all(
        [
            User(id=1, username="u1", email="u1@example.com", password_hash="x"),
            User(id=2, username="u2", email="u2@example.com", password_hash="x"),
        ]
    )
    batch_partial = "FGPARTIAL01"
    batch_done = "FGDONE00001"
    db.add_all(
        [
            FlowPointTransaction(
                user_id=1,
                feature_type="admin_grant_all",
                points_delta=Decimal("10.00"),
                balance_after=Decimal("10.00"),
                description=f"{GRANT_ALL_BATCH_PREFIX}{batch_partial}｜活动",
            ),
            FlowPointTransaction(
                user_id=2,
                feature_type="admin_grant_all",
                points_delta=Decimal("10.00"),
                balance_after=Decimal("10.00"),
                description=f"{GRANT_ALL_BATCH_PREFIX}{batch_partial}｜活动",
            ),
            # 只撤回了 u1，u2 尚未撤回 → 仍应允许继续撤回
            FlowPointTransaction(
                user_id=1,
                feature_type="admin_grant_all_revoke",
                points_delta=Decimal("-10.00"),
                balance_after=Decimal("0.00"),
                description=f"{GRANT_ALL_REVOKE_PREFIX}{batch_partial}｜撤回",
            ),
            # 全部已撤回的批次 → can_revoke 应为 False
            FlowPointTransaction(
                user_id=1,
                feature_type="admin_grant_all",
                points_delta=Decimal("5.00"),
                balance_after=Decimal("5.00"),
                description=f"{GRANT_ALL_BATCH_PREFIX}{batch_done}｜活动2",
            ),
            FlowPointTransaction(
                user_id=1,
                feature_type="admin_grant_all_revoke",
                points_delta=Decimal("-5.00"),
                balance_after=Decimal("0.00"),
                description=f"{GRANT_ALL_REVOKE_PREFIX}{batch_done}｜撤回2",
            ),
        ]
    )
    db.commit()

    items = flow_point_transactions(page=1, page_size=20, db=db)["data"]["items"]
    by_batch = {
        item["grant_batch_no"]: item["can_revoke"]
        for item in items
        if item["feature_type"] == "admin_grant_all"
    }
    assert by_batch[batch_partial] is True
    assert by_batch[batch_done] is False


def test_active_user_ids_counts_created_and_updated_resumes_separately():
    _, db = _sqlite_session(Resume.__table__, AiTask.__table__, ExportRecord.__table__)
    now = datetime.now()
    start = now - timedelta(days=2)
    db.add_all(
        [
            # 窗口内新建
            Resume(
                id=1,
                user_id=101,
                title="created",
                resume_data={},
                template_config={},
                create_time=now - timedelta(hours=3),
                update_time=now - timedelta(hours=3),
            ),
            # 窗口前新建、窗口内编辑
            Resume(
                id=2,
                user_id=102,
                title="updated",
                resume_data={},
                template_config={},
                create_time=now - timedelta(days=10),
                update_time=now - timedelta(hours=1),
            ),
            # 窗口外
            Resume(
                id=3,
                user_id=103,
                title="old",
                resume_data={},
                template_config={},
                create_time=now - timedelta(days=10),
                update_time=now - timedelta(days=5),
            ),
        ]
    )
    db.commit()

    assert _active_user_ids(db, start) == {101, 102}


def test_dashboard_redis_cache_serializes_decimal_and_refresh_updates_cache():
    """看板缓存不得因 Decimal 报 TypeError 静默失效，且 refresh=True 应回写最新结果。"""
    from app.api.admin.dashboard import dashboard as admin_dashboard
    from app.models.ai_config import FlowPointRedeemCode, FlowPointRedeemRecord
    from app.models.resume import UploadedFile

    _, db = _sqlite_session(
        User.__table__,
        Resume.__table__,
        UploadedFile.__table__,
        AiTask.__table__,
        AiModelConfig.__table__,
        ExportRecord.__table__,
        FlowPointTransaction.__table__,
        FlowPointRedeemCode.__table__,
        FlowPointRedeemRecord.__table__,
    )
    store: dict[str, str] = {}

    class _FakeRedis:
        def get(self, key: str):
            return store.get(key)

        def setex(self, key: str, _ttl: int, value: str):
            store[key] = value

    fake_redis = _FakeRedis()
    with (
        patch("app.api.admin.dashboard.redis_client", fake_redis),
        patch("app.api.admin.dashboard.settings.app_env", "production"),
        patch("app.api.admin.dashboard.settings.admin_dashboard_cache_ttl_seconds", 30),
    ):
        first = admin_dashboard(window="7d", refresh=False, db=db)["data"]
        assert len(store) == 1
        assert isinstance(first["points"]["consumed"], float)
        assert isinstance(first["revenue"]["redeemed"], float)

        # 写入新用户后不带 refresh 应命中缓存（users 仍为 0）
        db.add(User(id=1, username="u1", email="u1@example.com", password_hash="x"))
        db.commit()
        cached = admin_dashboard(window="7d", refresh=False, db=db)["data"]
        assert cached["totals"]["users"] == 0

        # refresh=True 跳过读取并把最新结果回写缓存，随后普通请求也能看到新值
        refreshed = admin_dashboard(window="7d", refresh=True, db=db)["data"]
        assert refreshed["totals"]["users"] == 1
        after_refresh = admin_dashboard(window="7d", refresh=False, db=db)["data"]
        assert after_refresh["totals"]["users"] == 1


def test_compact_sql_handles_tiny_max_chars():
    assert metrics.compact_sql("SELECT 1", max_chars=2) == "SE"
    assert metrics.compact_sql("SELECT 1", max_chars=0) == ""

