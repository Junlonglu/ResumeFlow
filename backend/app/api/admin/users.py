from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import logging
from typing import Literal, Optional
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.redis import redis_client
from app.core.response import success
from app.core.security import get_current_admin
from app.models.resume import Resume
from app.models.user import User
from app.services.admin_audit_service import record_admin_audit
from app.services.flow_points_service import add_point_transaction, point_amount, point_number
from app.api.admin.common import escape_like, page_data, paginate_query, parse_positive_int64


logger = logging.getLogger(__name__)
router = APIRouter(prefix="", tags=["admin"], dependencies=[Depends(get_current_admin)])
_POINTS_IDEMPOTENCY_TTL_SECONDS = 86400
_POINTS_IDEMPOTENCY_PENDING_TTL_SECONDS = 60


def _points_idempotency_key(user_id: int, request_id: str) -> str:
    digest = hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:32]
    return f"{settings.redis_key_prefix}:admin-points-adjust:{user_id}:{digest}"


class UserStateUpdate(BaseModel):
    status: Literal["active", "disabled"]


class UserPointsUpdate(BaseModel):
    points_delta: Decimal
    description: str = "管理员调整 Flow Points"
    request_id: Optional[str] = Field(default=None, max_length=64)


@router.get("/users")
def users(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str = "",
    status: Optional[str] = None,
    sort_by: str = Query("create_time"),
    sort_order: Literal["asc", "desc"] = Query("desc"),
    db: Session = Depends(get_db),
):
    count_query = select(func.count()).select_from(User)
    filters = []
    if keyword.strip():
        kw = keyword.strip()
        pattern = f"%{escape_like(kw)}%"
        kw_conds = [User.username.like(pattern, escape="\\"), User.email.like(pattern, escape="\\")]
        parsed_id = parse_positive_int64(kw)
        if parsed_id is not None:
            kw_conds.append(User.id == parsed_id)
        filters.append(or_(*kw_conds))
    if status:
        filters.append(User.status == status)

    if sort_by == "resume_count":
        resume_count = select(Resume.user_id, func.count(Resume.id).label("resume_count")).group_by(Resume.user_id).subquery()
        query = select(User, func.coalesce(resume_count.c.resume_count, 0)).outerjoin(
            resume_count, resume_count.c.user_id == User.id
        )
        sort_column = func.coalesce(resume_count.c.resume_count, 0)
        order_expr = sort_column.asc() if sort_order == "asc" else sort_column.desc()
        rows, total = paginate_query(
            db,
            query,
            count_query,
            page,
            page_size,
            filters=filters,
            order_by=(order_expr, User.id.desc()),
        )
        user_count_pairs = [(user, int(count)) for user, count in rows]
    else:
        # 常规排序只按当前页 user_id 聚合简历数，避免每次翻页都全表 GROUP BY resumes。
        sort_columns = {
            "username": User.username,
            "email": User.email,
            "role": User.role,
            "flow_points": User.flow_points,
            "status": User.status,
            "create_time": User.create_time,
        }
        sort_column = sort_columns.get(sort_by, User.create_time)
        order_expr = sort_column.asc() if sort_order == "asc" else sort_column.desc()
        user_rows, total = paginate_query(
            db,
            select(User),
            count_query,
            page,
            page_size,
            filters=filters,
            order_by=(order_expr, User.id.desc()),
            scalars=True,
        )
        user_ids = [user.id for user in user_rows]
        counts_by_user = (
            {
                int(uid): int(cnt or 0)
                for uid, cnt in db.execute(
                    select(Resume.user_id, func.count(Resume.id))
                    .where(Resume.user_id.in_(user_ids))
                    .group_by(Resume.user_id)
                ).all()
            }
            if user_ids
            else {}
        )
        user_count_pairs = [(user, counts_by_user.get(user.id, 0)) for user in user_rows]

    items = [
        {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "avatar_url": user.avatar_url,
            "role": user.role,
            "status": user.status,
            "flow_points": point_number(user.flow_points),
            "resume_count": count,
            "create_time": user.create_time,
        }
        for user, count in user_count_pairs
    ]
    return success(page_data(items, total, page, page_size))


@router.patch("/users/{user_id}/status")
def update_user_status(
    user_id: int,
    payload: UserStateUpdate,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    user = db.get(User, user_id)
    if not user:
        raise AppException("用户不存在", 404)
    if user.id == admin.id:
        raise AppException("不能停用当前管理员账号", 403)
    if user.role == "admin":
        raise AppException("不能在此停用其他管理员", 403)
    before_status = user.status
    user.status = payload.status
    record_admin_audit(
        db,
        admin,
        "user.status_update",
        "user",
        target_id=user.id,
        summary=f"{'停用' if payload.status == 'disabled' else '恢复'}用户 {user.username}（#{user.id}）",
        before={"status": before_status},
        after={"status": user.status},
    )
    db.commit()
    return success({"id": user.id, "status": user.status}, "用户状态已更新")


@router.patch("/users/{user_id}/flow-points")
def update_user_flow_points(
    user_id: int,
    payload: UserPointsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    user = db.get(User, user_id)
    if not user:
        raise AppException("用户不存在", 404)
    if payload.points_delta == 0:
        raise AppException("调整点数不能为 0", 400)

    desc = payload.description.strip() or "管理员调整 Flow Points"
    req_fingerprint = hashlib.sha256(
        f"{point_amount(payload.points_delta)}|{desc}".encode("utf-8")
    ).hexdigest()[:32]
    req_id = (payload.request_id or "").strip()
    idem_key = _points_idempotency_key(user_id, req_id) if req_id else None
    claimed_idem = False
    if idem_key:
        try:
            claimed_idem = bool(
                redis_client.set(idem_key, "PENDING", nx=True, ex=_POINTS_IDEMPOTENCY_PENDING_TTL_SECONDS)
            )
            if not claimed_idem:
                existing = redis_client.get(idem_key)
                if existing is None:
                    # 竞态窗口：前一个请求恰好失败清理或 PENDING 刚过期，重抢一次锁，失败则拒之门外不裸奔。
                    claimed_idem = bool(
                        redis_client.set(idem_key, "PENDING", nx=True, ex=_POINTS_IDEMPOTENCY_PENDING_TTL_SECONDS)
                    )
                    if not claimed_idem:
                        raise AppException("该点数调整正在处理中，请稍后重试", 409)
                elif existing == "PENDING":
                    raise AppException("该点数调整正在处理中，请勿重复提交", 409)
                else:
                    cached = json.loads(existing)
                    cached_fp = cached.get("fingerprint")
                    if cached_fp and cached_fp != req_fingerprint:
                        raise AppException("同一请求编号不能用于不同的调整参数，请重新提交", 409)
                    return success(
                        {"id": cached["id"], "flow_points": cached["flow_points"], "replayed": True},
                        "Flow Points 已调整",
                    )
        except AppException:
            raise
        except (RedisError, ValueError, KeyError):
            logger.warning("单人调点幂等键不可用，降级直接执行 user_id=%s", user_id, exc_info=True)
            idem_key = None

    try:
        txn = add_point_transaction(
            db,
            user,
            "admin_adjust",
            payload.points_delta,
            desc,
        )
        before_points = point_number(txn.balance_after - txn.points_delta)
        after_points = point_number(txn.balance_after)
        record_admin_audit(
            db,
            admin,
            "user.points_adjust",
            "user",
            target_id=user.id,
            summary=f"调整用户 {user.username}（#{user.id}）点数 {payload.points_delta:+}",
            before={"flow_points": before_points},
            after={"flow_points": after_points, "points_delta": point_number(txn.points_delta), "description": desc},
        )
        db.commit()
    except Exception:
        if idem_key and claimed_idem:
            try:
                redis_client.delete(idem_key)
            except RedisError:
                pass
        raise
    db.refresh(user)
    result_data = {"id": user.id, "flow_points": after_points}
    if idem_key and claimed_idem:
        try:
            redis_client.set(
                idem_key,
                json.dumps({**result_data, "fingerprint": req_fingerprint}),
                ex=_POINTS_IDEMPOTENCY_TTL_SECONDS,
            )
        except RedisError:
            logger.warning("写入单人调点幂等结果失败 user_id=%s", user_id, exc_info=True)
    return success(result_data, "Flow Points 已调整")


@router.get("/resumes")
def resumes(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str = "",
    db: Session = Depends(get_db),
):
    filters = []
    if keyword.strip():
        pattern = f"%{escape_like(keyword.strip())}%"
        filters.append(
            or_(
                Resume.title.like(pattern, escape="\\"),
                User.username.like(pattern, escape="\\"),
                User.email.like(pattern, escape="\\"),
            )
        )
    rows, total = paginate_query(
        db,
        select(Resume, User.username, User.email).join(User, User.id == Resume.user_id),
        select(func.count()).select_from(Resume).join(User, User.id == Resume.user_id),
        page,
        page_size,
        filters=filters,
        order_by=(Resume.update_time.desc(),),
    )
    items = [
        {
            "id": resume.id,
            "title": resume.title,
            "user_id": resume.user_id,
            "username": username,
            "email": email,
            "language": resume.language,
            "template_id": resume.template_id,
            "create_time": resume.create_time,
            "update_time": resume.update_time,
        }
        for resume, username, email in rows
    ]
    return success(page_data(items, total, page, page_size))
