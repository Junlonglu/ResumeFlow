"""生命周期清扫：把「没人收尾」的状态收掉。

系统的每个非终态都必须有租约和一个到期后负责收尾的进程，否则一次断连、
一次进程被杀就会留下永久的中间态——任务停在 pending、预扣的点数卡住、
提案一直显示「待确认」、用户消息等不到回复也没有计费记录（RF-009 / RF-040）。

四类回收都在这里，全部幂等：

1. 租约过期的 `pending` 任务 → `failed` + 退款；
2. 已交付但没结完账的 `success/unbilled` 任务 → 补结算（补不上记 `failed` 待核）；
3. 过期的待确认提案 → `superseded`；应用中途失联的 → `stale`；
4. 孤儿回合（用户消息没有回复也没有任务）→ 补一条 failed 占位任务。

设计取舍：
- 进程内 `asyncio` 任务，5 分钟一轮，不引调度框架（单 worker 部署足够）；
- 每轮先抢一个 Redis 锁（拿不到就跳过），但锁失败**不阻塞**清扫——收缩到
  数据库层的条件是幂等的，重复跑不会退两次款；
- 一个子任务抛错不影响其余子任务：清扫器本身不能因为某类数据畸形就整体停摆。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import uuid4

from redis.exceptions import RedisError
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.redis import redis_client
from app.models.ai_chat import AiChatMessage
from app.models.ai_task import AiTask
from app.models.resume import UploadedFile
from app.services.ai_chat_service import (
    ACTION_APPLYING,
    ACTION_PENDING,
    ACTION_STALE,
    ACTION_SUPERSEDED,
)
from app.services.ai_task_service import (
    BILLING_NONE,
    TASK_FAILED,
    expire_stale_pending_tasks,
    settle_overdue_billed_tasks,
)
from app.services.alert_service import notify_sweep_anomalies
from app.services.storage.storage_service import delete_object_names, list_object_names

logger = logging.getLogger(__name__)

# 应用提案占用的最长时限：超过它说明执行「应用」的进程已经不在了。
APPLY_CLAIM_TIMEOUT_MINUTES = 15
# 孤儿上传对象的最小年龄：上传与建索引之间只有毫秒级间隔，留一天足够宽。
ORPHAN_UPLOAD_MIN_AGE_HOURS = 24
# 每轮最多处理多少条，避免首轮（历史积压）把一次清扫拖成几分钟。
ORPHAN_TURN_SCAN_LIMIT = 200
ORPHAN_TURN_LOOKBACK_HOURS = 24

SWEEP_LOCK_PREFIX = f"{settings.redis_key_prefix}:maintenance-sweep"
_RELEASE_LOCK_LUA = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
_FALLBACK_LOCK_TOKEN = "__redis_unavailable_fallback__"

_last_sweep: dict[str, Any] = {}


def last_sweep_snapshot() -> dict[str, Any]:
    """最近一轮清扫的结果，供管理端与排障查看（M5 的指标来源）。"""
    return dict(_last_sweep)


def _run_step(name: str, counts: dict[str, int], step: Callable[[], int]) -> None:
    """单个子任务失败只记日志，不能让整轮清扫中断。"""
    try:
        counts[name] = int(step())
    except Exception:  # noqa: BLE001 - 清扫器必须活到下一轮
        logger.exception("清扫子任务失败：%s", name)
        counts[name] = -1


def close_stale_proposals(db: Session, *, now: datetime | None = None) -> tuple[int, int]:
    """过期提案置 superseded、失联的 applying 置 stale。返回 (superseded, stale)。"""
    moment = now or datetime.now()
    proposal_cutoff = moment - timedelta(hours=int(settings.ai_pending_proposal_ttl_hours))
    superseded = db.execute(
        update(AiChatMessage)
        .where(
            AiChatMessage.action_status == ACTION_PENDING,
            AiChatMessage.create_time < proposal_cutoff,
        )
        .values(action_status=ACTION_SUPERSEDED, update_time=moment)
        .execution_options(synchronize_session=False)
    )
    claim_cutoff = moment - timedelta(minutes=APPLY_CLAIM_TIMEOUT_MINUTES)
    stale = db.execute(
        update(AiChatMessage)
        .where(
            AiChatMessage.action_status == ACTION_APPLYING,
            AiChatMessage.update_time < claim_cutoff,
        )
        .values(action_status=ACTION_STALE, update_time=moment)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return int(superseded.rowcount or 0), int(stale.rowcount or 0)


def close_orphan_turns(db: Session, *, now: datetime | None = None) -> int:
    """给「用户说了话、没有回复、也没有任务」的回合补一条 failed 占位任务。

    这样三张表就重新对得上：任何用户消息要么有助手回复，要么有一条任务行
    记录这次回合失败了，不存在「凭空消失、也没有账」的回合（RF-040）。
    """
    moment = now or datetime.now()
    cutoff = moment - timedelta(seconds=int(settings.ai_orphan_turn_grace_seconds))
    lookback = moment - timedelta(hours=ORPHAN_TURN_LOOKBACK_HOURS)

    # 在 SQL 层直接排除已有任务行或本回合已有助手回复的正常消息：
    # 1）避免活跃期前 200 条正常消息占满 LIMIT 饿死后续孤儿回合；
    # 2）与 reconciliation_service.TURN_LEDGER_SQL 保持「下一条 user 之前是否有 assistant」同一口径。
    next_user = aliased(AiChatMessage)
    reply_msg = aliased(AiChatMessage)
    has_task = exists(select(1).where(AiTask.turn_id == AiChatMessage.id))
    next_user_id = (
        select(func.min(next_user.id))
        .where(
            next_user.session_id == AiChatMessage.session_id,
            next_user.role == "user",
            next_user.id > AiChatMessage.id,
        )
        .correlate(AiChatMessage)
        .scalar_subquery()
    )
    has_reply = exists(
        select(1).where(
            reply_msg.session_id == AiChatMessage.session_id,
            reply_msg.role == "assistant",
            reply_msg.id > AiChatMessage.id,
            or_(next_user_id.is_(None), reply_msg.id < next_user_id),
        )
    )
    candidates = list(
        db.scalars(
            select(AiChatMessage)
            .where(
                AiChatMessage.role == "user",
                AiChatMessage.create_time < cutoff,
                AiChatMessage.create_time > lookback,
                ~has_task,
                ~has_reply,
            )
            .order_by(AiChatMessage.id.asc())
            .limit(ORPHAN_TURN_SCAN_LIMIT)
        )
    )
    if not candidates:
        return 0
    closed = 0
    for message in candidates:
        db.add(
            AiTask(
                user_id=message.user_id,
                resume_id=message.resume_id,
                turn_id=message.id,
                turn_slot=0,
                task_type="ai_chat",
                status=TASK_FAILED,
                billing_status=BILLING_NONE,
                error_message="回合中断：没有助手回复，也没有计费记录",
                input_data={"source": "maintenance", "reason": "orphan_turn"},
            )
        )
        try:
            db.commit()
            closed += 1
        except IntegrityError:
            db.rollback()
    return closed


def cleanup_orphan_uploads(db: Session, *, now: datetime | None = None) -> int:
    """统计（并可选删除）没有索引行的 `ai-chat/` 上传对象。

    默认只统计不删：头像对象即便索引行已被用户删除，也可能仍被分享简历引用，
    自动删对象会直接打断外部访客看到的页面。`ai-chat/` 是唯一按回合产生、
    不参与分享的前缀，所以只扫它。
    """
    if not settings.maintenance_orphan_delete_enabled:
        return 0
    # MinIO / OSS 返回的对象 last_modified 是 UTC，去时区后与这里比较，因此必须统一用 UTC naive。
    if now is None:
        moment_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    elif now.tzinfo is not None:
        moment_utc = now.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        moment_utc = now
    cutoff = moment_utc - timedelta(hours=ORPHAN_UPLOAD_MIN_AGE_HOURS)
    names = list_object_names("ai-chat/", before=cutoff)
    if not names:
        return 0
    indexed = set(
        db.scalars(select(UploadedFile.object_name).where(UploadedFile.object_name.in_(names))).all()
    )
    orphans = [name for name in names if name not in indexed]
    if not orphans:
        return 0
    logger.info("清扫发现 %s 个无索引的上传对象（ai-chat/）", len(orphans))
    delete_object_names(orphans)
    return len(orphans)


def cleanup_stale_pdf_cache(*, now: datetime | None = None) -> int:
    """清理超过保留期的历史 PDF 缓存与崩溃残留的 .tmp 临时文件，防止磁盘无限增长。"""
    cache_dir = settings.export_path / "pdf_cache"
    if not cache_dir.exists() or not cache_dir.is_dir():
        return 0
    if now is None:
        now_ts = datetime.now().timestamp()
    else:
        now_ts = now.timestamp()
    pdf_cutoff_ts = now_ts - max(int(settings.maintenance_pdf_cache_ttl_days), 1) * 86400
    tmp_cutoff_ts = now_ts - 3600
    removed = 0
    for path in cache_dir.iterdir():
        if not path.is_file():
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        is_stale_pdf = path.name.startswith("resume_") and path.suffix == ".pdf" and mtime < pdf_cutoff_ts
        is_stale_tmp = path.suffix == ".tmp" and mtime < tmp_cutoff_ts
        if is_stale_pdf or is_stale_tmp:
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                logger.warning("清理过期 PDF 缓存文件失败：%s", path.name, exc_info=True)
    return removed


def sweep_once(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """跑一轮清扫，返回各类处理条数；失败项记 -1。"""
    moment = now or datetime.now()
    counts: dict[str, int] = {}
    _run_step("tasks_expired", counts, lambda: expire_stale_pending_tasks(db, now=moment))
    _run_step("tasks_settled", counts, lambda: settle_overdue_billed_tasks(db, now=moment))

    def _proposals() -> int:
        superseded, stale = close_stale_proposals(db, now=moment)
        counts["proposals_stale"] = stale
        return superseded

    _run_step("proposals_superseded", counts, _proposals)
    counts.setdefault("proposals_stale", 0)
    _run_step("orphan_turns", counts, lambda: close_orphan_turns(db, now=moment))
    _run_step("orphan_uploads", counts, lambda: cleanup_orphan_uploads(db, now=moment))
    _run_step("pdf_cache_cleaned", counts, lambda: cleanup_stale_pdf_cache(now=moment))

    _last_sweep.clear()
    _last_sweep.update(
        {
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "counts": dict(counts),
        }
    )
    if any(value for value in counts.values()):
        logger.info("清扫完成：%s", counts)
    try:
        notify_sweep_anomalies(db, counts)
    except Exception:
        logger.warning("触发清扫异常告警失败", exc_info=True)
    return counts


def _sweep_with_session() -> dict[str, int]:
    db = SessionLocal()
    try:
        return sweep_once(db)
    finally:
        db.close()


def _acquire_lock(ttl_seconds: int) -> str | None:
    """多 worker 时只让一个实例清扫；Redis 不可用则放行（清扫本身幂等）。"""
    token = uuid4().hex
    try:
        acquired = bool(redis_client.set(f"{SWEEP_LOCK_PREFIX}:lock", token, nx=True, ex=ttl_seconds))
        return token if acquired else None
    except RedisError:
        logger.warning("清扫锁不可用，本轮照常执行（幂等）", exc_info=True)
        return _FALLBACK_LOCK_TOKEN


def _release_lock(token: Any) -> None:
    """清扫结束后立即释放锁，避免 TTL 覆盖下一轮唤醒导致实际清扫间隔翻倍。"""
    if not isinstance(token, str) or not token or token == _FALLBACK_LOCK_TOKEN:
        return
    key = f"{SWEEP_LOCK_PREFIX}:lock"
    try:
        eval_fn = getattr(redis_client, "eval", None)
        if callable(eval_fn):
            eval_fn(_RELEASE_LOCK_LUA, 1, key, token)
        else:
            redis_client.delete(key)
    except RedisError:
        logger.warning("释放清扫锁失败（将由 TTL 自动过期）", exc_info=True)


def _claim_sweep_slot(cooldown_seconds: int) -> bool:
    """同周期节流键：防止多 worker 在前一个实例刚释放执行锁后立刻重复扫一遍。"""
    ttl = max(int(cooldown_seconds), 30)
    try:
        return bool(redis_client.set(f"{SWEEP_LOCK_PREFIX}:cooldown", "1", nx=True, ex=ttl))
    except RedisError:
        return True


def _clear_sweep_slot() -> None:
    try:
        redis_client.delete(f"{SWEEP_LOCK_PREFIX}:cooldown")
    except RedisError:
        pass


class MaintenanceSweeper:
    """进程内清扫循环，随 `lifespan` 启停。

    SIGTERM 时 `lifespan` 会调用 `stop()`：置位停止事件并等待当前这一轮结束，
    不会把半轮的数据库写入丢在身后，留下「改了一半」的中间态。
    """

    def __init__(self, interval_seconds: int | None = None) -> None:
        self.interval = int(interval_seconds or settings.maintenance_sweep_interval_seconds)
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def _loop(self) -> None:
        # 周期节流略短于 interval（85%），保证单机不翻倍间隔、多 worker 每周期也只跑一次。
        slot_ttl = max(int(self.interval * 0.85), 30)
        while not self._stop.is_set():
            lock_token: Any = None
            slot_claimed = False
            try:
                slot_claimed = await asyncio.to_thread(_claim_sweep_slot, slot_ttl)
                if slot_claimed:
                    lock_token = await asyncio.to_thread(_acquire_lock, max(self.interval * 2, 60))
                    if lock_token:
                        await asyncio.to_thread(_sweep_with_session)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 清扫失败不能杀进程
                if slot_claimed:
                    await asyncio.to_thread(_clear_sweep_slot)
                logger.exception("清扫轮次失败")
            finally:
                if lock_token:
                    await asyncio.to_thread(_release_lock, lock_token)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                continue

    def start(self) -> None:
        if not settings.maintenance_sweep_enabled:
            logger.info("清扫器已关闭（MAINTENANCE_SWEEP_ENABLED=false）")
            return
        if settings.app_env.strip().lower() in {"test", "testing"}:
            return
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="maintenance-sweeper")
        logger.info("清扫器已启动，间隔 %s 秒", self.interval)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop.set()
        try:
            await asyncio.wait_for(self._task, timeout=30)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self._task.cancel()
        finally:
            self._task = None
            logger.info("清扫器已停止")


sweeper = MaintenanceSweeper()
