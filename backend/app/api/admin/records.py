from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.ai_task_registry import (
    INTERNAL_TASK_TYPES,
    admin_ai_tasks_meta,
    billing_mode_label,
    billing_status_label,
    chat_feature_label,
    resolve_task_billing_mode,
    task_display_label,
    task_type_label,
)
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.response import success
from app.core.security import get_current_admin
from app.models.ai_task import AiTask
from app.models.ai_trace import AiAgentTrace
from app.models.export_record import ExportRecord
from app.models.resume import Resume
from app.models.user import User
from app.services.admin_audit_service import record_admin_audit
from app.services.ai.token_usage import normalize_token_usage
from app.services.flow_points_service import point_number
from app.api.admin.common import (
    _ai_model_config_lookups,
    _ai_task_model_filter,
    admin_task_model_info,
    escape_like,
    page_data,
    paginate_query,
    parse_positive_int64,
    window_start,
)


router = APIRouter(prefix="", tags=["admin"], dependencies=[Depends(get_current_admin)])

# 单次导出上限：排障只会看最近的几百条，全量导出既慢又没人看得完。
_AI_TASK_EXPORT_LIMIT = 5000


def _task_duration_ms(task: AiTask) -> int | None:
    """任务耗时：对话回合取 ai-service 上报的 turn_timing.total_ms，

    其余任务退回 create→update 的时间差（update_time 在收尾时写入）。
    """
    timing = (task.input_data or {}).get("turn_timing")
    if isinstance(timing, dict):
        total = timing.get("total_ms")
        if isinstance(total, (int, float)) and total >= 0:
            return int(total)
    if task.create_time and task.update_time:
        delta = (task.update_time - task.create_time).total_seconds() * 1000
        if delta >= 0:
            return int(delta)
    return None


def _byok_task_clause():
    """与 `resolve_task_billing_mode` 同口径的 BYOK SQL 判定（兼容 MySQL 8 与 SQLite，无 NULL 三值陷阱）。"""
    mode_expr = func.lower(func.coalesce(AiTask.input_data["billing_mode"].as_string(), ""))
    byok_flag = func.coalesce(AiTask.input_data["byok"].as_boolean(), False)
    input_model_expr = func.lower(func.coalesce(AiTask.input_data["model"].as_string(), ""))
    model_expr = func.lower(func.coalesce(AiTask.model_name, ""))
    return or_(
        mode_expr == "byok",
        and_(
            mode_expr != "platform",
            or_(
                byok_flag.is_(True),
                input_model_expr.like("byok-%"),
                input_model_expr.like("byok/%"),
                model_expr.like("byok-%"),
                model_expr.like("byok/%"),
            ),
        ),
    )


def _ai_task_conditions(
    db: Session,
    status: str | None,
    task_type: str | None,
    model: str | None,
    window: str | None,
    keyword: str = "",
    user_id: int | None = None,
    *,
    abnormal: bool = False,
    feature: str | None = None,
    billing_status: str | None = None,
    billing_mode: str | None = None,
    include_internal: bool = True,
) -> list[Any]:
    conditions: list[Any] = []
    if abnormal:
        # 异常视图覆盖「执行失败」以及「已交付但未结算 / 结算异常」两类核心运维问题。
        conditions.append(
            or_(
                AiTask.status == "failed",
                and_(
                    AiTask.status == "success",
                    AiTask.billing_status.in_(("unbilled", "failed")),
                ),
            )
        )
    elif status:
        conditions.append(AiTask.status == status)
    if task_type:
        conditions.append(AiTask.task_type == task_type)
    elif not include_internal and INTERNAL_TASK_TYPES:
        conditions.append(AiTask.task_type.notin_(INTERNAL_TASK_TYPES))
    if feature:
        conditions.append(AiTask.feature == feature)
    if billing_status:
        conditions.append(AiTask.billing_status == billing_status)
    if billing_mode == "byok":
        conditions.append(_byok_task_clause())
    elif billing_mode == "platform":
        conditions.append(~_byok_task_clause())
    if user_id is not None:
        conditions.append(AiTask.user_id == user_id)
    model_filter = _ai_task_model_filter(db, model)
    if model_filter is not None:
        conditions.append(model_filter)
    start = window_start(window)
    if start is not None:
        conditions.append(AiTask.create_time >= start)
    kw = (keyword or "").strip()
    if kw:
        pattern = f"%{escape_like(kw)}%"
        kw_conds: list[Any] = [
            User.username.like(pattern, escape="\\"),
            User.email.like(pattern, escape="\\"),
            AiTask.error_message.like(pattern, escape="\\"),
        ]
        parsed_num = parse_positive_int64(kw)
        if parsed_num is not None:
            kw_conds.extend([AiTask.id == parsed_num, AiTask.user_id == parsed_num, AiTask.turn_id == parsed_num])
        conditions.append(or_(*kw_conds))
    return conditions


def _ai_task_select():
    return (
        select(AiTask, User.username, User.email, Resume.title)
        .join(User, User.id == AiTask.user_id)
        .outerjoin(Resume, Resume.id == AiTask.resume_id)
    )


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: object) -> str:
    text = "" if value is None else str(value)
    # 防止 Excel / WPS CSV 公式注入：仅对非纯数字的字符串在危险前导字符前补单引号。
    if text and text.lstrip(" ").startswith(_CSV_FORMULA_PREFIXES):
        stripped = text.strip()
        try:
            float(stripped)
            is_numeric = True
        except ValueError:
            is_numeric = False
        if not is_numeric:
            text = "'" + text
    if any(char in text for char in (",", '"', "\n", "\r")):
        return '"' + text.replace('"', '""') + '"'
    return text


_STATUS_EXPORT_LABELS = {
    "success": "成功",
    "failed": "失败",
    "pending": "处理中",
}


@router.get("/ai-tasks/meta")
def ai_tasks_meta():
    """管理后台「AI 任务」与「点数流水」筛选元数据（单一事实源，新增任务无需改前端）。"""
    return success(admin_ai_tasks_meta())


@router.get("/ai-tasks")
def ai_tasks(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
    abnormal: bool = False,
    task_type: Optional[str] = None,
    feature: Optional[str] = None,
    billing_status: Optional[str] = None,
    billing_mode: Optional[str] = None,
    include_internal: bool = True,
    model: Optional[str] = None,
    window: Optional[str] = Query(None, alias="range"),
    keyword: str = "",
    user_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    conditions = _ai_task_conditions(
        db,
        status,
        task_type,
        model,
        window,
        keyword=keyword,
        user_id=user_id,
        abnormal=abnormal,
        feature=feature,
        billing_status=billing_status,
        billing_mode=billing_mode,
        include_internal=include_internal,
    )
    rows, total = paginate_query(
        db,
        _ai_task_select(),
        select(func.count()).select_from(AiTask).join(User, User.id == AiTask.user_id),
        page,
        page_size,
        filters=conditions,
        order_by=(AiTask.create_time.desc(),),
    )
    configs_by_id, configs_by_model = _ai_model_config_lookups(db)
    items = []
    for task, username, user_email, resume_title in rows:
        raw_input = task.input_data or {}
        mode = resolve_task_billing_mode(raw_input, task.model_name)
        b_status = getattr(task, "billing_status", None) or "unbilled"
        items.append(
            {
                "id": task.id,
                "user_id": task.user_id,
                "username": username,
                "user_email": user_email,
                "resume_id": task.resume_id,
                "resume_title": resume_title,
                "turn_id": task.turn_id,
                "turn_slot": task.turn_slot,
                "task_type": task.task_type,
                "task_label": task_display_label(task.task_type, task.feature),
                "feature": task.feature,
                "feature_label": chat_feature_label(task.feature, full=False) if task.task_type == "ai_chat" else None,
                "status": task.status,
                "billing_status": b_status,
                "billing_status_label": billing_status_label(b_status),
                "billing_mode": mode,
                "billing_mode_label": billing_mode_label(mode),
                **admin_task_model_info(task, configs_by_id, configs_by_model),
                "points_used": point_number(task.points_used),
                "tokens_used": task.tokens_used,
                "duration_ms": _task_duration_ms(task),
                "error_message": task.error_message,
                "input_data": {
                    **raw_input,
                    "billing_mode": mode,
                    "token_usage": normalize_token_usage(raw_input, task.tokens_used or 0),
                },
                "output_data": task.output_data or {},
                "create_time": task.create_time,
                "update_time": task.update_time,
            }
        )
    return success(page_data(items, total, page, page_size))


@router.get("/ai-tasks/export")
def export_ai_tasks(
    status: Optional[str] = None,
    abnormal: bool = False,
    task_type: Optional[str] = None,
    feature: Optional[str] = None,
    billing_status: Optional[str] = None,
    billing_mode: Optional[str] = None,
    include_internal: bool = True,
    model: Optional[str] = None,
    window: Optional[str] = Query(None, alias="range"),
    keyword: str = "",
    user_id: Optional[int] = None,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """导出当前筛选条件下的 AI 任务明细（最多 5000 条）。

    供客诉对账与计费复核使用；列与列表保持一致，不含 output_data。
    """
    conditions = _ai_task_conditions(
        db,
        status,
        task_type,
        model,
        window,
        keyword=keyword,
        user_id=user_id,
        abnormal=abnormal,
        feature=feature,
        billing_status=billing_status,
        billing_mode=billing_mode,
        include_internal=include_internal,
    )
    query = _ai_task_select()
    if conditions:
        query = query.where(*conditions)
    rows = db.execute(query.order_by(AiTask.create_time.desc()).limit(_AI_TASK_EXPORT_LIMIT)).all()
    configs_by_id, configs_by_model = _ai_model_config_lookups(db)
    record_admin_audit(
        db,
        admin,
        "ai_task.export",
        "ai_task",
        target_id="export",
        summary=f"导出 AI 任务明细 {len(rows)} 条",
        after={
            "count": len(rows),
            "status": status,
            "abnormal": abnormal or None,
            "task_type": task_type,
            "feature": feature,
            "billing_status": billing_status,
            "billing_mode": billing_mode,
            "include_internal": include_internal,
            "model": model,
            "range": window,
            "user_id": user_id,
            "keyword": keyword.strip() or None,
        },
        commit=True,
    )

    lines = [
        "时间,用户,任务类型,指令,模型,计费来源,状态,计费状态,扣点,输入 Token,输出 Token,总 Token,耗时(ms),回合 ID,简历 ID,简历标题,错误"
    ]
    for task, username, _user_email, resume_title in rows:
        raw_input = task.input_data or {}
        usage = normalize_token_usage(raw_input, task.tokens_used or 0)
        model_info = admin_task_model_info(task, configs_by_id, configs_by_model)
        mode = resolve_task_billing_mode(raw_input, task.model_name)
        b_status = getattr(task, "billing_status", None) or "unbilled"
        lines.append(",".join(_csv_cell(value) for value in (
            task.create_time.strftime("%Y-%m-%d %H:%M:%S") if task.create_time else "",
            username,
            task_type_label(task.task_type),
            chat_feature_label(task.feature, full=False) if task.task_type == "ai_chat" else "",
            model_info.get("model_name") or "",
            billing_mode_label(mode),
            _STATUS_EXPORT_LABELS.get(task.status, task.status),
            billing_status_label(b_status),
            point_number(task.points_used),
            usage["input_tokens"],
            usage["output_tokens"],
            usage["total_tokens"],
            _task_duration_ms(task) or "",
            task.turn_id or "",
            task.resume_id or "",
            resume_title or "",
            task.error_message or "",
        )))
    # BOM 让 Excel 直接用 UTF-8 打开中文列名
    text = "\ufeff" + "\n".join(lines)
    headers = {"Content-Disposition": 'attachment; filename="ai-tasks.csv"'}
    return PlainTextResponse(text, media_type="text/csv; charset=utf-8", headers=headers)


@router.get("/ai-tasks/{task_id}/trace")
def ai_task_trace(
    task_id: int,
    db: Session = Depends(get_db),
):
    """查询单条 AI 任务对应的 Agent 决策轨迹（ai_agent_traces，按 turn_id + user_id 精确关联）。"""
    task = db.get(AiTask, task_id)
    if not task:
        raise AppException("AI 任务不存在", 404)

    trace: AiAgentTrace | None = None
    if task.turn_id is not None:
        trace = db.scalar(
            select(AiAgentTrace)
            .where(
                AiAgentTrace.turn_id == task.turn_id,
                AiAgentTrace.user_id == task.user_id,
            )
            .order_by(AiAgentTrace.create_time.desc(), AiAgentTrace.id.desc())
            .limit(1)
        )

    trace_data = None
    if trace is not None:
        events = trace.events if isinstance(trace.events, list) else []
        trace_data = {
            "id": trace.id,
            "trace_id": trace.trace_id,
            "turn_id": trace.turn_id,
            "session_id": trace.session_id,
            "user_id": trace.user_id,
            "resume_id": trace.resume_id,
            "outcome": trace.outcome,
            "model": trace.model,
            "prompt_versions": trace.prompt_versions or {},
            "events": events,
            "event_count": trace.event_count or len(events),
            "create_time": trace.create_time,
        }

    return success({"task_id": task.id, "turn_id": task.turn_id, "trace": trace_data})


@router.get("/exports")
def exports(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
    db: Session = Depends(get_db),
):
    rows, total = paginate_query(
        db,
        select(ExportRecord, User.username).join(User, User.id == ExportRecord.user_id),
        select(func.count()).select_from(ExportRecord).join(User, User.id == ExportRecord.user_id),
        page,
        page_size,
        filters=[ExportRecord.status == status] if status else None,
        order_by=(ExportRecord.create_time.desc(),),
    )
    items = [
        {
            "id": record.id,
            "user_id": record.user_id,
            "username": username,
            "resume_id": record.resume_id,
            "file_type": record.file_type,
            "file_name": record.file_name,
            "status": record.status,
            "error_message": record.error_message,
            "create_time": record.create_time,
        }
        for record, username in rows
    ]
    return success(page_data(items, total, page, page_size))
