import { ref } from "vue"
import { listAvatarsApi, type AvatarItem } from "@/api/avatar"
import { AVATAR_MAX_BYTES, AVATAR_MAX_LABEL } from "@/utils/avatar"
import { errorMessage } from "@/utils/errorText"
import { showGlobalToast } from "@/utils/toast"

/** 校验并读取本地头像文件为 Data URL；超限或读取失败时弹提示并返回 null。 */
export async function readAvatarFile(file: File): Promise<string | null> {
  if (file.size > AVATAR_MAX_BYTES) {
    showGlobalToast(`图片不能超过 ${AVATAR_MAX_LABEL}`, "error")
    return null
  }
  return new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = (ev) => {
      const result = String(ev.target?.result || "")
      if (!result) {
        showGlobalToast("图片读取失败，请重试", "error")
        resolve(null)
        return
      }
      resolve(result)
    }
    reader.onerror = () => {
      showGlobalToast("图片读取失败，请重试", "error")
      resolve(null)
    }
    reader.readAsDataURL(file)
  })
}

/** 复用头像库加载状态，避免在基本信息表单与头像弹窗中各维护一份请求逻辑。 */
export function useAvatarLibrary() {
  const libraryLoading = ref(false)
  const libraryError = ref("")
  const libraryItems = ref<AvatarItem[]>([])

  async function refreshLibrary() {
    libraryLoading.value = true
    libraryError.value = ""
    try {
      const result = await listAvatarsApi()
      libraryItems.value = result.items
    } catch (error: unknown) {
      libraryItems.value = []
      libraryError.value = errorMessage(error, "头像库读取失败")
    } finally {
      libraryLoading.value = false
    }
  }

  return {
    libraryLoading,
    libraryError,
    libraryItems,
    refreshLibrary,
  }
}
