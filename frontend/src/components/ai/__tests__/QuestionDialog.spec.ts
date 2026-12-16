import { describe, expect, it } from "vitest"
import { mount } from "@vue/test-utils"
import QuestionDialog from "../QuestionDialog.vue"

describe("QuestionDialog", () => {
  it("输入框为空时按 Tab 自动填入去掉前缀的示例模板，非空时不覆盖用户内容", async () => {
    const wrapper = mount(QuestionDialog, {
      props: {
        open: true,
        questions: [
          {
            question: "实习的公司名称、岗位及起止时间？",
            hint: "例如：某科技有限公司 / 后端开发实习生 / 2025.07-2025.10",
          },
        ],
      },
      global: {
        stubs: {
          Teleport: true,
        },
      },
    })

    const textarea = wrapper.find("textarea")
    expect(textarea.exists()).toBe(true)
    expect(wrapper.text()).toContain("填入示例后修改")

    await textarea.trigger("keydown", { key: "Tab" })
    expect((textarea.element as HTMLTextAreaElement).value).toBe("某科技有限公司 / 后端开发实习生 / 2025.07-2025.10")
    expect(wrapper.text()).not.toContain("填入示例后修改")

    await textarea.setValue("字节跳动 / 后端实习生")
    await textarea.trigger("keydown", { key: "Tab" })
    expect((textarea.element as HTMLTextAreaElement).value).toBe("字节跳动 / 后端实习生")
  })

  it("以「如果/如何」开头时不会误截断首字，带冒号的「如：」才会去前缀", async () => {
    const wrapper = mount(QuestionDialog, {
      props: {
        open: true,
        questions: [
          { question: "还有其它实习吗？", hint: "如果有多段实习，请按时间倒序列出" },
          { question: "请简述核心职责", hint: "如：负责订单接口重构，延迟降低 30%" },
        ],
      },
      global: { stubs: { Teleport: true } },
    })

    const textarea = wrapper.find("textarea")
    await textarea.trigger("keydown", { key: "Tab" })
    expect((textarea.element as HTMLTextAreaElement).value).toBe("如果有多段实习，请按时间倒序列出")

    // 切到第 2 题，验证带冒号的「如：」正常去前缀
    const dots = wrapper.findAll("button[title^='第 ']")
    await dots[1].trigger("click")
    await wrapper.find("textarea").trigger("keydown", { key: "Tab" })
    expect((wrapper.find("textarea").element as HTMLTextAreaElement).value).toBe("负责订单接口重构，延迟降低 30%")
  })
})
