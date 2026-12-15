"""AI 对话在途并发保护：同简历串行（1）+ 单用户跨简历总并发上限（默认 2）。"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.ai.chat import _acquire_ai_chat_concurrency_guard, router as ai_chat_router
from app.core.database import get_db
from app.core.exceptions import AppException, register_exception_handlers
from app.core.security import get_current_user
from app.core.throttle import acquire_concurrency_slot, release_concurrency_slot


class _FakeZSetRedis:
    """支持 ZSET 基本命令的内存替身，不实现 eval，验证 fallback 路径与 ZSET 语义。"""

    def __init__(self) -> None:
        self.zsets: dict[str, dict[str, float]] = {}
        self.ttls: dict[str, int] = {}

    def zremrangebyscore(self, key: str, min_score: str | float, max_score: float) -> int:
        bucket = self.zsets.get(key)
        if not bucket:
            return 0
        min_val = float("-inf") if min_score == "-inf" else float(min_score)
        to_remove = [member for member, score in bucket.items() if min_val <= score <= float(max_score)]
        for member in to_remove:
            bucket.pop(member, None)
        return len(to_remove)

    def zcard(self, key: str) -> int:
        return len(self.zsets.get(key) or {})

    def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self.zsets.setdefault(key, {})
        bucket.update(mapping)
        return len(mapping)

    def zrem(self, key: str, member: str) -> int:
        bucket = self.zsets.get(key)
        if not bucket or member not in bucket:
            return 0
        bucket.pop(member, None)
        return 1

    def expire(self, key: str, ttl: int) -> bool:
        self.ttls[key] = ttl
        return True


class _BrokenRedis:
    def zremrangebyscore(self, *_args, **_kwargs):
        raise RuntimeError("redis down")

    def zrem(self, *_args, **_kwargs):
        raise RuntimeError("redis down")


class ConcurrencySlotUnitTest(unittest.TestCase):
    def test_acquire_enforce_limit_release_and_idempotency(self) -> None:
        fake = _FakeZSetRedis()
        with patch("app.core.throttle.redis_client", fake):
            lease1 = acquire_concurrency_slot("test_scope", "u1", limit=2, ttl_seconds=60)
            lease2 = acquire_concurrency_slot("test_scope", "u1", limit=2, ttl_seconds=60)
            self.assertTrue(lease1.acquired)
            self.assertTrue(lease2.acquired)

            with self.assertRaises(AppException) as ctx:
                acquire_concurrency_slot("test_scope", "u1", limit=2, ttl_seconds=60, message="已达上限")
            self.assertEqual(ctx.exception.code, 429)
            self.assertEqual(ctx.exception.message, "已达上限")

            # 释放 1 个后可再次申请，且重复释放幂等不影响 lease2。
            release_concurrency_slot(lease1)
            release_concurrency_slot(lease1)
            lease3 = acquire_concurrency_slot("test_scope", "u1", limit=2, ttl_seconds=60)
            self.assertTrue(lease3.acquired)
            release_concurrency_slot(lease2)
            release_concurrency_slot(lease3)
            self.assertEqual(fake.zcard(lease1.key), 0)

    def test_expired_lease_is_reclaimed_automatically(self) -> None:
        fake = _FakeZSetRedis()
        with patch("app.core.throttle.redis_client", fake):
            with patch("app.core.throttle.time.time", return_value=1000.0):
                lease1 = acquire_concurrency_slot("test_expire", "u1", limit=1, ttl_seconds=30)
            # 超过 TTL 后无需手工 release，新请求会自动清理过期成员并申请成功。
            with patch("app.core.throttle.time.time", return_value=1031.0):
                lease2 = acquire_concurrency_slot("test_expire", "u1", limit=1, ttl_seconds=30)
            self.assertTrue(lease2.acquired)
            self.assertEqual(fake.zcard(lease1.key), 1)

    def test_redis_failure_is_fail_open(self) -> None:
        with patch("app.core.throttle.redis_client", _BrokenRedis()):
            lease = acquire_concurrency_slot("test_fail_open", "u1", limit=1, ttl_seconds=60)
            self.assertFalse(lease.acquired)
            release_concurrency_slot(lease)


class AiChatConcurrencyGuardTest(unittest.TestCase):
    def test_same_resume_limited_to_one_and_cross_resume_limited_to_user_cap(self) -> None:
        fake = _FakeZSetRedis()
        with (
            patch("app.core.throttle.redis_client", fake),
            patch("app.api.ai.chat.settings.ai_chat_max_concurrent_per_user", 2),
        ):
            release_r1 = _acquire_ai_chat_concurrency_guard(user_id=7, resume_id=101)

            # 同简历第 2 个并发直接被拦。
            with self.assertRaises(AppException) as same_ctx:
                _acquire_ai_chat_concurrency_guard(user_id=7, resume_id=101)
            self.assertEqual(same_ctx.exception.code, 429)
            self.assertIn("当前简历", same_ctx.exception.message)

            # 跨简历第 2 个允许。
            release_r2 = _acquire_ai_chat_concurrency_guard(user_id=7, resume_id=102)

            # 跨简历第 3 个触发单用户上限 2；并且不能把 103 的同简历锁遗留下来。
            with self.assertRaises(AppException) as cap_ctx:
                _acquire_ai_chat_concurrency_guard(user_id=7, resume_id=103)
            self.assertEqual(cap_ctx.exception.code, 429)
            self.assertIn("最多 2 个", cap_ctx.exception.message)

            # 释放 101 后，103 必须能立刻申请成功（验证刚才没泄漏 103 的同简历锁）。
            release_r1()
            release_r3 = _acquire_ai_chat_concurrency_guard(user_id=7, resume_id=103)
            release_r2()
            release_r3()

    def test_stream_route_releases_slots_on_finish_and_on_early_close(self) -> None:
        fake = _FakeZSetRedis()
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(ai_chat_router, prefix="/api/ai")
        app.dependency_overrides[get_db] = lambda: object()
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=9)

        async def _ok_stream(*_args, **_kwargs):
            yield {"type": "delta", "content": "hi"}

        client = TestClient(app)
        with (
            patch("app.core.throttle.redis_client", fake),
            patch("app.api.ai.chat.enforce_rate_limit"),
            patch("app.api.ai.get_resume", return_value=SimpleNamespace(id=55)),
            patch("app.api.ai.common.stream_ai_service_chat", side_effect=_ok_stream),
        ):
            resp = client.post("/api/ai/resume-chat/55/messages/stream", json={"content": "诊断简历"})
            self.assertEqual(resp.status_code, 200)
            # 流结束后所有槽位应归零。
            self.assertTrue(all(len(v) == 0 for v in fake.zsets.values()))

    def test_relay_sse_releases_slot_when_client_closes_early(self) -> None:
        from app.api.ai.common import _relay_sse_events

        released = False

        def on_close() -> None:
            nonlocal released
            released = True

        async def _infinite_events():
            yield {"type": "delta", "content": "first"}
            await asyncio.sleep(60)

        async def _run():
            resp = _relay_sse_events(_infinite_events(), context="test", on_close=on_close)
            body_iter = resp.body_iterator
            first = await body_iter.__anext__()
            self.assertIn("first", first)
            await body_iter.aclose()

        asyncio.run(_run())
        self.assertTrue(released)

    def test_relay_sse_background_task_releases_slot_if_iterator_never_starts(self) -> None:
        from app.api.ai.common import _relay_sse_events

        release_count = 0

        def on_close() -> None:
            nonlocal release_count
            release_count += 1

        async def _never_iterated():
            yield {"type": "delta", "content": "never"}

        async def _run():
            resp = _relay_sse_events(_never_iterated(), context="test-unstarted", on_close=on_close)
            self.assertIsNotNone(resp.background)
            # 模拟未进入 body_iterator 即断连：直接执行 background 兜底仍能释放槽位。
            await resp.background()

        asyncio.run(_run())
        self.assertEqual(release_count, 1)


if __name__ == "__main__":
    unittest.main()
