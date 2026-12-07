import type { AdminAiTraceEvent } from "@/api/admin"
import { CHAT_FEEDBACK_REASON_OPTIONS } from "@/api/ai"
import { aiToolNameText } from "@/utils/adminFormat"

const FEEDBACK_ACTION_LABELS: Record<string, string> = {
  applied: "采纳修改",
  rejected: "拒绝修改",
  regenerate: "重新生成",
  thumbs_up: "点赞",
  thumbs_down: "点踩",
}

const FEEDBACK_REASON_LABELS: Record<string, string> = Object.fromEntries(
  CHAT_FEEDBACK_REASON_OPTIONS.map((item) => [item.value, item.label]),
)

function formatTraceToolName(name: unknown): string {
  return typeof name === "string" && name ? aiToolNameText(name) : "工具"
}

export function traceEventLabel(event: AdminAiTraceEvent): string {
  const type = typeof event.type === "string" ? event.type : ""
  if (type === "turn_start") return "回合开始"
  if (type === "turn_end") return "回合结束"
  if (type === "feedback") return "用户反馈"
  if (type === "tool_call") return `调用 · ${formatTraceToolName(event.name || event.tool)}`
  if (type === "tool_result") return `结果 · ${formatTraceToolName(event.name || event.tool)}`
  const fallback = typeof event.tool === "string" ? event.tool : typeof event.name === "string" ? event.name : type
  return fallback || "事件"
}

export function traceEventDetail(event: AdminAiTraceEvent): string {
  const type = typeof event.type === "string" ? event.type : ""
  const parts: string[] = []

  if (type === "turn_start") {
    if (typeof event.trigger === "string") parts.push(`触发=${event.trigger}`)
    const skill = event.skill as { name?: string; id?: string } | null | undefined
    if (skill?.name || skill?.id) parts.push(`技能=${skill.name || skill.id}`)
    const ctx = event.context as { resume_chars?: number; history_turns?: number } | null | undefined
    if (ctx && typeof ctx.history_turns === "number") parts.push(`历史 ${ctx.history_turns} 条`)
    return parts.join(" · ")
  }

  if (type === "tool_call") {
    const digest = event.args_digest as Record<string, unknown> | undefined
    if (digest) {
      if (Array.isArray(digest.sections) && digest.sections.length) parts.push(`模块=${digest.sections.join(",")}`)
      if (typeof digest.items === "number" && digest.items > 0) parts.push(`${digest.items} 条目`)
      if (typeof digest.from_library === "number" && digest.from_library > 0) parts.push(`信息库 ${digest.from_library} 条`)
      if (typeof digest.questions === "number" && digest.questions > 0) parts.push(`${digest.questions} 个问题`)
      if (typeof digest.skill === "string" && digest.skill) parts.push(`技能=${digest.skill}`)
    }
    return parts.join(" · ")
  }

  if (type === "tool_result") {
    if (typeof event.skill_id === "string" && event.skill_id) parts.push(`技能=${event.skill_id}`)
    if (typeof event.reason_code === "string" && event.reason_code) parts.push(`原因=${event.reason_code}`)
    if (typeof event.reason_path === "string" && event.reason_path) parts.push(`路径=${event.reason_path}`)
    return parts.join(" · ")
  }

  if (type === "turn_end") {
    if (typeof event.task_success_basis === "string" && event.task_success_basis) {
      parts.push(`判定=${event.task_success_basis}`)
    }
    if (typeof event.reply_chars === "number") parts.push(`回复 ${event.reply_chars} 字`)
    const rawErr = event.error
    if (typeof rawErr === "string" && rawErr) {
      parts.push(rawErr)
    } else if (rawErr && typeof rawErr === "object" && typeof (rawErr as { message?: unknown }).message === "string") {
      parts.push(String((rawErr as { message: string }).message))
    }
    return parts.join(" · ")
  }

  if (type === "feedback") {
    const action = typeof event.action === "string" ? FEEDBACK_ACTION_LABELS[event.action] || event.action : ""
    const reason = typeof event.reason === "string" ? FEEDBACK_REASON_LABELS[event.reason] || event.reason : ""
    if (action) parts.push(action)
    if (reason) parts.push(`原因：${reason}`)
    return parts.join(" · ")
  }

  if (typeof event.error === "string" && event.error) return event.error
  if (typeof event.message === "string" && event.message) return event.message
  return ""
}

export function traceEventDuration(event: AdminAiTraceEvent): number | null {
  const raw = event.duration_ms ?? event.ms
  return typeof raw === "number" && Number.isFinite(raw) ? raw : null
}
