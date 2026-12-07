"""零 token 确定性简历体检与版面呈现上下文。

规则检查结果与当前模板/样式/页数一并作为只读上下文注入 Agent：
- 消除模型靠肉眼猜格式与分页的盲区；
- 仅在发现真实问题时产出精简告警（最多 8 条），无告警时不占上下文。
"""
from __future__ import annotations

import re
from typing import Any

from app.core.template_config import normalize_template_config
from app.schemas.resume import default_template_config
from app.services.ai_chat.changes import TEMPLATE_NAME_BY_ID
from app.services.resume_locale import normalize_resume_language
from app.services.template_service import TEMPLATES

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DATE_DOT_RE = re.compile(r"^\d{4}\.\d{2}$")
_DATE_DASH_RE = re.compile(r"^\d{4}-\d{1,2}$")
_DATE_SLASH_RE = re.compile(r"^\d{4}/\d{1,2}$")
_DATE_PRESENT_RE = re.compile(r"^(至今|现在|present|current|now)$", re.IGNORECASE)
_METRIC_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|倍|万|千|亿|人|次|个|ms|s|秒|小时|天|月|年|k|w|m|qps|tps|\+)", re.IGNORECASE)
_WEAK_VERBS_RE = re.compile(r"(负责|参与|协助|配合|熟练掌握|精通各类|了解|熟悉)")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

_LIST_SECTION_LABELS: dict[str, str] = {
    "education": "教育经历",
    "skills": "专业技能",
    "work": "工作经历",
    "projects": "项目经历",
    "awards": "荣誉奖项",
}

_SUMMARY_STYLE_KEYS = (
    "font_family",
    "theme_color",
    "name_font_size",
    "title_font_size",
    "body_font_size",
    "line_height",
    "page_margin_top",
    "page_margin_bottom",
    "page_margin_left",
    "page_margin_right",
    "section_margin_top",
    "section_margin_bottom",
    "show_avatar",
    "avatar_position",
)


def _strip_html(text: Any) -> str:
    return _HTML_TAG_RE.sub("", str(text or "")).strip()


def _extract_page_count(client_meta: dict[str, Any] | None) -> int | None:
    if not isinstance(client_meta, dict):
        return None
    raw = client_meta.get("page_count")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        count = int(raw)
    except (TypeError, ValueError):
        return None
    return count if 1 <= count <= 20 else None


def run_resume_diagnostics(
    resume_data: dict[str, Any] | None,
    *,
    language: str | None = None,
    page_count: int | None = None,
) -> list[str]:
    """对简历做确定性规则体检，返回最多 8 条高价值提示。"""
    data = resume_data if isinstance(resume_data, dict) else {}
    layout = data.get("layout") if isinstance(data.get("layout"), dict) else {}
    hidden = {str(item) for item in (layout.get("hidden_sections") or []) if item}
    issues: list[str] = []

    if page_count is not None and page_count > 1:
        issues.append(
            f"版面已超出 1 页（当前渲染为 {page_count} 页）；若目标为一页简历，可精简低相关条目或调整样式（fit_one_page / 行高 / 页边距）。"
        )

    basics = data.get("basics") if isinstance(data.get("basics"), dict) else {}
    missing_basics: list[str] = []
    if not _strip_html(basics.get("name")):
        missing_basics.append("姓名")
    if not _strip_html(basics.get("title")):
        missing_basics.append("求职方向")
    if not _strip_html(basics.get("phone")) and not _strip_html(basics.get("email")):
        missing_basics.append("电话或邮箱")
    if missing_basics:
        issues.append(f"基本信息缺少关键项：{'、'.join(missing_basics)}。")

    empty_visible: list[str] = []
    for key, label in _LIST_SECTION_LABELS.items():
        if key in hidden:
            continue
        entries = data.get(key)
        if not isinstance(entries, list) or len(entries) == 0:
            empty_visible.append(f"{label}({key})")
    if empty_visible:
        issues.append(f"存在空模块未隐藏：{'、'.join(empty_visible[:4])}。")

    date_formats: set[str] = set()
    non_standard_dates: list[str] = []
    for sec in ("education", "work", "projects", "awards"):
        if sec in hidden:
            continue
        for item in data.get(sec) or []:
            if not isinstance(item, dict):
                continue
            for key in ("start_date", "end_date", "date"):
                raw = _strip_html(item.get(key))
                if not raw or _DATE_PRESENT_RE.match(raw):
                    continue
                if _DATE_DOT_RE.match(raw):
                    date_formats.add("YYYY.MM")
                elif _DATE_DASH_RE.match(raw):
                    date_formats.add("YYYY-MM")
                    non_standard_dates.append(raw)
                elif _DATE_SLASH_RE.match(raw):
                    date_formats.add("YYYY/MM")
                    non_standard_dates.append(raw)
                else:
                    non_standard_dates.append(raw)
    if len(date_formats) > 1 or non_standard_dates:
        samples = "、".join(dict.fromkeys(non_standard_dates[:3]))
        if len(date_formats) > 1:
            issues.append(f"日期格式混用（{' / '.join(sorted(date_formats))}），建议统一为 YYYY.MM。")
        elif samples:
            issues.append(f"存在非标准日期写法（{samples}），建议统一为 YYYY.MM。")

    long_highlights = 0
    dense_desc_entries: list[str] = []
    no_metric_entries: list[str] = []
    weak_verb_hits = 0
    corpus_parts: list[str] = [_strip_html((data.get("summary") or {}).get("content") if isinstance(data.get("summary"), dict) else "")]

    for sec in ("work", "projects"):
        if sec in hidden:
            continue
        for item in data.get(sec) or []:
            if not isinstance(item, dict):
                continue
            title = _strip_html(item.get("company") or item.get("name")) or item.get("id") or sec
            desc = _strip_html(item.get("description"))
            highlights = [
                _strip_html(h)
                for h in (item.get("highlights") if isinstance(item.get("highlights"), list) else [])
                if _strip_html(h)
            ]
            combined = "\n".join([desc, *highlights]).strip()
            if not combined:
                continue
            corpus_parts.append(combined)
            weak_verb_hits += len(_WEAK_VERBS_RE.findall(combined))
            if not highlights and len(desc) >= 160:
                dense_desc_entries.append(str(title))
            for h in highlights:
                if len(h) > 85:
                    long_highlights += 1
            if not _METRIC_RE.search(combined):
                no_metric_entries.append(str(title))

    if dense_desc_entries:
        issues.append(f"以下经历正文过长且未拆分亮点（highlights）：{'、'.join(dense_desc_entries[:3])}。")
    if long_highlights > 0:
        issues.append(f"有 {long_highlights} 条亮点超过 85 字，建议压缩为一句话成果以利扫读。")
    if no_metric_entries:
        issues.append(f"以下经历缺少量化数字/规模结果：{'、'.join(no_metric_entries[:3])}（勿编造，缺数据时先用 ask_user 核实）。")
    if weak_verb_hits >= 5:
        issues.append(f"弱动词/空话（负责/参与/熟悉等）出现 {weak_verb_hits} 次，建议改用具体动作与结果表达。")

    corpus = " ".join(corpus_parts)
    if len(corpus) >= 60 and language:
        norm_lang = normalize_resume_language(language)
        cjk = len(_CJK_CHAR_RE.findall(corpus))
        ascii_letters = len(_ASCII_LETTER_RE.findall(corpus))
        total_alpha = cjk + ascii_letters
        if total_alpha >= 40:
            en_ratio = ascii_letters / total_alpha
            if norm_lang == "zh-CN" and en_ratio >= 0.78 and cjk < 15:
                issues.append("正文以英文为主但简历语言设置仍为 zh-CN，可同步将 meta.language 切换为 en。")
            elif norm_lang == "en" and cjk >= 25 and en_ratio < 0.4:
                issues.append("正文以中文为主但简历语言设置仍为 en，可同步将 meta.language 切换为 zh-CN。")

    return issues[:8]


def build_resume_presentation_context(
    resume: Any,
    client_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装注入 Agent 的只读版面、模板样式与确定性体检上下文。"""
    template_id = str(getattr(resume, "template_id", "") or "classic")
    language = normalize_resume_language(getattr(resume, "language", None))
    merged_cfg = default_template_config(template_id)
    raw_cfg = getattr(resume, "template_config", None)
    if isinstance(raw_cfg, dict):
        merged_cfg.update(normalize_template_config(raw_cfg))
    summary_cfg = {key: merged_cfg[key] for key in _SUMMARY_STYLE_KEYS if key in merged_cfg}
    page_count = _extract_page_count(client_meta)
    diagnostics = run_resume_diagnostics(
        getattr(resume, "resume_data", None),
        language=language,
        page_count=page_count,
    )
    available_templates = [
        f"{item['template_id']}({item['name']}/{item['category']})"
        for item in TEMPLATES
    ]
    payload: dict[str, Any] = {
        "language": language,
        "template_id": template_id,
        "template_name": TEMPLATE_NAME_BY_ID.get(template_id, template_id),
        "template_config": summary_cfg,
        "available_templates": available_templates,
    }
    if page_count is not None:
        payload["page_count"] = page_count
    if diagnostics:
        payload["diagnostics"] = diagnostics
    return payload
