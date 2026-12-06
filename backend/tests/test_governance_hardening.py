"""工程治理与运维底线回归测试：

覆盖本次修复与新增的关键机制：
1. 清扫器锁用完即释放（不翻倍间隔）、孤儿回合不被后续回复掩盖、UTC 孤儿清理时间；
2. 崩溃卡死在 settling 的任务能被清扫器自动捞起补结算；
3. PDF 等锁超时快速返 503 且不泄漏 waiting 计数；
4. X-Request-ID 中间件生成/透传与 /health/live；
5. 运维告警 Webhook 适配与冷却去重；
6. 审计快照敏感字段强制脱敏；
7. 单人调点 request_id 幂等回放 & 全员撤回断点续撤；
8. 看板成本核算剔除 BYOK。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.admin.points import (
    UserPointsGrantRevoke,
    flow_point_transactions,
    revoke_all_users_flow_points_grant,
)
from app.api.admin.users import UserPointsUpdate, update_user_flow_points
from app.core import metrics
from app.core.database import Base
from app.core.exceptions import AppException
from app.main import app
from app.models.admin_audit import AdminAuditLog
from app.models.ai_chat import AiChatMessage
from app.models.ai_config import AiModelConfig, FlowPointTransaction
from app.models.ai_task import AiTask
from app.models.user import User
from app.services import (
    admin_audit_service,
    ai_task_service,
    alert_service,
    maintenance_service,
    pdf_export_service,
    reconciliation_service,
)
from app.services.ai.token_usage import build_token_usage, normalize_token_usage


class _MiniRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
        return removed

    def eval(self, _script: str, _numkeys: int, key: str, token: str) -> int:
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            AiTask.__table__,
            AiModelConfig.__table__,
            FlowPointTransaction.__table__,
            AiChatMessage.__table__,
            AdminAuditLog.__table__,
        ],
    )
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)()


class MaintenanceGovernanceTest(unittest.TestCase):
    def test_sweep_lock_is_released_after_use(self):
        fake = _MiniRedis()
        with patch.object(maintenance_service, "redis_client", fake):
            token1 = maintenance_service._acquire_lock(600)
            self.assertIsNotNone(token1)
            # 未释放前第二次拿不到
            self.assertIsNone(maintenance_service._acquire_lock(600))
            # 释放后立刻可以再拿
            maintenance_service._release_lock(token1)
            token2 = maintenance_service._acquire_lock(600)
            self.assertIsNotNone(token2)

    def test_orphan_turn_is_not_masked_by_later_reply(self):
        db = _session()
        db.add(User(id=1, username="u1", email="u1@example.com", password_hash="x"))
        past = datetime.now() - timedelta(minutes=30)
        # 第 1 条用户消息无回复，随后第 2 条用户消息获得了助手回复
        db.add_all(
            [
                AiChatMessage(id=10, session_id=1, user_id=1, resume_id=1, role="user", content="第一问", create_time=past),
                AiChatMessage(id=11, session_id=1, user_id=1, resume_id=1, role="user", content="第二问", create_time=past + timedelta(minutes=1)),
                AiChatMessage(id=12, session_id=1, user_id=1, resume_id=1, role="assistant", content="第二答", create_time=past + timedelta(minutes=2)),
            ]
        )
        db.commit()

        closed = maintenance_service.close_orphan_turns(db)
        self.assertEqual(closed, 1)
        tasks = list(db.scalars(select(AiTask)).all())
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].turn_id, 10)

        # 对账页与清扫器口径一致：10 号回合无回复，11 号回合有 1 条回复
        ledger = reconciliation_service.turn_ledger(db, since=past - timedelta(hours=1), limit=20)
        by_turn = {row["turn_id"]: row for row in ledger["rows"]}
        self.assertEqual(by_turn[10]["replies"], 0)
        self.assertEqual(by_turn[10]["state"], "missing_reply")
        self.assertEqual(by_turn[11]["replies"], 1)

    def test_stuck_settling_task_is_rescued_by_sweeper(self):
        db = _session()
        db.add(User(id=1, username="u1", email="u1@example.com", password_hash="x", flow_points=Decimal("100.00")))
        stale_time = datetime.now() - timedelta(hours=2)
        task = AiTask(
            id=50,
            user_id=1,
            task_type="ai_chat",
            status=ai_task_service.TASK_SUCCESS,
            billing_status="settling",
            create_time=stale_time,
            update_time=stale_time,
        )
        db.add(task)
        db.commit()

        with patch.object(ai_task_service, "settle_task_flow_points") as settle_mock:
            handled = ai_task_service.settle_overdue_billed_tasks(db)
        self.assertEqual(handled, 1)
        settle_mock.assert_called_once()
        db.expire_all()
        self.assertEqual(db.get(AiTask, 50).billing_status, ai_task_service.BILLING_BILLED)

    def test_cleanup_orphan_uploads_uses_utc_cutoff(self):
        db = _session()
        captured: dict[str, datetime] = {}

        def fake_list(prefix: str, *, before: datetime | None = None):
            captured["before"] = before
            return []

        aware_cst = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        with (
            patch.object(maintenance_service.settings, "maintenance_orphan_delete_enabled", True),
            patch.object(maintenance_service, "list_object_names", fake_list),
        ):
            maintenance_service.cleanup_orphan_uploads(db, now=aware_cst)

        # UTC+8 12:00 对应 UTC 04:00，减去 24 小时应为前一天 UTC 04:00
        self.assertEqual(captured["before"], datetime(2026, 5, 31, 4, 0, 0))

    def test_cleanup_stale_pdf_cache_removes_only_expired_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            export_root = Path(tmpdir)
            cache_dir = export_root / "pdf_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)

            old_pdf = cache_dir / "resume_1_chromium_aaaa.pdf"
            fresh_pdf = cache_dir / "resume_2_chromium_bbbb.pdf"
            old_tmp = cache_dir / "resume_3_chromium_cccc.1234.tmp"
            fresh_tmp = cache_dir / "resume_4_chromium_dddd.5678.tmp"
            unrelated = cache_dir / "notes.txt"
            for f in (old_pdf, fresh_pdf, old_tmp, fresh_tmp, unrelated):
                f.write_bytes(b"data")

            now = datetime(2026, 6, 1, 12, 0, 0)
            old_pdf_ts = (now - timedelta(days=31)).timestamp()
            fresh_pdf_ts = (now - timedelta(days=5)).timestamp()
            old_tmp_ts = (now - timedelta(hours=2)).timestamp()
            fresh_tmp_ts = (now - timedelta(minutes=10)).timestamp()

            os.utime(old_pdf, (old_pdf_ts, old_pdf_ts))
            os.utime(fresh_pdf, (fresh_pdf_ts, fresh_pdf_ts))
            os.utime(old_tmp, (old_tmp_ts, old_tmp_ts))
            os.utime(fresh_tmp, (fresh_tmp_ts, fresh_tmp_ts))
            os.utime(unrelated, (old_pdf_ts, old_pdf_ts))

            with (
                patch.object(maintenance_service.settings, "export_dir", str(export_root)),
                patch.object(maintenance_service.settings, "maintenance_pdf_cache_ttl_days", 30),
            ):
                removed = maintenance_service.cleanup_stale_pdf_cache(now=now)

            self.assertEqual(removed, 2)
            self.assertFalse(old_pdf.exists())
            self.assertFalse(old_tmp.exists())
            self.assertTrue(fresh_pdf.exists())
            self.assertTrue(fresh_tmp.exists())
            self.assertTrue(unrelated.exists())

            # 命中缓存时 _touch_cached_pdf 会刷新 mtime，使常用 PDF 免于过期淘汰
            os.utime(fresh_pdf, (old_pdf_ts, old_pdf_ts))
            pdf_export_service._touch_cached_pdf(fresh_pdf)
            self.assertGreater(fresh_pdf.stat().st_mtime, old_pdf_ts)


class PdfLockTimeoutTest(unittest.TestCase):
    def test_pdf_lock_timeout_raises_503_and_restores_metrics(self):
        key = "resume-timeout-test"
        entered = threading.Event()
        release = threading.Event()

        def holder():
            with pdf_export_service._pdf_lock(key):
                entered.set()
                release.wait(2)

        t = threading.Thread(target=holder)
        t.start()
        try:
            self.assertTrue(entered.wait(1))
            with patch.object(pdf_export_service, "PDF_LOCK_WAIT_TIMEOUT_SECONDS", 0.05):
                with self.assertRaises(AppException) as ctx:
                    with pdf_export_service._pdf_lock(key):
                        pass
            self.assertEqual(ctx.exception.code, 503)
            self.assertEqual(metrics.pdf_snapshot()["waiting"], 0)
        finally:
            release.set()
            t.join(timeout=2)
        self.assertNotIn(key, pdf_export_service._pdf_locks)


class RequestIdAndHealthTest(unittest.TestCase):
    def test_request_id_echo_and_live_health(self):
        client = TestClient(app)
        resp = client.get("/health/live", headers={"X-Request-ID": "trace-abc-123"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Request-ID"), "trace-abc-123")
        self.assertEqual(resp.json()["data"]["status"], "ok")

        # 非法字符会被替换为安全短 ID
        resp2 = client.get("/health/live", headers={"X-Request-ID": "bad\nid with spaces"})
        self.assertEqual(resp2.status_code, 200)
        generated = resp2.headers.get("X-Request-ID") or ""
        self.assertEqual(len(generated), 16)


class AlertAndAuditHardeningTest(unittest.TestCase):
    def test_alert_webhook_payload_and_cooldown(self):
        fake_redis = _MiniRedis()
        sent_calls: list[dict] = []

        def fake_webhook(url, title, text, severity):
            sent_calls.append({"url": url, "title": title, "text": text, "severity": severity})
            return True

        with (
            patch.object(alert_service, "redis_client", fake_redis),
            patch.object(alert_service.settings, "alert_webhook_url", "https://open.feishu.cn/open-apis/bot/v2/hook/test"),
            patch.object(alert_service, "_send_webhook", fake_webhook),
        ):
            self.assertTrue(alert_service.send_ops_alert("test_key", "测试告警", ["明细1"], cooldown_seconds=300))
            # 冷却期内第二次不重复发
            self.assertFalse(alert_service.send_ops_alert("test_key", "测试告警", ["明细2"], cooldown_seconds=300))
        self.assertEqual(len(sent_calls), 1)
        payload = alert_service._build_webhook_payload("https://open.feishu.cn/hook/1", "T", "B", "error")
        self.assertEqual(payload["msg_type"], "text")
        # 路径包含 feishu.cn 但域名非飞书时，走通用 JSON 格式
        generic = alert_service._build_webhook_payload("https://example.com/feishu.cn/hook", "T", "B", "error")
        self.assertEqual(generic["title"], "T")

    def test_alert_failure_releases_cooldown_for_retry(self):
        fake_redis = _MiniRedis()
        attempts = {"count": 0}

        def flaky_webhook(url, title, text, severity):
            attempts["count"] += 1
            return attempts["count"] >= 2

        with (
            patch.object(alert_service, "redis_client", fake_redis),
            patch.object(alert_service.settings, "alert_webhook_url", "https://example.com/hook"),
            patch.object(alert_service, "_send_webhook", flaky_webhook),
        ):
            # 第一次发失败，必须撤销冷却占位，让第二次立刻重试成功
            self.assertFalse(alert_service.send_ops_alert("flaky_key", "测试", ["1"], cooldown_seconds=300))
            self.assertTrue(alert_service.send_ops_alert("flaky_key", "测试", ["2"], cooldown_seconds=300))
            # 成功后才真正进入冷却
            self.assertFalse(alert_service.send_ops_alert("flaky_key", "测试", ["3"], cooldown_seconds=300))

    def test_audit_json_safe_redacts_secrets(self):
        sanitized = admin_audit_service._json_safe(
            {
                "api_key": "sk-1234567890abcdef123456",
                "access_token": "tok_secret_value",
                "api_key_supplied": True,
                "api_key_set": True,
                "api_key_updated": True,
                "points_per_million_input_tokens": 50.0,
                "maxTokens": 8192,
                "note": "Authorization: Bearer supersecretvalue12345",
            }
        )
        self.assertEqual(sanitized["api_key"], "***")
        self.assertEqual(sanitized["access_token"], "***")
        self.assertTrue(sanitized["api_key_supplied"])
        self.assertTrue(sanitized["api_key_set"])
        self.assertTrue(sanitized["api_key_updated"])
        self.assertEqual(sanitized["points_per_million_input_tokens"], 50.0)
        self.assertEqual(sanitized["maxTokens"], 8192)
        self.assertNotIn("supersecretvalue12345", sanitized["note"])

    def test_token_usage_preserves_cache_fields(self):
        usage = build_token_usage(100, 50, estimated=False, cache_read_tokens=80, cache_write_tokens=20)
        self.assertEqual(usage["cache_read_tokens"], 80)
        self.assertEqual(usage["cache_write_tokens"], 20)
        normalized = normalize_token_usage({"token_usage": usage})
        self.assertEqual(normalized["cache_read_tokens"], 80)
        self.assertEqual(normalized["cache_write_tokens"], 20)


class PointsIdempotencyAndResumableRevokeTest(unittest.TestCase):
    def test_single_user_points_adjust_is_idempotent_with_request_id(self):
        db = _session()
        admin = User(id=1, username="admin", email="admin@example.com", password_hash="x", role="admin")
        target = User(id=2, username="alice", email="alice@example.com", password_hash="x", flow_points=Decimal("100.00"))
        db.add_all([admin, target])
        db.commit()

        fake_redis = _MiniRedis()
        with patch("app.api.admin.users.redis_client", fake_redis):
            payload = UserPointsUpdate(points_delta=Decimal("50"), description="补偿", request_id="req-single-1")
            res1 = update_user_flow_points(2, payload, db=db, admin=admin)
            res2 = update_user_flow_points(2, payload, db=db, admin=admin)
            # 同一 request_id 换不同金额必须拦截，禁止静默返回旧结果
            with self.assertRaises(AppException) as mismatch_ctx:
                update_user_flow_points(
                    2,
                    UserPointsUpdate(points_delta=Decimal("80"), description="补偿", request_id="req-single-1"),
                    db=db,
                    admin=admin,
                )
            self.assertEqual(mismatch_ctx.exception.code, 409)

        self.assertEqual(res1["data"]["flow_points"], 150.0)
        self.assertEqual(res2["data"]["flow_points"], 150.0)
        self.assertTrue(res2["data"].get("replayed"))
        db.expire_all()
        self.assertEqual(db.get(User, 2).flow_points, Decimal("150.00"))

    def test_resumable_grant_all_revoke_finishes_remaining_users_then_409(self):
        db = _session()
        admin = User(id=1, username="admin", email="admin@example.com", password_hash="x", role="admin")
        u2 = User(id=2, username="u2", email="u2@example.com", password_hash="x", flow_points=Decimal("50.00"))
        u3 = User(id=3, username="u3", email="u3@example.com", password_hash="x", flow_points=Decimal("50.00"))
        db.add_all([admin, u2, u3])
        batch_no = "FGTEST0001"
        # 模拟两个人都收到了发放，但中途仅撤回了 u2
        db.add_all(
            [
                FlowPointTransaction(
                    user_id=2,
                    feature_type="admin_grant_all",
                    points_delta=Decimal("50.00"),
                    balance_after=Decimal("100.00"),
                    description=f"全员发放批次:{batch_no}｜活动",
                ),
                FlowPointTransaction(
                    user_id=3,
                    feature_type="admin_grant_all",
                    points_delta=Decimal("50.00"),
                    balance_after=Decimal("50.00"),
                    description=f"全员发放批次:{batch_no}｜活动",
                ),
                FlowPointTransaction(
                    user_id=2,
                    feature_type="admin_grant_all_revoke",
                    points_delta=Decimal("-50.00"),
                    balance_after=Decimal("50.00"),
                    description=f"撤回全员发放批次:{batch_no}｜误发",
                ),
            ]
        )
        db.commit()

        # 半途只撤回 u2 时，列表接口仍应允许继续撤回（can_revoke=True）
        partial_list = flow_point_transactions(page=1, page_size=20, db=db)["data"]["items"]
        grant_rows_partial = [row for row in partial_list if row["feature_type"] == "admin_grant_all"]
        self.assertTrue(all(row["can_revoke"] for row in grant_rows_partial))

        fake_redis = _MiniRedis()
        with patch("app.api.admin.points.redis_client", fake_redis):
            # 第一次续撤：跳过已撤的 u2，仅撤回 u3
            res = revoke_all_users_flow_points_grant(batch_no, UserPointsGrantRevoke(), db=db, admin=admin)
            self.assertEqual(res["data"]["count"], 1)
            self.assertEqual(res["data"]["skipped"], 1)
            db.expire_all()
            self.assertEqual(db.get(User, 2).flow_points, Decimal("50.00"))
            self.assertEqual(db.get(User, 3).flow_points, Decimal("0.00"))

            # 全部撤完后，列表接口才把 can_revoke 置为 False
            done_list = flow_point_transactions(page=1, page_size=20, db=db)["data"]["items"]
            grant_rows_done = [row for row in done_list if row["feature_type"] == "admin_grant_all"]
            self.assertTrue(all(not row["can_revoke"] for row in grant_rows_done))

            # 全部撤完后再次调用，才报 409（前一次批量撤回内部 expunge_all，模拟新请求重查 admin）
            admin_refreshed = db.get(User, 1)
            with self.assertRaises(AppException) as ctx:
                revoke_all_users_flow_points_grant(batch_no, UserPointsGrantRevoke(), db=db, admin=admin_refreshed)
            self.assertEqual(ctx.exception.code, 409)
