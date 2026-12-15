from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.ai.common import (
    _ai_service_stream_response,
    _format_sse_event,
    _pkg_attr,
    _relay_sse_events,
    _sse_stream_response,
)
from app.core.config import settings
from app.core.database import get_db
from app.core.response import success
from app.core.security import get_current_user
from app.core.throttle import (
    acquire_concurrency_slot,
    enforce_rate_limit,
    release_concurrency_slot,
)
from app.models.user import User
from app.schemas.ai_chat import (
    AiChatDecisionRequest,
    AiChatDecisionResponse,
    AiChatFeedbackRequest,
    AiChatRegenerateRequest,
    AiChatSendRequest,
    AiChatSessionCreateRequest,
    AiChatSessionPinRequest,
    AiChatSessionRenameRequest,
)
from app.services.ai_chat_service import (
    chat_session_data,
    clear_chat_messages,
    create_chat_session,
    delete_chat_session,
    get_chat_session,
    list_chat_messages,
    list_chat_sessions,
    rename_chat_session,
    resolve_chat_change,
    search_chat_sessions,
    set_chat_session_pinned,
    stream_ai_service_regenerate,
    submit_chat_feedback,
)
from app.services.resume_service import get_resume

router = APIRouter()


@router.get("/resume-chat/{resume_id}/sessions")
def resume_chat_sessions(
    resume_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """该简历下的会话列表（置顶优先，其余按最近活动），侧栏据此渲染多会话。"""
    _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    return success(list_chat_sessions(db, current_user.id, resume_id))


@router.get("/resume-chat/sessions/search")
def resume_chat_search_sessions(
    q: str = "",
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """跨简历搜会话（标题或消息内容），侧栏搜索面板据此跳转。"""
    return success(search_chat_sessions(db, current_user.id, q, limit=limit))


@router.post("/resume-chat/{resume_id}/sessions")
def resume_chat_create_session(
    resume_id: int,
    payload: AiChatSessionCreateRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    session = create_chat_session(db, current_user.id, resume_id, payload.title if payload else None)
    return success(chat_session_data(session))


@router.patch("/resume-chat/{resume_id}/sessions/{session_id}")
def resume_chat_rename_session(
    resume_id: int,
    session_id: int,
    payload: AiChatSessionRenameRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    session = rename_chat_session(db, current_user.id, resume_id, session_id, payload.title)
    return success(chat_session_data(session))


@router.post("/resume-chat/{resume_id}/sessions/{session_id}/pin")
def resume_chat_pin_session(
    resume_id: int,
    session_id: int,
    payload: AiChatSessionPinRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    session = set_chat_session_pinned(db, current_user.id, resume_id, session_id, payload.is_pinned)
    return success(chat_session_data(session))


@router.delete("/resume-chat/{resume_id}/sessions/{session_id}")
def resume_chat_delete_session(
    resume_id: int,
    session_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    delete_chat_session(db, current_user.id, resume_id, session_id)
    return success(True)


@router.get("/resume-chat/{resume_id}/messages")
def resume_chat_messages(
    resume_id: int,
    session_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    resume = _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    if session_id is not None:
        # 归属校验先做：越权/不存在的会话直接 404，不落一个空会话给前端。
        get_chat_session(db, current_user.id, resume.id, session_id)
    list_messages_fn = _pkg_attr("list_chat_messages", list_chat_messages)
    return success(
        [
            item.model_dump()
            for item in list_messages_fn(db, current_user.id, resume_id, session_id=session_id, resume=resume)
        ]
    )


def _acquire_ai_chat_concurrency_guard(user_id: int, resume_id: int) -> Callable[[], None]:
    """申请同简历互斥（1）+ 单用户跨简历并发上限槽位；第二把失败时回滚第一把。"""
    ttl = settings.ai_chat_concurrency_ttl_seconds
    resume_lease = acquire_concurrency_slot(
        "ai_chat_resume",
        f"{user_id}:{resume_id}",
        limit=1,
        ttl_seconds=ttl,
        message="当前简历已有正在进行的 AI 对话，请等待回复完成或先停止生成",
    )
    try:
        max_per_user = settings.ai_chat_max_concurrent_per_user
        user_lease = acquire_concurrency_slot(
            "ai_chat_user",
            str(user_id),
            limit=max_per_user,
            ttl_seconds=ttl,
            message=f"同时进行的 AI 对话已达上限（最多 {max_per_user} 个），请等待其他对话完成后再试",
        )
    except Exception:
        release_concurrency_slot(resume_lease)
        raise

    released = False

    def release() -> None:
        nonlocal released
        if released:
            return
        released = True
        release_concurrency_slot(user_lease)
        release_concurrency_slot(resume_lease)

    return release


@router.post("/resume-chat/{resume_id}/messages/stream")
def resume_chat_send_stream(
    resume_id: int,
    payload: AiChatSendRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_rate_limit(
        "ai_chat",
        str(current_user.id),
        limit=settings.rate_limit_ai_chat_per_min,
        window_seconds=60,
        message="AI 对话请求过于频繁，请稍后再试",
    )
    resume = _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    content = (payload.content or "").strip()
    if not content:
        async def empty_message():
            yield _format_sse_event({"type": "error", "message": "请输入要咨询的问题"})

        return _sse_stream_response(empty_message())
    attachments = [item.model_dump() for item in payload.attachments]
    release_slots = _acquire_ai_chat_concurrency_guard(current_user.id, resume.id)
    try:
        return _ai_service_stream_response(
            current_user.id,
            resume.id,
            content,
            attachments,
            payload.model_config_id,
            payload.session_id,
            payload.user_model_id,
            payload.client_meta,
            on_close=release_slots,
        )
    except Exception:
        release_slots()
        raise


@router.post("/resume-chat/{resume_id}/messages/{message_id}/regenerate/stream")
def resume_chat_regenerate_stream(
    resume_id: int,
    message_id: int,
    payload: AiChatRegenerateRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    enforce_rate_limit(
        "ai_chat",
        str(current_user.id),
        limit=settings.rate_limit_ai_chat_per_min,
        window_seconds=60,
        message="AI 对话请求过于频繁，请稍后再试",
    )
    resume = _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    release_slots = _acquire_ai_chat_concurrency_guard(current_user.id, resume.id)
    try:
        events = stream_ai_service_regenerate(
            current_user.id,
            resume.id,
            message_id,
            override_content=payload.content if payload and payload.content is not None else None,
            override_attachments=[item.model_dump() for item in payload.attachments]
            if payload and payload.attachments is not None
            else None,
            model_config_id=payload.model_config_id if payload else None,
            session_id=payload.session_id if payload else None,
            user_model_id=payload.user_model_id if payload else None,
            client_meta=payload.client_meta if payload else None,
        )
        return _relay_sse_events(
            events,
            context=f"regenerate:user={current_user.id}:resume={resume.id}:message={message_id}",
            fallback_message="AI 对话处理失败，请稍后重试",
            on_close=release_slots,
        )
    except Exception:
        release_slots()
        raise


@router.post("/resume-chat/{resume_id}/messages/{message_id}/decision")
def resume_chat_decision(
    resume_id: int,
    message_id: int,
    payload: AiChatDecisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    resume = _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    assistant_message, resume_data = resolve_chat_change(
        db,
        current_user,
        resume,
        message_id,
        payload.action,
        payload.merged_resume_data,
        expect_revision=payload.expect_revision,
    )
    return success(
        AiChatDecisionResponse(
            assistant_message=assistant_message,
            resume_data=resume_data,
            resume_meta=(
                {
                    "title": resume.title,
                    "language": resume.language,
                    "template_id": resume.template_id,
                    "template_config": resume.template_config,
                }
                if resume_data is not None
                else None
            ),
            # apply 没写简历时（纯 reject / 只入库信息）resume 对象可能已过期，
            # 取它的 revision 会拿旧值；只有真的写了才回。
            revision=int(resume.revision or 0) if resume_data is not None else None,
        ).model_dump()
    )


@router.post("/resume-chat/{resume_id}/messages/{message_id}/feedback")
def resume_chat_feedback(
    resume_id: int,
    message_id: int,
    payload: AiChatFeedbackRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """提交或取消对某条助手回复的点赞/点踩与原因标签（同步写入 L1 轨迹）。"""
    enforce_rate_limit(
        "ai_chat_feedback",
        str(current_user.id),
        limit=settings.rate_limit_ai_feedback_per_min,
        window_seconds=60,
        message="操作过于频繁，请稍后再试",
    )
    resume = _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    assistant_message = submit_chat_feedback(
        db,
        current_user,
        resume,
        message_id,
        payload.rating,
        payload.reason,
    )
    return success(assistant_message.model_dump())


@router.delete("/resume-chat/{resume_id}/messages")
def resume_chat_clear(
    resume_id: int,
    session_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _pkg_attr("get_resume", get_resume)(db, current_user.id, resume_id)
    clear_chat_messages(db, current_user.id, resume_id, session_id)
    return success(True)
