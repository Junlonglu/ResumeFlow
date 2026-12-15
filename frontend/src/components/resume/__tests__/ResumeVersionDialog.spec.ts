import { beforeEach, describe, expect, it, vi } from "vitest"
import { flushPromises, mount } from "@vue/test-utils"
import ResumeVersionDialog from "../ResumeVersionDialog.vue"

const listVersionsMock = vi.fn()
const getVersionMock = vi.fn()
const deleteVersionMock = vi.fn()

vi.mock("@/api/resume", () => ({
  listResumeVersionsApi: (...args: unknown[]) => listVersionsMock(...args),
  getResumeVersionApi: (...args: unknown[]) => getVersionMock(...args),
  createResumeVersionApi: vi.fn(),
  previewResumeVersionHtmlApi: vi.fn(),
  restoreResumeVersionApi: vi.fn(),
  deleteResumeVersionApi: (...args: unknown[]) => deleteVersionMock(...args),
}))

vi.mock("@/utils/toast", () => ({
  showGlobalToast: vi.fn(),
}))

const AppDialogStub = {
  props: ["open", "title"],
  template: `<div v-if="open" class="app-dialog-stub"><slot /><slot name="footer" /></div>`,
}

const ConfirmDialogStub = {
  props: ["open", "title", "confirmText"],
  emits: ["update:open", "confirm"],
  template: `<div v-if="open" class="confirm-dialog-stub" :data-title="title"><button class="confirm-ok" @click="$emit('confirm')">{{ confirmText }}</button></div>`,
}

describe("ResumeVersionDialog 删除版本", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listVersionsMock.mockResolvedValue({
      items: [
        { id: 10, reason: "投递前存档", source: "manual", template_id: "tech", size_bytes: 1024, create_time: "2026-01-02T10:00:00" },
        { id: 9, reason: "AI 修改前", source: "ai", template_id: "tech", size_bytes: 980, create_time: "2026-01-01T10:00:00" },
      ],
      total: 2,
      page: 1,
      page_size: 50,
    })
    getVersionMock.mockImplementation(async (_resumeId: number, versionId: number) => ({
      id: versionId,
      reason: versionId === 10 ? "投递前存档" : "AI 修改前",
      source: versionId === 10 ? "manual" : "ai",
      template_id: "tech",
      size_bytes: 1024,
      resume_data: { basics: { name: `版本${versionId}` } },
      template_config: {},
    }))
    deleteVersionMock.mockResolvedValue(null)
  })

  it("删除当前选中的版本后自动切换到下一条并更新总数", async () => {
    const wrapper = mount(ResumeVersionDialog, {
      props: {
        open: true,
        resumeId: 7,
        currentData: { basics: { name: "当前" } },
      },
      global: {
        stubs: {
          AppDialog: AppDialogStub,
          ConfirmDialog: ConfirmDialogStub,
        },
      },
    })

    await flushPromises()
    expect(wrapper.text()).toContain("共 2 个版本")

    const deleteBtn = wrapper.find('button[aria-label="删除版本：投递前存档"]')
    await deleteBtn.trigger("click")

    const confirmDialog = wrapper.find('.confirm-dialog-stub[data-title="删除该版本备份？"]')
    expect(confirmDialog.exists()).toBe(true)

    await confirmDialog.find(".confirm-ok").trigger("click")
    await flushPromises()

    expect(deleteVersionMock).toHaveBeenCalledWith(7, 10)
    expect(wrapper.text()).toContain("共 1 个版本")
    expect(wrapper.find('[data-version-id="10"]').exists()).toBe(false)
    expect(wrapper.find('[data-version-id="9"]').exists()).toBe(true)
    expect(getVersionMock).toHaveBeenLastCalledWith(7, 9)
  })

  it("删完最后一个版本后回到空态", async () => {
    listVersionsMock.mockResolvedValueOnce({
      items: [{ id: 10, reason: "唯一快照", source: "manual", template_id: "tech", size_bytes: 512 }],
      total: 1,
      page: 1,
      page_size: 50,
    })

    const wrapper = mount(ResumeVersionDialog, {
      props: {
        open: true,
        resumeId: 7,
        currentData: { basics: { name: "当前" } },
      },
      global: {
        stubs: {
          AppDialog: AppDialogStub,
          ConfirmDialog: ConfirmDialogStub,
        },
      },
    })

    await flushPromises()
    await wrapper.find('button[aria-label="删除版本：唯一快照"]').trigger("click")
    await wrapper.find('.confirm-dialog-stub[data-title="删除该版本备份？"] .confirm-ok').trigger("click")
    await flushPromises()

    expect(deleteVersionMock).toHaveBeenCalledWith(7, 10)
    expect(wrapper.text()).toContain("还没有版本快照")
  })

  it("存在未加载分页时删除版本会重拉列表，避免偏移分页漏项", async () => {
    listVersionsMock
      .mockResolvedValueOnce({
        items: [
          { id: 60, reason: "第1页第一条", source: "manual", template_id: "tech", size_bytes: 512 },
          { id: 59, reason: "第1页第二条", source: "ai", template_id: "tech", size_bytes: 512 },
        ],
        total: 60,
        page: 1,
        page_size: 50,
      })
      .mockResolvedValueOnce({
        items: [
          { id: 59, reason: "第1页第二条", source: "ai", template_id: "tech", size_bytes: 512 },
          { id: 58, reason: "补位条", source: "ai", template_id: "tech", size_bytes: 512 },
        ],
        total: 59,
        page: 1,
        page_size: 50,
      })

    const wrapper = mount(ResumeVersionDialog, {
      props: {
        open: true,
        resumeId: 7,
        currentData: { basics: { name: "当前" } },
      },
      global: {
        stubs: {
          AppDialog: AppDialogStub,
          ConfirmDialog: ConfirmDialogStub,
        },
      },
    })

    await flushPromises()
    await wrapper.find('button[aria-label="删除版本：第1页第一条"]').trigger("click")
    await wrapper.find('.confirm-dialog-stub[data-title="删除该版本备份？"] .confirm-ok').trigger("click")
    await flushPromises()

    expect(deleteVersionMock).toHaveBeenCalledWith(7, 60)
    expect(listVersionsMock).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[data-version-id="58"]').exists()).toBe(true)
  })
})
