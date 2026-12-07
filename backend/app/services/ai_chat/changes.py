from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.core.resume_schema import normalize_resume_document
from app.models.ai_chat import AiChatMessage
from app.models.resume import Resume
from app.models.user import User
from app.schemas.ai_chat import AiChatMessageOut
from app.services.ai_chat.common import (
    ACTION_APPLIED,
    ACTION_APPLYING,
    ACTION_PENDING,
    ACTION_REJECTED,
    ACTION_SUPERSEDED,
    SECTION_LABELS,
    _message_out,
)
from app.services.ai_task_service import append_trace_feedback
from app.services.info_fragment_service import apply_proposals
from app.services.resume_service import (
    VERSION_REASON_AI,
    VERSION_SOURCE_AI,
    persist_resume_data,
    stage_version,
)

_RESUME_SECTION_KEYS = {
    "basics",
    "summary",
    "education",
    "skills",
    "work",
    "projects",
    "awards",
    "custom_sections",
    "layout",
}
_RESUME_WRAPPER_KEYS = ("optimized_resume_data", "resume_data", "data", "result", "resume")

_LIST_SECTION_KEYS = {"education", "skills", "work", "projects", "awards", "custom_sections"}
_DICT_SECTION_KEYS = {"basics", "summary", "layout"}
_SECTION_ITEM_ID_PREFIX = {
    "education": "edu",
    "skills": "skill",
    "work": "work",
    "projects": "project",
    "awards": "award",
    "custom_sections": "custom",
}

# 列表模块允许字段白名单：拦住模型自造模板不渲染的字段名（如 skills.items / awards.title）。
SECTION_ITEM_ALLOWED_FIELDS: dict[str, frozenset[str] | None] = {
    "education": frozenset({"school", "major", "degree", "start_date", "end_date", "description"}),
    "skills": frozenset({"name", "keywords", "description"}),
    "work": frozenset({"company", "position", "start_date", "end_date", "description", "highlights"}),
    "projects": frozenset({"name", "role", "start_date", "end_date", "tech_stack", "description", "highlights"}),
    "awards": frozenset({"name", "date", "description"}),
    "custom_sections": None,
}


def _normalize_keeping_section_titles(data: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """normalize_resume_data 但保留调用方的模块标题（避免翻译提案的标题被 locale 重置）。"""
    titles_in = deepcopy((data.get("layout") or {}).get("section_titles"))
    normalized = normalize_resume_document(data, payload)
    if isinstance(titles_in, dict) and titles_in:
        normalized.setdefault("layout", {})["section_titles"] = {
            **normalized.get("layout", {}).get("section_titles", {}),
            **titles_in,
        }
    return normalized


def _unwrap_resume_data(value: dict[str, Any]) -> dict[str, Any]:
    """Remove occasional model response wrappers before persisting resume JSON."""
    candidate: Any = deepcopy(value)
    for _ in range(5):
        if not isinstance(candidate, dict):
            raise AppException("AI 修改结果不是有效的简历数据", 502)
        if _RESUME_SECTION_KEYS.intersection(candidate):
            return candidate
        nested = next(
            (
                candidate.get(key)
                for key in _RESUME_WRAPPER_KEYS
                if isinstance(candidate.get(key), dict)
            ),
            None,
        )
        if nested is None:
            break
        candidate = nested
    raise AppException("AI 修改结果缺少可写入的简历模块，请重新生成", 502)


def tool_issue_category(issue: str) -> str:
    """将工具校验失败原因归类为统一错误信封的 category（business / validation）。"""
    if (
        "没有生成实际内容变化" in issue
        or "没有产生实际内容变化" in issue
        or "未提供需要修改的模块内容" in issue
        or "未提供需要修改的内容" in issue
    ):
        return "business"
    return "validation"


def _section_item_field_issue(section: str, proposed: Any) -> str:
    allowed = SECTION_ITEM_ALLOWED_FIELDS.get(section)
    if allowed is None or not isinstance(proposed, list):
        return ""
    for index, item in enumerate(proposed, start=1):
        if not isinstance(item, dict):
            continue
        unknown = sorted(str(key) for key in item if key != "id" and key not in allowed)
        if unknown:
            supported = ", ".join(sorted(allowed))
            return f"第 {index} 条记录包含不支持的字段：{'、'.join(unknown)}（该模块支持的字段：{supported}）"
    return ""


def _section_item_id(section: str, n: int) -> str:
    prefix = _SECTION_ITEM_ID_PREFIX.get(section, section.rstrip("s"))
    return f"{prefix}_{n}"


def _merge_list_section(section: str, current: list, proposed: list, removed_ids: list[str] | None) -> list:
    """按条目 id 就地合并列表模块，保留未提及条目及其顺序；未知 id 作为新条目追加并重编 id。"""
    if not isinstance(proposed, list):
        return deepcopy(current)

    removed = {str(item) for item in (removed_ids or [])}
    result: list = []
    for item in current:
        if not isinstance(item, dict):
            result.append(deepcopy(item))
            continue
        item_id = item.get("id")
        if item_id is not None and str(item_id) in removed:
            continue
        patch = next(
            (p for p in proposed if isinstance(p, dict) and p.get("id") is not None and str(p.get("id")) == str(item_id)),
            None,
        )
        if patch is None:
            result.append(deepcopy(item))
            continue
        merged_item = deepcopy(item)
        for key, value in patch.items():
            if key == "id":
                continue
            merged_item[key] = value
        result.append(merged_item)

    existing_ids = {
        str(item.get("id"))
        for item in result
        if isinstance(item, dict) and item.get("id") is not None
    }
    next_n = 1
    for patch in proposed:
        if not isinstance(patch, dict):
            continue
        patch_id = patch.get("id")
        if patch_id is not None and str(patch_id) in existing_ids:
            continue
        new_item = deepcopy(patch)
        while _section_item_id(section, next_n) in existing_ids:
            next_n += 1
        new_item["id"] = _section_item_id(section, next_n)
        existing_ids.add(new_item["id"])
        result.append(new_item)
    return result


def merge_section_update(
    current_data: dict[str, Any] | None,
    section: str,
    proposed: Any,
    removed_ids: list[str] | None = None,
) -> dict[str, Any]:
    """将单模块增量改动合并到当前简历快照（对象模块字段级合并，列表模块按 id 合并）。"""
    current = deepcopy(current_data or {})
    if section in _LIST_SECTION_KEYS:
        current_section = current.get(section)
        if not isinstance(current_section, list):
            current_section = deepcopy(current_section) if current_section is not None else []
            current[section] = current_section
        current[section] = _merge_list_section(section, current_section, proposed, removed_ids)
    elif section in _DICT_SECTION_KEYS:
        current_section = current.get(section)
        merged_section = deepcopy(current_section) if isinstance(current_section, dict) else {}
        if isinstance(proposed, dict):
            merged_section.update(proposed)
        current[section] = merged_section
    return current


def _section_update_has_content(section: str, proposed: Any, removed_ids: list[str] | None) -> bool:
    if section in _LIST_SECTION_KEYS:
        if removed_ids:
            return True
        return any(
            isinstance(item, dict) and any(
                key != "id" and str(value or "").strip()
                for key, value in item.items()
            )
            for item in (proposed or [])
        )
    return isinstance(proposed, dict) and any(str(value or "").strip() for value in proposed.values())


def validate_propose_change(
    current_data: dict[str, Any] | None,
    updates: list[dict[str, Any]] | None,
    *,
    diff_base_data: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[str], str]:
    """校验并合并 update_resume 提交的多模块提案，返回待确认快照与变更摘要。"""
    if not isinstance(updates, list) or not updates:
        return None, [], "未提供需要修改的内容"

    merged = deepcopy(current_data or {})
    for entry in updates:
        if not isinstance(entry, dict):
            return None, [], "非法的修改提案"
        section = entry.get("section")
        proposed = entry.get("proposed")
        removed_ids = entry.get("removed_ids")
        if section not in _LIST_SECTION_KEYS and section not in _DICT_SECTION_KEYS:
            return None, [], f"不支持修改的简历模块：{section}"
        if not _section_update_has_content(section, proposed, removed_ids):
            return None, [], "未提供需要修改的模块内容"
        field_issue = _section_item_field_issue(section, proposed)
        if field_issue:
            return None, [], field_issue
        merged = merge_section_update(merged, section, proposed, removed_ids)

    if merged == (current_data or {}):
        return None, [], "模型没有生成实际内容变化，未创建待确认修改。"

    suggestions = _actual_change_suggestions(
        diff_base_data if diff_base_data is not None else current_data,
        merged,
    )
    return merged, suggestions, ""


# ---------------------------------------------------------------------------
# 跨轮暂存叠加与字段/条目级三方 Rebase
# ---------------------------------------------------------------------------


def _rebase_dict(
    base: dict[str, Any],
    pending: dict[str, Any],
    current: dict[str, Any],
    *,
    nested_dict_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """对象字段级三方合并：AI 改而用户未改则采纳 AI，冲突时用户手改胜出。"""
    result = deepcopy(current)
    keys = set(base) | set(pending) | set(current)
    for key in keys:
        in_b, in_p, in_c = key in base, key in pending, key in current
        b_val, p_val, c_val = base.get(key), pending.get(key), current.get(key)
        if (
            key in nested_dict_keys
            and (b_val is None or isinstance(b_val, dict))
            and isinstance(p_val, dict)
            and isinstance(c_val, dict)
        ):
            result[key] = _rebase_dict(b_val or {}, p_val, c_val)
            continue
        ai_changed = (in_p != in_b) or (p_val != b_val)
        if not ai_changed:
            continue
        user_changed = (in_c != in_b) or (c_val != b_val)
        if user_changed:
            continue
        if in_p:
            result[key] = deepcopy(p_val)
        else:
            result.pop(key, None)
    return result


def _item_id_of(item: Any) -> str | None:
    if isinstance(item, dict) and item.get("id") is not None and str(item.get("id")).strip():
        return str(item.get("id"))
    return None


def _rebase_list(
    section: str,
    base_list: list[Any],
    pending_list: list[Any],
    current_list: list[Any],
    *,
    nested_items_key: str | None = None,
) -> list[Any]:
    """列表按条目 id 做字段级三方合并；custom_sections 支持内层 items 递归合并。"""
    base_by_id = {iid: item for item in base_list if (iid := _item_id_of(item)) is not None}
    pending_by_id = {iid: item for item in pending_list if (iid := _item_id_of(item)) is not None}

    result: list[Any] = []
    used_ids: set[str] = set()

    for current_item in current_list:
        iid = _item_id_of(current_item)
        if iid is None:
            result.append(deepcopy(current_item))
            continue

        in_base = iid in base_by_id
        in_pending = iid in pending_by_id

        # AI 提议删除该条目：仅当用户期间未编辑该条时生效；用户改过则保留手改。
        if in_base and not in_pending:
            if current_item == base_by_id[iid]:
                continue
            result.append(deepcopy(current_item))
            used_ids.add(iid)
            continue

        if in_base and in_pending:
            b_item = base_by_id[iid]
            p_item = pending_by_id[iid]
            merged_item = _rebase_dict(b_item, p_item, current_item)
            if nested_items_key and (
                isinstance(b_item.get(nested_items_key), list)
                or isinstance(p_item.get(nested_items_key), list)
                or isinstance(current_item.get(nested_items_key), list)
            ):
                merged_item[nested_items_key] = _rebase_list(
                    "custom_item",
                    b_item.get(nested_items_key) if isinstance(b_item.get(nested_items_key), list) else [],
                    p_item.get(nested_items_key) if isinstance(p_item.get(nested_items_key), list) else [],
                    current_item.get(nested_items_key) if isinstance(current_item.get(nested_items_key), list) else [],
                )
            merged_item["id"] = current_item["id"]
            result.append(merged_item)
            used_ids.add(iid)
            continue

        # 用户期间新增的条目原样保留。
        result.append(deepcopy(current_item))
        used_ids.add(iid)

    # 追加 AI 新增的条目（id 不在 base 中，或未赋 id 的新子项）；若撞 id 则自动分配新 id 避免覆盖。
    next_n = 1
    for pending_item in pending_list:
        iid = _item_id_of(pending_item)
        if iid is not None and iid in base_by_id:
            continue
        if iid is None and pending_item in base_list:
            continue
        added = deepcopy(pending_item)
        if isinstance(added, dict) and (iid is None or iid in used_ids):
            while _section_item_id(section, next_n) in used_ids:
                next_n += 1
            added["id"] = _section_item_id(section, next_n)
            iid = added["id"]
        result.append(added)
        if iid is not None:
            used_ids.add(iid)

    return result


def rebase_pending_snapshot(
    base_data: dict[str, Any] | None,
    pending_data: dict[str, Any] | None,
    current_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """把基于 base_data 产出的 pending_data 变基到最新的 current_data 上（用户手改优先）。"""
    base = base_data or {}
    pending = pending_data or {}
    current = deepcopy(current_data or {})

    for section in _DICT_SECTION_KEYS:
        b_sec = base.get(section) if isinstance(base.get(section), dict) else {}
        p_sec = pending.get(section) if isinstance(pending.get(section), dict) else {}
        c_sec = current.get(section) if isinstance(current.get(section), dict) else {}
        if section not in pending and section not in current:
            continue
        nested = frozenset({"section_titles", "field_labels"}) if section == "layout" else frozenset()
        current[section] = _rebase_dict(b_sec, p_sec, c_sec, nested_dict_keys=nested)

    for section in _LIST_SECTION_KEYS:
        if section not in pending and section not in current:
            continue
        b_list = base.get(section) if isinstance(base.get(section), list) else []
        p_list = pending.get(section) if isinstance(pending.get(section), list) else []
        c_list = current.get(section) if isinstance(current.get(section), list) else []
        nested_key = "items" if section == "custom_sections" else None
        current[section] = _rebase_list(section, b_list, p_list, c_list, nested_items_key=nested_key)

    return current


def effective_pending_snapshot(
    pending_message: Any,
    resume: Any,
) -> tuple[dict[str, Any] | None, list[str]]:
    """计算一条 pending 消息相对当前简历的有效暂存快照与摘要；全撞车归零时返回 (None, [])。"""
    if pending_message is None:
        return None, []
    pending_data = getattr(pending_message, "optimized_resume_data", None)
    if not isinstance(pending_data, dict) or not pending_data:
        return None, []

    current = getattr(resume, "resume_data", None) or {}
    base_rev = getattr(pending_message, "base_revision", None)
    cur_rev = getattr(resume, "revision", None)
    base_data = getattr(pending_message, "base_resume_data", None)

    if base_rev is not None and cur_rev is not None and int(base_rev) == int(cur_rev):
        effective = deepcopy(pending_data)
    elif isinstance(base_data, dict):
        effective = rebase_pending_snapshot(base_data, pending_data, current)
    elif base_rev is None:
        # 兼容未写 base_revision 的轻量单测桩。
        effective = deepcopy(pending_data)
    else:
        return None, []

    if effective == current:
        return None, []
    suggestions = _actual_change_suggestions(current, effective)
    return effective, suggestions


def extract_pending_draft_diff(
    current_data: dict[str, Any] | None,
    pending_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """抽取 pending 相对 current 实际变化的局部字段与条目，供下一轮提示词展示暂存态。"""
    if not isinstance(pending_data, dict) or not pending_data:
        return {}
    current = current_data or {}
    diff: dict[str, Any] = {}

    for section in ("basics", "summary", "layout"):
        c_sec = current.get(section) if isinstance(current.get(section), dict) else {}
        p_sec = pending_data.get(section) if isinstance(pending_data.get(section), dict) else {}
        changed_fields = {key: value for key, value in p_sec.items() if c_sec.get(key) != value}
        if changed_fields:
            diff[section] = changed_fields

    for section in ("education", "skills", "work", "projects", "awards", "custom_sections"):
        c_list = current.get(section) if isinstance(current.get(section), list) else []
        p_list = pending_data.get(section) if isinstance(pending_data.get(section), list) else []
        if c_list == p_list:
            continue
        c_by_id = {iid: item for item in c_list if (iid := _item_id_of(item)) is not None}
        p_by_id = {iid: item for item in p_list if (iid := _item_id_of(item)) is not None}
        changed_items = [
            item
            for item in p_list
            if (iid := _item_id_of(item)) is None or c_by_id.get(iid) != item
        ]
        removed_ids = [iid for iid in c_by_id if iid not in p_by_id]
        entry: dict[str, Any] = {}
        if changed_items:
            entry["items"] = changed_items
        if removed_ids:
            entry["removed_ids"] = removed_ids
        if entry:
            diff[section] = entry

    return diff


def merge_pending_info_fragments(
    existing: list[dict[str, Any]] | None,
    incoming: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """合并两轮未保存的信息库提案并按内容去重，避免新回合覆盖旧提案。"""
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in [*(existing or []), *(incoming or [])]:
        if not isinstance(item, dict):
            continue
        key = json.dumps(
            {
                "kind": item.get("kind"),
                "title": item.get("title"),
                "payload": item.get("payload"),
                "fragment_id": item.get("fragment_id"),
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        if key in seen:
            continue
        seen.add(key)
        merged.append(deepcopy(item))
    return merged


def _actual_change_suggestions(
    current_data: dict[str, Any] | None,
    optimized_data: dict[str, Any] | None,
) -> list[str]:
    if not optimized_data:
        return []
    current = current_data or {}
    suggestions: list[str] = []
    for section in ("basics", "summary", "education", "skills", "work", "projects", "awards", "custom_sections"):
        if current.get(section) == optimized_data.get(section):
            continue
        label = SECTION_LABELS.get(section, "自定义模块")
        before = current.get(section)
        after = optimized_data.get(section)
        if section == "basics" and isinstance(before, dict) and isinstance(after, dict):
            basic_labels = {
                "name": "姓名", "title": "求职方向", "status": "当前状态", "phone": "电话",
                "email": "邮箱", "location": "所在城市", "expected_salary": "期望薪资",
                "highest_degree": "最高学历", "website": "个人网站", "github": "代码仓库",
            }
            changed = [basic_labels[key] for key in basic_labels if before.get(key) != after.get(key)]
            detail = "、".join(changed) if changed else "内容"
            suggestions.append(f"已修改：基本信息（{detail}）")
        elif isinstance(before, list) and isinstance(after, list):
            item_names = [
                str(item.get("name") or item.get("school") or item.get("company") or "").strip()
                for item in after
                if isinstance(item, dict)
            ]
            names = "、".join([name for name in item_names if name][:4])
            detail = f"{len(before)} 条变为 {len(after)} 条" + (f"：{names}" if names else "")
            suggestions.append(f"已修改：{label}（{detail}）")
        else:
            suggestions.append(f"已修改：{label}内容")
    before_layout = current.get("layout") if isinstance(current.get("layout"), dict) else {}
    after_layout = optimized_data.get("layout") if isinstance(optimized_data.get("layout"), dict) else {}
    if before_layout.get("section_order", []) != after_layout.get("section_order", []):
        suggestions.append("已修改：模块展示顺序")
    if before_layout.get("section_titles", {}) != after_layout.get("section_titles", {}):
        suggestions.append("已修改：模块标题")
    if before_layout.get("hidden_sections", []) != after_layout.get("hidden_sections", []):
        suggestions.append("已修改：模块显示状态")
    if before_layout.get("field_labels", {}) != after_layout.get("field_labels", {}):
        suggestions.append("已修改：字段显示名称")
    return suggestions


def _persist_resume_change(
    db: Session,
    user: User,
    resume: Resume,
    optimized_data: dict[str, Any],
    reason: str,
    expect_revision: int | None = None,
) -> dict[str, Any]:
    """Persist and verify one AI change before the assistant reports success."""
    before_data = deepcopy(resume.resume_data or {})
    next_data = deepcopy(_unwrap_resume_data(optimized_data))
    if next_data == before_data:
        raise AppException("本次方案没有产生实际内容变化，请重新生成修改", 400)
    # 暂存版本快照但不提交，确保 409 冲突时与简历写回一起回滚。
    stage_version(db, resume, reason or VERSION_REASON_AI, VERSION_SOURCE_AI)
    persist_resume_data(
        db,
        resume,
        next_data,
        source=VERSION_SOURCE_AI,
        expect_revision=expect_revision,
        user_id=user.id,
    )
    return deepcopy(resume.resume_data or {})


def _claim_pending_message(db: Session, message_id: int) -> bool:
    """把 pending 抢占成 applying；只有 rowcount==1 的调用方可以继续（防并发双写）。"""
    claimed = db.execute(
        update(AiChatMessage)
        .where(AiChatMessage.id == message_id, AiChatMessage.action_status == ACTION_PENDING)
        .values(action_status=ACTION_APPLYING, update_time=datetime.now())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return bool(claimed.rowcount)


def _release_claim(db: Session, message_id: int, status: str, *, commit: bool = True) -> None:
    """把 applying 落到终态（或退回 pending 允许重试）。"""
    values: dict[str, Any] = {"action_status": status, "update_time": datetime.now()}
    if status in (ACTION_APPLIED, ACTION_REJECTED):
        values["pending_info_fragments"] = None
        # 终态不再需要三方 rebase 基线，顺手清空释放 JSON 存储空间。
        values["base_resume_data"] = None
    db.execute(
        update(AiChatMessage)
        .where(AiChatMessage.id == message_id, AiChatMessage.action_status == ACTION_APPLYING)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if commit:
        db.commit()


def resolve_chat_change(
    db: Session,
    user: User,
    resume: Resume,
    message_id: int,
    action: str,
    merged_resume_data: dict[str, Any] | None = None,
    expect_revision: int | None = None,
) -> tuple[AiChatMessageOut, dict[str, Any] | None]:
    message = db.get(AiChatMessage, message_id)
    if (
        not message
        or message.user_id != user.id
        or message.resume_id != resume.id
        or message.role != "assistant"
    ):
        raise AppException("待确认修改不存在", 404)
    if message.action_status != ACTION_PENDING:
        raise AppException("这次修改已经处理过了", 409)
    newer_pending = db.scalar(
        select(func.max(AiChatMessage.id)).where(
            AiChatMessage.session_id == message.session_id,
            AiChatMessage.role == "assistant",
            AiChatMessage.action_status == ACTION_PENDING,
        )
    )
    if newer_pending and int(newer_pending) > int(message.id):
        raise AppException("已生成更新的修改方案，请处理最新那条", 409)

    if not _claim_pending_message(db, message.id):
        raise AppException("这次修改已经处理过了", 409)

    resume_data: dict[str, Any] | None = None
    try:
        if action == "apply":
            pending_fragments = getattr(message, "pending_info_fragments", None)
            had_fragments = bool(pending_fragments)
            if had_fragments:
                apply_proposals(db, user.id, pending_fragments, commit=False)
            if message.optimized_resume_data:
                if merged_resume_data is not None:
                    if not isinstance(merged_resume_data, dict) or not merged_resume_data:
                        raise AppException("提交的修改数据无效", 400)
                    pending_data: dict[str, Any] | None = _normalize_keeping_section_titles(
                        deepcopy(merged_resume_data), {"language": resume.language}
                    )
                else:
                    # 整包应用时自动按 base_revision / base_resume_data 三方 rebase，
                    # 防止期间用户手改的字段被旧快照覆盖，并统一走 schema 规范化。
                    pending_data, _ = effective_pending_snapshot(message, resume)
                    if pending_data is not None:
                        pending_data = _normalize_keeping_section_titles(
                            deepcopy(pending_data), {"language": resume.language}
                        )
                        if pending_data == (resume.resume_data or {}):
                            pending_data = None

                if pending_data is None:
                    # 所有 AI 改动均已被用户手改覆盖，不覆写简历：若有信息库条目则正常提交入库，否则标 rejected 结束卡片。
                    _release_claim(
                        db,
                        message.id,
                        ACTION_APPLIED if had_fragments else ACTION_REJECTED,
                        commit=False,
                    )
                    db.commit()
                else:
                    resume_data = _persist_resume_change(
                        db,
                        user,
                        resume,
                        pending_data,
                        VERSION_REASON_AI,
                        expect_revision=expect_revision,
                    )
                    db.execute(
                        update(AiChatMessage)
                        .where(
                            AiChatMessage.resume_id == resume.id,
                            AiChatMessage.user_id == user.id,
                            AiChatMessage.id != message.id,
                            AiChatMessage.action_status == ACTION_PENDING,
                            AiChatMessage.optimized_resume_data.is_not(None),
                        )
                        .values(action_status=ACTION_SUPERSEDED, update_time=datetime.now())
                        .execution_options(synchronize_session=False)
                    )
                    # 将 applying -> applied 与简历/片段写回合并在同一事务提交，消除半成功窗口。
                    _release_claim(db, message.id, ACTION_APPLIED, commit=False)
                    db.commit()
            elif had_fragments:
                _release_claim(db, message.id, ACTION_APPLIED, commit=False)
                db.commit()
            else:
                raise AppException("这次对话没有可写入的修改", 400)
        elif action == "reject":
            _release_claim(db, message.id, ACTION_REJECTED, commit=True)
        else:
            raise AppException("不支持的确认操作", 400)
    except Exception:
        db.rollback()
        _release_claim(db, message.id, ACTION_PENDING)
        raise

    db.refresh(message)
    # 先物化返回 DTO，防止旁路 commit/rollback 导致 message 过期重查甚至反向打挂主接口。
    result = _message_out(message)
    final_status = message.action_status or ""
    trace_id = getattr(message, "trace_id", None)
    turn_id = getattr(message, "turn_id", None)
    if final_status in (ACTION_APPLIED, ACTION_REJECTED):
        append_trace_feedback(
            db,
            user_id=user.id,
            trace_id=trace_id,
            turn_id=turn_id,
            source="decision",
            action=final_status,
        )
    return result, resume_data
