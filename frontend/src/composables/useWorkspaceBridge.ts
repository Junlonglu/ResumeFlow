import { ref } from "vue"
import { showGlobalToast } from "@/utils/toast"

/**
 * 工作区外壳与编辑器之间的桥接：
 * - `flushSave`：侧栏切换简历/页面前，把编辑器里防抖未落库的改动刷掉。
 * - `openAgent`：侧栏点击当前简历的对话或新建对话时，把编辑器切回 Flow Agent 面板。
 * 编辑器在挂载时注册，卸载时按引用注销。
 */
type FlushHandler = () => Promise<void>
type OpenAgentHandler = () => void

const flushHandler = ref<FlushHandler | null>(null)
const openAgentHandler = ref<OpenAgentHandler | null>(null)

export function useWorkspaceBridge() {
  function registerFlushSave(handler: FlushHandler) {
    flushHandler.value = handler
  }

  function clearFlushSave(handler?: FlushHandler) {
    if (!handler || flushHandler.value === handler) flushHandler.value = null
  }

  /** 保存失败时显式提醒用户，不再静默吞错导致改动悄无声息丢失。 */
  async function flushSave() {
    if (!flushHandler.value) return
    try {
      await flushHandler.value()
    } catch {
      showGlobalToast("离开前自动保存失败，请确认网络或返回检查最近修改", "error")
    }
  }

  function registerOpenAgent(handler: OpenAgentHandler) {
    openAgentHandler.value = handler
  }

  function clearOpenAgent(handler?: OpenAgentHandler) {
    if (!handler || openAgentHandler.value === handler) openAgentHandler.value = null
  }

  function openAgent() {
    openAgentHandler.value?.()
  }

  return {
    registerFlushSave,
    clearFlushSave,
    flushSave,
    registerOpenAgent,
    clearOpenAgent,
    openAgent,
  }
}
