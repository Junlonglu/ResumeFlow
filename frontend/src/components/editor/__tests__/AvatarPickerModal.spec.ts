import { beforeEach, describe, expect, it, vi } from "vitest"
import { flushPromises, mount } from "@vue/test-utils"
import AvatarPickerModal from "../AvatarPickerModal.vue"
import { readAvatarFile } from "@/composables/useAvatarLibrary"
import { AVATAR_MAX_BYTES } from "@/utils/avatar"

const listAvatarsMock = vi.fn()
const uploadAvatarMock = vi.fn()
const toastMock = vi.fn()

vi.mock("@/api/avatar", () => ({
  listAvatarsApi: (...args: unknown[]) => listAvatarsMock(...args),
}))

vi.mock("@/api/file", () => ({
  uploadAvatarApi: (...args: unknown[]) => uploadAvatarMock(...args),
}))

vi.mock("@/utils/toast", () => ({
  showGlobalToast: (...args: unknown[]) => toastMock(...args),
}))

const AppDialogStub = {
  props: ["open"],
  template: `<div v-if="open" class="picker-dialog-stub"><slot /></div>`,
}

const AvatarCropperStub = {
  props: ["open", "imageUrl", "submitting", "keepOpenOnConfirm"],
  emits: ["update:open", "confirm", "cancel"],
  methods: {
    emitConfirm(this: { $emit: (event: string, ...args: unknown[]) => void }) {
      this.$emit("confirm", new Blob(["img"], { type: "image/jpeg" }))
    },
  },
  template: `
    <div v-if="open" class="cropper-stub" :data-submitting="String(Boolean(submitting))">
      <button class="crop-confirm" @click="emitConfirm">确认</button>
      <button class="crop-cancel" @click="$emit('cancel'); $emit('update:open', false)">取消</button>
    </div>
  `,
}

describe("AvatarPickerModal", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listAvatarsMock.mockResolvedValue({ items: [], total: 0, limit: 30 })
  })

  it("直进裁剪模式上传失败后保持裁剪框可见可重试，取消时彻底清理并关闭", async () => {
    uploadAvatarMock.mockRejectedValueOnce(new Error("网络异常"))

    const wrapper = mount(AvatarPickerModal, {
      props: {
        open: true,
        initialCropUrl: "/api/files/ai-chat/1_a.jpg",
        initialCropName: "a.jpg",
      },
      global: {
        stubs: {
          AppDialog: AppDialogStub,
          AvatarCropperModal: AvatarCropperStub,
        },
      },
    })

    await flushPromises()
    expect(wrapper.find(".picker-dialog-stub").exists()).toBe(false)
    expect(wrapper.find(".cropper-stub").exists()).toBe(true)

    await wrapper.find(".crop-confirm").trigger("click")
    await flushPromises()

    expect(toastMock).toHaveBeenCalledWith("网络异常", "error")
    // 失败后裁剪框仍然可见，不会陷入不可见僵尸态
    expect(wrapper.find(".cropper-stub").exists()).toBe(true)
    expect(wrapper.emitted("update:open")).toBeUndefined()

    await wrapper.find(".crop-cancel").trigger("click")
    expect(wrapper.emitted("crop-cleared")).toHaveLength(1)
    expect(wrapper.emitted("update:open")).toEqual([[false]])
  })

  it("readAvatarFile 对超过上限的文件直接拦截并提示", async () => {
    const bigFile = new File([new Uint8Array(AVATAR_MAX_BYTES + 1)], "huge.png", { type: "image/png" })
    const result = await readAvatarFile(bigFile)
    expect(result).toBeNull()
    expect(toastMock).toHaveBeenCalledWith(expect.stringContaining("图片不能超过"), "error")
  })
})
