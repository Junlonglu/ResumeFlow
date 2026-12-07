"""对话上下文压缩与历史窗口预算模块。

按「Token 预算为主 + 条数为上下双护栏」管理长对话：
- 触发压缩前不踢头（全量发送未压缩历史，消除失忆盲区并最大化前缀缓存命中）；
- 发消息前同步压缩（最多 2 批、每批按最旧正序分批、20 秒超时保护），失败自动降级按硬顶截断继续回答；
- 数据库原文永不修改，单条超长历史截断与硬顶裁剪仅作用于发往模型的内存副本。
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redact import redact
from app.models.ai_chat import AiChatMessage, AiChatSession
from app.models.ai_task import AiTask
from app.services.ai.token_usage import build_token_usage, estimate_tokens
from app.services.ai_chat.common import (
    ACTION_APPLIED,
    ACTION_REJECTED,
    ACTION_STALE,
)
from app.services.ai_service_client import ai_service_task_result
from app.services.ai_task_service import create_ai_task, finish_ai_task
from app.services.resume_normalization import strip_thinking_text

logger = logging.getLogger(__name__)

# B 档（宽松少打扰）：纯历史 12,000 tokens 触发，压完保留最近 4,000 tokens 原文。
DEFAULT_TRIGGER_TOKENS = 12_000
DEFAULT_KEEP_RECENT_TOKENS = 4_000
DEFAULT_HARD_LIMIT_TOKENS = 18_000

# 单条进入历史的旧消息截断参数（当轮当前提问不走此截断）。
SINGLE_MESSAGE_MAX_TOKENS = 2_500
SINGLE_MESSAGE_HEAD_TOKENS = 1_800
SINGLE_MESSAGE_TAIL_TOKENS = 500

# 条数护栏与分批控制。
MIN_KEEP_MESSAGES = 4
MIN_COMPACT_MESSAGES = 4
MIN_COMPACT_TOKENS = 1_500
MESSAGE_TRIGGER_BUFFER = 12
BATCH_MAX_TOKENS = 12_000
BATCH_MAX_MESSAGES = 40
MAX_SYNC_COMPACT_BATCHES = 2
SYNC_COMPACT_TIMEOUT_SECONDS = 20.0

# 模型小窗口动态收紧参数与摘要防膨胀护栏。
RESERVE_OUTPUT_TOKENS = 4_096
BASE_OVERHEAD_FLOOR_TOKENS = 2_000
MIN_DYNAMIC_TRIGGER_TOKENS = 300
SUMMARY_WARN_CHARS = 2_000
SUMMARY_HARD_MAX_CHARS = 4_000


@dataclass(frozen=True)
class CompactionBudget:
    trigger_tokens: int
    keep_recent_tokens: int
    hard_limit_tokens: int
    trigger_messages: int
    min_keep_messages: int
    keep_max_messages: int


@dataclass(frozen=True)
class FormattedHistoryItem:
    id: int | None
    role: str
    content: str
    tokens: int


def resolve_context_message_limit(model_config: Any | None) -> int:
    """对话历史条数配置：跟随所选模型策略，未选时回退全局默认（夹在 1..40）。"""
    configured = getattr(model_config, "context_messages", None) if model_config else None
    return max(1, min(int(configured or settings.ai_service_context_messages or 12), 40))


def compute_compaction_budget(
    context_limit: int,
    *,
    context_window: int | None = None,
    base_tokens: int = 0,
) -> CompactionBudget:
    """结合模型上下文窗口与基础开销，计算本轮触发线、保留线与硬顶。"""
    safe_limit = max(1, min(int(context_limit or 12), 40))
    min_keep = min(MIN_KEEP_MESSAGES, safe_limit)
    trigger_messages = safe_limit + MESSAGE_TRIGGER_BUFFER

    if isinstance(context_window, int) and context_window > 0:
        overhead = max(BASE_OVERHEAD_FLOOR_TOKENS, int(base_tokens or 0))
        available = max(500, context_window - overhead - RESERVE_OUTPUT_TOKENS)
        hard_limit = min(DEFAULT_HARD_LIMIT_TOKENS, available)
        dynamic_trigger = max(MIN_DYNAMIC_TRIGGER_TOKENS, int(available * 0.6))
        trigger_tokens = min(DEFAULT_TRIGGER_TOKENS, dynamic_trigger, hard_limit)
        keep_recent_tokens = min(
            DEFAULT_KEEP_RECENT_TOKENS,
            max(150, int(trigger_tokens * 0.35)),
        )
    else:
        trigger_tokens = DEFAULT_TRIGGER_TOKENS
        keep_recent_tokens = DEFAULT_KEEP_RECENT_TOKENS
        hard_limit = DEFAULT_HARD_LIMIT_TOKENS

    return CompactionBudget(
        trigger_tokens=trigger_tokens,
        keep_recent_tokens=keep_recent_tokens,
        hard_limit_tokens=hard_limit,
        trigger_messages=trigger_messages,
        min_keep_messages=min_keep,
        keep_max_messages=safe_limit,
    )


def _is_cjk_char(ch: str) -> bool:
    return "\u3400" <= ch <= "\u4dbf" or "\u4e00" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"


def _prefix_within_tokens(text: str, max_tokens: int) -> str:
    """单趟 O(N) 扫描截取前缀，与 estimate_tokens 口径完全一致，避免事件循环内二分 + 反复正则。"""
    if not text or max_tokens <= 0:
        return ""
    cjk = 0
    non_cjk = 0
    for idx, ch in enumerate(text):
        if _is_cjk_char(ch):
            cjk += 1
        elif not ch.isspace():
            non_cjk += 1
        tokens = cjk + ((non_cjk + 3) // 4) if (cjk or non_cjk) else 0
        if tokens > max_tokens:
            return text[:idx].rstrip()
    return text


def _suffix_within_tokens(text: str, max_tokens: int) -> str:
    """单趟 O(N) 反向扫描截取后缀，与 estimate_tokens 口径完全一致。"""
    if not text or max_tokens <= 0:
        return ""
    cjk = 0
    non_cjk = 0
    for idx in range(len(text) - 1, -1, -1):
        ch = text[idx]
        if _is_cjk_char(ch):
            cjk += 1
        elif not ch.isspace():
            non_cjk += 1
        tokens = cjk + ((non_cjk + 3) // 4) if (cjk or non_cjk) else 0
        if tokens > max_tokens:
            return text[idx + 1:].lstrip()
    return text


def clip_history_text(
    text: str,
    *,
    max_tokens: int = SINGLE_MESSAGE_MAX_TOKENS,
    head_tokens: int = SINGLE_MESSAGE_HEAD_TOKENS,
    tail_tokens: int = SINGLE_MESSAGE_TAIL_TOKENS,
) -> str:
    """对进入历史的单条超长文本做头尾截断（仅改内存副本，不动库内原文）。"""
    cleaned = (text or "").strip()
    if not cleaned or estimate_tokens(cleaned) <= max_tokens:
        return cleaned
    head = _prefix_within_tokens(cleaned, head_tokens)
    tail = _suffix_within_tokens(cleaned, tail_tokens)
    omitted = max(0, len(cleaned) - len(head) - len(tail))
    if omitted <= 0:
        return cleaned
    return f"{head}\n…（中间省略约 {omitted} 字）…\n{tail}".strip()


def _message_meta_tags(message: Any) -> list[str]:
    """提取附件与简历提案决策状态，避免压缩后丢失「已拒绝/已应用/发过图」等信号。"""
    tags: list[str] = []
    attachments = getattr(message, "attachments", None) or []
    if isinstance(attachments, list) and attachments:
        tags.append(f"[附带 {len(attachments)} 张图片]")

    role = getattr(message, "role", None)
    if role == "assistant":
        status = getattr(message, "action_status", None)
        raw_suggestions = getattr(message, "suggestions", None) or []
        summary_items = [str(s).strip() for s in raw_suggestions if str(s).strip()][:3]
        detail = f" — {'；'.join(summary_items)}" if summary_items else ""
        if status == ACTION_APPLIED:
            tags.append(f"[简历修改提案：已应用{detail}]")
        elif status == ACTION_REJECTED:
            tags.append(f"[简历修改提案：用户已拒绝{detail}]")
        elif status == ACTION_STALE:
            tags.append(f"[简历修改提案：已失效{detail}]")
    return tags


def format_history_item(message: Any, *, clip: bool = True) -> FormattedHistoryItem:
    role = str(getattr(message, "role", "") or "user")
    raw_text = str(getattr(message, "content", "") or "")
    if role == "assistant":
        raw_text = strip_thinking_text(raw_text)
    raw_content = raw_text.strip()
    tags = _message_meta_tags(message)
    body = clip_history_text(raw_content) if clip else raw_content
    if tags:
        prefix = " ".join(tags)
        combined = f"{prefix}\n{body}".strip() if body else prefix
    else:
        combined = body
    msg_id = getattr(message, "id", None)
    return FormattedHistoryItem(
        id=int(msg_id) if msg_id is not None else None,
        role=role,
        content=combined,
        tokens=estimate_tokens(combined) if combined else 0,
    )


def plan_compaction_batch(
    items: list[FormattedHistoryItem],
    budget: CompactionBudget,
) -> list[FormattedHistoryItem]:
    """根据 Token 预算与条数护栏，选出本轮最旧的一批待压缩消息（无需压缩则返回空列表）。"""
    if not items:
        return []
    total_tokens = sum(item.tokens for item in items)
    if total_tokens <= budget.trigger_tokens and len(items) <= budget.trigger_messages:
        return []

    # 从最新往前凑出保留原文区：至少 min_keep_messages 条，至多 keep_max_messages 条且不超 keep_recent_tokens。
    min_keep = min(budget.min_keep_messages, len(items))
    keep_start = len(items) - min_keep
    kept_tokens = sum(item.tokens for item in items[keep_start:])
    kept_count = min_keep

    while keep_start > 0 and kept_count < budget.keep_max_messages:
        candidate = items[keep_start - 1]
        if kept_tokens + candidate.tokens > budget.keep_recent_tokens:
            break
        keep_start -= 1
        kept_tokens += candidate.tokens
        kept_count += 1

    # 切点尽量对齐到 user 消息开头，避免保留原文从孤立的助手回复开始。
    if 0 < keep_start < len(items) and items[keep_start].role != "user":
        if keep_start - 1 > 0 and items[keep_start - 1].role == "user":
            keep_start -= 1
        elif keep_start + 1 < len(items) and items[keep_start + 1].role == "user":
            keep_start += 1

    candidates = items[:keep_start]
    if not candidates:
        return []

    # 最小可压缩门槛：防止单条较长消息滞留保留区导致每轮为了几百字空转压缩。
    candidate_tokens = sum(item.tokens for item in candidates)
    if (
        len(candidates) < MIN_COMPACT_MESSAGES
        and candidate_tokens < MIN_COMPACT_TOKENS
        and total_tokens <= budget.hard_limit_tokens
    ):
        return []

    # 按最旧正序分批，限制单批 token 与条数，绝不截丢老消息。
    batch: list[FormattedHistoryItem] = []
    batch_tokens = 0
    for item in candidates:
        if batch and (len(batch) >= BATCH_MAX_MESSAGES or batch_tokens + item.tokens > BATCH_MAX_TOKENS):
            break
        batch.append(item)
        batch_tokens += item.tokens

    # 批次末尾若是 user 且后面还有未纳入的 assistant，尽量留成完整问答对（batch>1 时回退 1 条）。
    if (
        len(batch) > 1
        and len(batch) < len(candidates)
        and batch[-1].role == "user"
        and candidates[len(batch)].role == "assistant"
    ):
        batch.pop()

    return batch


def select_context_history(
    messages: list[Any],
    budget: CompactionBudget,
) -> list[dict[str, str]]:
    """构造发给 AI 的历史消息列表：未超硬顶全量发送（不踢头），超硬顶从最新往前截取。"""
    items = [format_history_item(msg, clip=True) for msg in messages]
    items = [item for item in items if item.content]
    if not items:
        return []

    total_tokens = sum(item.tokens for item in items)
    if total_tokens <= budget.hard_limit_tokens:
        return [{"role": item.role, "content": item.content} for item in items]

    # 降级/超长兜底：按 hard_limit_tokens 从最新消息往前装，至少留最新 1 条。
    selected_start = len(items) - 1
    accumulated = items[selected_start].tokens
    while selected_start > 0:
        prev = items[selected_start - 1]
        if accumulated + prev.tokens > budget.hard_limit_tokens:
            break
        selected_start -= 1
        accumulated += prev.tokens

    # 若裁完后开头是孤立的 assistant，尽量往新挪 1 条对齐到 user（前提是后面还有消息）。
    if (
        selected_start + 1 < len(items)
        and items[selected_start].role != "user"
        and items[selected_start + 1].role == "user"
    ):
        selected_start += 1

    return [{"role": item.role, "content": item.content} for item in items[selected_start:]]


def _load_uncompacted_messages(
    db: Session,
    session_id: int,
    *,
    user_id: int | None = None,
    after_id: int | None,
    before_id: int | None,
    limit: int = 200,
) -> list[AiChatMessage]:
    """按 id 正序读取未压缩历史（先取最旧批次，确保积压老消息绝不被截丢）。"""
    filters = [AiChatMessage.session_id == session_id]
    if user_id is not None:
        filters.append(AiChatMessage.user_id == user_id)
    if after_id is not None:
        filters.append(AiChatMessage.id > after_id)
    if before_id is not None:
        filters.append(AiChatMessage.id < before_id)
    return list(
        db.scalars(
            select(AiChatMessage)
            .where(*filters)
            .order_by(AiChatMessage.id.asc())
            .limit(limit)
        )
    )


def plan_sync_compaction(
    db: Session,
    session: AiChatSession,
    budget: CompactionBudget,
    *,
    before_id: int | None = None,
) -> tuple[int | None, list[FormattedHistoryItem]]:
    """规划首批待压缩消息，供调用方判断是否发出 phase 提示并直接复用到压缩阶段，避免重复查库。"""
    if db is None or not hasattr(db, "scalars") or getattr(session, "id", None) is None:
        return None, []
    expected_after = getattr(session, "summary_message_id", None)
    rows = _load_uncompacted_messages(
        db,
        session.id,
        user_id=getattr(session, "user_id", None),
        after_id=expected_after,
        before_id=before_id,
    )
    items = [format_history_item(row, clip=True) for row in rows]
    batch = plan_compaction_batch(items, budget)
    if not batch or batch[-1].id is None:
        return expected_after, []
    return expected_after, batch


def needs_sync_compaction(
    db: Session,
    session: AiChatSession,
    budget: CompactionBudget,
    *,
    before_id: int | None = None,
) -> bool:
    """发消息前轻量检测是否需要同步压缩，仅在确需压缩时才向前端发送 phase 提示。"""
    _, batch = plan_sync_compaction(db, session, budget, before_id=before_id)
    return bool(batch)


def _safe_compaction_model_label(
    model_ref: str | None,
    model_override: dict[str, Any] | None,
) -> str | None:
    """生成落库用的脱敏模型标识（绝不写入 api_key 或 base_url）。"""
    if model_override:
        model_name = str(model_override.get("model") or "").strip()
        return f"byok/{model_name}" if model_name else "byok/custom"
    return model_ref or None


def _compaction_secrets(model_override: dict[str, Any] | None) -> list[str]:
    if not model_override:
        return []
    secrets: list[str] = []
    for key in ("api_key", "base_url"):
        val = str(model_override.get(key) or "").strip()
        if val:
            secrets.append(val)
    return secrets


async def compact_chat_context_sync(
    db: Session,
    session: AiChatSession,
    budget: CompactionBudget,
    *,
    model_ref: str | None,
    model_override: dict[str, Any] | None = None,
    before_id: int | None = None,
    max_batches: int = MAX_SYNC_COMPACT_BATCHES,
    timeout_seconds: float = SYNC_COMPACT_TIMEOUT_SECONDS,
    initial_plan: tuple[int | None, list[FormattedHistoryItem]] | None = None,
) -> bool:
    """发前同步增量压缩：最多正序压 max_batches 批且受总墙钟超时保护；失败自动降级不阻断主对话。"""
    if db is None or not hasattr(db, "scalars") or getattr(session, "id", None) is None:
        return False

    compacted_any = False
    caller_session = session
    session_id = session.id
    session_user_id = getattr(session, "user_id", None)
    task_model_label = _safe_compaction_model_label(model_ref, model_override)
    secrets = _compaction_secrets(model_override)
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))

    for batch_idx in range(max(1, max_batches)):
        remaining = deadline - time.monotonic()
        if remaining <= 0.1:
            logger.warning("同步对话压缩达到总超时预算（%.1fs），停止后续批次", timeout_seconds)
            break

        if batch_idx == 0 and initial_plan is not None:
            expected_after, batch = initial_plan
            if not batch or batch[-1].id is None:
                break
        else:
            fresh_session = db.get(AiChatSession, session_id) if hasattr(db, "get") else session
            if fresh_session is None:
                return compacted_any
            session = fresh_session
            session_user_id = getattr(session, "user_id", session_user_id)
            expected_after = session.summary_message_id

            rows = _load_uncompacted_messages(
                db,
                session_id,
                user_id=session_user_id,
                after_id=expected_after,
                before_id=before_id,
            )
            items = [format_history_item(row, clip=True) for row in rows]
            batch = plan_compaction_batch(items, budget)
            if not batch or batch[-1].id is None:
                break

        new_upto = batch[-1].id
        payload_messages = [{"role": item.role, "content": item.content} for item in batch]
        previous_summary = (session.context_summary or "").strip()

        task = create_ai_task(
            db,
            session.user_id,
            "chat_summary",
            resume_id=session.resume_id,
            model_name=task_model_label,
            input_data={
                "model": task_model_label or "",
                "billing_mode": "byok" if model_override else "platform",
                "byok": bool(model_override),
                "messages": len(payload_messages),
                "tokens": sum(item.tokens for item in batch),
            },
        )
        task_id = getattr(task, "id", None)
        # 释放 DB 连接，避免等待摘要 LLM 期间占用连接池。
        db.rollback()

        remaining = deadline - time.monotonic()
        if remaining <= 0.1:
            refreshed_task = (db.get(AiTask, task_id) if task_id is not None and hasattr(db, "get") else None) or task
            finish_ai_task(
                db,
                refreshed_task,
                "failed",
                error_message="同步对话压缩超时，已降级使用现有历史",
                settle=False,
            )
            break

        try:
            data, usage = await asyncio.wait_for(
                ai_service_task_result(
                    "chat_summary",
                    {"previous_summary": previous_summary, "messages": payload_messages},
                    model_ref=None if model_override else model_ref,
                    model_override=model_override,
                    read_timeout_seconds=remaining,
                ),
                timeout=remaining,
            )
        except Exception as exc:
            raw_error = "同步对话压缩超时，已降级使用现有历史" if isinstance(exc, asyncio.TimeoutError) else str(exc)
            safe_error = redact(raw_error, secrets=secrets)[:4000]
            logger.warning("同步对话压缩失败，降级使用现有历史：%s", safe_error)
            refreshed_task = (db.get(AiTask, task_id) if task_id is not None and hasattr(db, "get") else None) or task
            finish_ai_task(db, refreshed_task, "failed", error_message=safe_error, settle=False)
            break

        token_usage = build_token_usage(
            sum(int(entry.get("input_tokens") or 0) for entry in usage),
            sum(int(entry.get("output_tokens") or 0) for entry in usage),
            estimated=False,
        )

        # 校验被压缩消息是否仍存在（防并发清空或重新生成导致旧摘要复活）。
        if hasattr(db, "scalar"):
            exists_filters = [
                AiChatMessage.id == new_upto,
                AiChatMessage.session_id == session_id,
            ]
            if session_user_id is not None:
                exists_filters.append(AiChatMessage.user_id == session_user_id)
            still_exists = db.scalar(select(AiChatMessage.id).where(*exists_filters))
            if still_exists is None:
                logger.info("压缩期间目标消息已被清空或重生成，丢弃过期摘要：session=%s upto=%s", session_id, new_upto)
                refreshed_task = (db.get(AiTask, task_id) if task_id is not None and hasattr(db, "get") else None) or task
                finish_ai_task(
                    db,
                    refreshed_task,
                    "success",
                    output_data={
                        "source": "chat_summary",
                        "skipped": True,
                        "reason": "messages_cleared",
                        "covered_message_id": new_upto,
                    },
                    token_usage=token_usage,
                    settle=False,
                )
                break

        raw_summary = str((data or {}).get("summary") or "").strip()
        # 空摘要保护：已有旧记忆时，本批若无新增信息，保留旧记忆绝不覆盖清空。
        if raw_summary:
            final_summary: str | None = raw_summary
        elif previous_summary:
            final_summary = previous_summary
        else:
            final_summary = None

        if final_summary and len(final_summary) > SUMMARY_WARN_CHARS:
            logger.warning("对话摘要偏长（%s 字符），session=%s", len(final_summary), session_id)
            if len(final_summary) > SUMMARY_HARD_MAX_CHARS:
                final_summary = final_summary[:SUMMARY_HARD_MAX_CHARS].rstrip()

        # CAS 条件更新：仅当 summary_message_id 未被其他请求改动时才落库。
        if hasattr(db, "execute"):
            cas_filter = (
                AiChatSession.summary_message_id.is_(None)
                if expected_after is None
                else AiChatSession.summary_message_id == expected_after
            )
            cas_where = [AiChatSession.id == session_id, cas_filter]
            if session_user_id is not None:
                cas_where.append(AiChatSession.user_id == session_user_id)
            result = db.execute(
                update(AiChatSession)
                .where(*cas_where)
                .values(context_summary=final_summary, summary_message_id=new_upto)
                .execution_options(synchronize_session=False)
            )
            if getattr(result, "rowcount", 1) == 0:
                db.rollback()
                logger.info("会话摘要 watermark 已被其他回合更新，跳过本次写入：session=%s", session_id)
                refreshed_task = (db.get(AiTask, task_id) if task_id is not None and hasattr(db, "get") else None) or task
                finish_ai_task(
                    db,
                    refreshed_task,
                    "success",
                    output_data={
                        "source": "chat_summary",
                        "skipped": True,
                        "reason": "watermark_conflict",
                        "covered_message_id": new_upto,
                    },
                    token_usage=token_usage,
                    settle=False,
                )
                break
            db.commit()
        else:
            session.context_summary = final_summary
            session.summary_message_id = new_upto
            db.add(session)
            db.commit()

        refreshed_task = (db.get(AiTask, task_id) if task_id is not None and hasattr(db, "get") else None) or task
        finish_ai_task(
            db,
            refreshed_task,
            "success",
            output_data={
                "source": "chat_summary",
                "covered_message_id": new_upto,
                "messages": len(payload_messages),
            },
            token_usage=token_usage,
            settle=False,
        )
        # 在 finish_ai_task 提交后用只读 refresh 同步 ORM 实例，避免 CAS 提交后标脏对象引发无条件覆盖写。
        if hasattr(db, "refresh"):
            db.refresh(session)
        else:
            session.context_summary = final_summary
            session.summary_message_id = new_upto
            if caller_session is not session:
                caller_session.context_summary = final_summary
                caller_session.summary_message_id = new_upto
        compacted_any = True

    return compacted_any
