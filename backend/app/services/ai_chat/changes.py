from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.contracts import RESUME_TITLE_MAX
from app.core.exceptions import AppException
from app.core.resume_schema import normalize_resume_document
from app.core.template_config import normalize_template_config
from app.models.ai_chat import AiChatMessage
from app.models.resume import Resume
from app.models.user import User
from app.schemas.ai_chat import AiChatMessageOut
from app.schemas.resume import default_template_config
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
from app.services.pdf_export_service import delete_cached_pdfs
from app.services.resume_locale import normalize_resume_language
from app.services.resume_normalization import DEFAULT_FIELD_CONFIG
from app.services.resume_service import (
    VERSION_REASON_AI,
    VERSION_SOURCE_AI,
    persist_resume_data,
    stage_version,
)
from app.services.template_service import TEMPLATES

RESUME_META_KEY = "_meta"

# 与前端 ResumeEditor.vue::fitOnePageLayout 保持同一套两档收紧阈值。
FIT_ONE_PAGE_COMPACT: dict[str, int | float] = {
    "line_height": 1.38,
    "body_font_size": 12,
    "name_font_size": 24,
    "title_font_size": 15,
    "page_margin_top": 10,
    "page_margin_bottom": 10,
    "page_margin_left": 13,
    "page_margin_right": 13,
    "next_page_margin_top": 10,
    "next_page_margin_bottom": 10,
    "section_margin_top": 6,
    "section_margin_bottom": 6,
    "section_title_margin_bottom": 4,
}
FIT_ONE_PAGE_TIGHT: dict[str, int | float] = {
    "line_height": 1.25,
    "body_font_size": 11,
    "name_font_size": 22,
    "title_font_size": 14,
    "page_margin_top": 8,
    "page_margin_bottom": 8,
    "page_margin_left": 10,
    "page_margin_right": 10,
    "next_page_margin_top": 8,
    "next_page_margin_bottom": 8,
    "section_margin_top": 4,
    "section_margin_bottom": 4,
    "section_title_margin_bottom": 3,
}

TEMPLATE_NAME_BY_ID: dict[str, str] = {
    str(item["template_id"]): str(item["name"]) for item in TEMPLATES
}

STYLE_FIELD_LABELS: dict[str, str] = {
    "theme_color": "主题色",
    "bg_color": "背景色",
    "font_family": "字体",
    "name_font_size": "姓名字号",
    "name_font_color": "姓名颜色",
    "title_font_size": "标题字号",
    "title_font_color": "标题颜色",
    "body_font_size": "正文字号",
    "body_font_color": "正文颜色",
    "icon_color": "图标颜色",
    "header_icon_color": "页眉图标颜色",
    "line_height": "正文行高",
    "page_margin_top": "首页上边距",
    "page_margin_right": "右边距",
    "page_margin_bottom": "首页下边距",
    "page_margin_left": "左边距",
    "next_page_margin_top": "续页上边距",
    "next_page_margin_bottom": "续页下边距",
    "section_margin_top": "模块上间距",
    "section_margin_bottom": "模块下间距",
    "section_title_margin_bottom": "模块标题间距",
    "show_avatar": "头像显示",
    "avatar_position": "头像位置",
}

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
    "custom_item": "citem",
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


def extract_resume_meta(data: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """从快照中剥离内部 `_meta`（标题/语言/模板样式），返回 `(纯净 resume_data, meta_dict)`。"""
    cleaned = deepcopy(data or {})
    raw_meta = cleaned.pop(RESUME_META_KEY, None)
    meta = deepcopy(raw_meta) if isinstance(raw_meta, dict) and raw_meta else {}
    return cleaned, meta


def strip_resume_meta(data: dict[str, Any] | None) -> dict[str, Any]:
    cleaned, _ = extract_resume_meta(data)
    return cleaned


def resume_meta_snapshot(resume: Any) -> dict[str, Any]:
    """提取当前简历元信息与排版样式的标准化快照（用于三方 rebase 与同值去重）。"""
    template_id = str(getattr(resume, "template_id", "") or "classic")
    cfg = default_template_config(template_id)
    raw_cfg = getattr(resume, "template_config", None)
    if isinstance(raw_cfg, dict):
        cfg.update(normalize_template_config(raw_cfg))
    cfg["template_id"] = template_id
    return {
        "title": str(getattr(resume, "title", "") or ""),
        "language": normalize_resume_language(getattr(resume, "language", None)),
        "template_id": template_id,
        "template_config": cfg,
    }


def attach_base_meta(base_data: dict[str, Any] | None, resume: Any, *, when_meta_present: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回附带当前元信息基线 `_meta` 的 `base_resume_data` 副本（不污染传入原对象）。"""
    copy_data = deepcopy(base_data or {})
    if when_meta_present is None or (isinstance(when_meta_present.get(RESUME_META_KEY), dict) and when_meta_present[RESUME_META_KEY]):
        copy_data[RESUME_META_KEY] = resume_meta_snapshot(resume)
    return copy_data


def _diff_meta_against_current(meta_patch: dict[str, Any], current_meta: dict[str, Any]) -> dict[str, Any]:
    """从待确认 `_meta` 中裁剪掉已与真实简历一致的字段，仅保留真正产生变化的项。"""
    if not isinstance(meta_patch, dict) or not meta_patch:
        return {}
    pruned: dict[str, Any] = {}
    if isinstance(meta_patch.get("title"), str):
        title = meta_patch["title"].strip()[:RESUME_TITLE_MAX]
        if title and title != str(current_meta.get("title") or ""):
            pruned["title"] = title
    if isinstance(meta_patch.get("language"), str) and meta_patch["language"].strip():
        lang = normalize_resume_language(meta_patch["language"])
        if lang != normalize_resume_language(current_meta.get("language")):
            pruned["language"] = lang
    if isinstance(meta_patch.get("template_id"), str):
        tpl = meta_patch["template_id"].strip()
        if tpl in TEMPLATE_NAME_BY_ID and tpl != str(current_meta.get("template_id") or "classic"):
            pruned["template_id"] = tpl
    raw_cfg = meta_patch.get("template_config")
    if isinstance(raw_cfg, dict):
        sanitized = normalize_template_config(raw_cfg)
        if "icon_color" in sanitized and "header_icon_color" not in sanitized:
            sanitized["header_icon_color"] = sanitized["icon_color"]
        cur_cfg = current_meta.get("template_config") if isinstance(current_meta.get("template_config"), dict) else {}
        changed_cfg = {
            k: v
            for k, v in sanitized.items()
            if k != "template_id" and cur_cfg.get(k) != v
        }
        if changed_cfg:
            pruned["template_config"] = changed_cfg
    return pruned


def prune_redundant_meta(resume: Any, data: dict[str, Any]) -> dict[str, Any]:
    """裁剪快照中已与真实简历列一致的 `_meta` 键；若裁剪为空则移除 `_meta`。"""
    result = deepcopy(data or {})
    raw_meta = result.get(RESUME_META_KEY)
    if not isinstance(raw_meta, dict) or not raw_meta:
        result.pop(RESUME_META_KEY, None)
        return result
    pruned = _diff_meta_against_current(raw_meta, resume_meta_snapshot(resume))
    if pruned:
        result[RESUME_META_KEY] = pruned
    else:
        result.pop(RESUME_META_KEY, None)
    return result


def resolve_resume_meta_for_render(resume: Any, data: dict[str, Any] | None) -> tuple[dict[str, Any], str, dict[str, Any], str]:
    """剥离审阅草稿中的 `_meta`，以与落库同构的基线合并出渲染用的模板、样式与语言。"""
    clean_data, meta = extract_resume_meta(data)
    template_id = str(getattr(resume, "template_id", "") or "classic")
    language = normalize_resume_language(getattr(resume, "language", None))

    if isinstance(meta.get("language"), str) and meta["language"].strip():
        language = normalize_resume_language(meta["language"])
    if isinstance(meta.get("template_id"), str):
        candidate = meta["template_id"].strip()
        if candidate in TEMPLATE_NAME_BY_ID:
            template_id = candidate

    config = default_template_config(template_id)
    if isinstance(getattr(resume, "template_config", None), dict):
        config.update(normalize_template_config(resume.template_config))
    if isinstance(meta.get("template_config"), dict):
        sanitized = normalize_template_config(meta["template_config"])
        if "icon_color" in sanitized and "header_icon_color" not in sanitized:
            sanitized["header_icon_color"] = sanitized["icon_color"]
        config.update(sanitized)
    config["template_id"] = template_id
    return clean_data, template_id, config, language


def _normalize_keeping_section_titles(data: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """normalize_resume_data 但保留调用方的模块标题（避免翻译提案的标题被 locale 重置）。"""
    clean_in, meta_in = extract_resume_meta(data)
    titles_in = deepcopy((clean_in.get("layout") or {}).get("section_titles"))
    normalized = normalize_resume_document(clean_in, payload)
    if isinstance(titles_in, dict) and titles_in:
        normalized.setdefault("layout", {})["section_titles"] = {
            **normalized.get("layout", {}).get("section_titles", {}),
            **titles_in,
        }
    if meta_in:
        normalized[RESUME_META_KEY] = meta_in
    return normalized


def _unwrap_resume_data(value: dict[str, Any]) -> dict[str, Any]:
    """Remove occasional model response wrappers before persisting resume JSON."""
    candidate: Any = deepcopy(value)
    valid_keys = _RESUME_SECTION_KEYS | {RESUME_META_KEY}
    for _ in range(5):
        if not isinstance(candidate, dict):
            raise AppException("AI 修改结果不是有效的简历数据", 502)
        if valid_keys.intersection(candidate):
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


def _apply_item_order(items: list[Any], item_order: list[str] | None) -> list[Any]:
    """按指定 id 顺序重排列表条目；未列入的既有条目与新增条目顺序跟在末尾，绝不丢数据。"""
    if not isinstance(item_order, list) or not item_order:
        return items
    wanted = [str(item).strip() for item in item_order if item is not None and str(item).strip()]
    if not wanted:
        return items
    by_id: dict[str, list[Any]] = {}
    for entry in items:
        iid = _item_id_of(entry)
        if iid is not None:
            by_id.setdefault(iid, []).append(entry)
    ordered: list[Any] = []
    placed_ids: set[str] = set()
    for iid in wanted:
        if iid in placed_ids or iid not in by_id:
            continue
        ordered.extend(by_id[iid])
        placed_ids.add(iid)
    for entry in items:
        iid = _item_id_of(entry)
        if iid is not None and iid in placed_ids:
            continue
        ordered.append(entry)
    return ordered


def _merge_custom_section_patch(current_item: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """合并单个 custom_sections 模块：支持内层 items 按子条目 id 增量改/增/删/重排。"""
    merged_item = deepcopy(current_item)
    current_subitems = merged_item.get("items") if isinstance(merged_item.get("items"), list) else []
    removed_sub_ids = patch.get("removed_item_ids") if isinstance(patch.get("removed_item_ids"), list) else None
    sub_order = patch.get("item_order") if isinstance(patch.get("item_order"), list) else None

    for key, value in patch.items():
        if key in ("id", "items", "removed_item_ids", "item_order"):
            continue
        merged_item[key] = deepcopy(value)

    has_items_key = "items" in patch
    patch_items = patch.get("items") if isinstance(patch.get("items"), list) else None
    has_other_fields = any(key not in ("id", "items", "removed_item_ids", "item_order") for key in patch)
    if has_items_key or removed_sub_ids or sub_order:
        if has_items_key and patch_items == [] and not removed_sub_ids and not sub_order:
            # 仅当调用方只传 items: []（不伴随修改 title 等其它字段）时才视为显式清空子条目，
            # 防止模型改标题时顺手带出空 items: [] 误删全部子条目。
            if not has_other_fields:
                merged_item["items"] = []
        else:
            merged_item["items"] = _merge_list_section(
                "custom_item",
                current_subitems,
                patch_items if patch_items is not None else [],
                removed_sub_ids,
                item_order=sub_order,
            )
    return merged_item


def _merge_list_section(
    section: str,
    current: list,
    proposed: list,
    removed_ids: list[str] | None,
    *,
    item_order: list[str] | None = None,
) -> list:
    """按条目 id 就地合并列表模块，支持显式删除与 item_order 重排；未知 id 作为新条目追加并重编 id。"""
    if not isinstance(proposed, list):
        proposed = []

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
        if section == "custom_sections":
            result.append(_merge_custom_section_patch(item, patch))
        else:
            merged_item = deepcopy(item)
            for key, value in patch.items():
                if key == "id":
                    continue
                merged_item[key] = deepcopy(value)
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
        if section == "custom_sections":
            new_item.pop("removed_item_ids", None)
            new_item.pop("item_order", None)
            raw_sub = new_item.get("items")
            if isinstance(raw_sub, list):
                used_sub: set[str] = set()
                normalized_sub: list[dict[str, Any]] = []
                for sub_idx, sub in enumerate(raw_sub, start=1):
                    if not isinstance(sub, dict):
                        continue
                    entry = deepcopy(sub)
                    sid = str(entry.get("id") or "").strip()
                    if not sid or sid in used_sub:
                        k = sub_idx
                        while f"citem_{k}" in used_sub:
                            k += 1
                        sid = f"citem_{k}"
                    entry["id"] = sid
                    used_sub.add(sid)
                    normalized_sub.append(entry)
                new_item["items"] = normalized_sub
        while _section_item_id(section, next_n) in existing_ids:
            next_n += 1
        new_item["id"] = _section_item_id(section, next_n)
        existing_ids.add(new_item["id"])
        result.append(new_item)
    return _apply_item_order(result, item_order)


def _clamp_row(value: Any, fallback: int = 1) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(1, min(4, num))


def _coerce_order(value: Any, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return fallback


def _merge_basics_field_config(
    current_cfg: dict[str, Any],
    proposed_cfg: dict[str, Any],
) -> dict[str, Any]:
    """对 basics.field_config 做二级字段合并，保护未提及字段的 row/order/icon/label。"""
    merged = deepcopy(current_cfg) if isinstance(current_cfg, dict) else {}
    for key, patch in proposed_cfg.items():
        if key not in DEFAULT_FIELD_CONFIG or not isinstance(patch, dict):
            continue
        base_entry = deepcopy(merged.get(key) if isinstance(merged.get(key), dict) else DEFAULT_FIELD_CONFIG[key])
        if "row" in patch:
            base_entry["row"] = _clamp_row(patch["row"], int(base_entry.get("row", 1)))
        if "order" in patch:
            base_entry["order"] = _coerce_order(patch["order"], int(base_entry.get("order", 1)))
        if "label" in patch and isinstance(patch["label"], str) and patch["label"].strip():
            base_entry["label"] = patch["label"].strip()[:40]
        if "icon" in patch and isinstance(patch["icon"], str) and patch["icon"].strip():
            base_entry["icon"] = patch["icon"].strip()[:40]
        if "visible" in patch and isinstance(patch["visible"], bool):
            base_entry["visible"] = patch["visible"]
        merged[key] = base_entry
    return merged


def _merge_basics_custom_fields(
    current_fields: list[Any],
    proposed_fields: list[Any],
) -> list[dict[str, Any]]:
    """规范并合并 basics.custom_fields：支持新增/修改/删除/重排，补齐 id/row/order。"""
    existing_by_id: dict[str, dict[str, Any]] = {}
    existing_by_label: dict[str, dict[str, Any]] = {}
    for entry in current_fields or []:
        if not isinstance(entry, dict):
            continue
        eid = str(entry.get("id") or "").strip()
        elabel = str(entry.get("label") or "").strip()
        if eid:
            existing_by_id[eid] = entry
        if elabel and elabel not in existing_by_label:
            existing_by_label[elabel] = entry

    result: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for index, raw in enumerate(proposed_fields):
        if not isinstance(raw, dict):
            continue
        raw_id = str(raw.get("id") or "").strip()
        raw_label = str(raw.get("label") or "").strip()
        base = existing_by_id.get(raw_id) or (existing_by_label.get(raw_label) if raw_label else None)
        merged = deepcopy(base) if isinstance(base, dict) else {}
        for key in ("label", "value", "icon"):
            if key in raw and raw[key] is not None:
                merged[key] = str(raw[key]).strip()[:200]
        merged["row"] = _clamp_row(raw.get("row", merged.get("row", 1)), 1)
        merged["order"] = _coerce_order(raw.get("order", merged.get("order", 1000 + index)), 1000 + index)
        if not merged.get("icon"):
            merged["icon"] = "Info"
        if not str(merged.get("label") or "").strip() and not str(merged.get("value") or "").strip():
            continue
        fid = raw_id or str(merged.get("id") or "").strip()
        if not fid or fid in used_ids:
            n = index + 1
            while f"cf_{n}" in used_ids:
                n += 1
            fid = f"cf_{n}"
        merged["id"] = fid
        used_ids.add(fid)
        result.append(merged)
    return result


def _merge_layout_section(
    current_layout: dict[str, Any],
    proposed_layout: dict[str, Any],
    current_data: dict[str, Any],
) -> dict[str, Any]:
    """合并 layout：对二级字典做字段级合并，保护 basics 始终在首且不可隐藏。"""
    merged = deepcopy(current_layout) if isinstance(current_layout, dict) else {}
    for key, value in proposed_layout.items():
        if key == "section_titles" and isinstance(value, dict):
            titles = deepcopy(merged.get("section_titles")) if isinstance(merged.get("section_titles"), dict) else {}
            for sec_key, sec_title in value.items():
                if isinstance(sec_key, str) and sec_key.strip() and isinstance(sec_title, str) and sec_title.strip():
                    titles[sec_key.strip()] = sec_title.strip()[:60]
            merged["section_titles"] = titles
        elif key == "field_labels" and isinstance(value, dict):
            labels = deepcopy(merged.get("field_labels")) if isinstance(merged.get("field_labels"), dict) else {}
            for sec_key, sec_map in value.items():
                if not isinstance(sec_key, str) or not isinstance(sec_map, dict):
                    continue
                target = deepcopy(labels.get(sec_key)) if isinstance(labels.get(sec_key), dict) else {}
                for field_key, field_label in sec_map.items():
                    if not isinstance(field_key, str) or not field_key.strip():
                        continue
                    text = str(field_label or "").strip()[:40]
                    if text:
                        target[field_key.strip()] = text
                    else:
                        target.pop(field_key.strip(), None)
                if target:
                    labels[sec_key] = target
                else:
                    labels.pop(sec_key, None)
            merged["field_labels"] = labels
        elif key == "skills_options" and isinstance(value, dict):
            opts = deepcopy(merged.get("skills_options")) if isinstance(merged.get("skills_options"), dict) else {}
            for opt_key in ("show_keywords", "description_inline"):
                if opt_key in value and isinstance(value[opt_key], bool):
                    opts[opt_key] = value[opt_key]
            merged["skills_options"] = opts
        elif key == "hidden_sections" and isinstance(value, list):
            seen_hidden: list[str] = []
            for item in value:
                sec = str(item or "").strip()
                if sec and sec != "basics" and sec not in seen_hidden:
                    seen_hidden.append(sec)
            merged["hidden_sections"] = seen_hidden
        elif key == "section_order" and isinstance(value, list):
            custom_ids = [
                str(item.get("id"))
                for item in (current_data.get("custom_sections") or [])
                if isinstance(item, dict) and item.get("id")
            ]
            allowed = ["basics", "summary", "education", "skills", "work", "projects", "awards", *custom_ids]
            existing_order = merged.get("section_order") if isinstance(merged.get("section_order"), list) else allowed
            cleaned_order: list[str] = ["basics"]
            for item in value:
                sec = str(item or "").strip()
                if sec in allowed and sec != "basics" and sec not in cleaned_order:
                    cleaned_order.append(sec)
            # 保留未在提案里提及的现有模块，避免遗漏导致模块凭空丢失。
            for sec in existing_order:
                if sec in allowed and sec not in cleaned_order:
                    cleaned_order.append(sec)
            merged["section_order"] = cleaned_order
        else:
            merged[key] = deepcopy(value)
    return merged


def merge_section_update(
    current_data: dict[str, Any] | None,
    section: str,
    proposed: Any,
    removed_ids: list[str] | None = None,
    *,
    item_order: list[str] | None = None,
) -> dict[str, Any]:
    """将单模块增量改动合并到当前简历快照（对象模块字段级合并，列表模块按 id 合并与重排）。"""
    current = deepcopy(current_data or {})
    if section in _LIST_SECTION_KEYS:
        current_section = current.get(section)
        if not isinstance(current_section, list):
            current_section = deepcopy(current_section) if current_section is not None else []
            current[section] = current_section
        current[section] = _merge_list_section(
            section, current_section, proposed, removed_ids, item_order=item_order
        )
    elif section in _DICT_SECTION_KEYS:
        current_section = current.get(section)
        merged_section = deepcopy(current_section) if isinstance(current_section, dict) else {}
        if isinstance(proposed, dict):
            if section == "basics":
                for key, value in proposed.items():
                    if key == "field_config" and isinstance(value, dict):
                        merged_section["field_config"] = _merge_basics_field_config(
                            merged_section.get("field_config") or {}, value
                        )
                    elif key == "custom_fields" and isinstance(value, list):
                        merged_section["custom_fields"] = _merge_basics_custom_fields(
                            merged_section.get("custom_fields") or [], value
                        )
                    else:
                        merged_section[key] = deepcopy(value)
            elif section == "layout":
                merged_section = _merge_layout_section(merged_section, proposed, current)
            else:
                merged_section.update(deepcopy(proposed))
        current[section] = merged_section
    return current


def _has_non_empty_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(_has_non_empty_value(item) for item in value)
    if isinstance(value, dict):
        return any(_has_non_empty_value(item) for item in value.values())
    return bool(str(value).strip())


def _section_update_has_content(
    section: str,
    proposed: Any,
    removed_ids: list[str] | None,
    *,
    current_section: Any = None,
    item_order: list[str] | None = None,
) -> bool:
    if section in _LIST_SECTION_KEYS:
        if removed_ids:
            return True
        if isinstance(item_order, list) and any(str(item or "").strip() for item in item_order):
            return True
        if not isinstance(proposed, list) or not proposed:
            return False
        existing_ids = {
            str(item.get("id"))
            for item in (current_section if isinstance(current_section, list) else [])
            if isinstance(item, dict) and item.get("id") is not None
        }
        for item in proposed:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            non_id_keys = [key for key in item if key != "id"]
            if not non_id_keys:
                continue
            # 修改已有条目时允许显式清空字段（如 description: ""、highlights: []、removed_item_ids）；
            # 新增条目仍要求至少一个字段非空，避免凭空插入空白记录。
            if item_id is not None and str(item_id) in existing_ids:
                return True
            if any(_has_non_empty_value(item[key]) for key in non_id_keys):
                return True
        return False
    # 对象模块允许显式清空字段（如 {"expected_salary": ""} 或 {"hidden_sections": []}），
    # 是否产生实质变化交给 merged == current_data 兜底判断。
    return isinstance(proposed, dict) and len(proposed) > 0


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
        item_order = entry.get("item_order")
        if section not in _LIST_SECTION_KEYS and section not in _DICT_SECTION_KEYS:
            return None, [], f"不支持修改的简历模块：{section}"
        if not _section_update_has_content(
            section,
            proposed,
            removed_ids,
            current_section=merged.get(section),
            item_order=item_order,
        ):
            return None, [], "未提供需要修改的模块内容"
        field_issue = _section_item_field_issue(section, proposed)
        if field_issue:
            return None, [], field_issue
        merged = merge_section_update(merged, section, proposed, removed_ids, item_order=item_order)

    if merged == (current_data or {}):
        return None, [], "模型没有生成实际内容变化，未创建待确认修改。"

    suggestions = _actual_change_suggestions(
        diff_base_data if diff_base_data is not None else current_data,
        merged,
    )
    return merged, suggestions, ""


def apply_meta_and_style_update(
    current_data: dict[str, Any],
    real_resume: Any,
    *,
    meta: dict[str, Any] | None = None,
    style: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """校验并合并元信息（title/language）与模板样式（template_id/template_config/fit_one_page）到 `_meta`。"""
    next_data = deepcopy(current_data or {})
    existing_meta = deepcopy(next_data.get(RESUME_META_KEY)) if isinstance(next_data.get(RESUME_META_KEY), dict) else {}

    real_title = str(getattr(real_resume, "title", "") or "")
    real_language = normalize_resume_language(getattr(real_resume, "language", None))
    real_template_id = str(getattr(real_resume, "template_id", "") or "classic")
    real_config_base = default_template_config(real_template_id)
    real_config_raw = getattr(real_resume, "template_config", None)
    if isinstance(real_config_raw, dict):
        real_config_base.update(normalize_template_config(real_config_raw))
    real_config_base["template_id"] = real_template_id

    eff_title = str(existing_meta.get("title") or real_title)
    eff_language = normalize_resume_language(existing_meta.get("language") or real_language)
    eff_template_id = str(existing_meta.get("template_id") or real_template_id)
    eff_config = deepcopy(real_config_base)
    if isinstance(existing_meta.get("template_config"), dict):
        eff_config.update(normalize_template_config(existing_meta["template_config"]))
    eff_config["template_id"] = eff_template_id

    if isinstance(meta, dict):
        if "title" in meta and meta["title"] is not None:
            candidate_title = str(meta["title"]).strip()[:RESUME_TITLE_MAX]
            if not candidate_title:
                return current_data, "简历标题不能为空"
            eff_title = candidate_title
        if "language" in meta and meta["language"] is not None:
            raw_lang = str(meta["language"]).strip().lower()
            if raw_lang in ("zh", "zh-cn", "zh_cn", "cn", "中文"):
                eff_language = "zh-CN"
            elif raw_lang in ("en", "en-us", "en_us", "english", "英文"):
                eff_language = "en"
            else:
                return current_data, f"不支持的简历语言：{meta['language']}（可选 zh-CN / en）"

    if isinstance(style, dict):
        if "template_id" in style and style["template_id"] is not None:
            candidate_tpl = str(style["template_id"]).strip()
            if candidate_tpl not in TEMPLATE_NAME_BY_ID:
                valid = "、".join(TEMPLATE_NAME_BY_ID.keys())
                return current_data, f"不支持的模板 ID：{candidate_tpl}（可选：{valid}）"
            eff_template_id = candidate_tpl
            eff_config["template_id"] = candidate_tpl
        if style.get("fit_one_page") is True:
            def _apply_preset(preset: dict[str, int | float]) -> bool:
                changed = False
                for k, target in preset.items():
                    cur = eff_config.get(k, target)
                    if isinstance(cur, (int, float)) and not isinstance(cur, bool) and cur > target:
                        eff_config[k] = target
                        changed = True
                return changed

            if not _apply_preset(FIT_ONE_PAGE_COMPACT):
                _apply_preset(FIT_ONE_PAGE_TIGHT)
        raw_cfg = style.get("template_config")
        if raw_cfg is not None:
            if not isinstance(raw_cfg, dict):
                return current_data, "template_config 必须是对象"
            sanitized = normalize_template_config(raw_cfg)
            if raw_cfg and not sanitized:
                return current_data, "template_config 中没有合法的样式配置项（请检查颜色 #rrggbb、字号/间距数值范围或字体名）"
            if "icon_color" in sanitized and "header_icon_color" not in sanitized:
                sanitized["header_icon_color"] = sanitized["icon_color"]
            eff_config.update(sanitized)
            eff_config["template_id"] = eff_template_id

    next_meta: dict[str, Any] = {}
    if eff_title != real_title:
        next_meta["title"] = eff_title
    if eff_language != real_language:
        next_meta["language"] = eff_language
    if eff_template_id != real_template_id:
        next_meta["template_id"] = eff_template_id
    changed_cfg = {
        key: val
        for key, val in eff_config.items()
        if key != "template_id" and real_config_base.get(key) != val
    }
    if changed_cfg:
        next_meta["template_config"] = changed_cfg

    if next_meta:
        next_data[RESUME_META_KEY] = next_meta
    else:
        next_data.pop(RESUME_META_KEY, None)
    return next_data, ""


# ---------------------------------------------------------------------------
# 跨轮暂存叠加与字段/条目级三方 Rebase
# ---------------------------------------------------------------------------


def _rebase_dict(
    base: dict[str, Any],
    pending: dict[str, Any],
    current: dict[str, Any],
    *,
    nested_dict_keys: frozenset[str] = frozenset(),
    deep_dict_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """对象字段级三方合并：AI 改而用户未改则采纳 AI，冲突时用户手改胜出。"""
    result = deepcopy(current)
    keys = set(base) | set(pending) | set(current)
    for key in keys:
        in_b, in_p, in_c = key in base, key in pending, key in current
        b_val, p_val, c_val = base.get(key), pending.get(key), current.get(key)
        if (
            key in deep_dict_keys
            and (b_val is None or isinstance(b_val, dict))
            and isinstance(p_val, dict)
            and isinstance(c_val, dict)
        ):
            child_keys = frozenset(
                k
                for k in (set(b_val or {}) | set(p_val) | set(c_val))
                if isinstance(p_val.get(k), dict) and isinstance(c_val.get(k), dict)
            )
            result[key] = _rebase_dict(b_val or {}, p_val, c_val, nested_dict_keys=child_keys)
            continue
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

    # 若用户未调整既有条目的相对顺序而 AI 调整了，采纳 AI 的条目顺序。
    base_ids = [iid for item in base_list if (iid := _item_id_of(item)) is not None]
    pending_ids = [iid for item in pending_list if (iid := _item_id_of(item)) is not None]
    current_ids = [iid for item in current_list if (iid := _item_id_of(item)) is not None]
    shared_ids = set(base_ids) & set(pending_ids) & set(current_ids)
    if len(shared_ids) >= 2:
        base_rel = [iid for iid in base_ids if iid in shared_ids]
        pending_rel = [iid for iid in pending_ids if iid in shared_ids]
        current_rel = [iid for iid in current_ids if iid in shared_ids]
        if current_rel == base_rel and pending_rel != base_rel:
            result = _apply_item_order(result, pending_ids)

    return result


def rebase_pending_snapshot(
    base_data: dict[str, Any] | None,
    pending_data: dict[str, Any] | None,
    current_data: dict[str, Any] | None,
    *,
    current_meta: dict[str, Any] | None = None,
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
        if section == "layout":
            current[section] = _rebase_dict(
                b_sec,
                p_sec,
                c_sec,
                nested_dict_keys=frozenset({"section_titles", "skills_options"}),
                deep_dict_keys=frozenset({"field_labels"}),
            )
        elif section == "basics":
            current[section] = _rebase_dict(
                b_sec,
                p_sec,
                c_sec,
                deep_dict_keys=frozenset({"field_config"}),
            )
        else:
            current[section] = _rebase_dict(b_sec, p_sec, c_sec)

    for section in _LIST_SECTION_KEYS:
        if section not in pending and section not in current:
            continue
        b_list = base.get(section) if isinstance(base.get(section), list) else []
        p_list = pending.get(section) if isinstance(pending.get(section), list) else []
        c_list = current.get(section) if isinstance(current.get(section), list) else []
        nested_key = "items" if section == "custom_sections" else None
        current[section] = _rebase_list(section, b_list, p_list, c_list, nested_items_key=nested_key)

    pending_meta = pending.get(RESUME_META_KEY)
    if isinstance(pending_meta, dict) and pending_meta:
        b_meta = base.get(RESUME_META_KEY) if isinstance(base.get(RESUME_META_KEY), dict) else {}
        if isinstance(current_meta, dict) and current_meta:
            if b_meta:
                # 构造完整 pending 元信息（在基线元信息上叠加 pending 差量）再与当前真实列做三方合并，
                # 确保期间用户手改标题/语言/模板/样式胜出，且不相关改动可共存。
                p_full = deepcopy(b_meta)
                for key in ("title", "language", "template_id"):
                    if key in pending_meta and pending_meta[key] is not None:
                        p_full[key] = pending_meta[key]
                if isinstance(pending_meta.get("template_config"), dict):
                    p_cfg = deepcopy(p_full.get("template_config") if isinstance(p_full.get("template_config"), dict) else {})
                    p_cfg.update(normalize_template_config(pending_meta["template_config"]))
                    p_full["template_config"] = p_cfg
                merged_full = _rebase_dict(
                    b_meta,
                    p_full,
                    current_meta,
                    nested_dict_keys=frozenset({"template_config"}),
                )
                merged_meta = _diff_meta_against_current(merged_full, current_meta)
            else:
                # 兼容未落库基线 `_meta` 的旧暂存：至少剔除已与真实简历一致的项。
                merged_meta = _diff_meta_against_current(pending_meta, current_meta)
        else:
            c_meta = current.get(RESUME_META_KEY) if isinstance(current.get(RESUME_META_KEY), dict) else {}
            merged_meta = _rebase_dict(
                b_meta,
                pending_meta,
                c_meta,
                nested_dict_keys=frozenset({"template_config"}),
            )
        if merged_meta:
            current[RESUME_META_KEY] = merged_meta
        else:
            current.pop(RESUME_META_KEY, None)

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
    current_meta = resume_meta_snapshot(resume)

    if base_rev is not None and cur_rev is not None and int(base_rev) == int(cur_rev):
        effective = prune_redundant_meta(resume, pending_data)
    elif isinstance(base_data, dict):
        effective = rebase_pending_snapshot(base_data, pending_data, current, current_meta=current_meta)
    elif base_rev is None:
        # 兼容未写 base_revision 的轻量单测桩。
        effective = prune_redundant_meta(resume, pending_data)
    else:
        return None, []

    clean_eff, meta_eff = extract_resume_meta(effective)
    if clean_eff == current and not meta_eff:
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
        c_ids = [iid for item in c_list if (iid := _item_id_of(item)) is not None]
        p_ids = [iid for item in p_list if (iid := _item_id_of(item)) is not None]
        entry: dict[str, Any] = {}
        if changed_items:
            entry["items"] = changed_items
        if removed_ids:
            entry["removed_ids"] = removed_ids
        if p_ids != c_ids and len(p_ids) >= 2:
            entry["item_order"] = p_ids
        if entry:
            diff[section] = entry

    pending_meta = pending_data.get(RESUME_META_KEY)
    if isinstance(pending_meta, dict) and pending_meta:
        diff[RESUME_META_KEY] = deepcopy(pending_meta)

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
                "field_config": "字段顺序与排版", "custom_fields": "自定义字段",
            }
            changed = [basic_labels[key] for key in basic_labels if before.get(key) != after.get(key)]
            detail = "、".join(changed) if changed else "内容"
            suggestions.append(f"已修改：基本信息（{detail}）")
        elif isinstance(before, list) and isinstance(after, list):
            before_ids = [iid for item in before if (iid := _item_id_of(item)) is not None]
            after_ids = [iid for item in after if (iid := _item_id_of(item)) is not None]
            before_by_id = {iid: item for item in before if (iid := _item_id_of(item)) is not None}
            after_by_id = {iid: item for item in after if (iid := _item_id_of(item)) is not None}
            only_reordered = (
                len(before) == len(after)
                and before_ids != after_ids
                and set(before_ids) == set(after_ids)
                and all(before_by_id.get(iid) == after_by_id.get(iid) for iid in after_ids)
            )
            if only_reordered:
                suggestions.append(f"已修改：{label}（调整条目顺序）")
            else:
                item_names = [
                    str(item.get("name") or item.get("school") or item.get("company") or item.get("title") or "").strip()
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
    if before_layout.get("skills_options", {}) != after_layout.get("skills_options", {}):
        suggestions.append("已修改：技能展示方式")

    after_meta = optimized_data.get(RESUME_META_KEY) if isinstance(optimized_data.get(RESUME_META_KEY), dict) else {}
    before_meta = current.get(RESUME_META_KEY) if isinstance(current.get(RESUME_META_KEY), dict) else {}
    if after_meta.get("title") and after_meta.get("title") != before_meta.get("title"):
        suggestions.append(f"已修改：简历标题（{after_meta['title']}）")
    if after_meta.get("language") and after_meta.get("language") != before_meta.get("language"):
        lang_label = "英文" if str(after_meta["language"]).lower().startswith("en") else "中文"
        suggestions.append(f"已修改：简历语言（{lang_label}）")
    if after_meta.get("template_id") and after_meta.get("template_id") != before_meta.get("template_id"):
        tpl_id = str(after_meta["template_id"])
        tpl_name = TEMPLATE_NAME_BY_ID.get(tpl_id, tpl_id)
        suggestions.append(f"已修改：简历模板（{tpl_name}）")
    if (
        isinstance(after_meta.get("template_config"), dict)
        and after_meta.get("template_config") != before_meta.get("template_config")
    ):
        changed_style_keys = [
            STYLE_FIELD_LABELS.get(key, key)
            for key in after_meta["template_config"]
            if key != "template_id"
        ]
        detail = "、".join(changed_style_keys[:4]) + ("等" if len(changed_style_keys) > 4 else "")
        suggestions.append(f"已修改：排版样式（{detail or '样式参数'}）")
    return suggestions


def _meta_update_values(resume: Resume, meta_patch: dict[str, Any]) -> dict[str, Any]:
    """把待确认快照里的 `_meta` 转成安全的 Resume 列更新字典。"""
    if not isinstance(meta_patch, dict) or not meta_patch:
        return {}
    values: dict[str, Any] = {}
    if isinstance(meta_patch.get("title"), str):
        title = meta_patch["title"].strip()[:RESUME_TITLE_MAX]
        if title and title != (resume.title or ""):
            values["title"] = title
    if isinstance(meta_patch.get("language"), str) and meta_patch["language"].strip():
        language = normalize_resume_language(meta_patch["language"])
        if language != normalize_resume_language(resume.language):
            values["language"] = language

    target_template_id = resume.template_id or "classic"
    template_changed = False
    if isinstance(meta_patch.get("template_id"), str):
        candidate_tpl = meta_patch["template_id"].strip()
        if candidate_tpl in TEMPLATE_NAME_BY_ID and candidate_tpl != target_template_id:
            target_template_id = candidate_tpl
            values["template_id"] = candidate_tpl
            template_changed = True

    raw_cfg_patch = meta_patch.get("template_config")
    if template_changed or isinstance(raw_cfg_patch, dict):
        merged_cfg = default_template_config(target_template_id)
        if isinstance(resume.template_config, dict):
            merged_cfg.update(normalize_template_config(resume.template_config))
        if isinstance(raw_cfg_patch, dict):
            sanitized_patch = normalize_template_config(raw_cfg_patch)
            if "icon_color" in sanitized_patch and "header_icon_color" not in sanitized_patch:
                sanitized_patch["header_icon_color"] = sanitized_patch["icon_color"]
            merged_cfg.update(sanitized_patch)
        merged_cfg["template_id"] = target_template_id
        if merged_cfg != (resume.template_config or {}):
            values["template_config"] = merged_cfg

    return values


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
    unwrapped = deepcopy(_unwrap_resume_data(optimized_data))
    next_data, meta_patch = extract_resume_meta(unwrapped)
    meta_values = _meta_update_values(resume, meta_patch)
    data_changed = next_data != before_data
    if not data_changed and not meta_values:
        raise AppException("本次方案没有产生实际内容变化，请重新生成修改", 400)
    # 暂存版本快照但不提交，确保 409 冲突时与简历写回一起回滚。
    stage_version(db, resume, reason or VERSION_REASON_AI, VERSION_SOURCE_AI)
    persist_resume_data(
        db,
        resume,
        next_data if data_changed else None,
        source=VERSION_SOURCE_AI,
        expect_revision=expect_revision,
        user_id=user.id,
        values=meta_values or None,
    )
    if any(key in meta_values for key in ("template_id", "template_config", "language")):
        delete_cached_pdfs(resume.id)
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
                    next_lang = (
                        (merged_resume_data.get(RESUME_META_KEY) or {}).get("language")
                        if isinstance(merged_resume_data.get(RESUME_META_KEY), dict)
                        else None
                    ) or resume.language
                    pending_data: dict[str, Any] | None = _normalize_keeping_section_titles(
                        deepcopy(merged_resume_data), {"language": next_lang}
                    )
                else:
                    # 整包应用时自动按 base_revision / base_resume_data 三方 rebase，
                    # 防止期间用户手改的字段被旧快照覆盖，并统一走 schema 规范化。
                    pending_data, _ = effective_pending_snapshot(message, resume)
                    if pending_data is not None:
                        next_lang = (
                            (pending_data.get(RESUME_META_KEY) or {}).get("language")
                            if isinstance(pending_data.get(RESUME_META_KEY), dict)
                            else None
                        ) or resume.language
                        pending_data = _normalize_keeping_section_titles(
                            deepcopy(pending_data), {"language": next_lang}
                        )
                        clean_pending, meta_pending = extract_resume_meta(pending_data)
                        if clean_pending == (resume.resume_data or {}) and not _meta_update_values(resume, meta_pending):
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
