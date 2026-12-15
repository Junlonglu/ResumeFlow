import { reactive } from "vue"

import type { ChatMessage } from "@/types/chat"

/**
 * 按简历隔离的聊天流状态桶。
 *
 * 抽到模块级响应式注册表的原因：用户在同一浏览器标签页内切到另一份简历或离开
 * 编辑器页面时，前一份简历的 SSE 回合不应被组件卸载/路由切换中断；状态按 resumeId
 * 独立存放后，切走时后台继续收流并落库，切回来可直接接上实时流式气泡。
 *
 * AbortController 放在普通 Map 里而不进 reactive，避免 Proxy 包装原生对象破坏内部槽位。
 */
export interface ResumeChatStreamBucket {
  resumeId: number
  sessionId: number | null
  messages: ChatMessage[]
  loading: boolean
  loaded: boolean
  error: string
  insufficientPointsMessage: string
  decisionLoadingId: number | string | null
  sessionSwitchLock: boolean
  jdOptimizeArmed: boolean
  loadSeq: number
}

const buckets = reactive<Record<number, ResumeChatStreamBucket>>({})
const activeTurnByResume = new Map<number, AbortController>()

function createBucket(resumeId: number): ResumeChatStreamBucket {
  return {
    resumeId,
    sessionId: null,
    messages: [],
    loading: false,
    loaded: false,
    error: "",
    insufficientPointsMessage: "",
    decisionLoadingId: null,
    sessionSwitchLock: false,
    jdOptimizeArmed: false,
    loadSeq: 0,
  }
}

export function getResumeChatStreamBucket(resumeId: number): ResumeChatStreamBucket {
  const key = Number(resumeId) || 0
  if (!buckets[key]) {
    buckets[key] = createBucket(key)
  }
  return buckets[key]
}

export function getResumeActiveTurn(resumeId: number): AbortController | null {
  return activeTurnByResume.get(Number(resumeId) || 0) ?? null
}

export function setResumeActiveTurn(resumeId: number, controller: AbortController | null): void {
  const key = Number(resumeId) || 0
  if (controller) {
    activeTurnByResume.set(key, controller)
  } else {
    activeTurnByResume.delete(key)
  }
}

export function abortResumeActiveTurn(resumeId: number): void {
  const key = Number(resumeId) || 0
  const active = activeTurnByResume.get(key)
  if (active) {
    activeTurnByResume.delete(key)
    active.abort()
  }
}

/** 某份简历当前是否有在途 AI 对话流（响应式，供侧栏展示后台运行指示器）。 */
export function isResumeChatStreaming(resumeId: number): boolean {
  const key = Number(resumeId) || 0
  return Boolean(buckets[key]?.loading)
}

/** 某份简历的指定会话当前是否有在途 AI 对话流。 */
export function isResumeSessionStreaming(resumeId: number, sessionId: number | null): boolean {
  const key = Number(resumeId) || 0
  const bucket = buckets[key]
  if (!bucket?.loading) return false
  return sessionId !== null && bucket.sessionId === sessionId
}

/** 删除简历时中止其后台流并释放缓存。 */
export function forgetResumeChatStream(resumeId: number): void {
  const key = Number(resumeId) || 0
  abortResumeActiveTurn(key)
  delete buckets[key]
}

/** 退出登录或测试重置时中止全部后台流并清空所有简历状态。 */
export function resetAllResumeChatStreams(): void {
  for (const controller of activeTurnByResume.values()) {
    controller.abort()
  }
  activeTurnByResume.clear()
  for (const key of Object.keys(buckets)) {
    delete buckets[Number(key)]
  }
}
