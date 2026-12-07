import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { generateResumeStreamApi, isSilentStreamError, sendResumeChatMessageStreamApi } from "@/api/ai"
import { showGlobalToast } from "@/utils/toast"

vi.mock("@/utils/toast", () => ({ showGlobalToast: vi.fn() }))

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    body: {},
    headers: new Headers({ "content-type": "application/json" }),
    text: async () => JSON.stringify(body),
  } as unknown as Response
}

function textResponse(status: number, body: string, contentType = "text/html") {
  return {
    ok: status >= 200 && status < 300,
    status,
    body: {},
    headers: new Headers({ "content-type": contentType }),
    text: async () => body,
  } as unknown as Response
}

function sseResponse(chunks: string[]) {
  const encoder = new TextEncoder()
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk))
      }
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { "content-type": "text/event-stream; charset=utf-8" },
  })
}

describe("postAiStream SSE streaming", () => {
  beforeEach(() => {
    localStorage.clear()
    vi.mocked(showGlobalToast).mockClear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("parses chunked SSE frames, ignores keepalive comments, and sends Bearer + Accept headers", async () => {
    localStorage.setItem("vitaflow_token", "jwt-token-123")
    const fetchMock = vi.fn().mockResolvedValue(
      sseResponse([
        ": keepalive\n\n",
        'event: start\ndata: {"type":"start","data":{}}\n\n',
        'event: phase\ndata: {"type":"phase","phase":"replying","text":"正在组织',
        '回复"}\n\n',
        'event: delta\r\ndata: {"text":"你好"}\r\n\r\n',
        'event: result\ndata: ["ignored-array"]\n\n',
        'event: result\ndata: {"type":"result","data":{"ok":true}}',
      ]),
    )
    vi.stubGlobal("fetch", fetchMock)

    const seen: string[] = []
    const result = await generateResumeStreamApi(
      { target_position: "后端工程师" },
      {
        onStart: () => seen.push("start"),
        onPhase: (phase, text) => seen.push(`phase:${phase}:${text}`),
        onDelta: (text) => seen.push(`delta:${text}`),
        onResult: () => seen.push("result"),
      },
    )

    expect(result).toEqual({ ok: true })
    expect(seen).toEqual(["start", "phase:replying:正在组织回复", "delta:你好", "result"])

    const [, init] = fetchMock.mock.calls[0]
    expect(init.method).toBe("POST")
    expect(init.headers.Authorization).toBe("Bearer jwt-token-123")
    expect(init.headers.Accept).toBe("text/event-stream")
  })

  it("surfaces SSE error events with code", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse(['event: error\ndata: {"type":"error","message":"余额不足","code":402}\n\n']),
      ),
    )

    const error = await generateResumeStreamApi({}).catch((err) => err)
    expect(error.message).toBe("余额不足")
    expect(error.status).toBe(402)
  })

  it("returns immediately once billing arrives after result without waiting for EOF", async () => {
    const encoder = new TextEncoder()
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('event: result\ndata: {"type":"result","data":{"user_message_id":10}}\n\n'))
        controller.enqueue(
          encoder.encode(
            'event: billing\ndata: {"type":"billing","data":{"points_used":1.5,"tokens_used":900,"input_tokens":600,"output_tokens":300,"billing_mode":"platform"}}\n\n',
          ),
        )
        // 刻意不 close，验证收到 billing 后立即返回，不阻塞等 EOF。
      },
    })
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(stream, {
          status: 200,
          headers: { "content-type": "text/event-stream; charset=utf-8" },
        }),
      ),
    )

    const onResult = vi.fn()
    const onBilling = vi.fn()
    const result = await sendResumeChatMessageStreamApi(1, { content: "hi" }, { onResult, onBilling })
    expect(result).toEqual({ user_message_id: 10 })
    expect(onResult).toHaveBeenCalledWith({ user_message_id: 10 })
    expect(onBilling).toHaveBeenCalledWith({
      points_used: 1.5,
      tokens_used: 900,
      input_tokens: 600,
      output_tokens: 300,
      billing_mode: "platform",
    })
  })

  it("preserves finalResult if the stream breaks while waiting for trailing billing", async () => {
    const encoder = new TextEncoder()
    let step = 0
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (step === 0) {
          step += 1
          controller.enqueue(encoder.encode('event: result\ndata: {"type":"result","data":{"user_message_id":42}}\n\n'))
          return
        }
        controller.error(new TypeError("network reset"))
      },
    })
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(stream, {
          status: 200,
          headers: { "content-type": "text/event-stream; charset=utf-8" },
        }),
      ),
    )

    const onBilling = vi.fn()
    const result = await sendResumeChatMessageStreamApi(1, { content: "hi" }, { onBilling })
    expect(result).toEqual({ user_message_id: 42 })
    expect(onBilling).not.toHaveBeenCalled()
  })
})

describe("postAiStream error handling", () => {
  beforeEach(() => {
    localStorage.clear()
    vi.mocked(showGlobalToast).mockClear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("treats 402 as an already-reported error, regardless of wording", async () => {
    // 关键点：判定不依赖「点数」「Flow Points」这类文案。
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(402, { message: "Insufficient balance" })),
    )

    const error = await generateResumeStreamApi({}).catch((err) => err)

    expect(showGlobalToast).toHaveBeenCalledWith("Insufficient balance", "error")
    expect(isSilentStreamError(error)).toBe(true)
    expect(error.message).toBe("Insufficient balance")
  })

  it("keeps ordinary 4xx errors as-is without a global toast", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(400, { message: "简历内容不完整" })),
    )

    const error = await generateResumeStreamApi({}).catch((err) => err)

    expect(showGlobalToast).not.toHaveBeenCalled()
    expect(isSilentStreamError(error)).toBe(false)
    expect(error.message).toBe("简历内容不完整")
  })

  it("reads detail from validation errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(422, { detail: "字段格式不正确" })),
    )

    const error = await generateResumeStreamApi({}).catch((err) => err)

    expect(error.message).toBe("字段格式不正确")
  })

  it("does not leak a gateway HTML page to the user", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(textResponse(502, "<html><body>Bad Gateway</body></html>")),
    )

    const error = await generateResumeStreamApi({}).catch((err) => err)

    expect(error.message).toBe("AI 请求失败")
  })

  it("reports a JSON body returned with 200 as an error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(200, { message: "当前没有可用的模型" })),
    )

    const error = await generateResumeStreamApi({}).catch((err) => err)

    expect(error.message).toBe("当前没有可用的模型")
    expect(showGlobalToast).not.toHaveBeenCalled()
  })
})
