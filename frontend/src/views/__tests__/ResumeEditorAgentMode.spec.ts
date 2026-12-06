import { beforeEach, describe, expect, it, vi } from "vitest"
import { flushPromises, mount } from "@vue/test-utils"
import { createPinia, setActivePinia } from "pinia"
import { reactive } from "vue"
import ResumeEditor from "../ResumeEditor.vue"
import { useWorkspaceBridge } from "@/composables/useWorkspaceBridge"
import { useResumeStore } from "@/stores/resume"

const route = reactive<{ path: string; params: { id?: string }; query: Record<string, string> }>({
  path: "/workspace/10",
  params: { id: "10" },
  query: {},
})
const routerPush = vi.fn()
const routerReplace = vi.fn()

let resizeCallback: ((entries: Array<{ contentRect: { width: number } }>) => void) | null = null

class MockResizeObserver {
  constructor(cb: (entries: Array<{ contentRect: { width: number } }>) => void) {
    resizeCallback = cb
  }
  observe() {}
  disconnect() {}
}

vi.mock("vue-router", () => ({
  useRoute: () => route,
  useRouter: () => ({ push: routerPush, replace: routerReplace }),
  RouterLink: { props: ["to"], template: "<a><slot /></a>" },
}))

vi.mock("@/api/resume", () => ({
  getResumeApi: vi.fn().mockResolvedValue({
    id: 10,
    title: "新建简历",
    language: "zh-CN",
    template_id: "tech",
    revision: 1,
    resume_data: {
      basics: { name: "", title: "" },
      summary: { content: "" },
      education: [],
      skills: [],
      work: [],
      projects: [],
      awards: [],
      custom_sections: [],
      layout: { section_order: ["basics"], hidden_sections: [], section_titles: {} },
    },
    template_config: { template_id: "tech" },
  }),
  previewHtmlApi: vi.fn().mockResolvedValue("<div>preview</div>"),
  previewPdfApi: vi.fn(),
  previewResumeDataApi: vi.fn().mockResolvedValue("<div>preview</div>"),
  updateResumeApi: vi.fn(),
  duplicateResumeApi: vi.fn(),
  createResumeApi: vi.fn(),
  createResumeFromStarterApi: vi.fn(),
  deleteResumeApi: vi.fn(),
  listResumesApi: vi.fn(),
}))

vi.mock("@/api/ai", () => ({
  getFlowPointSummaryApi: vi.fn().mockResolvedValue({ balance: 100, rules: [] }),
  getResumeChatSessionsApi: vi.fn().mockResolvedValue([]),
  getResumeChatMessagesApi: vi.fn().mockResolvedValue([]),
  getAiCapabilityApi: vi.fn().mockResolvedValue({ models: [], default_model_id: null }),
  listUserModelsApi: vi.fn().mockResolvedValue([]),
  isSilentStreamError: () => false,
}))

vi.mock("@/api/export", () => ({ exportJsonApi: vi.fn(), exportPdfApi: vi.fn() }))
vi.mock("@/api/infoFragment", () => ({ applyInfoFragmentsApi: vi.fn(), createInfoFragmentApi: vi.fn() }))
vi.mock("@/api/template", () => ({ listTemplatesApi: vi.fn().mockResolvedValue([]) }))
vi.mock("@/utils/toast", () => ({ showGlobalToast: vi.fn() }))

function mountEditor() {
  return mount(ResumeEditor, {
    props: { resumeId: 10 },
    global: {
      stubs: {
        ResumeEditorHeader: true,
        ModuleSidebar: true,
        ResumeFormPanel: true,
        ResumeReviewPanel: true,
        StyleSettingsDrawer: true,
        TemplatePickerDrawer: true,
        A4Preview: true,
        ResumeAiChatPanel: {
          name: "ResumeAiChatPanel",
          props: ["active"],
          template: `<div data-chat-panel :data-active="String(active)"></div>`,
        },
        ConfirmDialog: true,
        ResumeShareDialog: true,
        ResumeVersionDialog: true,
        QuestionDialog: true,
        SaveAsResumeDialog: true,
        InfoLibraryPickerDialog: true,
        FlowAgentIcon: true,
        Button: { template: "<button><slot /></button>" },
      },
    },
  })
}

describe("ResumeEditor Agent 默认导航与紧凑同步", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resizeCallback = null
    vi.stubGlobal("ResizeObserver", MockResizeObserver)
    setActivePinia(createPinia())
    const bridge = useWorkspaceBridge()
    bridge.clearFlushSave()
    bridge.clearOpenAgent()
    route.path = "/workspace/10"
    route.params = { id: "10" }
    route.query = {}
  })

  it("进入紧凑视口时默认停留在 Agent，且通过 workspace bridge 可从编辑/预览切回 Agent", async () => {
    const wrapper = mountEditor()
    await flushPromises()
    expect(useResumeStore().currentResume?.id).toBe(10)

    // 模拟容器宽度落入紧凑阈值（< 900px）：默认应保持在 Agent，而不是被覆盖成编辑
    resizeCallback?.([{ contentRect: { width: 720 } }])
    await flushPromises()

    expect(wrapper.find("[data-compact-bottom-nav]").exists()).toBe(true)
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("true")

    // 从 Agent 直接切到「预览」时，聊天面板应立即失活，切回 Agent 才会重新触发自动滚底
    const navButtons = wrapper.findAll("[data-compact-bottom-nav] button")
    await navButtons[2].trigger("click")
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("false")

    // 侧栏触发 openAgent：立即从预览切回 Agent
    useWorkspaceBridge().openAgent()
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("true")

    // 再从「编辑」切到「预览」，依然能经 openAgent 切回 Agent
    await navButtons[0].trigger("click")
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("false")

    await navButtons[2].trigger("click")
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("false")

    useWorkspaceBridge().openAgent()
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("true")
  })

  it("桌面端在内容编辑态切进紧凑模式时保持编辑态；通过 bridge 可切回 Agent", async () => {
    const wrapper = mountEditor()
    await flushPromises()

    // 桌面宽屏默认 Agent
    resizeCallback?.([{ contentRect: { width: 1100 } }])
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("true")

    // 切到桌面「内容编辑」
    const editBtn = wrapper.findAll("button").find((b) => b.text().includes("内容编辑"))
    await editBtn!.trigger("click")
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("false")

    // 窗口缩窄到紧凑模式：保持编辑态不误跳
    resizeCallback?.([{ contentRect: { width: 700 } }])
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("false")

    // 侧栏点击对话触发 openAgent：切回 Agent
    useWorkspaceBridge().openAgent()
    await flushPromises()
    expect(wrapper.find("[data-chat-panel]").attributes("data-active")).toBe("true")

    // 卸载时按引用清理 handler
    wrapper.unmount()
  })
})
