import { beforeEach, describe, expect, it, vi } from "vitest"
import { flushPromises, mount } from "@vue/test-utils"
import AiComposer from "../AiComposer.vue"

vi.mock("@/api/file", () => ({
  uploadAiChatImageApi: vi.fn(),
}))

const ActionMenuStub = {
  props: ["items"],
  emits: ["select"],
  template: `
    <div class="action-menu-stub">
      <slot name="trigger" />
      <div role="menu">
        <button
          v-for="item in items"
          :key="item.key"
          type="button"
          role="menuitem"
          :disabled="item.disabled"
          @click="$emit('select', item.key)"
        >
          {{ item.label }}<span v-if="item.hint">{{ item.hint }}</span>
        </button>
      </div>
    </div>
  `,
}

describe("AiComposer 简历头像快捷入口", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("纯文本模型下开启 allowAvatarAction 时仍显示 + 菜单且可直接打开头像弹窗", async () => {
    const wrapper = mount(AiComposer, {
      props: {
        supportsMultimodal: false,
        allowAvatarAction: true,
      },
      global: {
        stubs: {
          Select: true,
          ConfirmDialog: true,
          ActionMenu: ActionMenuStub,
        },
      },
    })

    const plusBtn = wrapper.find('button[aria-label="添加图片或更换简历头像"]')
    expect(plusBtn.exists()).toBe(true)

    const menuItems = wrapper.findAll('[role="menuitem"]')
    expect(menuItems.length).toBe(2)
    expect(menuItems[0].text()).toContain("设置 / 更换简历头像")
    expect(menuItems[1].text()).toContain("需多模态")
    expect((menuItems[1].element as HTMLButtonElement).disabled).toBe(true)

    await menuItems[0].trigger("click")
    expect(wrapper.emitted("open-avatar-picker")).toHaveLength(1)
  })

  it("待发附件缩略图点击「设头像」后触发回调并从附件列表移出", async () => {
    const wrapper = mount(AiComposer, {
      props: {
        supportsMultimodal: true,
        allowAvatarAction: true,
      },
      global: {
        stubs: {
          Select: true,
          ConfirmDialog: true,
        },
      },
    })

    await (wrapper.vm as unknown as { setDraft: (t: string, a: unknown[]) => Promise<void> }).setDraft("", [
      { url: "/api/files/ai-chat/1_abc.jpg?sig=x", name: "photo.jpg", content_type: "image/jpeg", object_name: "ai-chat/1_abc.jpg" },
    ])
    await flushPromises()

    const setAvatarBtn = wrapper.findAll("button").find((btn) => btn.text().trim() === "设头像")
    expect(setAvatarBtn).toBeDefined()
    await setAvatarBtn!.trigger("click")

    const emitted = wrapper.emitted("set-avatar-from-attachment")
    expect(emitted).toHaveLength(1)
    expect(emitted![0][0]).toEqual({
      file: null,
      url: "/api/files/ai-chat/1_abc.jpg?sig=x",
      name: "photo.jpg",
    })
    expect(wrapper.findAll("img").length).toBe(0)
  })
})
