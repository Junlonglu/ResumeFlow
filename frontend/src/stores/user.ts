import { defineStore } from "pinia"
import { loginApi, meApi } from "@/api/auth"
import { resetAllResumeChatStreams } from "@/stores/chatStream"
import type { UserInfo } from "@/types/user"

export const useUserStore = defineStore("user", {
  state: () => ({
    token: localStorage.getItem("vitaflow_token") || "",
    userInfo: null as UserInfo | null,
  }),
  actions: {
    async login(email: string, password: string) {
      const data = await loginApi({ email, password })
      this.token = data.access_token
      this.userInfo = data.user
      localStorage.setItem("vitaflow_token", data.access_token)
    },
    logout() {
      resetAllResumeChatStreams()
      this.token = ""
      this.userInfo = null
      localStorage.removeItem("vitaflow_token")
    },
    /** 改密后接住新签发的 token：旧 token 已被版本号吊销。 */
    setToken(token: string) {
      this.token = token
      localStorage.setItem("vitaflow_token", token)
    },
    async getUserInfo() {
      this.userInfo = await meApi()
    },
    /** 同步服务端最新的 Flow Points 余额，确保侧边栏与当前页展示一致。 */
    setFlowPoints(balance: number | null | undefined) {
      if (this.userInfo && typeof balance === "number" && Number.isFinite(balance)) {
        this.userInfo.flow_points = balance
      }
    },
  },
})
