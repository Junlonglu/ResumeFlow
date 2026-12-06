import { beforeEach, describe, expect, it, vi } from "vitest"
import { flushPromises, mount } from "@vue/test-utils"
import { createPinia, setActivePinia } from "pinia"
import { reactive } from "vue"
import WorkspaceSidebar from "../WorkspaceSidebar.vue"
import { useChatStore } from "@/stores/chat"
import { useResumeStore } from "@/stores/resume"
import { useWorkspaceBridge } from "@/composables/useWorkspaceBridge"
import type { AiChatSession } from "@/api/ai"

const route = reactive<{ path: string; params: { id?: string } }>({
  path: "/workspace/10",
  params: { id: "10" },
})
const routerPush = vi.fn()
const listResumesApi = vi.fn()
const getResumeChatSessionsApi = vi.fn()
const createResumeChatSessionApi = vi.fn()
const searchResumeChatSessionsApi = vi.fn()

vi.mock("vue-router", () => ({
  useRoute: () => route,
  useRouter: () => ({ push: routerPush }),
  RouterLink: { props: ["to"], template: "<a :href='to'><slot /></a>" },
}))

vi.mock("@/api/resume", () => ({
  listResumesApi: (...args: unknown[]) => listResumesApi(...args),
  createResumeApi: vi.fn(),
  createResumeFromStarterApi: vi.fn(),
  deleteResumeApi: vi.fn(),
  duplicateResumeApi: vi.fn(),
  getResumeApi: vi.fn(),
  previewHtmlApi: vi.fn(),
  previewPdfApi: vi.fn(),
  updateResumeApi: vi.fn(),
}))

vi.mock("@/api/ai", () => ({
  getResumeChatSessionsApi: (...args: unknown[]) => getResumeChatSessionsApi(...args),
  createResumeChatSessionApi: (...args: unknown[]) => createResumeChatSessionApi(...args),
  deleteResumeChatSessionApi: vi.fn(),
  pinResumeChatSessionApi: vi.fn(),
  renameResumeChatSessionApi: vi.fn(),
  searchResumeChatSessionsApi: (...args: unknown[]) => searchResumeChatSessionsApi(...args),
}))

vi.mock("@/utils/toast", () => ({ showGlobalToast: vi.fn() }))

function makeSession(overrides: Partial<AiChatSession> = {}): AiChatSession {
  return {
    id: 101,
    resume_id: 20,
    title: "请帮我简单总结",
    is_pinned: false,
    message_count: 2,
    last_message: "好的",
    create_time: "2026-12-06 10:00:00",
    update_time: "2026-12-06 10:00:00",
    ...overrides,
  }
}

function mountSidebar() {
  return mount(WorkspaceSidebar, {
    global: {
      stubs: {
        BrandLogo: true,
        WorkspaceUserMenu: true,
        ConfirmPopover: true,
        Teleport: true,
      },
    },
  })
}

describe("WorkspaceSidebar 空态与 Agent 导航", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    const bridge = useWorkspaceBridge()
    bridge.clearFlushSave()
    bridge.clearOpenAgent()
    route.path = "/workspace/10"
    route.params = { id: "10" }

    listResumesApi.mockResolvedValue({
      items: [
        { id: 10, title: "新建空简历", update_time: "2026-12-06 10:40:00" },
        { id: 20, title: "已有对话简历", update_time: "2026-12-06 10:30:00" },
      ],
      total: 2,
      page: 1,
      page_size: 48,
    })

    getResumeChatSessionsApi.mockImplementation(async (resumeId: number) => {
      if (resumeId === 20) {
        return [
          makeSession({ id: 101, resume_id: 20, title: "首条对话", update_time: "2026-12-06 10:20:00" }),
          makeSession({ id: 102, resume_id: 20, title: "第二条对话", update_time: "2026-12-06 10:10:00" }),
        ]
      }
      return []
    })
  })

  it("新建空简历不自动展开，避免侧栏露出一截空白；手动展开展示可点击空态", async () => {
    const openAgentSpy = vi.fn()
    useWorkspaceBridge().registerOpenAgent(openAgentSpy)

    const wrapper = mountSidebar()
    await flushPromises()

    // 空简历未自动展开，没有空态行也没有空白子容器
    const toggleBtn = wrapper.find('button[aria-label="展开对话"]')
    expect(toggleBtn.exists()).toBe(true)
    expect(toggleBtn.attributes("aria-expanded")).toBe("false")
    expect(wrapper.find("[data-empty-session]").exists()).toBe(false)

    // 手动展开空简历：显示「暂无对话，点击开始」，点击后切到 Agent 且不建空会话
    await toggleBtn.trigger("click")
    await flushPromises()

    const emptyRow = wrapper.find("[data-empty-session]")
    expect(emptyRow.exists()).toBe(true)
    expect(emptyRow.text()).toContain("暂无对话，点击开始")

    await emptyRow.trigger("click")
    await flushPromises()
    expect(openAgentSpy).toHaveBeenCalledTimes(1)
    expect(createResumeChatSessionApi).not.toHaveBeenCalled()
  })

  it("当前空简历产生第一条对话后自动展开侧栏", async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.find("[data-session-row]").exists()).toBe(false)

    const chatStore = useChatStore()
    createResumeChatSessionApi.mockResolvedValueOnce(
      makeSession({ id: 201, resume_id: 10, title: "新对话" }),
    )
    await chatStore.createSession(10)
    await flushPromises()

    const rows = wrapper.findAll("[data-session-row]")
    expect(rows).toHaveLength(1)
    expect(rows[0].text()).toContain("新对话")
  })

  it("已有对话的简历自动展开；点击同简历当前会话、另一会话、新建对话均切回 Agent，点父行不打断编辑", async () => {
    route.path = "/workspace/20"
    route.params = { id: "20" }
    const openAgentSpy = vi.fn()
    useWorkspaceBridge().registerOpenAgent(openAgentSpy)

    const wrapper = mountSidebar()
    await flushPromises()

    const rows = wrapper.findAll("[data-session-row]")
    expect(rows).toHaveLength(2)

    // 点击当前已激活的第一条对话：仍触发 openAgent
    await rows[0].trigger("click")
    await flushPromises()
    expect(openAgentSpy).toHaveBeenCalledTimes(1)

    // 点击当前简历的第二条对话：切换会话并触发 openAgent
    await rows[1].trigger("click")
    await flushPromises()
    expect(useChatStore().activeSessionId(20)).toBe(102)
    expect(openAgentSpy).toHaveBeenCalledTimes(2)

    // 点击当前简历的「新建对话」按钮：建会话并触发 openAgent
    createResumeChatSessionApi.mockResolvedValueOnce(
      makeSession({ id: 103, resume_id: 20, title: "新对话" }),
    )
    const newBtns = wrapper.findAll("[data-new-session]")
    await newBtns[1].trigger("click")
    await flushPromises()
    expect(createResumeChatSessionApi).toHaveBeenCalledWith(20, undefined)
    expect(openAgentSpy).toHaveBeenCalledTimes(3)

    // 点击当前简历父行本身：只折叠/展开，不触发 openAgent
    await wrapper.find('button[aria-label="已有对话简历"]').trigger("click")
    await flushPromises()
    expect(openAgentSpy).toHaveBeenCalledTimes(3)
    expect(useResumeStore().resumeList).toHaveLength(2)
  })
})
