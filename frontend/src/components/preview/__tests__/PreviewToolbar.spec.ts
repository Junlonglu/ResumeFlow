import { mount } from "@vue/test-utils"
import { describe, expect, it } from "vitest"
import PreviewToolbar from "../PreviewToolbar.vue"

const mountOptions = {
  global: {
    directives: {
      "scroll-hint": {},
    },
  },
}

describe("PreviewToolbar", () => {
  it("HTML 实时模式下展示按需核对 PDF 按钮并触发切入 PDF 模式", async () => {
    const wrapper = mount(PreviewToolbar, {
      ...mountOptions,
      props: {
        scale: 0.85,
        mode: "html",
        showModeToggle: true,
        pageCount: 1,
      },
    })

    expect(wrapper.find('[role="tablist"]').exists()).toBe(false)
    const checkBtn = wrapper.findAll("button").find((btn) => btn.text().includes("核对 PDF"))
    expect(checkBtn).toBeDefined()

    await checkBtn!.trigger("click")
    expect(wrapper.emitted("update:mode")).toEqual([["pdf"]])
  })

  it("多页窄屏时操作区支持横向滚动并完整展示一键一页按钮", async () => {
    const wrapper = mount(PreviewToolbar, {
      ...mountOptions,
      props: {
        scale: 0.41,
        mode: "html",
        showModeToggle: true,
        showOnePageFit: true,
        pageCount: 2,
      },
    })

    const actions = wrapper.find("[data-preview-toolbar-actions]")
    expect(actions.exists()).toBe(true)
    expect(actions.classes()).toContain("overflow-x-auto")

    const fitOnePageBtn = wrapper.findAll("button").find((btn) => btn.text().includes("一键一页"))
    expect(fitOnePageBtn).toBeDefined()
    await fitOnePageBtn!.trigger("click")
    expect(wrapper.emitted("fitOnePage")).toHaveLength(1)
  })

  it("PDF 核对模式下展示返回实时预览与手动刷新按钮", async () => {
    const wrapper = mount(PreviewToolbar, {
      ...mountOptions,
      props: {
        scale: 0.85,
        mode: "pdf",
        showModeToggle: true,
        pageCount: 2,
      },
    })

    expect(wrapper.text()).toContain("PDF 导出效果")
    const backBtn = wrapper.findAll("button").find((btn) => btn.text().includes("返回"))
    expect(backBtn).toBeDefined()
    await backBtn!.trigger("click")
    expect(wrapper.emitted("update:mode")).toEqual([["html"]])

    const refreshBtn = wrapper.find('button[aria-label="重新生成 PDF 导出效果"]')
    expect(refreshBtn.exists()).toBe(true)
    await refreshBtn.trigger("click")
    expect(wrapper.emitted("refreshPdf")).toHaveLength(1)
  })
})
