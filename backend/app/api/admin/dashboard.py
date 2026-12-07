from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.api.admin.common import WINDOW_DAYS
from app.core.config import settings
from app.core.database import get_db
from app.core.redis import redis_client
from app.core.response import success
from app.core.security import get_current_admin
from app.services.admin_dashboard_service import (  # noqa: F401 - re-exported for tests
    _active_user_ids,
    _breakdown_key,
    _day_key,
    _failure_reasons,
    _funnel,
    _kpi,
    _model_pricing,
    _normalize_reason,
    _p95,
    _pct_delta,
    _percentile,
    _points_consumed,
    _redeem_revenue,
    _redeem_revenue_query,
    _resolve_model_key,
    _resolve_window,
    _stage_quality_breakdown,
    build_dashboard_payload,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="", tags=["admin"], dependencies=[Depends(get_current_admin)])


def _dashboard_cache_key(window: str) -> str:
    normalized = window if window in WINDOW_DAYS else "7d"
    return f"{settings.redis_key_prefix}:admin-dashboard:{normalized}"


@router.get("/dashboard")
def dashboard(
    window: str = Query("7d", alias="range"),
    refresh: bool = Query(False),
    db: Session = Depends(get_db),
):
    ttl = int(settings.admin_dashboard_cache_ttl_seconds or 0)
    cache_enabled = (
        ttl > 0
        and settings.app_env.strip().lower() not in {"test", "testing"}
    )
    cache_key = _dashboard_cache_key(window) if cache_enabled else ""
    if cache_enabled and not refresh:
        try:
            raw = redis_client.get(cache_key)
            if raw:
                return success(json.loads(raw))
        except (RedisError, ValueError):
            logger.debug("读取看板缓存失败，降级直查数据库", exc_info=True)

    payload = build_dashboard_payload(db, window=window)
    # refresh=True 跳过读取但仍回写最新聚合结果，避免刷新后后续请求继续命中旧缓存。
    if cache_enabled:
        try:
            serialized = json.dumps(jsonable_encoder(payload), ensure_ascii=False)
        except TypeError:
            logger.warning("序列化看板缓存失败，请检查看板字段类型", exc_info=True)
        else:
            try:
                redis_client.setex(cache_key, ttl, serialized)
            except RedisError:
                logger.debug("写入看板缓存失败", exc_info=True)
    return success(payload)
