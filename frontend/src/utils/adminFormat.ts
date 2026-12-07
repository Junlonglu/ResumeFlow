/**
 * 管理后台的展示型格式化。
 *
 * 这些函数原来只长在 `Admin.vue` 里，抽面板时必须共用同一份：`statusClass` 的
 * 颜色档位、`statusText` 的文案一旦各写一遍，同一个状态在两个面板里就会显示成
 * 不同颜色和不同措辞。
 */
import type { AdminAiTask } from "@/api/admin"

export function formatDate(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" }).format(new Date(value))
}

export function formatNumber(value?: number): string {
  return Number(value || 0).toLocaleString()
}

export function formatCurrency(value?: number): string {
  return `¥${Number(value || 0).toFixed(2)}`
}

export function formatTokenNumber(value?: number): string {
  const num = Number(value || 0)
  if (num >= 1000000) {
    return (num / 1000000).toFixed(2) + "M"
  }
  if (num >= 1000) {
    return (num / 1000).toFixed(2) + "K"
  }
  return num.toString()
}

/** 耗时（毫秒）→ 可读文本：不足 1 秒给毫秒，超过给一位小数秒。 */
export function formatMs(value?: number | null): string {
  if (value === null || value === undefined) return "—"
  return value < 1000 ? `${value}ms` : `${(value / 1000).toFixed(1)}s`
}

/** 美元金额：成本估算常是几百到几千分之一美元，小于 1 美元时给四位小数。 */
export function formatUsd(value?: number): string {
  const num = Number(value || 0)
  return `$${num < 1 ? num.toFixed(4) : num.toFixed(2)}`
}

/** 字节数 → GB/MB：存储占用只需要两位有效量级。 */
export function formatBytes(value?: number): string {
  const num = Number(value || 0)
  if (num >= 1024 ** 3) return `${(num / 1024 ** 3).toFixed(2)} GB`
  if (num >= 1024 ** 2) return `${(num / 1024 ** 2).toFixed(1)} MB`
  if (num >= 1024) return `${(num / 1024).toFixed(1)} KB`
  return `${num} B`
}

/** 环比百分比；无基数（上一窗口为 0）时给「—」，持平给「持平」。 */
export function formatDeltaPct(delta?: number | null): string {
  if (delta === null || delta === undefined) return "—"
  if (delta > 0) return `↑${delta}%`
  if (delta < 0) return `↓${Math.abs(delta)}%`
  return "持平"
}

/**
 * 环比涨跌的颜色：涨用 emerald、跌用 red。
 *
 * `inverted` 用于「越少越好」的指标（失败数），涨了才是坏消息。
 */
export function deltaToneClass(delta?: number | null, inverted = false): string {
  if (!delta) return "text-zinc-400"
  const good = inverted ? delta < 0 : delta > 0
  return good ? "text-emerald-600" : "text-red-600"
}

export function tokenUsage(item: AdminAiTask): { total: number; input: number; output: number } {
  const usage = item.input_data?.token_usage
  const total = Number(usage?.total_tokens ?? item.tokens_used ?? 0)
  const input = Number(usage?.input_tokens || item.input_data?.request_input_tokens || 0)
  const output = Number(usage?.output_tokens ?? Math.max(total - input, 0))
  return { total, input, output }
}

export function modelDisplay(item: {
  model_name?: string | null
  model_config_name?: string | null
  model_raw_name?: string | null
}): { display: string; raw: string } {
  const display = item.model_name || item.model_config_name || item.model_raw_name || ""
  const raw = item.model_raw_name && item.model_raw_name !== display ? item.model_raw_name : ""
  return { display, raw }
}

/**
 * 模型列的第二行：只在两个名字确实不同源时才给。
 *
 * 配置名常常就是上游名去掉 vendor 前缀（`deepseek/deepseek-v4-flash` ↔
 * `deepseek-v4-flash`），两行并排只是同一串字符被截两遍，反而挤掉列宽。
 * 但「友好名 vs 精确版本号」（`Claude Sonnet 4.5` ↔ `claude-sonnet-4-5-20250929`）
 * 携带的是不同信息，不能因为一方包含另一方就吞掉。
 */
export function modelSecondaryText(item: {
  model_name?: string | null
  model_config_name?: string | null
  model_raw_name?: string | null
}): string {
  const { display, raw } = modelDisplay(item)
  if (!raw || !display) return raw
  const normalize = (value: string) => value.toLowerCase().replace(/[^a-z0-9]/g, "")
  const bare = raw.includes("/") ? raw.slice(raw.lastIndexOf("/") + 1) : raw
  return normalize(bare) === normalize(display) ? "" : raw
}

export function statusText(value: string): string {
  return (
    { active: "正常", disabled: "已停用", success: "成功", failed: "失败", pending: "处理中" } as Record<string, string>
  )[value] || value
}

export function taskTypeText(value: string): string {
  return ({
    ai_chat: "简历对话",
    generate_resume: "AI 简历生成",
    import_resume: "导入简历",
    chat_summary: "上下文摘要",
  } as Record<string, string>)[value] || value
}

/** 对话回合的子指令文案兜底（后端 `task_label` 缺失时使用）。 */
const FEATURE_LABELS: Record<string, string> = {
  diagnose: "对话 · 简历诊断",
  match: "对话 · JD 匹配",
  optimize: "对话 · 优化改写",
  translate: "对话 · 翻译",
  greeting: "对话 · 开场白",
  chat: "对话 · 自由交流",
}

/** 对话回合（ai_chat）按 feature 显示具体指令；未指定时回退「简历对话」。 */
export function featureText(value?: string | null): string {
  return FEATURE_LABELS[value || ""] || "简历对话"
}

/**
 * 看板「功能分布」行的文案兜底（后端 `ai_breakdown[].label` 已直接给中文，缺失时走此处）。
 */
export function aiBreakdownLabel(key: string): string {
  const taskLabel = taskTypeText(key)
  if (taskLabel !== key) return taskLabel
  return FEATURE_LABELS[key] || key
}

export function billingStatusText(value?: string | null): string {
  if (!value) return "—"
  return ({
    billed: "已结算",
    unbilled: "未结算",
    refunded: "已退款",
    failed: "结算异常",
    none: "不计费",
    settling: "结算中",
  } as Record<string, string>)[value] || value
}

export function billingStatusClass(value?: string | null): string {
  if (value === "billed" || value === "none") return "bg-zinc-100 text-zinc-600 ring-zinc-200"
  if (value === "refunded") return "bg-blue-50 text-blue-700 ring-blue-600/20"
  if (value === "failed") return "bg-red-50 text-red-700 ring-red-600/20"
  return "bg-amber-50 text-amber-700 ring-amber-600/20"
}

export function billingModeText(value?: string | null): string {
  if (value === "byok") return "自带模型"
  if (value === "platform") return "平台模型"
  return value || "—"
}

/** Agent 内置工具中文展示名（看板质量分布与任务轨迹详情共用）。 */
export const AI_TOOL_LABELS: Record<string, string> = {
  update_resume: "修改简历",
  ask_user: "补充信息",
  search_library: "检索信息库",
  save_library: "整理到信息库",
  use_skill: "加载技能",
  web_search: "联网搜索",
}

export function aiToolNameText(name?: string | null): string {
  if (!name) return "工具"
  return AI_TOOL_LABELS[name] || name
}

export function feedbackStatusText(value: string): string {
  return ({ open: "待处理", processing: "处理中", resolved: "已解决", closed: "已关闭" } as Record<string, string>)[value] || value
}

/** AI 任务列表的「AI 功能」列：优先读后端下发的 `task_label`，兜底按本地映射解析。 */
export function aiTaskFeatureText(item: AdminAiTask): string {
  if (item.task_label) return item.task_label
  return item.task_type === "ai_chat" ? featureText(item.feature) : taskTypeText(item.task_type)
}

/** AI 任务列表的副行信息：工具步数与多槽位标记，不写特定任务的硬编码分支。 */
export function aiTaskModuleText(item: AdminAiTask): string {
  const parts: string[] = []
  if (item.input_data?.tool_calls) parts.push(`${item.input_data.tool_calls} 步工具`)
  if (item.turn_slot && item.turn_slot > 0) parts.push(`槽位 #${item.turn_slot}`)
  return parts.length ? parts.join(" · ") : "—"
}

/**
 * AI 任务关联的简历文案。
 *
 * 简历删掉后 `resume_id` 还在、标题 join 不到，裸 ID 对运营没有意义，
 * 所以明确写成「已删除的简历 #N」，方便客诉时回溯。
 */
export function aiTaskResumeText(item: Pick<AdminAiTask, "resume_id" | "resume_title">): string {
  if (item.resume_title) return item.resume_title
  if (item.resume_id) return `已删除的简历 #${item.resume_id}`
  return "无关联简历"
}

export function statusClass(value: string): string {
  if (["active", "success"].includes(value)) return "bg-emerald-50 text-emerald-700 ring-emerald-600/20"
  if (["disabled", "failed"].includes(value)) return "bg-red-50 text-red-700 ring-red-600/20"
  return "bg-amber-50 text-amber-700 ring-amber-600/20"
}

/**
 * 反馈状态 → 胶囊色档。
 *
 * 反馈状态和后端通用状态不同名（`open`/`processing` 后端没有），所以要先折叠再
 * 交给 `statusClass`。这段折叠原来在列表行与处理弹窗里各写一遍，一旦改档位就会
 * 出现「列表里是黄的、弹窗里是灰的」。
 */
export function feedbackStatusClass(value?: string): string {
  return statusClass(value === "resolved" ? "success" : value === "closed" ? "disabled" : "pending")
}

/** 管理后台列表共用的每页条数档位（默认 10 条）。 */
export const ADMIN_PAGE_SIZE_DEFAULT = 10
export const ADMIN_PAGE_SIZE_OPTIONS = [
  { label: "10 条/页", value: 10 },
  { label: "20 条/页", value: 20 },
  { label: "50 条/页", value: 50 },
  { label: "100 条/页", value: 100 },
]
