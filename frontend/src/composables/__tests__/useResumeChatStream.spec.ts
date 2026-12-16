import { beforeEach, describe, expect, it, vi } from "vitest"
import { computed, defineComponent, h, ref } from "vue"
import { flushPromises, mount } from "@vue/test-utils"

import {
  decideResumeChatChangeApi,
  getResumeChatMessagesApi,
  sendResumeChatMessageStreamApi,
  submitResumeChatFeedbackApi,
} from "@/api/ai"
import { ApiError } from "@/api/request"
import { useResumeChatStream, type ResumeChatStreamOptions } from "@/composables/useResumeChatStream"
import {
  isResumeChatStreaming,
  isResumeSessionStreaming,
  resetAllResumeChatStreams,
} from "@/stores/chatStream"

const mockActiveSessionByResume = ref<Record<number, number | null>>({})

vi.mock("@/stores/chat", () => ({
  useChatStore: () => ({
    activeSessionId: (resumeId: number) => mockActiveSessionByResume.value[resumeId] ?? 1,
    isLoaded: () => true,
    fetchSessions: vi.fn(async () => undefined),
    ensureSession: vi.fn(async () => ({ id: 1 })),
    createSession: vi.fn(async () => ({ id: 1 })),
    touchSession: vi.fn(),
    setActiveSession: vi.fn(),
  }),
}))

vi.mock("@/api/ai", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/ai")>()
  return {
    ...actual,
    sendResumeChatMessageStreamApi: vi.fn(),
    regenerateResumeChatMessageStreamApi: vi.fn(),
    getResumeChatMessagesApi: vi.fn(),
    clearResumeChatMessagesApi: vi.fn(),
    decideResumeChatChangeApi: vi.fn(),
    submitResumeChatFeedbackApi: vi.fn(),
  }
})

type StreamCallbacksStub = {
  signal?: AbortSignal
  onDelta?: (text: string) => void
  onResult?: (data: any) => void
  onBilling?: (billing: {
    points_used: number
    tokens_used: number
    input_tokens: number
    output_tokens: number
    billing_mode: "platform" | "byok"
  }) => void
}

/** 让 mock 的流式请求像真 fetch 一样响应 abort。 */
function pendingUntilAborted(callbacks?: StreamCallbacksStub) {
  return new Promise((_resolve, reject) => {
    callbacks?.signal?.addEventListener("abort", () => {
      const error = new Error("aborted")
      error.name = "AbortError"
      reject(error)
    })
  })
}

/** mockImplementation 需要显式参数类型，否则 noImplicitAny 会报错。 */
function mockSendStream(handler: (callbacks?: StreamCallbacksStub) => Promise<unknown>) {
  vi.mocked(sendResumeChatMessageStreamApi).mockImplementation(
    ((_resumeId: number, _payload: unknown, callbacks?: StreamCallbacksStub) =>
      handler(callbacks)) as unknown as typeof sendResumeChatMessageStreamApi,
  )
}

function createOptions(): ResumeChatStreamOptions {
  return {
    resumeId: computed(() => 7),
    supportsImages: computed(() => false),
    modelConfigId: computed(() => null),
    userModelId: computed(() => null),
    ensureReady: async () => true,
    flushHistory: () => undefined,
    beforeRequest: async () => undefined,
    applyResumeSnapshot: async () => undefined,
    onPendingQuestions: () => undefined,
    onJdOptimized: () => undefined,
    onPointsUsed: () => undefined,
    onTurnEnd: () => undefined,
  }
}

function mountStream(options: ResumeChatStreamOptions = createOptions()) {
  let stream!: ReturnType<typeof useResumeChatStream>
  const Harness = defineComponent({
    setup() {
      stream = useResumeChatStream(options)
      return () => h("div")
    },
  })
  const wrapper = mount(Harness)
  return { stream, wrapper }
}

describe("useResumeChatStream cancellation and background continuation", () => {
  beforeEach(() => {
    resetAllResumeChatStreams()
    mockActiveSessionByResume.value = {}
    vi.mocked(sendResumeChatMessageStreamApi).mockReset()
    vi.mocked(getResumeChatMessagesApi).mockReset()
  })

  it("keeps the in-flight turn running in background when the component unmounts without firing view callbacks", async () => {
    let signal: AbortSignal | undefined
    let capturedCallbacks: StreamCallbacksStub | undefined
    let resolveStream!: (value: unknown) => void
    mockSendStream((callbacks) => {
      signal = callbacks?.signal
      capturedCallbacks = callbacks
      return new Promise((resolve) => {
        resolveStream = resolve
      })
    })

    const onPendingQuestions = vi.fn()
    const applyResumeSnapshot = vi.fn(async () => undefined)
    const { stream, wrapper } = mountStream({
      ...createOptions(),
      onPendingQuestions,
      applyResumeSnapshot,
    })
    const sendPromise = stream.send("帮我看看简历")
    await flushPromises()
    expect(signal?.aborted).toBe(false)
    expect(isResumeChatStreaming(7)).toBe(true)

    wrapper.unmount()
    await flushPromises()

    expect(signal?.aborted).toBe(false)
    expect(isResumeChatStreaming(7)).toBe(true)

    capturedCallbacks?.onDelta?.("后台继续生成完成")
    resolveStream({
      user_message_id: 11,
      assistant_message: {
        id: 12,
        role: "assistant",
        content: "后台继续生成完成",
        pending_questions: [{ id: "q1", question: "目标岗位？", options: ["后端"] }],
      },
      resume_data: { basics: { name: "更新后" } },
    })
    await sendPromise
    await flushPromises()

    expect(isResumeChatStreaming(7)).toBe(false)
    expect(onPendingQuestions).not.toHaveBeenCalled()
    expect(applyResumeSnapshot).not.toHaveBeenCalled()
  })

  it("keeps resume A streaming in background when switching to resume B and restores live bubbles on switch back", async () => {
    const activeResumeId = ref(7)
    const signalsByResume = new Map<number, AbortSignal | undefined>()
    const callbacksByResume = new Map<number, StreamCallbacksStub | undefined>()
    const resolversByResume = new Map<number, (value: unknown) => void>()

    vi.mocked(sendResumeChatMessageStreamApi).mockImplementation(
      ((resumeId: number, _payload: unknown, callbacks?: StreamCallbacksStub) => {
        signalsByResume.set(resumeId, callbacks?.signal)
        callbacksByResume.set(resumeId, callbacks)
        return new Promise((resolve) => {
          resolversByResume.set(resumeId, resolve)
        })
      }) as unknown as typeof sendResumeChatMessageStreamApi,
    )

    const { stream } = mountStream({
      ...createOptions(),
      resumeId: computed(() => activeResumeId.value),
    })

    const sendA = stream.send("优化简历 A")
    await flushPromises()
    expect(stream.loading.value).toBe(true)
    expect(isResumeChatStreaming(7)).toBe(true)

    // 切到简历 8：简历 7 的流不应被中断，且简历 8 可独立发消息。
    activeResumeId.value = 8
    stream.reset()
    await flushPromises()

    expect(signalsByResume.get(7)?.aborted).toBe(false)
    expect(stream.loading.value).toBe(false)
    expect(stream.messages.value).toEqual([])

    const sendB = stream.send("优化简历 B")
    await flushPromises()
    expect(stream.loading.value).toBe(true)
    expect(isResumeChatStreaming(8)).toBe(true)

    // 简历 7 后台吐字，不应串台到当前正在看的简历 8。
    callbacksByResume.get(7)?.onDelta?.("简历A后台增量")
    expect(stream.messages.value[stream.messages.value.length - 1]?.content).toBe("")

    // 切回简历 7 并触发 load()：正在后台流式输出中的气泡必须保留，不发 GET 覆盖。
    activeResumeId.value = 7
    stream.reset()
    await stream.load()
    expect(getResumeChatMessagesApi).not.toHaveBeenCalled()
    expect(stream.loading.value).toBe(true)
    expect(stream.messages.value[stream.messages.value.length - 1]?.content).toBe("简历A后台增量")

    // 主动停止简历 7，不应影响简历 8 的后台流。
    stream.stopTurn()
    expect(signalsByResume.get(7)?.aborted).toBe(true)
    expect(signalsByResume.get(8)?.aborted).toBe(false)
    expect(isResumeChatStreaming(7)).toBe(false)
    expect(isResumeChatStreaming(8)).toBe(true)

    resolversByResume.get(7)?.({})
    resolversByResume.get(8)?.({ assistant_message: { id: 88, role: "assistant", content: "简历B完成" } })
    await Promise.all([sendA, sendB])
    expect(isResumeChatStreaming(8)).toBe(false)
  })

  it("clears the abort controller after a normal turn so later turns are unaffected", async () => {
    const signals: (AbortSignal | undefined)[] = []
    mockSendStream((callbacks) => {
      signals.push(callbacks?.signal)
      return Promise.resolve({ assistant_message: { id: 2, content: "好的" } })
    })

    const { stream } = mountStream()
    await stream.send("第一句")
    await stream.send("第二句")

    expect(signals[0]?.aborted).toBe(false)
    expect(signals[1]).toBeDefined()
    expect(signals[1]).not.toBe(signals[0])
    expect(stream.error.value).toBe("")
  })

  it("marks loaded false when active session changes away from cached bucket session", async () => {
    mockActiveSessionByResume.value = { 7: 101 }
    vi.mocked(getResumeChatMessagesApi).mockResolvedValueOnce([
      { id: 1, role: "assistant", content: "会话 101 消息" },
    ] as unknown as Awaited<ReturnType<typeof getResumeChatMessagesApi>>)

    const { stream, wrapper } = mountStream()
    await stream.load()
    expect(stream.loaded.value).toBe(true)
    expect(stream.messages.value).toHaveLength(1)

    // 模拟卸载编辑器后从侧栏切换到同一简历的另一条会话再重新挂载。
    wrapper.unmount()
    mockActiveSessionByResume.value = { 7: 102 }
    const remounted = mountStream()
    expect(remounted.stream.loaded.value).toBe(false)
    expect(remounted.stream.messages.value).toEqual([])

    // 切到会话 102 后尚未 load() 就抢发消息，旧会话 101 的缓存消息不能混入新会话。
    mockSendStream(() =>
      Promise.resolve({
        user_message_id: 301,
        assistant_message: { id: 302, role: "assistant", content: "会话 102 新回复" },
      }),
    )
    await remounted.stream.send("新会话首条消息")
    expect(remounted.stream.messages.value.map((item) => item.content)).toEqual([
      "新会话首条消息",
      "会话 102 新回复",
    ])
  })

  it("drops unsaved user bubble and restores draft when backend rejects with HTTP 429", async () => {
    mockSendStream(() => Promise.reject(new ApiError("同时进行的 AI 对话已达上限（最多 2 个）", 429)))
    const onRestoreDraft = vi.fn()
    const { stream } = mountStream({
      ...createOptions(),
      onRestoreDraft,
    })

    await stream.send("请帮我优化这段经历", [])

    expect(stream.messages.value).toEqual([])
    expect(onRestoreDraft).toHaveBeenCalledWith("请帮我优化这段经历", [])
    expect(stream.error.value).toContain("已达上限")
  })

  it("reports streaming per session via isResumeSessionStreaming", async () => {
    mockActiveSessionByResume.value = { 7: 101 }
    let resolveStream!: (value: unknown) => void
    mockSendStream(
      () =>
        new Promise((resolve) => {
          resolveStream = resolve
        }),
    )

    const { stream } = mountStream()
    const sendPromise = stream.send("正在流式输出")
    await flushPromises()

    expect(isResumeSessionStreaming(7, 101)).toBe(true)
    expect(isResumeSessionStreaming(7, 102)).toBe(false)
    expect(isResumeSessionStreaming(8, 101)).toBe(false)

    resolveStream({ assistant_message: { id: 9, role: "assistant", content: "完成" } })
    await sendPromise
    expect(isResumeSessionStreaming(7, 101)).toBe(false)
  })
})

describe("isAbortError wiring", () => {
  beforeEach(() => {
    resetAllResumeChatStreams()
  })

  it("silently absorbs AbortError thrown from the stream without setting an error banner", async () => {
    mockSendStream((callbacks) => {
      expect(callbacks?.signal).toBeInstanceOf(AbortSignal)
      const err = new Error("aborted")
      err.name = "AbortError"
      return Promise.reject(err)
    })

    const { stream } = mountStream()
    await stream.send("你好")

    expect(stream.error.value).toBe("")
    expect(stream.loading.value).toBe(false)
  })
})

describe("decide · 应用提案前刷盘与参数透传", () => {
  const pendingMessage = (optimized: unknown) => ({
    id: 5,
    role: "assistant" as const,
    content: "",
    action_status: "pending" as const,
    optimized_resume_data: optimized,
  })

  beforeEach(() => {
    resetAllResumeChatStreams()
    vi.mocked(decideResumeChatChangeApi).mockReset()
    vi.mocked(decideResumeChatChangeApi).mockImplementation(async (_resumeId, _msgId, action, merged) => ({
      assistant_message: { id: 5, action_status: action === "apply" ? "applied" : "rejected" },
      resume_data: action === "apply" ? (merged ?? { basics: { name: "AI 版" } }) : undefined,
      revision: action === "apply" ? 2 : undefined,
    }) as any)
  })

  it("主按钮应用先调用 beforeRequest 刷盘未保存编辑，再带最新 revision 提交给后端 rebase", async () => {
    let revision = 5
    const beforeRequest = vi.fn(async () => {
      revision = 6
    })
    const applyResumeSnapshot = vi.fn(async () => undefined)
    const { stream } = mountStream({
      ...createOptions(),
      beforeRequest,
      currentRevision: () => revision,
      applyResumeSnapshot,
    })
    stream.messages.value = [pendingMessage({ basics: { name: "AI 版" } })]

    await stream.decide(stream.messages.value[0], "apply")

    expect(beforeRequest).toHaveBeenCalledTimes(1)
    // 主按钮不传 merged_resume_data（第 4 参为 undefined），且第 5 参拿到的是刷盘后的最新版本号 6
    expect(vi.mocked(decideResumeChatChangeApi).mock.calls[0][3]).toBeUndefined()
    expect(vi.mocked(decideResumeChatChangeApi).mock.calls[0][4]).toBe(6)
    expect(applyResumeSnapshot).toHaveBeenCalledTimes(1)
  })

  it("审阅台显式传入的逐条勾选结果原样透传", async () => {
    const explicit = { basics: { name: "只勾了一条" } }
    const { stream } = mountStream(createOptions())
    stream.messages.value = [pendingMessage({ basics: { name: "AI 版" } })]

    await stream.decide(stream.messages.value[0], "apply", explicit)

    expect(vi.mocked(decideResumeChatChangeApi).mock.calls[0][3]).toEqual(explicit)
  })

  it("beforeRequest 失败（如保存冲突）时不调用应用接口，避免覆盖未保存编辑", async () => {
    const beforeRequest = vi.fn(async () => {
      throw new Error("请先处理顶部的保存冲突后再操作")
    })
    const { stream } = mountStream({ ...createOptions(), beforeRequest })
    stream.messages.value = [pendingMessage({ basics: { name: "AI 版" } })]

    await stream.decide(stream.messages.value[0], "apply")

    expect(decideResumeChatChangeApi).not.toHaveBeenCalled()
    expect(stream.error.value).toContain("保存冲突")
  })

  it("驳回不触发 beforeRequest 刷盘", async () => {
    const beforeRequest = vi.fn(async () => undefined)
    const { stream } = mountStream({ ...createOptions(), beforeRequest })
    stream.messages.value = [pendingMessage({ basics: { name: "AI 版" } })]

    await stream.decide(stream.messages.value[0], "reject")

    expect(beforeRequest).not.toHaveBeenCalled()
    expect(vi.mocked(decideResumeChatChangeApi).mock.calls[0][2]).toBe("reject")
    expect(vi.mocked(decideResumeChatChangeApi).mock.calls[0][3]).toBeUndefined()
  })
})

describe("submitFeedback · 按消息串行排队防并发覆盖", () => {
  beforeEach(() => {
    resetAllResumeChatStreams()
    vi.mocked(submitResumeChatFeedbackApi).mockReset()
  })

  it("点踩后紧接着选原因按序串行提交，旧响应不会覆盖新原因且失败仅回滚到最后确认态", async () => {
    let resolveFirst!: (value: { id: number; feedback_rating: "down"; feedback_reason: null }) => void
    const firstPromise = new Promise<{ id: number; feedback_rating: "down"; feedback_reason: null }>((resolve) => {
      resolveFirst = resolve
    })
    let rejectSecond!: (err: Error) => void
    const secondPromise = new Promise<{ id: number; feedback_rating: "down"; feedback_reason: "generic_copy" }>(
      (_resolve, reject) => {
        rejectSecond = reject
      },
    )

    vi.mocked(submitResumeChatFeedbackApi)
      .mockImplementationOnce(() => firstPromise)
      .mockImplementationOnce(() => secondPromise)

    const { stream } = mountStream(createOptions())
    stream.messages.value = [{ id: 12, role: "assistant", content: "诊断建议", streaming: false }]
    const msg = stream.messages.value[0]

    const p1 = stream.submitFeedback(msg, "down", null)
    const p2 = stream.submitFeedback(msg, "down", "generic_copy")

    // 乐观更新立即显示最新原因，且第 2 个请求在第 1 个完成前不会并发发出
    expect(msg.feedback_rating).toBe("down")
    expect(msg.feedback_reason).toBe("generic_copy")
    await flushPromises()
    expect(submitResumeChatFeedbackApi).toHaveBeenCalledTimes(1)

    // 第 1 个请求返回 {reason: null} 时，不应把 UI 覆盖回 null
    resolveFirst({ id: 12, feedback_rating: "down", feedback_reason: null })
    await p1
    await flushPromises()
    expect(msg.feedback_rating).toBe("down")
    expect(msg.feedback_reason).toBe("generic_copy")
    expect(submitResumeChatFeedbackApi).toHaveBeenCalledTimes(2)

    // 第 2 个请求失败时，应回滚到第 1 个已确认态 {down, null} 而非最初的 {null, null}
    rejectSecond(new Error("网络波动"))
    await p2
    await flushPromises()
    expect(msg.feedback_rating).toBe("down")
    expect(msg.feedback_reason).toBeNull()
  })

  it("同简历内切换/重载会话后，旧会话滞后返回的反馈响应不会覆写新状态", async () => {
    let resolvePending!: (value: { id: number; feedback_rating: "up"; feedback_reason: null }) => void
    vi.mocked(submitResumeChatFeedbackApi).mockImplementationOnce(
      () => new Promise((resolve) => {
        resolvePending = resolve
      }),
    )
    vi.mocked(getResumeChatMessagesApi).mockResolvedValueOnce(
      [{ id: 21, role: "assistant", content: "重载后消息", feedback_rating: null, feedback_reason: null }] as unknown as Awaited<
        ReturnType<typeof getResumeChatMessagesApi>
      >,
    )

    const { stream } = mountStream(createOptions())
    stream.messages.value = [{ id: 21, role: "assistant", content: "旧会话回复", streaming: false }]
    const oldMsg = stream.messages.value[0]

    const pending = stream.submitFeedback(oldMsg, "up", null)
    // 让微任务排队的请求真正发出后再触发 load() 切换/刷新会话
    await flushPromises()
    expect(submitResumeChatFeedbackApi).toHaveBeenCalledTimes(1)

    await stream.load()
    resolvePending({ id: 21, feedback_rating: "up", feedback_reason: null })
    await pending
    await flushPromises()
    expect(stream.messages.value[0]?.feedback_rating).toBeNull()
  })

  it("流式末尾收到 onBilling 时在落库后的助手气泡上保留真实扣点", async () => {
    mockSendStream((callbacks) => {
      callbacks?.onDelta?.("已为你优化项目描述")
      callbacks?.onBilling?.({
        points_used: 2.85,
        tokens_used: 4100,
        input_tokens: 3000,
        output_tokens: 1100,
        billing_mode: "platform",
      })
      return Promise.resolve({
        user_message_id: 101,
        assistant_message: { id: 102, role: "assistant", content: "已为你优化项目描述", billing: null },
      })
    })

    const { stream } = mountStream()
    await stream.send("帮我润色项目")

    const assistant = stream.messages.value[stream.messages.value.length - 1]
    expect(assistant?.billing).toEqual({
      points_used: 2.85,
      tokens_used: 4100,
      input_tokens: 3000,
      output_tokens: 1100,
      billing_mode: "platform",
    })
  })

  it("收到 onResult 时立即结束流式态，后续到达的 onBilling 异步回填到已落位气泡", async () => {
    let finishStream!: () => void
    let capturedCallbacks: StreamCallbacksStub | undefined
    const payload = {
      user_message_id: 201,
      assistant_message: { id: 202, role: "assistant", content: "正文已完成", billing: null },
    }
    mockSendStream((callbacks) => {
      capturedCallbacks = callbacks
      callbacks?.onDelta?.("正文已完成")
      callbacks?.onResult?.(payload)
      return new Promise((resolve) => {
        finishStream = () => resolve(payload)
      })
    })

    const { stream } = mountStream()
    const sendPromise = stream.send("优化简历")
    await flushPromises()

    // 流仍在等尾帧 billing，但气泡已经落地、streaming=false，不再卡住 2.5s。
    const assistant = stream.messages.value[stream.messages.value.length - 1]
    expect(assistant?.id).toBe(202)
    expect(assistant?.streaming).toBe(false)
    expect(assistant?.billing).toBeNull()

    capturedCallbacks?.onBilling?.({
      points_used: 1.9,
      tokens_used: 3200,
      input_tokens: 2200,
      output_tokens: 1000,
      billing_mode: "platform",
    })
    finishStream()
    await sendPromise

    expect(stream.messages.value[stream.messages.value.length - 1]?.billing).toEqual({
      points_used: 1.9,
      tokens_used: 3200,
      input_tokens: 2200,
      output_tokens: 1000,
      billing_mode: "platform",
    })
  })

  it("第二轮新提案落地时会同步把前一条 pending 标为 superseded，应用后不会复活旧提案", async () => {
    mockSendStream(() =>
      Promise.resolve({
        user_message_id: 301,
        assistant_message: {
          id: 302,
          role: "assistant",
          content: "第二轮修改",
          action_status: "pending",
          optimized_resume_data: { basics: { name: "第二轮" } },
        },
      }),
    )
    vi.mocked(decideResumeChatChangeApi).mockResolvedValueOnce({
      assistant_message: {
        id: 302,
        role: "assistant",
        content: "第二轮修改",
        action_status: "applied",
        optimized_resume_data: { basics: { name: "第二轮" } },
      },
      resume_data: { basics: { name: "第二轮" } },
    } as unknown as Awaited<ReturnType<typeof decideResumeChatChangeApi>>)

    const { stream } = mountStream()
    stream.messages.value = [
      {
        id: 201,
        role: "assistant",
        content: "第一轮修改",
        action_status: "pending",
        optimized_resume_data: { basics: { name: "第一轮" } },
      },
    ]

    await stream.send("再改一版")
    expect(stream.messages.value[0]?.action_status).toBe("superseded")
    const second = stream.messages.value[stream.messages.value.length - 1]
    expect(second?.id).toBe(302)
    expect(second?.action_status).toBe("pending")

    await stream.decide(second, "apply", { basics: { name: "第二轮" } })
    expect(second?.action_status).toBe("applied")
    expect(stream.messages.value.filter((item) => item.action_status === "pending")).toHaveLength(0)
  })

  it("decide 收到非版本号冲突的 409 时展示服务端真实原因并重载对话，不误报简历已在别处更新", async () => {
    const onRevisionConflict = vi.fn(async () => undefined)
    vi.mocked(decideResumeChatChangeApi).mockRejectedValueOnce(new ApiError("这次修改已经处理过了", 409))
    vi.mocked(getResumeChatMessagesApi).mockResolvedValueOnce([
      { id: 401, role: "assistant", content: "第一轮修改", action_status: "superseded" },
    ] as unknown as Awaited<ReturnType<typeof getResumeChatMessagesApi>>)

    const { stream } = mountStream({ ...createOptions(), onRevisionConflict })
    stream.messages.value = [
      { id: 401, role: "assistant", content: "第一轮修改", action_status: "pending", optimized_resume_data: {} },
    ]

    await stream.decide(stream.messages.value[0], "apply", {})
    await flushPromises()

    expect(onRevisionConflict).not.toHaveBeenCalled()
    expect(stream.error.value).toBe("这次修改已经处理过了")
    expect(getResumeChatMessagesApi).toHaveBeenCalledTimes(1)
  })

  it("decide 收到带 latest_revision 的 409 时触发 onRevisionConflict 并提示重新应用", async () => {
    const onRevisionConflict = vi.fn(async () => undefined)
    vi.mocked(decideResumeChatChangeApi).mockRejectedValueOnce(
      new ApiError("简历已在其它位置被修改", 409, undefined, { latest_revision: 5 }),
    )

    const { stream } = mountStream({ ...createOptions(), onRevisionConflict })
    stream.messages.value = [
      { id: 402, role: "assistant", content: "修改", action_status: "pending", optimized_resume_data: {} },
    ]

    await stream.decide(stream.messages.value[0], "apply", {})
    expect(onRevisionConflict).toHaveBeenCalledTimes(1)
    expect(stream.error.value).toBe("简历已在别处更新，已同步最新内容，请重新应用")
  })
})
