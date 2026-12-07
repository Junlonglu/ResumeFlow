import { computed, ref } from "vue"

import { getAdminAiTasksMetaApi, type AdminAiTasksMeta } from "@/api/admin"

/**
 * 兜底元数据：仅在 `/admin/ai-tasks/meta` 尚未加载或请求失败时使用，
 * 真正运行时由后端唯一注册表 `ai_task_registry.py` 下发，新增任务类型无需改前端。
 */
const FALLBACK_META: AdminAiTasksMeta = {
  task_types: [
    {
      key: "ai_chat",
      label: "简历对话",
      category: "chat",
      user_visible: true,
      billable: true,
      has_trace: true,
      features: [
        { key: "chat", label: "自由交流", full_label: "对话 · 自由交流" },
        { key: "diagnose", label: "简历诊断", full_label: "对话 · 简历诊断" },
        { key: "match", label: "JD 匹配", full_label: "对话 · JD 匹配" },
        { key: "optimize", label: "优化改写", full_label: "对话 · 优化改写" },
        { key: "translate", label: "翻译", full_label: "对话 · 翻译" },
        { key: "greeting", label: "开场白", full_label: "对话 · 开场白" },
      ],
    },
    { key: "generate_resume", label: "AI 简历生成", category: "one_shot", user_visible: true, billable: true, has_trace: false, features: [] },
    { key: "import_resume", label: "导入简历", category: "one_shot", user_visible: true, billable: true, has_trace: false, features: [] },
    { key: "chat_summary", label: "上下文摘要", category: "internal", user_visible: false, billable: false, has_trace: false, features: [] },
  ],
  point_feature_types: [
    { key: "ai_chat", label: "简历对话", group: "ai" },
    { key: "generate_resume", label: "AI 简历生成", group: "ai" },
    { key: "import_resume", label: "导入简历", group: "ai" },
    { key: "redeem", label: "兑换码充值", group: "points" },
    { key: "signup_gift", label: "注册赠送", group: "points" },
    { key: "admin_grant_all", label: "全员发放", group: "points" },
    { key: "admin_grant_all_revoke", label: "全员发放撤回", group: "points" },
    { key: "admin_adjust", label: "管理员调整", group: "points" },
  ],
  billing_statuses: [
    { key: "billed", label: "已结算" },
    { key: "unbilled", label: "未结算" },
    { key: "refunded", label: "已退款" },
    { key: "failed", label: "结算异常" },
    { key: "none", label: "不计费" },
    { key: "settling", label: "结算中" },
  ],
  billing_modes: [
    { key: "platform", label: "平台模型" },
    { key: "byok", label: "自带模型" },
  ],
}

/**
 * AI 任务与点数流水共用的筛选元数据加载器。
 *
 * 与 `useAdminModelFilter` 同模式：失败时安静退回兜底集合，不阻断主列表渲染；
 * 静态元数据在模块级共享缓存，后台切 Tab 不重复请求。
 */
const sharedMeta = ref<AdminAiTasksMeta>(FALLBACK_META)
let sharedLoaded = false
let inFlight: Promise<void> | null = null

export function resetAdminAiTasksMetaCache() {
  sharedMeta.value = FALLBACK_META
  sharedLoaded = false
  inFlight = null
}

export function useAdminAiTasksMeta() {
  const meta = sharedMeta

  const taskTypeOptions = computed(() => [
    { label: "全部 AI 任务", value: "" },
    ...meta.value.task_types.map((item) => ({
      label: item.category === "internal" ? `${item.label}（系统）` : item.label,
      value: item.key,
    })),
  ])

  const pointFeatureOptions = computed(() => [
    { label: "全部功能", value: "" },
    ...meta.value.point_feature_types.map((item) => ({
      label: item.label,
      value: item.key,
    })),
  ])

  const billingStatusOptions = computed(() => [
    { label: "全部计费状态", value: "" },
    ...meta.value.billing_statuses.map((item) => ({
      label: item.label,
      value: item.key,
    })),
  ])

  const billingModeOptions = computed(() => [
    { label: "全部计费来源", value: "" },
    ...meta.value.billing_modes.map((item) => ({
      label: item.label,
      value: item.key,
    })),
  ])

  function featuresForTaskType(taskType: string) {
    const found = meta.value.task_types.find((item) => item.key === taskType)
    if (!found || !found.features.length) return []
    return [
      { label: "全部指令", value: "" },
      ...found.features.map((feat) => ({ label: feat.label, value: feat.key })),
    ]
  }

  function hasTraceForTaskType(taskType: string): boolean {
    const found = meta.value.task_types.find((item) => item.key === taskType)
    return found ? found.has_trace : taskType === "ai_chat"
  }

  async function ensureLoaded() {
    if (sharedLoaded) return
    if (!inFlight) {
      inFlight = (async () => {
        try {
          const res = await getAdminAiTasksMetaApi()
          if (res && Array.isArray(res.task_types) && res.task_types.length) {
            sharedMeta.value = res
          }
          sharedLoaded = true
        } catch {
          // 元数据拉取失败时沿用兜底集合，不影响主表格加载。
        } finally {
          inFlight = null
        }
      })()
    }
    await inFlight
  }

  return {
    meta,
    taskTypeOptions,
    pointFeatureOptions,
    billingStatusOptions,
    billingModeOptions,
    featuresForTaskType,
    hasTraceForTaskType,
    ensureLoaded,
  }
}
