"""AI 路由共享流式与分页辅助函数。"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.core.config import settings
from app.core.exceptions import AppException
from app.services.ai_chat_service import stream_ai_service_chat

logger = logging.getLogger(__name__)


def _pkg_attr(name: str, default: Any) -> Any:
    """兼容单测通过 ``app.api.ai.<name>`` 打桩的钩子解析。"""
    pkg = sys.modules.get("app.api.ai")
    return getattr(pkg, name, default) if pkg is not None else default


async def _close_async_iter(events: Any) -> None:
    """显式关闭上游异步生成器，确保客户端断连或早退时释放 httpx 连接。"""
    aclose = getattr(events, "aclose", None)
    if callable(aclose):
        await aclose()


SSE_KEEPALIVE_INTERVAL_SECONDS = 15.0
SSE_KEEPALIVE_FRAME = ": keepalive\n\n"


def _format_sse_event(event: dict[str, Any]) -> str:
    """将业务事件编码为标准 SSE 帧（event + data + 空行），保留 JSON 内的 type 字段。"""
    payload = (
        json.dumps(event, ensure_ascii=False)
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    event_type = event.get("type")
    if isinstance(event_type, str) and event_type and "\r" not in event_type and "\n" not in event_type:
        return f"event: {event_type}\ndata: {payload}\n\n"
    return f"data: {payload}\n\n"


async def _with_sse_keepalive(
    frames: AsyncIterator[str],
    *,
    interval_seconds: float | None = None,
) -> AsyncIterator[str]:
    """上游静默期间定期向客户端补发 SSE 注释心跳，避免代理/网关空闲断流，且不取消上游读取。"""
    interval = SSE_KEEPALIVE_INTERVAL_SECONDS if interval_seconds is None else interval_seconds
    if interval <= 0:
        try:
            async for frame in frames:
                yield frame
        finally:
            await _close_async_iter(frames)
        return

    pending: asyncio.Task[str] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(frames.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield SSE_KEEPALIVE_FRAME
                continue
            task = pending
            pending = None
            try:
                frame = task.result()
            except StopAsyncIteration:
                break
            yield frame
    finally:
        if pending is not None:
            if not pending.done():
                pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration, Exception):
                pass
        await _close_async_iter(frames)


def _sse_stream_response(iterator, *, background: BackgroundTask | None = None) -> StreamingResponse:
    return StreamingResponse(
        _with_sse_keepalive(iterator),
        media_type="text/event-stream",
        background=background,
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


def _format_sse_stream_error(
    exc: Exception,
    *,
    context: str,
    fallback_message: str = "AI 处理失败，请稍后重试",
) -> str:
    """将流式生成器内抛出的异常编码为 SSE error 帧；非调试模式不回显底层异常细节。"""
    if isinstance(exc, AppException):
        return _format_sse_event({"type": "error", "message": exc.message, "code": exc.code})
    logger.exception("AI 流式响应失败（%s）", context)
    if _pkg_attr("settings", settings).debug_enabled:
        detail = str(exc).strip()
        if detail:
            prefix = fallback_message.removesuffix("，请稍后重试")
            return _format_sse_event({"type": "error", "message": f"{prefix}：{detail}"})
    return _format_sse_event({"type": "error", "message": fallback_message})


def _relay_sse_events(
    events,
    *,
    context: str,
    fallback_message: str = "AI 对话处理失败，请稍后重试",
    on_close: Callable[[], None] | None = None,
) -> StreamingResponse:
    async def iterator():
        try:
            async for event in events:
                yield _format_sse_event(event)
        except Exception as exc:  # defensive: never let a relay failure surface as a raw 500
            yield _format_sse_stream_error(exc, context=context, fallback_message=fallback_message)
        finally:
            try:
                await _close_async_iter(events)
            finally:
                if callable(on_close):
                    await asyncio.to_thread(on_close)

    # 双重兜底：iterator.finally 负责流结束/早退时即时释放；BackgroundTask 防止
    # 客户端在尚未进入迭代器前断连导致未启动的生成器跳过 finally（on_close 需幂等）。
    background = BackgroundTask(on_close) if callable(on_close) else None
    return _sse_stream_response(iterator(), background=background)


def _ai_service_stream_response(
    user_id: int,
    resume_id: int,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
    model_config_id: int | None = None,
    session_id: int | None = None,
    user_model_id: int | None = None,
    client_meta: dict[str, Any] | None = None,
    on_close: Callable[[], None] | None = None,
) -> StreamingResponse:
    """代理对话回合到 AI 服务，只传原始 ID，避免将请求级 ORM 实例带入长流。"""
    events = stream_ai_service_chat(
        user_id,
        resume_id,
        content,
        attachments,
        model_config_id,
        session_id,
        user_model_id,
        client_meta=client_meta,
    )
    return _relay_sse_events(
        events,
        context=f"chat:user={user_id}:resume={resume_id}",
        fallback_message="AI 对话处理失败，请稍后重试",
        on_close=on_close,
    )


def page_data(items: list[dict[str, Any]], total: int, page: int, page_size: int) -> dict[str, Any]:
    return {"items": items, "total": total, "page": page, "page_size": page_size}
