import { computed, onBeforeUnmount, type ComputedRef } from "vue"

import {
  clearResumeChatMessagesApi,
  decideResumeChatChangeApi,
  getResumeChatMessagesApi,
  isSilentStreamError,
  regenerateResumeChatMessageStreamApi,
  sendResumeChatMessageStreamApi,
  submitResumeChatFeedbackApi,
  type AiChatAttachment,
  type ChatFeedbackRating,
  type ChatFeedbackReason,
  type ChatTurnBilling,
  type PendingQuestion,
  type ToolStep,
} from "@/api/ai"
import { useChatStore } from "@/stores/chat"
import {
  abortResumeActiveTurn,
  getResumeActiveTurn,
  getResumeChatStreamBucket,
  setResumeActiveTurn,
  type ResumeChatStreamBucket,
} from "@/stores/chatStream"
import { ApiError, isConflictError } from "@/api/request"
import { errorMessage, isAbortError } from "@/utils/errorText"
import { isJdIntentPrompt } from "@/utils/jdContext"
import { showGlobalToast } from "@/utils/toast"
import type { ChatMessage } from "@/types/chat"

/** 回合种类：首轮发送与重新生成共享同一套流式处理，只有文案与收尾分支不同。 */
type TurnKind = "chat" | "regenerate"

export interface ResumeChatStreamOptions {
  resumeId: ComputedRef<number>
  /** 当前模型是否支持图片输入，决定附件能否提交。 */
  supportsImages: ComputedRef<boolean>
  modelConfigId: ComputedRef<number | null | undefined>
  userModelId: ComputedRef<number | null | undefined>
  /** 发送前的就绪检查；返回 false 表示放弃本次发送（例如简历还没加载完）。 */
  ensureReady: () => Promise<boolean>
  /** 同步：丢弃防抖中的历史快照，避免回合结束后的提交把中间态记进撤销栈。 */
  flushHistory: () => void
  /** 异步：把未落库的编辑写掉，避免模型读到旧简历。 */
  beforeRequest: () => Promise<void>
  /** 用后端返回的最新简历刷新编辑器与撤销栈。 */
  applyResumeSnapshot: () => Promise<void>
  /** 当前预览渲染出的页数，用于向 Agent 反馈是否超页。 */
  currentPageCount?: () => number | undefined
  /**
   * 「应用」时带上当前简历的版本号。
   *
   * 与编辑器保存共用同一把乐观锁：拿不到（详情还没加载完）就不带，服务端
   * 按「放弃冲突保护」处理，而不是拿一个猜的值去撞。
   */
  currentRevision?: () => number | undefined
  /**
   * 「应用」撞上 409（期间保存/另一标签页已经写过）时的收尾。
   *
   * 由页面负责把本地同步到服务端最新版，让用户可以直接再点一次，而不是
   * 卡在「一直失败」的状态里。
   */
  onRevisionConflict?: () => Promise<void> | void
  onPendingQuestions: (questions: PendingQuestion[]) => void
  onJdOptimized: (messageId: number | null) => void
  onPointsUsed: (points: number, kind: TurnKind) => void
  /** 回合收尾（刷新积分余额等页面级状态）。 */
  onTurnEnd: (sessionId: number | null) => void
  /** 发送前置校验或余额不足失败时把草稿退回输入框，防止长文本与图片丢失。 */
  onRestoreDraft?: (content: string, attachments: AiChatAttachment[]) => void
  /** 确认/取消一条待确认修改之后的额外业务处理（JD 优化的另存弹窗等）。 */
  onDecisionApplied?: (message: ChatMessage, action: "apply" | "reject", response: any) => void
}

function buildClientMeta(pageCount?: number): { page_count: number } | undefined {
  return typeof pageCount === "number" && Number.isFinite(pageCount) && pageCount >= 1
    ? { page_count: Math.trunc(pageCount) }
    : undefined
}

const IMAGE_UNSUPPORTED = "当前选择的模型不支持图片输入，请切换到支持多模态的模型后再"
const EMPTY_MESSAGES = Object.freeze([]) as unknown as ChatMessage[]

/**
 * 简历对话的流式回合：消息列表、发送、重新生成、确认/取消、清空、新建会话。
 *
 * 抽出来的原因：`send` 与 `regenerate` 原先各自复制了一份「流式回调 + 结果合并 +
 * 待回答问题 + 简历刷新 + 积分提示」，约 100 行逐字重复，改一处漏一处的风险很高。
 * 这里只保留两份真正的差异（会话准备、失败回退），其余收敛到 `settleTurn`。
 *
 * 与页面无关的业务（弹窗、另存、撤销栈）通过 options 回调注入，composable 不反向依赖页面。
 */
export function useResumeChatStream(options: ResumeChatStreamOptions) {
  const chatStore = useChatStore()
  let unmounted = false

  const currentBucket = computed(() => getResumeChatStreamBucket(options.resumeId.value))
  const activeSessionId = computed(() => chatStore.activeSessionId(options.resumeId.value))
  const messages = computed<ChatMessage[]>({
    get: () =>
      currentBucket.value.sessionId === activeSessionId.value
        ? currentBucket.value.messages
        : EMPTY_MESSAGES,
    set: (value) => {
      currentBucket.value.sessionId = activeSessionId.value
      currentBucket.value.messages = value
    },
  })
  const loading = computed<boolean>({
    get: () => currentBucket.value.loading,
    set: (value) => {
      currentBucket.value.loading = value
    },
  })
  const error = computed<string>({
    get: () => currentBucket.value.error,
    set: (value) => {
      currentBucket.value.error = value
    },
  })
  /** 余额不足（402）时显示站内恢复引导条（前往兑换 / 接入自带模型）。 */
  const insufficientPointsMessage = computed<string>({
    get: () => currentBucket.value.insufficientPointsMessage,
    set: (value) => {
      currentBucket.value.insufficientPointsMessage = value
    },
  })
  const loaded = computed<boolean>({
    get: () =>
      currentBucket.value.loaded &&
      currentBucket.value.sessionId === activeSessionId.value,
    set: (value) => {
      currentBucket.value.loaded = value
    },
  })
  const decisionLoadingId = computed<number | string | null>({
    get: () => currentBucket.value.decisionLoadingId,
    set: (value) => {
      currentBucket.value.decisionLoadingId = value
    },
  })
  /** 仅在内部初始化/自动建会话时屏蔽 watch，不挡住用户主动切会话拦截。 */
  const sessionSwitchLock = computed<boolean>({
    get: () => currentBucket.value.sessionSwitchLock,
    set: (value) => {
      currentBucket.value.sessionSwitchLock = value
    },
  })

  // 单条消息的赞/踩与原因标签按序串行提交，防止“点踩→立刻选原因”并发乱序或回滚覆盖最新状态。
  const feedbackSeqById = new Map<number, number>()
  const feedbackQueueById = new Map<number, Promise<void>>()
  const confirmedFeedbackById = new Map<
    number,
    { rating: ChatFeedbackRating | null; reason: ChatFeedbackReason | null }
  >()

  function clearFeedbackState() {
    feedbackSeqById.clear()
    feedbackQueueById.clear()
    confirmedFeedbackById.clear()
  }

  function isActiveView(targetResumeId: number): boolean {
    return !unmounted && options.resumeId.value === targetResumeId
  }

  function isInsufficientPointsError(err: unknown): boolean {
    if (err instanceof ApiError && err.status === 402) return true
    const msg = err instanceof Error ? err.message : ""
    return msg.includes("Flow Points 不足")
  }

  function isRateOrConcurrencyLimitError(err: unknown): boolean {
    return err instanceof ApiError && err.status === 429
  }

  function beginTurn(targetResumeId: number) {
    // 同简历同一时刻只允许一个回合：旧的先断，避免两路 delta 交错；同时作废在途的后台 load，防止旧快照覆盖新气泡。
    const bucket = getResumeChatStreamBucket(targetResumeId)
    abortResumeActiveTurn(targetResumeId)
    bucket.loadSeq += 1
    const controller = new AbortController()
    setResumeActiveTurn(targetResumeId, controller)
    return controller
  }

  /** 中断指定简历进行中的回合；仅由「停止生成」或「清空对话」触发，切简历与卸载不再中断。 */
  function cancelTurn(targetResumeId: number = options.resumeId.value) {
    const bucket = getResumeChatStreamBucket(targetResumeId)
    abortResumeActiveTurn(targetResumeId)
    bucket.loadSeq += 1
  }

  /** 用户主动点击「停止生成」：中断当前简历的请求、体面结束流式气泡，并在后台与服务端对齐消息。 */
  function stopTurn() {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    if (!bucket.loading) return
    const targetSessionId = activeSessionId.value
    cancelTurn(targetResumeId)
    bucket.loading = false
    bucket.sessionSwitchLock = false
    const last = bucket.messages[bucket.messages.length - 1]
    if (last?.role === "assistant" && last.streaming) {
      last.streaming = false
      if (!last.content && !(last.tool_trace?.length)) {
        bucket.messages = bucket.messages.slice(0, -1)
      }
    }
    if (targetResumeId) {
      chatStore.fetchSessions(targetResumeId, { force: true }).catch(() => undefined)
    }
    options.onTurnEnd?.(targetSessionId)
    void load().catch(() => undefined)
  }

  // 组件卸载（例如切去工作台/模板库）时不再中止在途流，允许后台跑完并落库；仅屏蔽已卸载视图的页面级回调。
  onBeforeUnmount(() => {
    unmounted = true
  })

  function upsertToolStep(assistant: ChatMessage | undefined, step: ToolStep) {
    if (!assistant) return
    const trace: ToolStep[] = assistant.tool_trace || (assistant.tool_trace = [])
    const existing = trace.find((item) => item.id === step.id && item.status === "start")
    if (step.status === "start") {
      if (!existing) trace.push({ ...step })
      return
    }
    if (existing) {
      existing.status = "end"
      existing.ok = step.ok
      existing.detail = step.detail
      existing.category = step.category
      existing.duration_ms = step.duration_ms
      return
    }
    trace.push({ ...step })
  }

  /** 流式回调绑定到发起请求的那份简历 bucket，切到其他简历后仍精准写入原简历气泡，不串台。 */
  function streamHandlers(
    bucket: ResumeChatStreamBucket,
    assistantIndex: number,
    controller: AbortController,
    onResultReady: (data: any) => void,
  ) {
    const current = () => bucket.messages[assistantIndex]
    return {
      onDelta: (text: string) => {
        const assistant = current()
        if (assistant) assistant.content += text
      },
      onPhase: (phase: string, text: string) => {
        const assistant = current()
        if (!assistant) return
        Object.assign(assistant, { phase, phaseText: text })
        const trail = assistant.phaseTrail || (assistant.phaseTrail = [])
        if (text && trail[trail.length - 1] !== text) trail.push(text)
      },
      onThinking: (text: string) => {
        const assistant = current()
        if (assistant) assistant.thinking = (assistant.thinking || "") + text
      },
      onTool: (step: ToolStep) => upsertToolStep(current(), step),
      onResult: (data: any) => {
        if (controller.signal.aborted) return
        onResultReady(data)
      },
      onBilling: (billing: ChatTurnBilling) => {
        if (controller.signal.aborted) return
        const assistant = current()
        if (assistant) assistant.billing = billing
      },
    }
  }

  function createAssistant(kind: TurnKind, startedAt: number): ChatMessage {
    return {
      id: kind === "regenerate" ? `assistant-regenerate-${startedAt}` : `assistant-${startedAt}`,
      role: "assistant",
      content: "",
      streaming: true,
      phase: kind === "regenerate" ? "understanding_intent" : "replying",
      phaseText: kind === "regenerate" ? "正在重新理解这条消息" : "正在组织回复",
      phaseTrail: [],
      thinking: "",
      tool_trace: [],
      startedAt,
    }
  }

  /**
   * 同步后端的 superseded 规则：同一会话里新提案落地、或某条简历提案被应用后，
   * 更早的 pending 提案在库里已置 superseded；前端必须同步清掉，否则旧提案会复活回审阅台。
   */
  function markOtherPendingSuperseded(
    bucket: ResumeChatStreamBucket,
    keepMessageId: number | string | undefined,
    onlyResumeChanges = false,
  ) {
    for (const item of bucket.messages) {
      if (item.role !== "assistant" || item.id === keepMessageId) continue
      if ((item.action_status || "none") !== "pending") continue
      if (onlyResumeChanges && !item.optimized_resume_data) continue
      item.action_status = "superseded"
    }
  }

  /** 回合落地：数据更新写入目标简历 bucket；弹窗/简历刷新等页面级副作用仅在仍停留在当前简历时触发。 */
  async function settleTurn(
    bucket: ResumeChatStreamBucket,
    targetResumeId: number,
    response: any,
    assistant: ChatMessage | undefined,
    kind: TurnKind,
    startedAt: number,
    userMessage?: ChatMessage,
  ) {
    if (userMessage && response?.user_message_id) {
      userMessage.id = Number(response.user_message_id)
    }
    const saved = response?.assistant_message
    const preservedBilling = assistant?.billing ?? saved?.billing ?? null
    if (assistant && saved) {
      Object.assign(assistant, saved, {
        streaming: false,
        ...(preservedBilling ? { billing: preservedBilling } : {}),
      })
      if (saved.action_status === "pending" && (saved.optimized_resume_data || saved.pending_info_fragments?.length)) {
        markOtherPendingSuperseded(bucket, saved.id)
      }
    } else if (assistant) {
      assistant.streaming = false
    }
    // 兜底：后端偶发没带 timing 时用本地墙钟补齐，顶部用时不能凭空消失。
    if (assistant && !assistant.timing) assistant.timing = { total_ms: Date.now() - startedAt }

    if (response?.resolved_message) {
      const resolved = bucket.messages.find((item) => item.id === response.resolved_message.id)
      if (resolved) Object.assign(resolved, response.resolved_message)
    }

    bucket.loaded = true

    if (!isActiveView(targetResumeId)) {
      if (saved?.action_status === "pending" && bucket.jdOptimizeArmed) {
        bucket.jdOptimizeArmed = false
      }
      return
    }

    if (saved?.pending_questions?.length) options.onPendingQuestions(saved.pending_questions)

    if (saved?.action_status === "pending" && bucket.jdOptimizeArmed) {
      options.onJdOptimized(Number(saved.id) || null)
      bucket.jdOptimizeArmed = false
    }

    if (response?.resume_data) await options.applyResumeSnapshot()

    const points = Number(response?.usage?.points_used || 0)
    if (points > 0) options.onPointsUsed(points, kind)
  }

  async function load() {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    const seq = ++bucket.loadSeq
    clearFeedbackState()
    bucket.error = ""
    try {
      if (!chatStore.isLoaded(targetResumeId)) await chatStore.fetchSessions(targetResumeId)
      if (seq !== bucket.loadSeq || options.resumeId.value !== targetResumeId) return
      const sessionId = chatStore.activeSessionId(targetResumeId)
      // 切回仍在后台流式回复中的同一会话时，保留内存里的实时流式气泡，不用服务端旧快照覆盖。
      if (bucket.loading && bucket.sessionId === sessionId) {
        bucket.loaded = true
        return
      }
      // 还没建过会话（简历刚创建）时不发请求：GET 会在后端凭空建一个空会话，
      // 会话留给第一条消息去创建，标题才能拿到内容。
      const loadedMessages = sessionId
        ? ((await getResumeChatMessagesApi(targetResumeId, sessionId)) as unknown as ChatMessage[])
        : []
      if (seq !== bucket.loadSeq || options.resumeId.value !== targetResumeId) return
      bucket.messages = loadedMessages
      bucket.sessionId = sessionId
      bucket.loaded = true
      bucket.jdOptimizeArmed = false
    } catch (err: unknown) {
      if (seq !== bucket.loadSeq || options.resumeId.value !== targetResumeId) return
      bucket.error = errorMessage(err, "对话记录加载失败")
    }
  }

  async function send(content: string, attachments: AiChatAttachment[] = []) {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    if (bucket.loading) return
    if (!(await options.ensureReady())) return
    if (options.resumeId.value !== targetResumeId) return
    if (attachments.length && !options.supportsImages.value) {
      bucket.error = `${IMAGE_UNSUPPORTED}发送。`
      return
    }

    options.flushHistory()
    let sessionId = chatStore.activeSessionId(targetResumeId)
    if (!sessionId) {
      bucket.sessionSwitchLock = true
      try {
        sessionId = (await chatStore.ensureSession(targetResumeId)).id
      } catch (err: unknown) {
        if (isActiveView(targetResumeId)) options.onRestoreDraft?.(content, attachments)
        bucket.error = errorMessage(err, "创建对话失败，请重试")
        return
      } finally {
        bucket.sessionSwitchLock = false
      }
      if (options.resumeId.value !== targetResumeId) return
    }

    if (bucket.sessionId !== sessionId) bucket.messages = []
    bucket.loading = true
    bucket.sessionId = sessionId
    bucket.error = ""
    bucket.insufficientPointsMessage = ""
    const controller = beginTurn(targetResumeId)
    if (isJdIntentPrompt(content)) bucket.jdOptimizeArmed = true

    const stamp = Date.now()
    const pendingUser: ChatMessage = { id: `user-${stamp}`, role: "user", content, attachments }
    const pendingAssistant = createAssistant("chat", stamp)
    bucket.messages.push(pendingUser, pendingAssistant)
    const assistantIndex = bucket.messages.length - 1

    let settlePromise: Promise<void> | null = null
    const runSettle = (response: any) => {
      if (!settlePromise) {
        settlePromise = settleTurn(
          bucket,
          targetResumeId,
          response,
          bucket.messages[assistantIndex],
          "chat",
          stamp,
          pendingUser,
        )
      }
      return settlePromise
    }

    try {
      await options.beforeRequest()
      if (controller.signal.aborted) return
      const clientMeta = buildClientMeta(options.currentPageCount?.())
      const response = await sendResumeChatMessageStreamApi(targetResumeId, {
        content,
        attachments,
        model_config_id: options.modelConfigId.value,
        user_model_id: options.userModelId.value,
        session_id: sessionId,
        ...(clientMeta ? { client_meta: clientMeta } : {}),
      }, {
        ...streamHandlers(bucket, assistantIndex, controller, (data) => {
          void runSettle(data)
        }),
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      await runSettle(response)
    } catch (err: unknown) {
      if (isAbortError(err)) return
      const assistant = bucket.messages[assistantIndex]
      if (assistant) assistant.streaming = false
      // 一个字都没吐出来就失败：撤掉空白助手气泡；如果是余额不足（402）或并发/限频（429）
      // 在入库前就拦下（用户消息未落库），一并撤回并把草稿还给输入框。
      const noReplyYet = !assistant?.content && !(assistant?.tool_trace?.length)
      if (noReplyYet) {
        const dropIds = new Set<number | string>([pendingAssistant.id])
        if (isInsufficientPointsError(err)) {
          dropIds.add(pendingUser.id)
          bucket.insufficientPointsMessage = errorMessage(err, "Flow Points 余额不足，请先兑换点数或配置自带模型")
          if (isActiveView(targetResumeId)) options.onRestoreDraft?.(content, attachments)
        } else if (isRateOrConcurrencyLimitError(err)) {
          dropIds.add(pendingUser.id)
          if (isActiveView(targetResumeId)) options.onRestoreDraft?.(content, attachments)
        }
        bucket.messages = bucket.messages.filter((item) => !dropIds.has(item.id))
      }
      bucket.error = isSilentStreamError(err) || isInsufficientPointsError(err) ? "" : errorMessage(err, "AI 对话失败")
    } finally {
      // 被主动停止或新一轮接管时，收尾交给接管方，别覆盖它的状态。
      if (getResumeActiveTurn(targetResumeId) === controller) {
        setResumeActiveTurn(targetResumeId, null)
        bucket.loading = false
        if (sessionId) {
          // 会话标题/预览/排序由后端维护（首条消息自动命名），回合结束后同步一次。
          chatStore.touchSession(targetResumeId, sessionId)
          chatStore.fetchSessions(targetResumeId, { force: true }).catch(() => undefined)
        }
        if (!unmounted) options.onTurnEnd(sessionId)
      }
    }
  }

  async function regenerate(message?: ChatMessage, overrideContent?: string, overrideAttachments?: AiChatAttachment[]) {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    if (bucket.loading) return
    if (!(await options.ensureReady())) return
    if (options.resumeId.value !== targetResumeId) return

    let userIndex = -1
    if (message) {
      userIndex = bucket.messages.findIndex((item) => item.id === message.id)
    } else {
      for (let index = bucket.messages.length - 1; index >= 0; index -= 1) {
        if (bucket.messages[index]?.role === "user") {
          userIndex = index
          break
        }
      }
    }
    if (userIndex < 0) return

    const userMessage = bucket.messages[userIndex]
    if (!userMessage || userMessage.role !== "user") return
    const content = String(overrideContent ?? userMessage.content ?? "").trim()
    const attachments = overrideAttachments ? [...overrideAttachments] : [...(userMessage.attachments || [])]
    if (!content && !attachments.length) return
    if (attachments.length && !options.supportsImages.value) {
      bucket.error = `${IMAGE_UNSUPPORTED}重新生成。`
      return
    }

    // 还没落库的那条消息没有 id 可重生成，退化成「重发」：先摘掉它再走 send。
    const numericId = Number(userMessage.id)
    const hasPersistedMessage = Number.isFinite(numericId) && !String(userMessage.id).startsWith("user-")
    if (!hasPersistedMessage) {
      bucket.messages = bucket.messages.slice(0, userIndex)
      bucket.error = ""
      await send(content || "请结合我上传的图片分析简历。", attachments)
      return
    }

    options.flushHistory()
    const targetSessionId = chatStore.activeSessionId(targetResumeId)
    bucket.loading = true
    bucket.sessionId = targetSessionId
    bucket.error = ""
    bucket.insufficientPointsMessage = ""
    const controller = beginTurn(targetResumeId)
    if (isJdIntentPrompt(content)) bucket.jdOptimizeArmed = true
    userMessage.content = content || "请结合我上传的图片分析简历。"
    userMessage.attachments = attachments
    bucket.messages = bucket.messages.slice(0, userIndex + 1)

    const startedAt = Date.now()
    const pendingAssistant = createAssistant("regenerate", startedAt)
    bucket.messages.push(pendingAssistant)
    const assistantIndex = bucket.messages.length - 1

    let settlePromise: Promise<void> | null = null
    const runSettle = (response: any) => {
      if (!settlePromise) {
        settlePromise = settleTurn(
          bucket,
          targetResumeId,
          response,
          bucket.messages[assistantIndex],
          "regenerate",
          startedAt,
          userMessage,
        )
      }
      return settlePromise
    }

    try {
      await options.beforeRequest()
      if (controller.signal.aborted) return
      const clientMeta = buildClientMeta(options.currentPageCount?.())
      const response = await regenerateResumeChatMessageStreamApi(targetResumeId, numericId, {
        content: content || "请结合我上传的图片分析简历。",
        attachments,
        model_config_id: options.modelConfigId.value,
        user_model_id: options.userModelId.value,
        session_id: targetSessionId,
        ...(clientMeta ? { client_meta: clientMeta } : {}),
      }, {
        ...streamHandlers(bucket, assistantIndex, controller, (data) => {
          void runSettle(data)
        }),
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      await runSettle(response)
    } catch (err: unknown) {
      if (isAbortError(err)) return
      // 重新生成会截断后续气泡，本地状态已不可信，直接以服务端为准重载。
      if (isActiveView(targetResumeId)) {
        await load().catch(() => undefined)
      } else {
        bucket.loaded = false
      }
      if (isInsufficientPointsError(err)) {
        bucket.insufficientPointsMessage = errorMessage(err, "Flow Points 余额不足，请先兑换点数或配置自带模型")
      } else {
        bucket.error = isSilentStreamError(err) ? "" : errorMessage(err, "重新发送失败")
      }
    } finally {
      if (getResumeActiveTurn(targetResumeId) === controller) {
        setResumeActiveTurn(targetResumeId, null)
        bucket.loading = false
        if (targetSessionId) {
          chatStore.fetchSessions(targetResumeId, { force: true }).catch(() => undefined)
        }
        if (!unmounted) options.onTurnEnd(targetSessionId)
      }
    }
  }

  async function decide(message: ChatMessage, action: "apply" | "reject", mergedResumeData?: any) {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    if (!message?.id || bucket.decisionLoadingId !== null) return
    if (action === "apply") options.flushHistory()
    // 不提前把 action_status 改成 "applying"：否则 latestPendingId 与审阅态会立即失效、
    // 卡片闪出「已有更新版本」，且失败回滚时会清掉审阅台的勾选与微调。提交态完全由 decisionLoadingId 承载。
    bucket.decisionLoadingId = message.id
    bucket.error = ""
    try {
      // 主按钮走后端三方 rebase：先刷盘未保存的本地编辑并拿到最新 revision，防止防抖中的手改被覆盖。
      if (action === "apply") {
        await options.beforeRequest()
        if (!isActiveView(targetResumeId)) return
      }
      const response: any = await decideResumeChatChangeApi(
        targetResumeId,
        Number(message.id),
        action,
        mergedResumeData,
        action === "apply" ? options.currentRevision?.() : undefined,
      )
      if (action === "apply" && response?.resume_data) {
        // 先同步同会话其它带简历改动的旧 pending 为 superseded，再落当前状态，避免审阅台瞬间切回旧提案。
        markOtherPendingSuperseded(bucket, message.id, true)
      }
      if (response?.assistant_message) Object.assign(message, response.assistant_message)
      if (!isActiveView(targetResumeId)) return
      if (action === "apply" && response?.resume_data) await options.applyResumeSnapshot()
      if (!isActiveView(targetResumeId)) return
      options.onDecisionApplied?.(message, action, response)
    } catch (err: unknown) {
      if (isConflictError(err)) {
        const isRevisionConflict = Boolean(err.data && typeof err.data === "object" && "latest_revision" in err.data)
        if (isRevisionConflict) {
          // 写入撞车：先把本地同步到最新版，否则用户重试还是同一个旧版本号。
          if (isActiveView(targetResumeId)) await options.onRevisionConflict?.()
          bucket.error = "简历已在别处更新，已同步最新内容，请重新应用"
        } else {
          // 消息状态冲突（例如已被处理或已被更新方案取代）：重载消息对齐服务端状态，不误报简历冲突。
          if (isActiveView(targetResumeId)) void load().catch(() => undefined)
          bucket.error = errorMessage(err, "该修改状态已变更，已同步最新对话")
        }
      } else {
        bucket.error = errorMessage(err, action === "apply" ? "修改写入失败" : "取消修改失败")
      }
    } finally {
      bucket.decisionLoadingId = null
    }
  }

  function submitFeedback(
    message: ChatMessage,
    rating: ChatFeedbackRating | null,
    reason?: ChatFeedbackReason | null,
  ): Promise<void> {
    if (!message || message.role !== "assistant" || message.streaming) return Promise.resolve()
    const numericId = Number(message.id)
    if (!Number.isFinite(numericId) || typeof message.id === "string") return Promise.resolve()
    const targetResumeId = options.resumeId.value
    if (!targetResumeId) return Promise.resolve()
    const bucket = getResumeChatStreamBucket(targetResumeId)
    const targetSessionId = activeSessionId.value
    const targetLoadSeq = bucket.loadSeq

    if (!confirmedFeedbackById.has(numericId)) {
      confirmedFeedbackById.set(numericId, {
        rating: message.feedback_rating ?? null,
        reason: message.feedback_reason ?? null,
      })
    }

    const seq = (feedbackSeqById.get(numericId) ?? 0) + 1
    feedbackSeqById.set(numericId, seq)
    const nextReason = rating === "down" ? (reason ?? null) : null
    message.feedback_rating = rating
    message.feedback_reason = nextReason

    const isSameContext = () =>
      isActiveView(targetResumeId) &&
      activeSessionId.value === targetSessionId &&
      bucket.loadSeq === targetLoadSeq

    const prev = feedbackQueueById.get(numericId) ?? Promise.resolve()
    const run = prev.then(async () => {
      if (!isSameContext()) return
      try {
        const updated = await submitResumeChatFeedbackApi(targetResumeId, numericId, {
          rating,
          reason: nextReason,
        })
        if (!isSameContext()) return
        const serverState = {
          rating: updated?.feedback_rating ?? null,
          reason: updated?.feedback_reason ?? null,
        }
        confirmedFeedbackById.set(numericId, serverState)
        if (feedbackSeqById.get(numericId) === seq) {
          const liveTarget = bucket.messages.find((item) => item.id === numericId) ?? message
          liveTarget.feedback_rating = serverState.rating
          liveTarget.feedback_reason = serverState.reason
        }
      } catch (err: unknown) {
        if (!isSameContext()) return
        if (feedbackSeqById.get(numericId) === seq) {
          const confirmed = confirmedFeedbackById.get(numericId)
          const liveTarget = bucket.messages.find((item) => item.id === numericId) ?? message
          liveTarget.feedback_rating = confirmed?.rating ?? null
          liveTarget.feedback_reason = confirmed?.reason ?? null
          showGlobalToast(errorMessage(err, "反馈提交失败，请稍后重试"), "error")
        }
      } finally {
        if (feedbackQueueById.get(numericId) === run) {
          feedbackQueueById.delete(numericId)
          confirmedFeedbackById.delete(numericId)
        }
      }
    })
    feedbackQueueById.set(numericId, run)
    return run
  }

  async function clear() {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    // 清空时先断流：否则被清掉的那条气泡还会继续接收 delta。
    cancelTurn(targetResumeId)
    clearFeedbackState()
    bucket.loading = false
    bucket.error = ""
    const sessionId = activeSessionId.value
    if (!sessionId) {
      bucket.messages = []
      bucket.loaded = true
      return
    }
    try {
      await clearResumeChatMessagesApi(targetResumeId, sessionId)
      bucket.messages = []
      bucket.loaded = true
      chatStore.fetchSessions(targetResumeId, { force: true }).catch(() => undefined)
    } catch (err: unknown) {
      bucket.error = errorMessage(err, "清除对话记录失败")
    }
  }

  /** 面板里的「新对话」：开一条新会话（侧栏同步出现，首条消息自动命名）。 */
  async function startNewSession() {
    const targetResumeId = options.resumeId.value
    const bucket = getResumeChatStreamBucket(targetResumeId)
    if (bucket.loading) return
    bucket.error = ""
    try {
      const created = await chatStore.createSession(targetResumeId)
      clearFeedbackState()
      bucket.messages = []
      bucket.sessionId = created.id
      bucket.loaded = true
    } catch (err: unknown) {
      bucket.error = errorMessage(err, "新建对话失败，请重试")
    }
  }

  /** 切换到另一份简历时仅清理视图级临时反馈队列：保留原简历在后台继续接收流式回复。 */
  function reset() {
    clearFeedbackState()
  }

  return {
    messages,
    loading,
    error,
    insufficientPointsMessage,
    loaded,
    decisionLoadingId,
    sessionSwitchLock,
    activeSessionId,
    load,
    send,
    regenerate,
    stopTurn,
    decide,
    submitFeedback,
    clear,
    startNewSession,
    reset,
  }
}
