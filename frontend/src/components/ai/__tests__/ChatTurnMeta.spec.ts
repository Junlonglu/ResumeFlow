import { describe, expect, it } from "vitest"
import { mount } from "@vue/test-utils"

import ChatTurnMeta from "@/components/ai/ChatTurnMeta.vue"
import { estimateChatTurnPoints } from "@/composables/useChatModels"

describe("ChatTurnMeta & estimateChatTurnPoints", () => {
  it("渲染平台模型的用时与实际扣点，悬停包含 Token 明细", () => {
    const wrapper = mount(ChatTurnMeta, {
      props: {
        timing: { first_token_ms: 420, tool_ms: 150, total_ms: 3200 },
        billing: { points_used: 3.25, tokens_used: 6120, input_tokens: 3720, output_tokens: 2400, billing_mode: "platform" },
        streaming: false,
      },
    })

    expect(wrapper.text()).toContain("用时 3.2s")
    expect(wrapper.text()).toContain("消耗 3.25 点")
    expect(wrapper.attributes("title")).toContain("输入 3.72K / 输出 2.4K tokens")
  })

  it("自带模型显示「自带 0 点」且流式期间不显示扣点", () => {
    const settled = mount(ChatTurnMeta, {
      props: {
        timing: { total_ms: 1800 },
        billing: { points_used: 0, tokens_used: 1200, input_tokens: 800, output_tokens: 400, billing_mode: "byok" },
        streaming: false,
      },
    })
    expect(settled.text()).toContain("自带 0 点")

    const streaming = mount(ChatTurnMeta, {
      props: {
        startedAt: Date.now() - 500,
        billing: { points_used: 2, tokens_used: 1000, input_tokens: 700, output_tokens: 300, billing_mode: "platform" },
        streaming: true,
      },
    })
    expect(streaming.text()).toContain("已用时")
    expect(streaming.text()).not.toContain("消耗")
  })

  it("发送前预估区分平台模型与自带模型", () => {
    const byok = estimateChatTurnPoints(null, { isByok: true })
    expect(byok?.label).toBe("自带 · 0 点")

    const cheap = estimateChatTurnPoints(
      {
        id: 1,
        name: "DeepSeek Chat",
        context_messages: 12,
        supports_multimodal: false,
        points_per_call: 2,
        points_per_million_input_tokens: 330,
        points_per_million_output_tokens: 1300,
      },
      { contextChars: 2000 },
    )
    expect(cheap).not.toBeNull()
    expect(cheap!.min).toBeGreaterThanOrEqual(2)
    expect(cheap!.max).toBeGreaterThan(cheap!.min)
    expect(cheap!.label).toMatch(/^约 .+ 点\/轮$/)
  })
})
