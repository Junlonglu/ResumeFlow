from __future__ import annotations

from copy import deepcopy
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.ai.common import _pkg_attr
from app.api.ai.service_auth import (
    AI_CHAT_FEATURES,
    _verify_service_ticket,
    guard_turn_scope,
    require_turn_ticket,
)
from app.core.ai_task_registry import resolve_task_billing_mode
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.response import success
from app.core.service_ticket import TurnTicket
from app.models.ai_task import AiTask
from app.models.user import User
from app.schemas.ai import (
    AiServiceTraceRequest,
    AiServiceUsageEntry,
    AiServiceUsageRequest,
    UpdateResumeRequest,
)
from app.schemas.info_fragment import ServiceProposeFragmentsRequest
from app.services import info_fragment_service
from app.services.ai.token_usage import build_token_usage
from app.services.ai_chat.changes import (
    RESUME_META_KEY,
    _actual_change_suggestions,
    apply_meta_and_style_update,
    attach_base_meta,
    effective_pending_snapshot,
    extract_pending_draft_diff,
    extract_resume_meta,
    rebase_pending_snapshot,
    resume_meta_snapshot,
    tool_issue_category,
    validate_propose_change,
)
from app.services.ai_chat_service import latest_pending_message
from app.services.ai_config_service import get_ai_config_by_model_ref
from app.services.ai_task_service import (
    BILLING_BILLED,
    create_ai_task,
    finish_ai_task,
    record_agent_trace,
    turn_tasks,
)
from app.services.flow_points_service import point_number
from app.services.info_fragment_service import (
    import_fragments as import_info_fragments,
    search_for_agent,
    validate_proposals,
)
from app.services.resume_service import get_resume, get_version, list_resumes, list_versions

router = APIRouter()


@router.post("/service/tool/update-resume")
def service_update_resume(
    payload: UpdateResumeRequest,
    request: Request,
    db: Session = Depends(get_db),
    ticket: TurnTicket = Depends(require_turn_ticket),
):
    """Agent 的唯一写入端点：支持跨轮暂存叠加与手改三方 rebase，合并校验后返回待确认快照。"""
    guard_turn_scope(ticket, user_id=payload.user_id, resume_id=payload.resume_id, request=request)
    get_resume_fn = _pkg_attr("get_resume", get_resume)
    import_fragments_fn = _pkg_attr("import_info_fragments", import_info_fragments)

    resume = get_resume_fn(db, payload.user_id, payload.resume_id)
    if payload.session_id is None:
        raise AppException("工具回调缺少 session_id，无法确定本轮对话上下文", 400)

    real_resume_data: dict[str, Any] = deepcopy(resume.resume_data or {})
    cur_rev = getattr(resume, "revision", None)
    if payload.reset_pending:
        base_data: dict[str, Any] = deepcopy(real_resume_data)
    elif payload.base_resume_data is not None:
        if (
            payload.origin_revision is not None
            and cur_rev is not None
            and int(payload.origin_revision) != int(cur_rev)
            and isinstance(payload.origin_resume_data, dict)
        ):
            # 同轮两次调用之间若用户手改保存了简历，先把前一次暂存 rebase 到最新简历上再叠加。
            base_data = rebase_pending_snapshot(
                payload.origin_resume_data,
                payload.base_resume_data,
                real_resume_data,
                current_meta=resume_meta_snapshot(resume),
            )
        else:
            base_data = deepcopy(payload.base_resume_data)
    else:
        prev_pending = latest_pending_message(db, payload.user_id, payload.resume_id, payload.session_id)
        effective_prev, _ = effective_pending_snapshot(prev_pending, resume)
        base_data = deepcopy(effective_prev) if effective_prev is not None else deepcopy(real_resume_data)

    data: dict[str, Any] = deepcopy(base_data)
    import_labels: list[str] = []

    if payload.from_library:
        # import_fragments 末尾会调 normalize_resume_document 剥离 `_meta`，
        # 导入前先留存已有元信息/样式暂存，导入后再回填，避免叠加导入把前序样式提案洗掉。
        clean_for_import, preserved_meta = extract_resume_meta(data)
        data, added, _rows = import_fragments_fn(
            db, payload.user_id, resume, payload.from_library, base_data=clean_for_import
        )
        if preserved_meta:
            data[RESUME_META_KEY] = preserved_meta
        import_labels.extend(f"导入信息库：{label}" for label in added)

    if payload.updates:
        merged, _step_suggestions, issue = validate_propose_change(
            data,
            payload.updates,
            diff_base_data=real_resume_data,
        )
        if issue:
            return success({"ok": False, "category": tool_issue_category(issue), "retryable": False, "reason": issue})
        data = merged or data

    if payload.meta or payload.style:
        data, meta_issue = apply_meta_and_style_update(
            data,
            resume,
            meta=payload.meta,
            style=payload.style,
        )
        if meta_issue:
            return success({"ok": False, "category": "validation", "retryable": False, "reason": meta_issue})

    if data == base_data and not import_labels:
        return success(
            {
                "ok": False,
                "category": "business",
                "retryable": False,
                "reason": "这次改动没有产生实际内容变化，请检查要改的条目或字段。",
            }
        )

    # 叠加后恰好还原成真实简历（例如第 1 轮广州→深圳，第 2 轮改回广州）：不报错，撤销旧暂存。
    if data == real_resume_data:
        return success(
            {
                "ok": True,
                "reverted": True,
                "suggestions": ["已撤销待确认修改"],
            }
        )

    diff_labels = _actual_change_suggestions(real_resume_data, data)
    labels: list[str] = []
    for label in [*import_labels, *diff_labels]:
        if label and label not in labels:
            labels.append(label)

    return success(
        {
            "ok": True,
            "optimized_resume_data": data,
            "suggestions": labels,
            "base_revision": cur_rev,
            "base_resume_data": attach_base_meta(real_resume_data, resume, when_meta_present=data),
        }
    )


def _fragment_card(row) -> dict[str, Any]:
    """给模型的精简卡片：够判断相关性就够了，不塞整份 payload 撑上下文。"""
    return {
        "id": row.id,
        "kind": row.kind,
        "kind_label": info_fragment_service.fragment_kind_label(row.kind),
        "title": row.title,
        "summary": row.summary,
        "tags": row.tags or [],
        "payload": row.payload or {},
        "usage_count": row.usage_count or 0,
        # 默认个人信息：模型要「用我的信息」时优先这条，不必再问用户。
        "is_default": bool(row.is_default),
    }


@router.get("/service/tool/info-fragments/search")
def service_search_info_fragments(
    user_id: int,
    request: Request,
    query: str = "",
    kinds: str = "",
    limit: int = 8,
    db: Session = Depends(get_db),
    ticket: TurnTicket = Depends(require_turn_ticket),
):
    """内部工具回调：检索用户的原子信息库（只读）。"""
    guard_turn_scope(ticket, user_id=user_id, request=request)
    kind_list = [item.strip() for item in str(kinds or "").split(",") if item.strip()]
    rows = search_for_agent(db, user_id, query, kind_list, limit)
    return success({"ok": True, "items": [_fragment_card(row) for row in rows], "total": len(rows)})


@router.post("/service/tool/info-fragments/propose")
def service_propose_info_fragments(
    payload: ServiceProposeFragmentsRequest,
    request: Request,
    db: Session = Depends(get_db),
    ticket: TurnTicket = Depends(require_turn_ticket),
):
    """内部工具回调：校验 Agent 从对话里整理出的信息条目。"""
    guard_turn_scope(ticket, user_id=payload.user_id, resume_id=payload.resume_id, request=request)
    proposals = [item.model_dump() for item in payload.fragments]
    pending, issues = validate_proposals(db, payload.user_id, proposals)
    if not pending:
        reason = "；".join(issues) or "没有可保存的信息"
        return success({"ok": False, "reason": reason, "category": "validation", "retryable": False})
    return success(
        {
            "ok": True,
            "pending_info_fragments": pending,
            "suggestions": [f"{item['kind_label']}：{item['title']}" for item in pending],
            "issues": issues,
        }
    )


def _compact_resume_for_agent(resume_data: dict[str, Any] | None) -> dict[str, Any]:
    """跨简历读取时的精简视图：去掉头像/大布局配置，保留核心经历与技能，控制上下文开销。"""
    data = deepcopy(resume_data or {})
    basics = data.get("basics")
    if isinstance(basics, dict):
        basics.pop("avatar", None)
        basics.pop("field_config", None)
    data.pop("layout", None)
    return data


def _resume_card(resume: Any, current_resume_id: int | None = None) -> dict[str, Any]:
    data = getattr(resume, "resume_data", None) or {}
    basics = data.get("basics") if isinstance(data.get("basics"), dict) else {}
    counts = {
        key: len(data.get(key) or [])
        for key in ("education", "skills", "work", "projects", "awards", "custom_sections")
        if isinstance(data.get(key), list) and len(data.get(key) or []) > 0
    }
    updated = getattr(resume, "update_time", None)
    return {
        "id": resume.id,
        "title": resume.title,
        "target_title": str(basics.get("title") or "").strip(),
        "language": resume.language,
        "template_id": resume.template_id,
        "is_current": current_resume_id is not None and int(resume.id) == int(current_resume_id),
        "section_counts": counts,
        "update_time": updated.isoformat(timespec="seconds") if updated else None,
    }


@router.get("/service/tool/resumes/search")
def service_search_user_resumes(
    user_id: int,
    request: Request,
    query: str = "",
    target_resume_id: int | None = None,
    current_resume_id: int | None = None,
    limit: int = 8,
    db: Session = Depends(get_db),
    ticket: TurnTicket = Depends(require_turn_ticket),
):
    """内部工具回调：跨简历只读检索与读取（严格按 user_id 隔离）。"""
    guard_turn_scope(ticket, user_id=user_id, request=request)
    if target_resume_id is not None:
        try:
            target = _pkg_attr("get_resume", get_resume)(db, user_id, target_resume_id)
        except AppException:
            return success({"ok": False, "category": "business", "reason": "目标简历不存在或无权访问"})
        return success(
            {
                "ok": True,
                "resume": {
                    **_resume_card(target, current_resume_id),
                    "data": _compact_resume_for_agent(target.resume_data),
                },
            }
        )
    capped = max(1, min(int(limit or 8), 20))
    items, total = list_resumes(db, user_id, page=1, page_size=capped, keyword=query.strip() or None)
    return success(
        {
            "ok": True,
            "items": [_resume_card(item, current_resume_id) for item in items],
            "total": total,
        }
    )


@router.get("/service/tool/resumes/versions")
def service_inspect_resume_versions(
    user_id: int,
    resume_id: int,
    request: Request,
    version_id: int | None = None,
    limit: int = 10,
    db: Session = Depends(get_db),
    ticket: TurnTicket = Depends(require_turn_ticket),
):
    """内部工具回调：查看当前简历的历史版本列表或指定版本与当前版本的差异（只读）。"""
    guard_turn_scope(ticket, user_id=user_id, resume_id=resume_id, request=request)
    resume = _pkg_attr("get_resume", get_resume)(db, user_id, resume_id)
    if version_id is not None:
        try:
            version = get_version(db, user_id, resume_id, version_id)
        except AppException:
            return success({"ok": False, "category": "business", "reason": "指定的历史版本不存在"})
        current_data = resume.resume_data or {}
        version_data = version.resume_data or {}
        changes = _actual_change_suggestions(version_data, current_data)
        diff = extract_pending_draft_diff(version_data, current_data)
        created = getattr(version, "create_time", None)
        return success(
            {
                "ok": True,
                "version": {
                    "id": version.id,
                    "revision": version.revision,
                    "source": version.source,
                    "reason": version.reason,
                    "create_time": created.isoformat(timespec="seconds") if created else None,
                    "resume_title": getattr(version, "resume_title", None),
                    "language": getattr(version, "language", None),
                    "changes_since_version": changes,
                    "diff_since_version": diff,
                    "data": _compact_resume_for_agent(version_data),
                },
            }
        )
    capped = max(1, min(int(limit or 10), 20))
    rows, total = list_versions(db, user_id, resume_id, page=1, page_size=capped)
    items = []
    for row in rows:
        created = getattr(row, "create_time", None)
        cfg = getattr(row, "template_config", None) or {}
        items.append(
            {
                "id": row.id,
                "revision": row.revision,
                "source": row.source,
                "reason": row.reason,
                "template_id": cfg.get("template_id") if isinstance(cfg, dict) else None,
                "create_time": created.isoformat(timespec="seconds") if created else None,
            }
        )
    return success({"ok": True, "items": items, "total": total})


def _usage_entry_payload(task: AiTask) -> dict[str, Any]:
    """把已落库的任务行还原成上报响应里的一条（重放路径用）。"""
    data = task.input_data or {}
    billing_mode = data.get("billing_mode") or "platform"
    task_billing_status = getattr(task, "billing_status", BILLING_BILLED)
    return {
        "model_ref": data.get("model"),
        "mapped": bool(data.get("mapped")),
        "model_config_id": data.get("model_config_id"),
        "points_used": point_number(task.points_used),
        "tokens_used": int(task.tokens_used or 0),
        "requests": int(data.get("requests") or 1),
        "billed": billing_mode == "platform" and task_billing_status == BILLING_BILLED,
        "billing_mode": billing_mode,
        "replayed": True,
    }


def _is_settled_usage_task(task: AiTask) -> bool:
    """区分真实计费槽位与失败占位行（失败行会保留 model 排障，但不对应 usage 条目）。"""
    data = task.input_data or {}
    if not data.get("model"):
        return False
    return task.status != "failed" or "requests" in data or "token_usage" in data


def _replay_turn_usage(db: Session, turn_id: int, user_id: int) -> list[dict[str, Any]] | None:
    """这一回合已经结算过就返回既有结果；没结算过返回 None。"""
    tasks = turn_tasks(db, turn_id)
    if not tasks:
        return None
    if {task.user_id for task in tasks} != {user_id}:
        raise AppException("回合不属于该用户", 409)
    return [_usage_entry_payload(task) for task in tasks if _is_settled_usage_task(task)]


def _record_failed_turn_usage(
    db: Session,
    user: User,
    payload: AiServiceUsageRequest,
    *,
    feature: str | None,
    tool_quality: list[dict[str, Any]],
    turn_timing: dict[str, Any] | None,
) -> dict[str, Any]:
    """失败回合不计费，只落一条 failed 任务行（保留尝试的模型引用以便排障）。"""
    get_config_fn = _pkg_attr("get_ai_config_by_model_ref", get_ai_config_by_model_ref)
    create_fn = _pkg_attr("create_ai_task", create_ai_task)
    finish_fn = _pkg_attr("finish_ai_task", finish_ai_task)
    requested_ref = (payload.requested_ref or "").strip() or None
    billing_mode = resolve_task_billing_mode(None, requested_ref)
    config = get_config_fn(db, requested_ref) if (requested_ref and billing_mode == "platform") else None
    turn_input: dict[str, Any] = {"billing_mode": billing_mode}
    if requested_ref:
        turn_input["model"] = requested_ref
        if config is not None:
            turn_input["model_name"] = config.name
            turn_input["model_config_id"] = config.id
        elif billing_mode == "byok":
            bare = requested_ref.split("/", 1)[-1]
            turn_input["model_name"] = f"自带 · {bare}"[:120]
    if payload.tool_calls:
        turn_input["tool_calls"] = payload.tool_calls
    if tool_quality:
        turn_input["tool_quality"] = tool_quality
    if turn_timing:
        turn_input["turn_timing"] = turn_timing
    try:
        task = create_fn(
            db,
            user.id,
            "ai_chat",
            resume_id=payload.resume_id,
            input_data=turn_input,
            model_name=requested_ref[:120] if requested_ref else None,
            feature=feature,
            turn_id=payload.turn_id,
        )
    except IntegrityError:
        db.rollback()
        replayed = _replay_turn_usage(db, payload.turn_id, user.id) if payload.turn_id else None
        if replayed is None:
            raise AppException("回合计费冲突，请重试", 409) from None
        return {"entries": replayed, "replayed": True}
    finish_fn(db, task, "failed", error_message=(payload.error_message or "AI 回合失败")[:4000])
    return {"entries": []}


def _settle_usage_slot(
    db: Session,
    user: User,
    payload: AiServiceUsageRequest,
    *,
    slot: int,
    item: AiServiceUsageEntry,
    feature: str | None,
    tool_quality: list[dict[str, Any]],
    turn_timing: dict[str, Any] | None,
    attach_turn_meta: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """结算单个模型槽位。返回 ``(entry, replay_payload)``；并发冲突时返回后者。"""
    get_config_fn = _pkg_attr("get_ai_config_by_model_ref", get_ai_config_by_model_ref)
    create_fn = _pkg_attr("create_ai_task", create_ai_task)
    finish_fn = _pkg_attr("finish_ai_task", finish_ai_task)

    ref = f"{item.provider.strip()}/{item.model.strip()}"
    # 用户自带模型（BYOK）：仍记一条 AI 记录用于成功率/功能统计，但不消耗平台 Flow Points。
    billing_mode = resolve_task_billing_mode(None, ref)
    config = get_config_fn(db, ref)
    # 路由组：成员模型可能没有单独的配置映射，此时按请求原始引用（组）的配置结算。
    if config is None and payload.requested_ref:
        config = get_config_fn(db, payload.requested_ref.strip())
    token_usage = build_token_usage(
        item.input_tokens,
        item.output_tokens,
        estimated=False,
        cache_read_tokens=item.cache_read_tokens,
        cache_write_tokens=item.cache_write_tokens,
    )
    display_model_name = (
        config.name
        if config
        else (f"自带 · {item.model.strip()}" if billing_mode == "byok" else ref)
    )[:120]
    input_data: dict[str, Any] = {
        "model": ref,
        "model_name": display_model_name,
        "token_usage": token_usage,
        "billing_override": config.chat_billing_override() if config else None,
        "billing_mode": billing_mode,
        # 供重放路径还原与首次结算一致的响应。
        "mapped": config is not None,
        "model_config_id": config.id if config else None,
        "requests": item.requests,
    }
    if payload.tool_calls:
        input_data["tool_calls"] = payload.tool_calls
    if tool_quality and attach_turn_meta:
        input_data["tool_quality"] = tool_quality
    if turn_timing and attach_turn_meta:
        input_data["turn_timing"] = turn_timing
    # model_name 列统一存规范 model_ref（与 generate_resume / import_resume / chat_summary 一致），
    # 展示名放在 input_data.model_name，保证后台按模型筛选能准确命中对话任务。
    try:
        task = create_fn(
            db,
            user.id,
            "ai_chat",
            resume_id=payload.resume_id,
            input_data=input_data,
            model_name=ref[:120],
            feature=feature,
            turn_id=payload.turn_id,
            turn_slot=slot,
        )
    except IntegrityError:
        db.rollback()
        replayed = _replay_turn_usage(db, payload.turn_id, user.id) if payload.turn_id else None
        if replayed is None:
            raise AppException("回合计费冲突，请重试", 409) from None
        return None, {"entries": replayed, "replayed": True}
    try:
        finish_fn(
            db,
            task,
            "success",
            output_data={"source": "ai_service_usage"},
            token_usage=token_usage,
            settle=billing_mode == "platform",
        )
        if billing_mode == "byok":
            task.points_used = 0
            db.add(task)
            db.commit()
    except AppException as exc:
        finish_fn(db, task, "failed", error_message=exc.message)
        return {
            "model_ref": ref,
            "mapped": config is not None,
            "model_config_id": config.id if config else None,
            "points_used": point_number(task.points_used),
            "tokens_used": int(task.tokens_used or 0),
            "requests": item.requests,
            "billed": False,
            "billing_mode": billing_mode,
            "error": exc.message,
        }, None
    refreshed_task = db.get(AiTask, task.id) if isinstance(task, AiTask) else task
    if not isinstance(refreshed_task, AiTask):
        refreshed_task = task
    task_billing_status = getattr(refreshed_task, "billing_status", BILLING_BILLED)
    return {
        "model_ref": ref,
        "mapped": config is not None,
        "model_config_id": config.id if config else None,
        "points_used": point_number(refreshed_task.points_used),
        "tokens_used": int(refreshed_task.tokens_used or 0),
        "requests": item.requests,
        "billed": billing_mode == "platform" and task_billing_status == BILLING_BILLED,
        "billing_mode": billing_mode,
    }, None


@router.post("/service/usage")
def report_ai_service_usage(
    payload: AiServiceUsageRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """按模型粒度结算对话回合 Flow Points；未映射 ref 按默认 ai_chat 规则兜底，失败回合不计费。"""
    guard_turn_scope(
        _verify_service_ticket(request),
        user_id=payload.user_id,
        resume_id=payload.resume_id,
        turn_id=payload.turn_id,
        require_turn_id=True,
        request=request,
    )
    user = db.get(User, payload.user_id)
    if not user:
        raise AppException("用户不存在", 404)

    feature = payload.feature if payload.feature in AI_CHAT_FEATURES else None
    tool_quality = [step.model_dump(exclude_none=True) for step in payload.tool_quality]
    turn_timing = payload.turn_timing.model_dump(exclude_none=True) if payload.turn_timing else None

    # 按槽位幂等：若本回合所有槽位均已落库（或已记失败行），原样返回重放结果；
    # 若多模型回合上次仅落库了前几个槽位，重试时跳过已存在的槽位、补齐剩余槽位。
    existing_by_slot: dict[int, AiTask] = {}
    if payload.turn_id:
        existing_tasks = turn_tasks(db, payload.turn_id)
        if existing_tasks:
            if {task.user_id for task in existing_tasks} != {user.id}:
                raise AppException("回合不属于该用户", 409)
            if payload.status == "failed" or len(existing_tasks) >= len(payload.usage):
                replayed = [_usage_entry_payload(task) for task in existing_tasks if _is_settled_usage_task(task)]
                return success({"entries": replayed, "replayed": True})
            existing_by_slot = {int(task.turn_slot or 0): task for task in existing_tasks}

    if payload.status == "failed":
        return success(
            _record_failed_turn_usage(
                db, user, payload, feature=feature, tool_quality=tool_quality, turn_timing=turn_timing
            )
        )

    entries: list[dict[str, Any]] = []
    for slot, item in enumerate(payload.usage):
        if slot in existing_by_slot:
            entries.append(_usage_entry_payload(existing_by_slot[slot]))
            continue
        entry, replay_payload = _settle_usage_slot(
            db,
            user,
            payload,
            slot=slot,
            item=item,
            feature=feature,
            tool_quality=tool_quality,
            turn_timing=turn_timing,
            attach_turn_meta=not entries,
        )
        if replay_payload is not None:
            return success(replay_payload)
        if entry is not None:
            entries.append(entry)
    return success({"entries": entries})


@router.post("/service/trace")
def report_agent_trace(
    payload: AiServiceTraceRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Persist one agent turn's L1 trajectory (docs/ai/ai-trajectory.md, P0)."""
    guard_turn_scope(
        _verify_service_ticket(request),
        user_id=payload.user_id,
        resume_id=payload.resume_id,
        turn_id=payload.turn_id,
        require_turn_id=True,
        request=request,
    )
    event_count = record_agent_trace(db, payload)
    return success({"trace_id": payload.trace_id, "event_count": event_count})
