export interface JdTraceMessageLike {
  role?: string
  content?: string
  tool_trace?: Array<{ name?: string; label?: string }>
}

export const JD_CONTEXT_RE = /(^\/JD匹配|^\/JD优化|岗位描述|任职要求|岗位职责|\bJD\b|投递.*岗位|按.*JD)/i

/** 判断一条用户提示是否明确带有 JD 匹配/定向优化意图。 */
export function isJdIntentPrompt(text: string | undefined): boolean {
  return JD_CONTEXT_RE.test((text || "").trim())
}

/** 判断一条助手消息是否调用过 JD匹配 技能。 */
export function messageUsedJdSkill(msg: JdTraceMessageLike | undefined): boolean {
  return Boolean(
    msg?.tool_trace?.some(
      (step) => step.name === "use_skill" && typeof step.label === "string" && step.label.includes("JD匹配"),
    ),
  )
}

/**
 * 判断某条带提案的助手消息是否处于 JD 匹配上下文（用于开放「另存为新简历」）：
 * 当前消息本身触发过 JD匹配，或前序对话中用户贴过 JD / 助手执行过 JD匹配 均视为命中。
 */
export function hasJdMatchContext(messages: ReadonlyArray<JdTraceMessageLike>, index: number): boolean {
  if (index < 0 || index >= messages.length) return false
  if (messageUsedJdSkill(messages[index])) return true
  for (let i = index - 1; i >= 0; i--) {
    const prev = messages[i]
    if (prev.role === "assistant" && messageUsedJdSkill(prev)) return true
    if (prev.role === "user" && isJdIntentPrompt(prev.content)) return true
  }
  return false
}
