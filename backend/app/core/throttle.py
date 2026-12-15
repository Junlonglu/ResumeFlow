"""失败计数限频（Redis）。

登录密码与邮箱验证码都是"可被穷举的短凭据"：6 位数字十位数级别的空间，
不限次就可以在有效期内试完。这里只做一件事——按身份累计失败次数，到上限后
在一段窗口里拒绝请求。

Redis 不可用时**放行**（fail-open）：限频是加固手段，不该在缓存故障时把
登录整条链路一起拖垮；同时留 warning 供运维发现。真正的密码校验始终在。
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from dataclasses import dataclass

from app.core.config import settings
from app.core.redis import redis_client

logger = logging.getLogger(__name__)


def _key(scope: str, identity: str) -> str:
    # 身份里含邮箱和 IP，哈希后入 key，避免把明文邮箱写进 Redis。
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    return f"{settings.redis_key_prefix}:throttle:{scope}:{digest}"


def failure_count(scope: str, identity: str) -> int:
    try:
        return int(redis_client.get(_key(scope, identity)) or 0)
    except Exception:
        logger.warning("读取限频计数失败：scope=%s", scope, exc_info=True)
        return 0


def retry_after(scope: str, identity: str) -> int:
    """剩余锁定秒数；用于提示"请 N 分钟后再试"。"""
    try:
        return max(int(redis_client.ttl(_key(scope, identity)) or 0), 0)
    except Exception:
        return 0


def record_failure(scope: str, identity: str, window_seconds: int) -> int:
    """记一次失败并返回当前累计次数；TTL 每次刷新，窗口从最后一次失败算起。"""
    key = _key(scope, identity)
    try:
        with redis_client.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds)
            count, _ = pipe.execute()
        return int(count or 0)
    except Exception:
        logger.warning("记录限频失败计数出错：scope=%s", scope, exc_info=True)
        return 0


_FIXED_WINDOW_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


def hit(scope: str, identity: str, limit: int, window_seconds: int) -> bool:
    """记一次请求并返回是否已超限；用于给公开端点加基本速率。

    与 ``record_failure`` 的区别是「成功也计数」：公开可枚举入口（如
    ``/shares/{token}``）没有账号可锁，需要的是每 IP 的请求上限而不是失败
    次数。采用固定窗口（仅首次计数设置 TTL），避免持续请求无限续期。
    同样 fail-open——Redis 故障时放行，不把公开页面一起拖死。
    """
    key = _key(scope, identity)
    try:
        eval_fn = getattr(redis_client, "eval", None)
        if callable(eval_fn):
            count = eval_fn(_FIXED_WINDOW_LUA, 1, key, int(window_seconds))
            return int(count or 0) > limit
        with redis_client.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds)
            count, _ = pipe.execute()
        return int(count or 0) > limit
    except Exception:
        logger.warning("公开端点限速计数失败：scope=%s", scope, exc_info=True)
        return False


def clear(scope: str, identity: str) -> None:
    try:
        redis_client.delete(_key(scope, identity))
    except Exception:
        logger.warning("清理限频计数失败：scope=%s", scope, exc_info=True)


def lock_remaining_minutes(scope: str, identity: str) -> int:
    """给用户看的剩余时间，向上取整到分钟，至少 1 分钟。"""
    return max((retry_after(scope, identity) + 59) // 60, 1)


def enforce_rate_limit(
    scope: str,
    identity: str,
    *,
    limit: int,
    window_seconds: int,
    message: str = "请求过于频繁，请稍后再试",
) -> None:
    """对高成本接口做固定窗口限速；超限时抛 429，Redis 不可用时 fail-open。"""
    from app.core.exceptions import AppException

    if hit(scope, identity, limit, window_seconds):
        raise AppException(message, 429)


_CONCURRENCY_ACQUIRE_LUA = """
local key = KEYS[1]
local ttl_seconds = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local token = ARGV[3]
local key_ttl = tonumber(ARGV[4])
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local expires_at = now + ttl_seconds
redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
local active = redis.call('ZCARD', key)
if active >= limit then
    return 0
end
redis.call('ZADD', key, expires_at, token)
redis.call('EXPIRE', key, key_ttl)
return 1
"""


@dataclass(frozen=True)
class ConcurrencyLease:
    """单个在途并发槽位的租约句柄；释放时按 token 精准移除，幂等且不误删其他请求。"""

    key: str
    token: str
    acquired: bool = False


def acquire_concurrency_slot(
    scope: str,
    identity: str,
    *,
    limit: int,
    ttl_seconds: int,
    message: str = "当前已有进行中的请求，请稍后再试",
) -> ConcurrencyLease:
    """申请一个基于 Redis ZSET 的在途并发槽位；超限抛 429，Redis 故障时 fail-open。

    每个在途请求以唯一 token 写入 ZSET，score 为过期时间戳：
    - 申请前先清理已过期成员，进程异常退出也能自动自愈；
    - 释放时只删除自己的 token，避免计数错减或误删同用户其他在途请求。
    """
    from app.core.exceptions import AppException

    key = _key(f"concurrency:{scope}", identity)
    token = uuid.uuid4().hex
    ttl = max(int(ttl_seconds), 1)
    key_ttl = ttl + 60
    try:
        eval_fn = getattr(redis_client, "eval", None)
        if callable(eval_fn):
            ok = int(eval_fn(_CONCURRENCY_ACQUIRE_LUA, 1, key, ttl, int(limit), token, key_ttl) or 0)
        else:
            now = time.time()
            expires_at = now + ttl
            redis_client.zremrangebyscore(key, "-inf", now)
            active = int(redis_client.zcard(key) or 0)
            if active >= int(limit):
                ok = 0
            else:
                redis_client.zadd(key, {token: expires_at})
                redis_client.expire(key, key_ttl)
                ok = 1
    except Exception:
        logger.warning("申请在途并发槽位失败（fail-open）：scope=%s", scope, exc_info=True)
        return ConcurrencyLease(key=key, token=token, acquired=False)

    if ok != 1:
        raise AppException(message, 429)
    return ConcurrencyLease(key=key, token=token, acquired=True)


def release_concurrency_slot(lease: ConcurrencyLease | None) -> None:
    """释放已申请的在途并发槽位；未成功占位或 Redis 异常时静默兜底。"""
    if lease is None or not lease.acquired:
        return
    try:
        redis_client.zrem(lease.key, lease.token)
    except Exception:
        logger.warning("释放在途并发槽位失败：key=%s", lease.key, exc_info=True)
