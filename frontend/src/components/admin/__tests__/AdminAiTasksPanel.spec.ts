import { beforeEach, describe, expect, it, vi } from "vitest"
import { flushPromises, mount } from "@vue/test-utils"

import AdminAiTasksPanel from "@/components/admin/AdminAiTasksPanel.vue"
import { resetAdminAiTasksMetaCache } from "@/composables/useAdminAiTasksMeta"
import {
  getAdminAiConfigsApi,
  getAdminAiTaskTraceApi,
  getAdminAiTasksApi,
  getAdminAiTasksMetaApi,
  type AdminAiConfig,
  type AdminAiTask,
  type AdminAiTasksMeta,
} from "@/api/admin"

vi.mock("@/api/admin", () => ({
  getAdminAiTasksApi: vi.fn(),
  getAdminAiTasksMetaApi: vi.fn(),
  getAdminAiTaskTraceApi: vi.fn(),
  getAdminAiConfigsApi: vi.fn(),
  exportAdminAiTasksApi: vi.fn(),
}))

const AI_CONFIGS: AdminAiConfig[] = [
  {
    id: 1,
    name: "Claude Sonnet 4.5",
    model_ref: "anthropic/claude-sonnet-4-5",
    context_messages: 12,
    is_chat_selectable: true,
    sort_order: 1,
    is_active: true,
    create_time: "2026-11-16T09:00:00Z",
    update_time: "2026-11-16T09:00:00Z",
  },
]

const AI_TASKS_META: AdminAiTasksMeta = {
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
        { key: "optimize", label: "优化改写", full_label: "对话 · 优化改写" },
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
  ],
  billing_statuses: [
    { key: "billed", label: "已结算" },
    { key: "unbilled", label: "未结算" },
    { key: "refunded", label: "已退款" },
    { key: "failed", label: "结算异常" },
    { key: "none", label: "不计费" },
  ],
  billing_modes: [
    { key: "platform", label: "平台模型" },
    { key: "byok", label: "自带模型" },
  ],
}

const TASKS: AdminAiTask[] = [
  {
    id: 11,
    user_id: 2,
    username: "alice",
    resume_id: 80,
    turn_id: 901,
    turn_slot: 0,
    task_type: "ai_chat",
    task_label: "对话 · 优化改写",
    feature: "optimize",
    status: "success",
    billing_status: "unbilled",
    billing_status_label: "未结算",
    billing_mode: "platform",
    model_name: "Claude Sonnet 4.5",
    model_raw_name: "claude-sonnet-4-5-20250929",
    points_used: 3,
    tokens_used: 1200,
    input_data: {
      billing_mode: "platform",
      tool_calls: 3,
      turn_timing: { first_token_ms: 420, tool_ms: 150, total_ms: 1850 },
      token_usage: { total_tokens: 1200, input_tokens: 900, output_tokens: 300 },
    },
    create_time: "2026-11-16T09:00:00Z",
    update_time: "2026-11-16T09:00:00Z",
  },
  {
    id: 12,
    user_id: 3,
    username: "bob",
    task_type: "import_resume",
    task_label: "导入简历",
    status: "failed",
    billing_status: "refunded",
    billing_status_label: "已退款",
    billing_mode: "byok",
    model_name: "deepseek-chat",
    model_raw_name: "deepseek-chat",
    points_used: 0,
    tokens_used: 0,
    error_message: "上游 502",
    input_data: { billing_mode: "byok" },
    create_time: "2026-11-16T09:10:00Z",
    update_time: "2026-11-16T09:10:00Z",
  },
]

function cloneTasks(): AdminAiTask[] {
  return TASKS.map((item) => ({ ...item, input_data: { ...item.input_data } }))
}

function lastParams(): Record<string, unknown> | undefined {
  const calls = vi.mocked(getAdminAiTasksApi).mock.calls
  return calls.length ? calls[calls.length - 1][0] : undefined
}

function findSelectByPlaceholder(wrapper: ReturnType<typeof mount>, placeholder: string) {
  const found = wrapper
    .findAllComponents({ name: "Select" })
    .find((node) => node.props("placeholder") === placeholder)
  expect(found, `missing Select with placeholder "${placeholder}"`).toBeDefined()
  return found!
}

async function mountPanel(initialQuery?: Record<string, string>) {
  const wrapper = mount(AdminAiTasksPanel, {
    props: initialQuery ? { initialQuery } : undefined,
    global: {
      stubs: {
        PaginationFooter: {
          name: "PaginationFooter",
          template: "<div class='pagination-stub' />",
          props: ["page", "total", "pageSize"],
        },
        Teleport: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe("AdminAiTasksPanel", () => {
  beforeEach(() => {
    resetAdminAiTasksMetaCache()
    vi.mocked(getAdminAiTasksApi)
      .mockReset()
      .mockResolvedValue({ items: cloneTasks(), total: 2, page: 1, page_size: 10 })
    vi.mocked(getAdminAiTasksMetaApi)
      .mockReset()
      .mockResolvedValue(AI_TASKS_META)
    vi.mocked(getAdminAiConfigsApi)
      .mockReset()
      .mockResolvedValue(AI_CONFIGS.map((item) => ({ ...item })))
    vi.mocked(getAdminAiTaskTraceApi)
      .mockReset()
      .mockResolvedValue({
        task_id: 11,
        turn_id: 901,
        trace: {
          id: 1,
          trace_id: "trace-abcdef123456",
          turn_id: 901,
          user_id: 2,
          outcome: "failed",
          model: "anthropic/claude-sonnet-4-5",
          prompt_versions: { rules: "r123" },
          event_count: 3,
          create_time: "2026-11-16T09:00:00Z",
          events: [
            { type: "tool_call", name: "update_resume", args_digest: { sections: ["work"], items: 1 } },
            { type: "tool_result", name: "update_resume", ok: false, category: "validation", reason_code: "unknown_field", reason_path: "changes[0].items[0].foo", duration_ms: 48 },
            { type: "turn_end", outcome: "failed", task_success_basis: "turn_error", reply_chars: 0, error: { message: "上游超时" } },
          ],
        },
      })
  })

  it("挂载默认进入异常视图（abnormal=true）并渲染计费状态与 BYOK 标签", async () => {
    const wrapper = await mountPanel()

    expect(vi.mocked(getAdminAiTasksApi).mock.calls[0][0]).toMatchObject({ page: 1, page_size: 10, abnormal: true })
    const text = wrapper.text()
    expect(text).toContain("对话 · 优化改写")
    expect(text).toContain("3 步工具")
    expect(text).toContain("未结算")
    expect(text).toContain("自带模型")
    expect(text).toContain("已退款")
    expect(text).toContain("alice")
    expect(text).toContain("Claude Sonnet 4.5")
    expect(text).toContain("已交付但未结算")
  })

  it("展示模型名与原始模型名分两行，相同时不重复显示", async () => {
    const wrapper = await mountPanel()
    const rows = wrapper.findAll("tbody tr")

    expect(rows[0].text()).toContain("Claude Sonnet 4.5")
    expect(rows[0].text()).toContain("claude-sonnet-4-5-20250929")
    expect(rows[1].text().match(/deepseek-chat/g)).toHaveLength(1)
  })

  it("切到全部视图后展示状态与计费状态筛选并传参重查", async () => {
    const wrapper = await mountPanel()
    expect(wrapper.findAllComponents({ name: "Select" }).some((n) => n.props("placeholder") === "全部状态")).toBe(false)

    const allTab = wrapper.findAll("button").find((btn) => btn.text().trim() === "全部")
    expect(allTab).toBeDefined()
    await allTab!.trigger("click")
    await flushPromises()

    const statusSelect = findSelectByPlaceholder(wrapper, "全部状态")
    statusSelect.vm.$emit("update:modelValue", "success")
    statusSelect.vm.$emit("change", "success")
    await flushPromises()
    expect(lastParams()).toMatchObject({ page: 1, status: "success", abnormal: undefined })

    const billingSelect = findSelectByPlaceholder(wrapper, "全部计费状态")
    billingSelect.vm.$emit("update:modelValue", "unbilled")
    billingSelect.vm.$emit("change", "unbilled")
    await flushPromises()
    expect(lastParams()).toMatchObject({ page: 1, billing_status: "unbilled" })
  })

  it("选中带子指令的任务类型后动态展示指令筛选，模型选项不含旧类型", async () => {
    const wrapper = await mountPanel()
    const typeSelect = findSelectByPlaceholder(wrapper, "全部功能")
    const typeValues = (typeSelect.props("options") as { value: string }[]).map((item) => item.value)
    expect(typeValues).toEqual(["", "ai_chat", "generate_resume", "import_resume", "chat_summary"])
    expect(typeValues).not.toContain("resume_score")
    expect(typeValues).not.toContain("section_optimize")

    // 未选 ai_chat 前不展示指令下拉
    expect(wrapper.findAllComponents({ name: "Select" }).some((n) => n.props("placeholder") === "全部指令")).toBe(false)

    typeSelect.vm.$emit("update:modelValue", "ai_chat")
    typeSelect.vm.$emit("change", "ai_chat")
    await flushPromises()
    expect(lastParams()).toMatchObject({ task_type: "ai_chat" })

    const featureSelect = findSelectByPlaceholder(wrapper, "全部指令")
    featureSelect.vm.$emit("update:modelValue", "diagnose")
    featureSelect.vm.$emit("change", "diagnose")
    await flushPromises()
    expect(lastParams()).toMatchObject({ task_type: "ai_chat", feature: "diagnose" })

    const modelSelect = findSelectByPlaceholder(wrapper, "全部模型")
    const modelValues = (modelSelect.props("options") as { value: string }[]).map((item) => item.value)
    expect(modelValues).toContain("anthropic/claude-sonnet-4-5")
    expect(modelValues).toContain("__other__")

    modelSelect.vm.$emit("update:modelValue", "__other__")
    modelSelect.vm.$emit("change", "__other__")
    await flushPromises()
    expect(lastParams()).toMatchObject({ model: "__other__" })
  })

  it("点击任务行打开详情并正确解析 L1 轨迹事件（含对象错误与 reason_code）", async () => {
    const wrapper = await mountPanel()
    await wrapper.find("tbody tr").trigger("click")
    await flushPromises()

    expect(vi.mocked(getAdminAiTaskTraceApi)).toHaveBeenCalledWith(11)
    const text = wrapper.text()
    expect(text).toContain("调用 · 修改简历")
    expect(text).toContain("结果 · 修改简历")
    expect(text).toContain("原因=unknown_field")
    expect(text).toContain("路径=changes[0].items[0].foo")
    expect(text).toContain("上游超时")
    expect(text).not.toContain("[object Object]")
  })

  it("模型与元数据接口失败时保留兜底选项，表格照常渲染", async () => {
    vi.mocked(getAdminAiConfigsApi).mockRejectedValueOnce(new Error("模型接口 500"))
    vi.mocked(getAdminAiTasksMetaApi).mockRejectedValueOnce(new Error("元数据 500"))
    const wrapper = await mountPanel()

    expect(wrapper.text()).toContain("对话 · 优化改写")
    expect(wrapper.text()).not.toContain("模型接口 500")
    const modelValues = (findSelectByPlaceholder(wrapper, "全部模型").props("options") as { value: string }[]).map(
      (item) => item.value,
    )
    expect(modelValues).toEqual(["", "__other__"])
  })

  it("initialQuery 带 billing_status 与 model 时自动进入全部视图并透传参数", async () => {
    await mountPanel({ billing_status: "unbilled", model: "anthropic/claude-sonnet-4-5" })

    expect(vi.mocked(getAdminAiTasksApi).mock.calls[0][0]).toMatchObject({
      page: 1,
      page_size: 10,
      abnormal: undefined,
      billing_status: "unbilled",
      model: "anthropic/claude-sonnet-4-5",
    })
  })

  it("列表接口失败时展示错误条", async () => {
    vi.mocked(getAdminAiTasksApi).mockRejectedValueOnce(new Error("AI 任务读取失败"))
    const wrapper = await mountPanel()

    expect(wrapper.text()).toContain("AI 任务读取失败")
  })
})
