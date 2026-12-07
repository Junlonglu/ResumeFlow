from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core import contracts
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.exceptions import AppException
from app.core.resume_schema import schema_compact
from app.models.ai_chat import AiChatMessage, AiChatSession
from app.models.resume import Resume
from app.models.user import User
from app.schemas.ai_chat import (
    CHAT_FEEDBACK_RATINGS,
    CHAT_FEEDBACK_REASONS,
    AiChatMessageOut,
)
from app.services.ai.token_usage import estimate_tokens
from app.services.ai_task_service import append_trace_feedback
from app.services.ai_chat.changes import (
    _claim_pending_message,
    attach_base_meta,
    effective_pending_snapshot,
    extract_pending_draft_diff,
    merge_pending_info_fragments,
    merge_section_update,
    rebase_pending_snapshot,
    resolve_chat_change,
    tool_issue_category,
    validate_propose_change,
)
from app.services.ai_chat.diagnostics import build_resume_presentation_context
from app.services.ai_chat.common import (
    ACTION_APPLIED,
    ACTION_APPLYING,
    ACTION_NONE,
    ACTION_PENDING,
    ACTION_REJECTED,
    ACTION_STALE,
    ACTION_SUPERSEDED,
    _attachment_data,
    _message_out,
    _signed_attachments,
)
from app.services.ai_chat.compaction import (
    BASE_OVERHEAD_FLOOR_TOKENS,
    CompactionBudget,
    compact_chat_context_sync,
    compute_compaction_budget,
    plan_sync_compaction,
    resolve_context_message_limit,
    select_context_history,
)
from app.services.ai_chat.sessions import (
    _AUTO_SESSION_TITLE_LENGTH,
    _CHAT_SEARCH_KEYWORD_LENGTH,
    _auto_session_title,
    _maybe_apply_auto_title,
    _search_like_pattern,
    chat_session_data,
    clear_chat_messages,
    create_chat_session,
    delete_chat_session,
    get_chat_session,
    get_or_create_chat_session,
    list_chat_messages,
    list_chat_sessions,
    rename_chat_session,
    search_chat_sessions,
    set_chat_session_pinned,
)
from app.services.ai_config_service import (
    capability_context_window,
    capability_supports_images,
    get_catalog_capabilities,
    resolve_chat_ai_config,
)
from app.services.ai_service_client import ai_service_chat_events
from app.services.flow_points_service import precheck_flow_points
from app.services.resume_normalization import localize_ai_text, strip_thinking_text
from app.services.storage.storage_service import (
    owned_object_names,
    owned_upload_total_bytes,
)
from app.services.user_ai_service import audit_chat_use, build_skills_payload, resolve_model_override

logger = logging.getLogger(__name__)


def _sanitize_attachments(db: Session, user_id: int, attachments: list[Any] | None) -> list[dict[str, Any]]:
    """只保留确属当前用户上传的附件对象。

    ``object_name`` 完全由前端提供，直接拿去读存储等于把对象桶当成公开读接口：
    换个 object_name 就能把别人的对话图片喂给模型。这里按 uploaded_files 的
    ``(user_id, object_name)`` 归属过滤，越权项静默丢弃（不报错，避免探测）。
    没有 object_name 的附件不读存储，保持原样即可。
    """
    items = [_attachment_data(item) for item in attachments or []]
    names = [item["object_name"] for item in items if isinstance(item.get("object_name"), str) and item["object_name"]]
    owned = owned_object_names(db, user_id, names) if names else set()
    kept: list[dict[str, Any]] = []
    for item in items:
        object_name = item.get("object_name")
        if isinstance(object_name, str) and object_name and object_name not in owned:
            logger.warning("丢弃不属于当前用户的对话附件：user=%s object=%s", user_id, object_name)
            continue
        kept.append(item)
    return kept


def _attachment_budget_issue(db: Session, user_id: int, attachments: list[dict[str, Any]]) -> str | None:
    """一次消息的附图总量是否超预算。

    单张 5MB × 9 张 = 45MB，base64 后约 60MB——远超 Node 的 body 上限。若不在
    落库前拦下，Node 会先 413，而用户消息已经写进库里，于是留下一轮「有提问、
    无回复」的死回合（RF-044）。预算值与 Node body 上限同源，见 core.contracts。
    """
    names = [
        item["object_name"]
        for item in attachments
        if isinstance(item.get("object_name"), str) and item["object_name"]
    ]
    if not names:
        return None
    total = owned_upload_total_bytes(db, user_id, names)
    if total <= contracts.CHAT_ATTACHMENT_TOTAL_MAX_BYTES:
        return None
    return (
        f"一次消息的图片合计不能超过 {contracts.CHAT_ATTACHMENT_TOTAL_MAX_MB}MB"
        f"（当前约 {total // (1024 * 1024)}MB），请分批发送"
    )


def latest_pending_message(
    db: Session,
    user_id: int,
    resume_id: int,
    session_id: int | None = None,
) -> AiChatMessage | None:
    """查询当前会话最新一条待确认助手消息（含简历或信息库提案）。"""
    if db is None or not hasattr(db, "scalar"):
        return None
    filters = [
        AiChatMessage.user_id == user_id,
        AiChatMessage.resume_id == resume_id,
        AiChatMessage.role == "assistant",
        AiChatMessage.action_status == ACTION_PENDING,
    ]
    if session_id is not None:
        filters.append(AiChatMessage.session_id == session_id)
    return db.scalar(select(AiChatMessage).where(*filters).order_by(AiChatMessage.id.desc()))


def _save_assistant_message(
    db: Session,
    session: AiChatSession,
    user: User,
    resume: Resume,
    reply: str,
    suggestions: list[str],
    optimized_resume_data: dict[str, Any] | None,
    tool_trace: list[dict[str, Any]] | None = None,
    pending_questions: list[dict[str, Any]] | None = None,
    timing: dict[str, Any] | None = None,
    pending_info_fragments: list[dict[str, Any]] | None = None,
    *,
    reset_pending: bool = False,
    reverted: bool = False,
    base_revision: int | None = None,
    base_resume_data: dict[str, Any] | None = None,
    turn_id: int | None = None,
    trace_id: str | None = None,
) -> AiChatMessageOut:
    reply = strip_thinking_text(localize_ai_text(reply or "")).strip()
    fresh_resume = db.get(Resume, resume.id) if hasattr(db, "get") else None
    current_resume = fresh_resume or resume

    prev_pending = latest_pending_message(db, user.id, resume.id, session.id)
    final_resume_data = optimized_resume_data
    final_suggestions = list(suggestions or [])
    final_fragments = list(pending_info_fragments or [])
    final_base_revision: int | None = base_revision
    final_base_resume_data: dict[str, Any] | None = (
        deepcopy(base_resume_data) if isinstance(base_resume_data, dict) else None
    )

    if reverted:
        # 仅撤销简历暂存：若前轮还带着未保存的信息库提案，继承到本轮新卡片避免连带丢失。
        if prev_pending is not None:
            prev_fragments = getattr(prev_pending, "pending_info_fragments", None)
            if prev_fragments:
                final_fragments = merge_pending_info_fragments(prev_fragments, final_fragments)
        final_resume_data = None
        if final_fragments:
            db.execute(
                update(AiChatMessage)
                .where(
                    AiChatMessage.session_id == session.id,
                    AiChatMessage.user_id == user.id,
                    AiChatMessage.resume_id == resume.id,
                    AiChatMessage.action_status == ACTION_PENDING,
                )
                .values(action_status=ACTION_SUPERSEDED, update_time=datetime.now())
                .execution_options(synchronize_session=False)
            )
            final_suggestions = [str(item.get("title") or "信息") for item in final_fragments]
        else:
            # 既无简历修改也无信息库提案：把上一条未确认提案标 rejected，不生成空待确认卡。
            db.execute(
                update(AiChatMessage)
                .where(
                    AiChatMessage.session_id == session.id,
                    AiChatMessage.user_id == user.id,
                    AiChatMessage.resume_id == resume.id,
                    AiChatMessage.action_status == ACTION_PENDING,
                )
                .values(
                    action_status=ACTION_REJECTED,
                    base_resume_data=None,
                    pending_info_fragments=None,
                    update_time=datetime.now(),
                )
                .execution_options(synchronize_session=False)
            )
            final_suggestions = []
    else:
        has_new_proposal = bool(final_resume_data or final_fragments)
        if has_new_proposal and not reset_pending and prev_pending is not None:
            # 继承上一条 pending 未保存的信息库提案，避免新改简历把旧信息库提案误伤。
            prev_fragments = getattr(prev_pending, "pending_info_fragments", None)
            if prev_fragments:
                final_fragments = merge_pending_info_fragments(prev_fragments, final_fragments)
            # 若本轮只存了信息库、未改简历，顺手继承上一条仍有效的简历暂存。
            if final_resume_data is None and prev_pending.optimized_resume_data:
                effective_prev, effective_suggestions = effective_pending_snapshot(prev_pending, current_resume)
                if effective_prev is not None:
                    final_resume_data = effective_prev
                    final_suggestions = effective_suggestions
                    final_base_revision = getattr(current_resume, "revision", None)
                    final_base_resume_data = attach_base_meta(
                        current_resume.resume_data, current_resume, when_meta_present=effective_prev
                    )

        if final_resume_data is not None:
            if final_base_resume_data is None:
                # 兜底（无工具透传基线的直调场景）：保证版本号与底稿来自同一份 current_resume，绝不跨版本混配。
                final_base_revision = getattr(current_resume, "revision", None)
                final_base_resume_data = attach_base_meta(
                    current_resume.resume_data, current_resume, when_meta_present=final_resume_data
                )
            elif final_base_revision is None:
                final_base_revision = getattr(current_resume, "revision", None)

        if has_new_proposal or (reset_pending and prev_pending is not None):
            # 同一会话只允许存在一条待确认提案：新方案落地后旧提案标 superseded（保留 base_resume_data 供重新生成恢复）。
            db.execute(
                update(AiChatMessage)
                .where(
                    AiChatMessage.session_id == session.id,
                    AiChatMessage.user_id == user.id,
                    AiChatMessage.resume_id == resume.id,
                    AiChatMessage.action_status == ACTION_PENDING,
                )
                .values(action_status=ACTION_SUPERSEDED, update_time=datetime.now())
                .execution_options(synchronize_session=False)
            )

    has_proposal = bool(final_resume_data or final_fragments)
    assistant_message = AiChatMessage(
        session_id=session.id,
        user_id=user.id,
        resume_id=resume.id,
        role="assistant",
        content=reply,
        suggestions=final_suggestions,
        optimized_resume_data=final_resume_data,
        base_revision=final_base_revision if final_resume_data is not None else None,
        base_resume_data=final_base_resume_data if final_resume_data is not None else None,
        pending_info_fragments=final_fragments or None,
        tool_trace=tool_trace or None,
        timing=timing or None,
        pending_questions=pending_questions or None,
        turn_id=turn_id,
        trace_id=(trace_id.strip()[:64] if isinstance(trace_id, str) and trace_id.strip() else None),
        action_status=ACTION_PENDING if has_proposal else ACTION_NONE,
    )
    session.update_time = datetime.now()
    db.add(assistant_message)
    db.add(session)
    db.commit()
    db.refresh(assistant_message)
    return _message_out(assistant_message)


def build_ai_service_context(
    db: Session,
    user: User,
    resume: Resume,
    *,
    limit: int | None = None,
    summary: str | None = None,
    summary_message_id: int | None = None,
    before_id: int | None = None,
    session_id: int | None = None,
    context_window: int | None = None,
    base_tokens: int | None = None,
    budget: CompactionBudget | None = None,
    client_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the context block injected into the AI service prompt.

    Mirrors the shape FastAPI reads from MySQL: resume snapshot, all uncompacted
    history (guarded by ``hard_limit_tokens``, never dropping head messages before
    compaction), and the outstanding pending-change summary + localized draft diff.
    """
    context_limit = limit or max(1, min(int(settings.ai_service_context_messages or 12), 40))
    resume_data = resume.resume_data or {}
    effective_budget = budget or compute_compaction_budget(
        context_limit,
        context_window=context_window,
        base_tokens=(
            base_tokens
            if base_tokens is not None
            else BASE_OVERHEAD_FLOOR_TOKENS + estimate_tokens(resume_data) + estimate_tokens(summary or "")
        ),
    )
    list_kwargs: dict[str, Any] = {
        "limit": max(effective_budget.trigger_messages + 40, 80),
        "after_id": summary_message_id,
        "session_id": session_id,
        "sign_attachments": False,
        "include_billing": False,
    }
    if before_id is not None:
        list_kwargs["before_id"] = before_id
    history = list_chat_messages(
        db,
        user.id,
        resume.id,
        **list_kwargs,
    )
    pending_filters = [
        AiChatMessage.user_id == user.id,
        AiChatMessage.resume_id == resume.id,
        AiChatMessage.role == "assistant",
        AiChatMessage.action_status == ACTION_PENDING,
        AiChatMessage.optimized_resume_data.is_not(None),
    ]
    if session_id is not None:
        pending_filters.append(AiChatMessage.session_id == session_id)
    pending_change = db.scalar(
        select(AiChatMessage)
        .where(*pending_filters)
        .order_by(AiChatMessage.id.desc())
    )

    pending_payload: dict[str, Any] = {"exists": False, "message_id": None, "summary": []}
    if pending_change is not None:
        effective_pending, effective_summary = effective_pending_snapshot(pending_change, resume)
        if effective_pending is not None:
            draft_diff = extract_pending_draft_diff(resume_data, effective_pending)
            pending_payload = {
                "exists": True,
                "message_id": pending_change.id,
                "summary": effective_summary or list(pending_change.suggestions or []),
                "draft_diff": draft_diff,
            }

    return {
        "resume": {
            "id": resume.id,
            "title": resume.title,
            # 简历全文随上下文下发：Agent 要改内容时不必再单独读一次，
            # 字段名也能照着现有 JSON 写，省掉一轮工具往返。
            "data": resume_data,
        },
        "context_summary": summary or "",
        "history": select_context_history(history, effective_budget),
        # 字段清单（一行一个模块）由 core/resume_schema.py 单一维护，比整份契约省一个数量级。
        "resume_fields": schema_compact(),
        "presentation": build_resume_presentation_context(resume, client_meta),
        "pending_change": pending_payload,
    }


async def _resolve_turn_context_window(
    model_config,
    model_override: dict[str, Any] | None = None,
) -> int | None:
    """解析本轮模型的上下文窗口（BYOK 优先读用户配置，平台模型读目录缓存）。"""
    if model_override:
        raw = model_override.get("context_window")
        try:
            value = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None
    model_ref = getattr(model_config, "model_ref", None) if model_config else None
    if not model_ref:
        return None
    try:
        capabilities = await get_catalog_capabilities()
    except Exception:
        return None
    return capability_context_window(capabilities, model_ref)


def _resolve_turn_model_config(db: Session, user: User, model_config_id: int | None):
    if model_config_id is not None:
        # 显式指定模型 ID 时绝不吞异常：否则非法/不可选 ID 会回落 None 跳过计费与多模态守卫。
        return resolve_chat_ai_config(db, user, model_config_id)
    try:
        return resolve_chat_ai_config(db, user, None)
    except AppException:
        return None


def _resolve_user_ai(
    db: Session, user_id: int, credential_id: int | None = None
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """BYOK 与自定义技能是可选增强：读不到就静默回退平台默认。

    迁移未执行、配置表异常、密钥轮换后解不开等都不该让整轮对话失败；
    这里统一兜底并留一条 warning 供运维排查。``credential_id`` 由前端的
    模型选择器下发，用于在不改默认项的前提下临时切换自带模型。
    """
    try:
        override = resolve_model_override(db, user_id, credential_id)
        skills = build_skills_payload(db, user_id)
        if override:
            # 审计走独立 session，不碰本轮流式请求的事务；失败只告警。
            audit_chat_use(user_id, override)
        return override, skills
    except Exception:
        logger.warning("读取用户自定义模型/技能失败，本轮回退平台默认", exc_info=True)
        return None, []


def _turn_image_attachments(attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    # 与代理层 _attachment_image_blocks 保持同一筛选条件，避免非图片附件误触多模态拦截。
    return [
        item
        for item in (attachments or [])
        if isinstance(item, dict)
        and item.get("url")
        and (item.get("content_type") or "").startswith("image/")
    ]


def _reject_turn_images(model_config, supports_images: bool, image_attachments: list[dict[str, Any]]) -> str | None:
    # 纯文本模型会静默丢弃图片块，前置拒绝以免用户误以为模型已识图。
    if image_attachments and model_config and not supports_images:
        return "当前模型未开启多模态能力，暂不支持在对话中上传图片"
    return None


def _precheck_turn_points(db: Session, user: User, model_config, *, byok_active: bool = False) -> None:
    # 提前校验按次起步积分，精确 token 扣费在回合结束后的 /service/usage 回调结算；BYOK 不扣平台积分。
    if byok_active:
        return
    precheck_flow_points(
        db,
        user,
        "ai_chat",
        input_tokens=0,
        pricing_override=model_config.chat_billing_override() if model_config else None,
    )


async def _stream_ai_service_reply(
    db: Session,
    user: User,
    resume: Resume,
    session: AiChatSession,
    user_message: AiChatMessage,
    model_config,
    model_override: dict[str, Any] | None = None,
    skills: list[dict[str, str]] | None = None,
    trigger: str = "free_text",
    restored_message_id: int | None = None,
    client_meta: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """代理单轮对话流并在 result 事件时落库助手消息（发送与重新生成共用）。"""
    context_limit = resolve_context_message_limit(model_config)
    model_ref_str = model_config.model_ref if model_config else None
    turn_id = getattr(user_message, "id", None)
    context_window = await _resolve_turn_context_window(model_config, model_override)
    static_base_tokens = (
        BASE_OVERHEAD_FLOOR_TOKENS
        + estimate_tokens(getattr(resume, "resume_data", None) or {})
        + estimate_tokens(skills or [])
    )
    budget = compute_compaction_budget(
        context_limit,
        context_window=context_window,
        base_tokens=static_base_tokens + estimate_tokens(getattr(session, "context_summary", None) or ""),
    )
    # 超过阈值时在调对话模型前同步整理记忆；任何失败或超时都静默降级按硬顶继续回答。
    compacted = False
    try:
        initial_plan = plan_sync_compaction(db, session, budget, before_id=turn_id)
        if initial_plan[1]:
            yield {"type": "phase", "phase": "compacting", "text": "正在整理对话记忆"}
            compacted = await compact_chat_context_sync(
                db,
                session,
                budget,
                model_ref=model_ref_str,
                model_override=model_override,
                before_id=turn_id,
                initial_plan=initial_plan,
            )
    except Exception:
        logger.warning("同步对话压缩异常，降级使用现有历史", exc_info=True)

    if compacted:
        # 压缩产出新摘要后重算本轮硬顶，防止小窗口模型未扣除新摘要 token 开销。
        budget = compute_compaction_budget(
            context_limit,
            context_window=context_window,
            base_tokens=static_base_tokens + estimate_tokens(getattr(session, "context_summary", None) or ""),
        )

    context = build_ai_service_context(
        db,
        user,
        resume,
        limit=context_limit,
        summary=session.context_summary,
        summary_message_id=session.summary_message_id,
        before_id=turn_id,
        session_id=session.id,
        budget=budget,
        client_meta=client_meta,
    )
    text_parts: list[str] = []
    # 转发前按归属再收一次，防止历史消息残留未校验的 object_name。
    attachment_names = [
        item["object_name"]
        for item in (_attachment_data(raw) for raw in (user_message.attachments or []))
        if isinstance(item.get("object_name"), str) and item["object_name"]
    ]
    allowed_attachment_names = owned_object_names(db, user.id, attachment_names)
    session_id_val = getattr(session, "id", None)
    user_content = user_message.content or ""
    user_attachments = list(user_message.attachments or [])
    # 进入长流前释放数据库连接，防止并发流耗尽连接池导致 ai-service 回调时自死锁。
    if db is not None:
        db.rollback()
    events = ai_service_chat_events(
        user_content,
        context=context,
        user_id=user.id,
        resume_id=resume.id,
        attachments=user_attachments,
        allowed_attachment_names=allowed_attachment_names,
        model_ref=model_ref_str,
        model_override=model_override,
        skills=skills,
        turn_id=turn_id,
        session_id=session_id_val,
        trigger=trigger,
    )
    try:
        async for event in events:
            event_type = event.get("type")
            if event_type == "delta":
                text_parts.append(event.get("text", ""))
                yield event
            elif event_type == "result":
                reply = "".join(text_parts)
                data = event.get("data") or {}
                pending = data.get("pending_change")
                trace = data.get("tool_trace")
                tool_trace = [item for item in trace if isinstance(item, dict)] if isinstance(trace, list) else None
                questions = data.get("pending_questions")
                pending_questions = [item for item in questions if isinstance(item, dict)] if isinstance(questions, list) else None
                raw_timing = data.get("timing")
                timing = (
                    {key: value for key, value in raw_timing.items() if isinstance(value, (int, float)) or value is None}
                    if isinstance(raw_timing, dict)
                    else None
                )
                pending_fragments = data.get("pending_info_fragments")
                pending_info_fragments = (
                    [item for item in pending_fragments if isinstance(item, dict)]
                    if isinstance(pending_fragments, list)
                    else None
                )
                extra_save_kwargs: dict[str, Any] = {}
                raw_trace_id = data.get("trace_id")
                if isinstance(raw_trace_id, str) and raw_trace_id.strip():
                    extra_save_kwargs["trace_id"] = raw_trace_id.strip()[:64]
                if isinstance(turn_id, int):
                    extra_save_kwargs["turn_id"] = turn_id
                if isinstance(pending, dict):
                    if pending.get("reset_pending"):
                        extra_save_kwargs["reset_pending"] = True
                    if pending.get("reverted"):
                        extra_save_kwargs["reverted"] = True
                    if isinstance(pending.get("base_revision"), int):
                        extra_save_kwargs["base_revision"] = pending.get("base_revision")
                    if isinstance(pending.get("base_resume_data"), dict):
                        extra_save_kwargs["base_resume_data"] = pending.get("base_resume_data")
                if isinstance(pending, dict) and pending.get("optimized_resume_data"):
                    assistant = _save_assistant_message(
                        db,
                        session,
                        user,
                        resume,
                        reply,
                        list(pending.get("suggestions") or []),
                        pending.get("optimized_resume_data"),
                        tool_trace,
                        pending_questions=pending_questions,
                        timing=timing,
                        pending_info_fragments=pending_info_fragments,
                        **extra_save_kwargs,
                    )
                else:
                    assistant = _save_assistant_message(
                        db,
                        session,
                        user,
                        resume,
                        reply,
                        [str(item.get("title") or "信息") for item in (pending_info_fragments or [])],
                        None,
                        tool_trace,
                        pending_questions=pending_questions,
                        timing=timing,
                        pending_info_fragments=pending_info_fragments,
                        **extra_save_kwargs,
                    )
                result_data: dict[str, Any] = {
                    "assistant_message": assistant.model_dump(mode="json"),
                    "user_message_id": getattr(user_message, "id", None),
                }
                if restored_message_id is not None and hasattr(db, "get"):
                    restored_row = db.get(AiChatMessage, restored_message_id)
                    if restored_row is not None:
                        result_data["resolved_message"] = _message_out(restored_row).model_dump(mode="json")
                yield {
                    "type": "result",
                    "data": result_data,
                }
            else:
                yield event
    except AppException as exc:
        yield {"type": "error", "message": exc.message, "code": exc.code}
    except Exception as exc:
        logger.exception("AI 对话流式处理异常 user_id=%s resume_id=%s", user.id, resume.id)
        if settings.debug_enabled:
            detail = str(exc).strip()
            message = f"AI 对话处理失败：{detail}" if detail else "AI 对话处理失败，请稍后重试"
        else:
            message = "AI 对话处理失败，请稍后重试"
        yield {"type": "error", "message": message}
    finally:
        aclose = getattr(events, "aclose", None)
        if callable(aclose):
            await aclose()


async def _run_stream_with_db(
    user: User | int,
    resume: Resume | int,
    db_factory: Callable[[], Session],
    runner: Callable[[Session, User, Resume], AsyncIterator[dict[str, Any]]],
) -> AsyncIterator[dict[str, Any]]:
    """生产入口传原始 id，在生成器自持的会话里现查实体，避免请求级 Session 提前关闭；同时兼容单测直传对象。"""
    db = db_factory()
    try:
        resolved_user = db.get(User, user) if isinstance(user, int) else user
        resolved_resume = db.get(Resume, resume) if isinstance(resume, int) else resume
        if resolved_user is None or resolved_resume is None:
            yield {"type": "error", "message": "用户或简历不存在"}
            return
        async for event in runner(db, resolved_user, resolved_resume):
            yield event
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def _prepare_turn_model(
    db: Session,
    user: User,
    model_config_id: int | None,
    user_model_id: int | None,
    attachments: list[dict[str, Any]] | None,
) -> tuple[Any, dict[str, Any] | None, list[dict[str, Any]], str | None]:
    """解析本轮模型配置、BYOK/技能覆盖、图片能力守卫与积分预检。"""
    model_config = _resolve_turn_model_config(db, user, model_config_id)
    model_override, skills = _resolve_user_ai(db, user.id, user_model_id)
    # 使用 BYOK 时多模态能力以自带模型配置为准，不能被平台默认模型的能力覆盖放行。
    supports_images = (
        bool(model_override.get("supports_image"))
        if model_override
        else capability_supports_images(
            await get_catalog_capabilities(), model_config.model_ref if model_config else None
        )
    )
    image_issue = _reject_turn_images(model_config, supports_images, _turn_image_attachments(attachments))
    if image_issue:
        return model_config, model_override, skills, image_issue
    _precheck_turn_points(db, user, model_config, byok_active=bool(model_override))
    return model_config, model_override, skills, None


async def stream_ai_service_chat(
    user: User | int,
    resume: Resume | int,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
    model_config_id: int | None = None,
    session_id: int | None = None,
    user_model_id: int | None = None,
    *,
    client_meta: dict[str, Any] | None = None,
    db_factory: Callable[[], Session] = SessionLocal,
) -> AsyncIterator[dict[str, Any]]:
    """Stream a chat turn backed by the Node AI service."""
    async for event in _run_stream_with_db(
        user,
        resume,
        db_factory,
        lambda db, u, r: _stream_chat_turn(
            db, u, r, content, attachments, model_config_id, session_id, user_model_id, client_meta=client_meta
        ),
    ):
        yield event


async def _stream_chat_turn(
    db: Session,
    user: User,
    resume: Resume,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
    model_config_id: int | None = None,
    session_id: int | None = None,
    user_model_id: int | None = None,
    *,
    client_meta: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    message = (content or "").strip()
    if not message:
        yield {"type": "error", "message": "请输入要咨询的问题"}
        return

    # 附件归属与总量预算必须在落库前校验，避免 413 留下孤儿用户消息。
    attachments = _sanitize_attachments(db, user.id, attachments)
    budget_issue = _attachment_budget_issue(db, user.id, attachments)
    if budget_issue:
        yield {"type": "error", "message": budget_issue}
        return

    model_config, model_override, skills, image_issue = await _prepare_turn_model(
        db, user, model_config_id, user_model_id, attachments
    )
    if image_issue:
        yield {"type": "error", "message": image_issue}
        return

    session = get_or_create_chat_session(db, user.id, resume.id, session_id)
    # 首条消息给未命名会话起标题（必须在插入本条之前判定「有没有历史回合」）。
    if _maybe_apply_auto_title(db, session, message):
        db.add(session)
        db.commit()
    user_message = AiChatMessage(
        session_id=session.id,
        user_id=user.id,
        resume_id=resume.id,
        role="user",
        content=message,
        attachments=attachments or [],
        suggestions=[],
        optimized_resume_data=None,
    )
    db.add(user_message)
    db.commit()
    db.refresh(user_message)

    async for event in _stream_ai_service_reply(
        db, user, resume, session, user_message, model_config, model_override, skills, client_meta=client_meta
    ):
        yield event


async def stream_ai_service_regenerate(
    user: User | int,
    resume: Resume | int,
    message_id: int,
    override_content: str | None = None,
    override_attachments: list[dict[str, Any]] | None = None,
    model_config_id: int | None = None,
    session_id: int | None = None,
    user_model_id: int | None = None,
    *,
    client_meta: dict[str, Any] | None = None,
    db_factory: Callable[[], Session] = SessionLocal,
) -> AsyncIterator[dict[str, Any]]:
    """Regenerate the reply to a user message via the Node AI service (ticket 09)."""
    async for event in _run_stream_with_db(
        user,
        resume,
        db_factory,
        lambda db, u, r: _regenerate_turn(
            db,
            u,
            r,
            message_id,
            override_content,
            override_attachments,
            model_config_id,
            session_id,
            user_model_id,
            client_meta=client_meta,
        ),
    ):
        yield event


async def _regenerate_turn(
    db: Session,
    user: User,
    resume: Resume,
    message_id: int,
    override_content: str | None = None,
    override_attachments: list[dict[str, Any]] | None = None,
    model_config_id: int | None = None,
    session_id: int | None = None,
    user_model_id: int | None = None,
    *,
    client_meta: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    user_message = db.get(AiChatMessage, message_id)
    if (
        not user_message
        or user_message.user_id != user.id
        or user_message.resume_id != resume.id
        or user_message.role != "user"
    ):
        yield {"type": "error", "message": "只能重新生成自己的用户消息"}
        return
    if session_id is not None and user_message.session_id != session_id:
        yield {"type": "error", "message": "这条消息不属于当前会话"}
        return

    applying_overrides = override_content is not None or override_attachments is not None
    next_content = ""
    next_attachments: list[dict[str, Any]] = []
    if applying_overrides:
        next_content = (override_content if override_content is not None else user_message.content or "").strip()
        next_attachments = _sanitize_attachments(
            db,
            user.id,
            override_attachments if override_attachments is not None else (user_message.attachments or []),
        )
        if not next_content and not next_attachments:
            yield {"type": "error", "message": "重新生成内容不能为空"}
            return
        budget_issue = _attachment_budget_issue(db, user.id, next_attachments)
        if budget_issue:
            yield {"type": "error", "message": budget_issue}
            return

    # 守卫与点数预检必须先于删除：失败不能连带把后面的消息历史丢掉。
    effective_attachments = next_attachments if applying_overrides else (user_message.attachments or [])
    model_config, model_override, skills, image_issue = await _prepare_turn_model(
        db, user, model_config_id, user_model_id, effective_attachments
    )
    if image_issue:
        yield {"type": "error", "message": image_issue}
        return

    if applying_overrides:
        user_message.content = next_content or "请结合我上传的图片分析简历。"
        user_message.attachments = [_attachment_data(item) for item in next_attachments]
        flag_modified(user_message, "attachments")
        db.add(user_message)

    next_message = db.scalar(
        select(AiChatMessage)
        .where(
            AiChatMessage.session_id == user_message.session_id,
            AiChatMessage.user_id == user.id,
            AiChatMessage.resume_id == resume.id,
            AiChatMessage.id > user_message.id,
        )
        .order_by(AiChatMessage.id.asc())
        .limit(1)
    )
    # 仅当紧邻 user_message 的下一条确实是本回合助手回复时才标记 regenerated，
    # 避免本条原本无回复时跨过后续用户消息误标其他回合。
    next_turn_id = getattr(next_message, "turn_id", None) if next_message is not None else None
    replaced_assistant = (
        next_message
        if (
            next_message is not None
            and next_message.role == "assistant"
            and (next_turn_id is None or int(next_turn_id) == int(user_message.id))
        )
        else None
    )
    replaced_trace_id = getattr(replaced_assistant, "trace_id", None) if replaced_assistant is not None else None
    replaced_turn_id = (
        getattr(replaced_assistant, "turn_id", None) or getattr(user_message, "id", None)
        if replaced_assistant is not None
        else None
    )

    deleted_had_pending = bool(
        db.scalar(
            select(AiChatMessage.id)
            .where(
                AiChatMessage.session_id == user_message.session_id,
                AiChatMessage.user_id == user.id,
                AiChatMessage.resume_id == resume.id,
                AiChatMessage.id > user_message.id,
                AiChatMessage.action_status == ACTION_PENDING,
            )
            .limit(1)
        )
    )
    db.execute(
        delete(AiChatMessage).where(
            AiChatMessage.session_id == user_message.session_id,
            AiChatMessage.user_id == user.id,
            AiChatMessage.resume_id == resume.id,
            AiChatMessage.id > user_message.id,
        )
    )
    restored_message_id: int | None = None
    if deleted_had_pending:
        # 删掉的后续消息里曾有 pending：若此前紧邻的提案是被它取代的 superseded，恢复为 pending，
        # 让重新生成时仍能接着上一轮暂存叠加而不丢失前轮修改。
        prev_proposal = db.scalar(
            select(AiChatMessage)
            .where(
                AiChatMessage.session_id == user_message.session_id,
                AiChatMessage.user_id == user.id,
                AiChatMessage.resume_id == resume.id,
                AiChatMessage.role == "assistant",
                AiChatMessage.id < user_message.id,
                AiChatMessage.action_status.in_((ACTION_SUPERSEDED, ACTION_APPLIED, ACTION_REJECTED)),
            )
            .order_by(AiChatMessage.id.desc())
            .limit(1)
        )
        if prev_proposal is not None and prev_proposal.action_status == ACTION_SUPERSEDED:
            prev_proposal.action_status = ACTION_PENDING
            prev_proposal.update_time = datetime.now()
            db.add(prev_proposal)
            restored_message_id = int(prev_proposal.id)
    session = get_or_create_chat_session(db, user.id, resume.id, user_message.session_id)
    if session.summary_message_id is not None and int(session.summary_message_id) >= int(user_message.id):
        session.context_summary = None
        session.summary_message_id = None
    session.update_time = datetime.now()
    db.add(session)
    db.commit()
    db.refresh(user_message)
    user_message_id = user_message.id
    if replaced_assistant is not None:
        append_trace_feedback(
            db,
            user_id=user.id,
            trace_id=replaced_trace_id,
            turn_id=replaced_turn_id,
            source="regenerate",
            action="regenerated",
        )

    yield {"type": "start", "data": {"user_message_id": user_message_id}}
    async for event in _stream_ai_service_reply(
        db,
        user,
        resume,
        session,
        user_message,
        model_config,
        model_override,
        skills,
        trigger="regenerate",
        restored_message_id=restored_message_id,
        client_meta=client_meta,
    ):
        yield event


def submit_chat_feedback(
    db: Session,
    user: User,
    resume: Resume,
    message_id: int,
    rating: str | None,
    reason: str | None = None,
) -> AiChatMessageOut:
    """记录用户对单条助手回复的点赞/点踩与结构化原因，并同步追写 L1 轨迹 feedback 事件。"""
    message = db.get(AiChatMessage, message_id)
    if (
        not message
        or message.user_id != user.id
        or message.resume_id != resume.id
        or message.role != "assistant"
    ):
        raise AppException("对话消息不存在", 404)

    normalized_rating = rating if rating in CHAT_FEEDBACK_RATINGS else None
    normalized_reason = (
        reason if normalized_rating == "down" and reason in CHAT_FEEDBACK_REASONS else None
    )
    message.feedback_rating = normalized_rating
    message.feedback_reason = normalized_reason
    message.update_time = datetime.now()
    db.add(message)
    db.commit()
    db.refresh(message)
    # 先物化返回对象并提取轨迹关联键，避免旁路 commit/rollback 令 message 过期触发额外查库或异常传播。
    result = _message_out(message)
    trace_id = getattr(message, "trace_id", None)
    turn_id = getattr(message, "turn_id", None)

    if normalized_rating == "up":
        action = "thumbs_up"
    elif normalized_rating == "down":
        action = "thumbs_down"
    else:
        action = "feedback_cleared"

    append_trace_feedback(
        db,
        user_id=user.id,
        trace_id=trace_id,
        turn_id=turn_id,
        source="explicit",
        action=action,
        reason=normalized_reason,
    )
    return result



