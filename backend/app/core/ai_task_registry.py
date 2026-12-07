"""AI 任务类型、对话子指令、点数流水类型与计费状态的单一事实源。

所有后端路由、计费规则、后台筛选元数据与 CSV 导出文案均从本模块派生；
跨语言侧（ai-service 的 TaskType / RESUME_SKILLS）由
``tests/test_cross_layer_contracts.py`` 直接校验一致性，避免多处硬编码漂移。

本模块保持零业务依赖（不 import SQLAlchemy / FastAPI / settings），供全项目安全引用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

TaskCategory = Literal["chat", "one_shot", "internal"]


@dataclass(frozen=True)
class FeatureSpec:
    key: str
    label: str
    # 看板/任务列表展示的全称（例如「对话 · 简历诊断」）。
    full_label: str


@dataclass(frozen=True)
class TaskTypeSpec:
    key: str
    label: str
    category: TaskCategory
    user_visible: bool
    billable: bool
    has_trace: bool
    features: tuple[FeatureSpec, ...] = ()


# 对话回合的子指令（与 ai-service/src/skills.ts 的 RESUME_SKILLS.id 对齐，chat 为自由交流）。
AI_CHAT_FEATURE_SPECS: tuple[FeatureSpec, ...] = (
    FeatureSpec("chat", "自由交流", "对话 · 自由交流"),
    FeatureSpec("diagnose", "简历诊断", "对话 · 简历诊断"),
    FeatureSpec("match", "JD 匹配", "对话 · JD 匹配"),
    FeatureSpec("optimize", "优化改写", "对话 · 优化改写"),
    FeatureSpec("translate", "翻译", "对话 · 翻译"),
    FeatureSpec("greeting", "开场白", "对话 · 开场白"),
)

AI_CHAT_FEATURES_BY_KEY: dict[str, FeatureSpec] = {
    spec.key: spec for spec in AI_CHAT_FEATURE_SPECS
}
AI_CHAT_FEATURE_KEYS: frozenset[str] = frozenset(AI_CHAT_FEATURES_BY_KEY.keys())

# 当前全部在用 AI 任务类型（清库后不会再写入已下线的单功能类型）。
AI_TASK_TYPE_SPECS: tuple[TaskTypeSpec, ...] = (
    TaskTypeSpec(
        key="ai_chat",
        label="简历对话",
        category="chat",
        user_visible=True,
        billable=True,
        has_trace=True,
        features=AI_CHAT_FEATURE_SPECS,
    ),
    TaskTypeSpec(
        key="generate_resume",
        label="AI 简历生成",
        category="one_shot",
        user_visible=True,
        billable=True,
        has_trace=False,
    ),
    TaskTypeSpec(
        key="import_resume",
        label="导入简历",
        category="one_shot",
        user_visible=True,
        billable=True,
        has_trace=False,
    ),
    TaskTypeSpec(
        key="chat_summary",
        label="上下文摘要",
        category="internal",
        user_visible=False,
        billable=False,
        has_trace=False,
    ),
)

AI_TASK_TYPES_BY_KEY: dict[str, TaskTypeSpec] = {
    spec.key: spec for spec in AI_TASK_TYPE_SPECS
}
ALL_TASK_TYPE_KEYS: frozenset[str] = frozenset(AI_TASK_TYPES_BY_KEY.keys())
ACTIVE_BILLABLE_TASK_TYPES: frozenset[str] = frozenset(
    spec.key for spec in AI_TASK_TYPE_SPECS if spec.billable
)
ONE_SHOT_BILLABLE_TASK_TYPES: frozenset[str] = frozenset(
    spec.key for spec in AI_TASK_TYPE_SPECS if spec.billable and spec.category == "one_shot"
)
INTERNAL_TASK_TYPES: frozenset[str] = frozenset(
    spec.key for spec in AI_TASK_TYPE_SPECS if not spec.user_visible
)

# 非 AI 消耗类的点数流水类型（充值、赠送、管理员操作）。
NON_AI_POINT_FEATURE_SPECS: tuple[tuple[str, str], ...] = (
    ("redeem", "兑换码充值"),
    ("signup_gift", "注册赠送"),
    ("admin_grant_all", "全员发放"),
    ("admin_grant_all_revoke", "全员发放撤回"),
    ("admin_adjust", "管理员调整"),
)
NON_AI_POINT_FEATURE_LABELS: dict[str, str] = dict(NON_AI_POINT_FEATURE_SPECS)

# 计费状态（ai_tasks.billing_status，与 status 正交）。
BILLING_STATUS_SPECS: tuple[tuple[str, str], ...] = (
    ("billed", "已结算"),
    ("unbilled", "未结算"),
    ("refunded", "已退款"),
    ("failed", "结算异常"),
    ("none", "不计费"),
    ("settling", "结算中"),
)
BILLING_STATUS_LABELS: dict[str, str] = dict(BILLING_STATUS_SPECS)

# 计费来源（平台模型 vs 用户自带 BYOK）。
BILLING_MODE_SPECS: tuple[tuple[str, str], ...] = (
    ("platform", "平台模型"),
    ("byok", "自带模型"),
)
BILLING_MODE_LABELS: dict[str, str] = dict(BILLING_MODE_SPECS)


def task_type_spec(task_type: str | None) -> TaskTypeSpec | None:
    if not task_type:
        return None
    return AI_TASK_TYPES_BY_KEY.get(task_type)


def task_type_label(task_type: str) -> str:
    spec = AI_TASK_TYPES_BY_KEY.get(task_type)
    return spec.label if spec else task_type


def chat_feature_label(feature: str | None, *, full: bool = True) -> str:
    spec = AI_CHAT_FEATURES_BY_KEY.get(feature or "")
    if spec:
        return spec.full_label if full else spec.label
    return task_type_label("ai_chat")


def task_display_label(task_type: str, feature: str | None = None) -> str:
    """任务行主展示文案：对话按子指令细分，其余取任务类型名。"""
    if task_type == "ai_chat":
        return chat_feature_label(feature, full=True)
    return task_type_label(task_type)


def point_feature_label(feature_type: str) -> str:
    """点数流水与用户账单共用的类型中文名。"""
    if feature_type in AI_TASK_TYPES_BY_KEY:
        return AI_TASK_TYPES_BY_KEY[feature_type].label
    return NON_AI_POINT_FEATURE_LABELS.get(feature_type, feature_type)


def breakdown_label(key: str) -> str:
    """数据看板「功能分布」行的展示名（聚合键可能是 task_type 或 ai_chat.feature）。"""
    if key in AI_TASK_TYPES_BY_KEY:
        return AI_TASK_TYPES_BY_KEY[key].label
    if key in AI_CHAT_FEATURES_BY_KEY:
        return AI_CHAT_FEATURES_BY_KEY[key].full_label
    return key


def billing_status_label(billing_status: str | None) -> str:
    if not billing_status:
        return ""
    return BILLING_STATUS_LABELS.get(billing_status, billing_status)


def billing_mode_label(billing_mode: str | None) -> str:
    if not billing_mode:
        return ""
    return BILLING_MODE_LABELS.get(billing_mode, billing_mode)


def resolve_task_billing_mode(input_data: dict[str, Any] | None, model_name: str | None = None) -> str:
    """统一判断任务计费来源：platform 或 byok。"""
    payload = input_data or {}
    raw_mode = str(payload.get("billing_mode") or "").strip().lower()
    if raw_mode in BILLING_MODE_LABELS:
        return raw_mode
    if payload.get("byok") is True:
        return "byok"
    for candidate in (payload.get("model"), model_name):
        text = str(candidate or "").strip().lower()
        if text.startswith("byok-") or text.startswith("byok/"):
            return "byok"
    return "platform"


def admin_ai_tasks_meta() -> dict[str, Any]:
    """管理后台「AI 任务」与「点数流水」共用的筛选元数据，新增任务类型无需改前端。"""
    point_features = [
        {"key": spec.key, "label": spec.label, "group": "ai"}
        for spec in AI_TASK_TYPE_SPECS
        if spec.billable
    ] + [
        {"key": key, "label": label, "group": "points"}
        for key, label in NON_AI_POINT_FEATURE_SPECS
    ]
    return {
        "task_types": [
            {
                "key": spec.key,
                "label": spec.label,
                "category": spec.category,
                "user_visible": spec.user_visible,
                "billable": spec.billable,
                "has_trace": spec.has_trace,
                "features": [
                    {"key": feat.key, "label": feat.label, "full_label": feat.full_label}
                    for feat in spec.features
                ],
            }
            for spec in AI_TASK_TYPE_SPECS
        ],
        "point_feature_types": point_features,
        "billing_statuses": [
            {"key": key, "label": label} for key, label in BILLING_STATUS_SPECS
        ],
        "billing_modes": [
            {"key": key, "label": label} for key, label in BILLING_MODE_SPECS
        ],
    }
