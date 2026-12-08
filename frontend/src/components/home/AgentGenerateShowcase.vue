<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue"
import {
  ArrowUp,
  Bot,
  ChevronDown,
  Github,
  Loader2,
  LoaderCircle,
  Mail,
  MapPin,
  Phone,
  Plus,
  RotateCcw,
  Sparkles,
} from "lucide-vue-next"
import ToolSteps from "@/components/ai/ToolSteps.vue"
import type { ToolStep } from "@/api/ai"
import {
  COMPOSER_INPUT_CLASS,
  COMPOSER_SEND_CLASS,
  COMPOSER_SHELL_CLASS,
  COMPOSER_TOOLBAR_CLASS,
  COMPOSER_TOOL_BUTTON_CLASS,
} from "@/components/ai/composerStyles"

type PresetId = "backend" | "frontend"
type PaperStyleId = "classic" | "slate" | "teal"

interface GeneratePreset {
  id: PresetId
  label: string
  avatarBg: string
  suitColor: string
  userInput: string
  replyText: string
  toolTemplates: {
    skillLabel: string
    skillDetail: string
    searchLabel: string
    searchDetail: string
    writeLabel: string
    writeDetail: string
  }
  resume: {
    name: string
    role: string
    city: string
    phone: string
    email: string
    github: string
    education: {
      school: string
      major: string
      period: string
      courses: string
    }
    internships: {
      company: string
      title: string
      period: string
      bullets: string[]
    }[]
    projects: {
      name: string
      role: string
      period: string
      stack: string
      bullets: string[]
    }[]
    skills: { label: string; content: string }[]
    awards: string
  }
}

const presets: GeneratePreset[] = [
  {
    id: "backend",
    label: "后端开发实习",
    avatarBg: "#eef2ff",
    suitColor: "#1e3a8a",
    userInput:
      "我是 26 届软件工程本科，去年在启明实验室实习了 4 个月，做企业知识库检索优化；课余用 FastAPI、MySQL 和 Redis 写过校园活动报名系统，想投后端开发实习，帮我生成一份一页简历。",
    replyText:
      "已按「后端开发实习」整理成一页简历，突出了知识库检索与 FastAPI + Redis 并发防超卖。你可以直接点右侧查看，或继续告诉我调整哪一段。",
    toolTemplates: {
      skillLabel: "加载技能：按岗位起稿",
      skillDetail: "对齐后端实习结构与一页篇幅",
      searchLabel: "拆解个人背景与经历要点",
      searchDetail: "提取 1 段教育、1 段实习、1 个核心项目",
      writeLabel: "写入结构化简历并排版",
      writeDetail: "生成 5 个模块，适配一页 A4",
    },
    resume: {
      name: "林知行",
      role: "后端开发实习生（2026 届）",
      city: "上海",
      phone: "138-0000-0000",
      email: "linzhixing@example.com",
      github: "github.com/linzhixing",
      education: {
        school: "示例大学",
        major: "软件工程 · 本科",
        period: "2022.09 - 2026.06",
        courses: "主修课程：数据结构与算法、操作系统、数据库系统原理、计算机网络",
      },
      internships: [
        {
          company: "启明实验室",
          title: "后端研发实习生",
          period: "2025.06 - 2025.10",
          bullets: [
            "参与企业知识库混合检索服务开发，结合向量召回与关键词过滤，优化长文档问答相关度。",
            "基于 FastAPI 封装检索与文档解析异步接口，补充核心路径回归测试集与耗时监控埋点。",
            "排查 MySQL 高频查询慢 SQL，通过联合索引改写与 Redis 热点缓存降低接口响应耗时。",
          ],
        },
      ],
      projects: [
        {
          name: "校园活动报名与名额管理系统",
          role: "后端开发",
          period: "2025.03 - 2025.05",
          stack: "Python · FastAPI · MySQL · Redis · Docker",
          bullets: [
            "设计活动发布、报名审核与候补队列等核心表结构及 RESTful API，支撑校内多场讲座报名。",
            "使用 Redis Lua 脚本实现名额原子扣减与接口限频，防止高并发抢票场景下的数据超卖。",
          ],
        },
      ],
      skills: [
        { label: "后端与语言", content: "熟练掌握 Python / FastAPI，熟悉 RESTful API 设计与异步编程；了解 Go 基础。" },
        { label: "数据库与中间件", content: "熟悉 MySQL 索引与事务机制，掌握 Redis 缓存、分布式锁与常见数据结构应用。" },
        { label: "工程与工具", content: "熟练使用 Git、Docker Compose 与 Linux 常用排错命令，具备完整接口测试习惯。" },
      ],
      awards: "示例大学二等奖学金（2024） · 全国大学生软件创新大赛省级二等奖（2025）",
    },
  },
  {
    id: "frontend",
    label: "前端开发实习",
    avatarBg: "#f0fdfa",
    suitColor: "#1f2937",
    userInput:
      "我是 26 届数字媒体技术本科，熟悉 Vue 3、TypeScript 和 Tailwind，做过在线文档审阅台前端和一个移动端校园课表项目，想投前端开发实习，帮我生成一份简历。",
    replyText:
      "已为你生成「前端开发实习」一页简历，重点展开了 Vue 3 组件封装、流式交互与移动端适配细节，可继续对话微调。",
    toolTemplates: {
      skillLabel: "加载技能：按岗位起稿",
      skillDetail: "对齐前端实习结构与技术栈展示",
      searchLabel: "拆解技术栈与代表项目",
      searchDetail: "提取 1 段教育、1 段实习、1 个独立项目",
      writeLabel: "写入结构化简历并排版",
      writeDetail: "生成 5 个模块，适配一页 A4",
    },
    resume: {
      name: "陈思远",
      role: "前端开发实习生（2026 届）",
      city: "杭州",
      phone: "139-0000-0000",
      email: "chensiyuan@example.com",
      github: "github.com/chensiyuan",
      education: {
        school: "示例大学",
        major: "数字媒体技术 · 本科",
        period: "2022.09 - 2026.06",
        courses: "主修课程：Web 前端工程、人机交互设计、数据结构、计算机图形学",
      },
      internships: [
        {
          company: "星云效率工具团队",
          title: "前端开发实习生",
          period: "2025.07 - 2025.10",
          bullets: [
            "基于 Vue 3 + TypeScript 参与文档协同审阅台开发，实现逐条 Diff 对比视图与键盘快捷操作。",
            "封装通用弹窗、下拉选择与表单校验组件，沉淀亮暗双主题语义变量，统一桌面与移动端体验。",
            "配合后端接入 SSE 流式响应，处理断线重连、滚动跟随与骨架屏加载态。",
          ],
        },
      ],
      projects: [
        {
          name: "轻量校园课表与日程 Web 应用",
          role: "独立开发",
          period: "2025.03 - 2025.05",
          stack: "Vue 3 · TypeScript · Tailwind CSS · Vite · Pinia",
          bullets: [
            "支持教务课表一键导入、周视图手势切换与本地离线缓存，适配主流手机浏览器屏幕。",
            "通过路由懒加载与资源按需拆分压缩首屏包体积，优化弱网环境下的打开速度。",
          ],
        },
      ],
      skills: [
        { label: "前端核心", content: "熟练掌握 TypeScript、ES6+、HTML5 / CSS3，熟悉 Vue 3 Composition API 与 Pinia。" },
        { label: "样式与工程", content: "熟练使用 Tailwind CSS、Vite 构建配置与响应式布局，注重无障碍与细节交互。" },
        { label: "协作与测试", content: "熟练使用 Git 分支协作，了解 Vitest 单元测试与前后端接口联调排查。" },
      ],
      awards: "示例大学优秀学生奖学金（2024） · 高校 Web 应用设计竞赛一等奖（2025）",
    },
  },
]

const paperStyles: { id: PaperStyleId; label: string; accent: string }[] = [
  { id: "classic", label: "经典蓝", accent: "#2563eb" },
  { id: "slate", label: "极简黑", accent: "#18181b" },
  { id: "teal", label: "现代青", accent: "#0f766e" },
]

const activePresetId = ref<PresetId>("backend")
const activePaperStyle = ref<PaperStyleId>("classic")

// 演示状态：typing -> sendPulse -> submitted + phase 1..3 -> 停留 5s -> 自动切下一个示例循环播放
const typedCount = ref(0)
const submitted = ref(false)
const sendPulse = ref(false)
const phase = ref(0)

let timers: number[] = []

const currentPreset = computed(
  () => presets.find((p) => p.id === activePresetId.value) ?? presets[0],
)
const accentColor = computed(
  () => paperStyles.find((s) => s.id === activePaperStyle.value)?.accent ?? "#2563eb",
)
const visibleInput = computed(() =>
  currentPreset.value.userInput.slice(0, typedCount.value),
)
const isTyping = computed(
  () => !submitted.value && typedCount.value < currentPreset.value.userInput.length,
)
const isStreaming = computed(() => submitted.value && phase.value < 3)

/** 复用真实 ToolSteps 组件的数据结构，与工作区处理流程保持一致 */
const liveToolSteps = computed<ToolStep[]>(() => {
  if (!submitted.value) return []
  const t = currentPreset.value.toolTemplates
  const list: ToolStep[] = []
  if (phase.value >= 1) {
    list.push({
      id: "step-skill",
      kind: "skill",
      name: "use_skill",
      label: t.skillLabel,
      status: "end",
      ok: true,
      duration_ms: 120,
      detail: t.skillDetail,
    })
    list.push({
      id: "step-extract",
      kind: "tool",
      name: "extract_profile",
      label: t.searchLabel,
      status: phase.value >= 2 ? "end" : "start",
      ok: phase.value >= 2 ? true : undefined,
      duration_ms: phase.value >= 2 ? 640 : undefined,
      detail: phase.value >= 2 ? t.searchDetail : undefined,
    })
  }
  if (phase.value >= 2) {
    list.push({
      id: "step-write",
      kind: "tool",
      name: "update_resume",
      label: t.writeLabel,
      status: phase.value >= 3 ? "end" : "start",
      ok: phase.value >= 3 ? true : undefined,
      duration_ms: phase.value >= 3 ? 820 : undefined,
      detail: phase.value >= 3 ? t.writeDetail : undefined,
    })
  }
  return list
})

const liveStatusText = computed(() => {
  if (!isStreaming.value) return ""
  if (phase.value === 0) return "正在理解你的经历与目标岗位…"
  if (phase.value === 1) return "正在整理经历要点…"
  return "正在排版一页 A4 简历…"
})

function clearTimers() {
  for (const id of timers) window.clearTimeout(id)
  timers = []
}

function runSequence(preset: GeneratePreset) {
  clearTimers()
  typedCount.value = 0
  submitted.value = false
  sendPulse.value = false
  phase.value = 0

  const fullText = preset.userInput
  let pos = 0

  const tick = () => {
    pos = Math.min(fullText.length, pos + 1)
    typedCount.value = pos
    if (pos < fullText.length) {
      timers.push(window.setTimeout(tick, 34))
    } else {
      timers.push(window.setTimeout(() => (sendPulse.value = true), 260))
      timers.push(
        window.setTimeout(() => {
          sendPulse.value = false
          submitted.value = true
        }, 520),
      )
      timers.push(window.setTimeout(() => (phase.value = 1), 950))
      timers.push(window.setTimeout(() => (phase.value = 2), 1850))
      timers.push(
        window.setTimeout(() => {
          phase.value = 3
          // 一直循环播放：停留 5.5s 后自动切到下一示例重播
          timers.push(
            window.setTimeout(() => {
              const nextId: PresetId = activePresetId.value === "backend" ? "frontend" : "backend"
              activePresetId.value = nextId
              const nextPreset = presets.find((p) => p.id === nextId) ?? presets[0]
              runSequence(nextPreset)
            }, 5500),
          )
        }, 2800),
      )
    }
  }

  timers.push(window.setTimeout(tick, 300))
}

function selectPreset(id: PresetId) {
  activePresetId.value = id
  const preset = presets.find((p) => p.id === id) ?? presets[0]
  runSequence(preset)
}

function replay() {
  runSequence(currentPreset.value)
}

onMounted(() => {
  runSequence(currentPreset.value)
})

onBeforeUnmount(() => {
  clearTimers()
})
</script>

<template>
  <section class="border-b border-zinc-200/70 bg-zinc-50/70 py-16 sm:py-24">
    <div class="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
      <div class="max-w-xl">
        <h2 class="text-balance text-2xl font-semibold tracking-tight text-zinc-900 sm:text-3xl">
          说一段话，生成一份完整简历
        </h2>
        <p class="mt-2.5 text-sm leading-relaxed text-zinc-600 sm:text-base">
          把背景和目标岗位告诉 Flow Agent，自动拆解模块并排好 A4 简历。
        </p>
      </div>

      <div class="mt-8 overflow-hidden rounded-2xl border border-zinc-200 bg-white">
        <!-- 顶栏：示例切换、色系切换、重播 -->
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200/80 px-4 py-3 sm:px-5">
          <div class="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="切换生成示例">
            <button
              v-for="preset in presets"
              :key="preset.id"
              type="button"
              role="tab"
              :aria-selected="activePresetId === preset.id"
              class="inline-flex h-8 items-center rounded-md px-3 text-xs transition-colors duration-100"
              :class="activePresetId === preset.id
                ? 'bg-zinc-900 font-semibold text-white'
                : 'text-zinc-600 hover:bg-wb-hover hover:text-zinc-900'"
              @click="selectPreset(preset.id)"
            >
              {{ preset.label }}
            </button>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <div class="flex items-center gap-1 rounded-md bg-zinc-100 p-0.5" role="group" aria-label="切换简历主题色">
              <button
                v-for="style in paperStyles"
                :key="style.id"
                type="button"
                :aria-pressed="activePaperStyle === style.id"
                class="inline-flex h-6 items-center gap-1.5 rounded px-2 text-xs transition-colors"
                :class="activePaperStyle === style.id
                  ? 'bg-white font-medium text-zinc-900'
                  : 'text-zinc-600 hover:text-zinc-900'"
                @click="activePaperStyle = style.id"
              >
                <span class="h-2 w-2 rounded-full" :style="{ backgroundColor: style.accent }"></span>
                <span>{{ style.label }}</span>
              </button>
            </div>
            <button
              type="button"
              class="inline-flex h-7 items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 text-xs text-zinc-600 transition-colors hover:bg-wb-hover hover:text-zinc-900"
              @click="replay"
            >
              <RotateCcw class="h-3 w-3" />
              <span>重新演示</span>
            </button>
            <span class="rounded-md bg-zinc-100 px-2 py-0.5 text-xs text-zinc-500">示例数据</span>
          </div>
        </div>

        <div class="grid grid-cols-1 divide-y divide-zinc-200/80 lg:grid-cols-12 lg:divide-x lg:divide-y-0">
          <!-- 左：对齐工作区真实对话流 + 复用 ToolSteps & composerStyles -->
          <div class="flex flex-col justify-between bg-zinc-50/40 p-4 sm:p-5 lg:col-span-5">
            <div class="min-h-[300px] space-y-4">
              <template v-if="submitted">
                <!-- 用户消息（右对齐气泡 + 用户头像） -->
                <div class="flex items-start justify-end gap-2.5">
                  <div class="max-w-[84%] rounded-xl bg-zinc-100 px-3.5 py-2.5 text-[13.5px] leading-relaxed text-zinc-900">
                    {{ currentPreset.userInput }}
                  </div>
                  <div
                    class="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full bg-zinc-900 text-[11px] font-semibold text-white"
                    aria-hidden="true"
                  >
                    {{ currentPreset.resume.name.slice(0, 1) }}
                  </div>
                </div>

                <!-- 助手消息（对齐 ResumeAiChatPanel：左侧 Bot 头像 + ToolSteps + 回复正文） -->
                <div class="flex items-start gap-2.5">
                  <div
                    class="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded bg-zinc-100 text-zinc-500"
                    aria-hidden="true"
                  >
                    <Bot class="h-3.5 w-3.5" stroke-width="1.75" />
                  </div>
                  <div class="min-w-0 flex-1 space-y-2">
                    <ToolSteps
                      :steps="liveToolSteps"
                      :streaming="isStreaming"
                      :status="liveStatusText"
                    />
                    <p
                      v-if="phase === 3"
                      class="text-[13.5px] leading-relaxed text-zinc-700"
                    >
                      {{ currentPreset.replyText }}
                    </p>
                  </div>
                </div>
              </template>

              <div
                v-else
                class="flex min-h-[260px] flex-col items-center justify-center text-center"
              >
                <p class="text-sm font-medium text-zinc-800">告诉我你的经历和目标岗位</p>
                <p class="mt-1 text-xs text-zinc-500">Flow Agent 会自动拆解模块并生成右侧简历</p>
              </div>
            </div>

            <!-- 底部对话框：复用与 AiComposer 完全一致的壳体、内边距与工具条（无分隔线） -->
            <div :class="COMPOSER_SHELL_CLASS" class="mt-4">
              <div
                :class="COMPOSER_INPUT_CLASS"
                class="min-h-[68px]"
              >
                <template v-if="!submitted">
                  <span>{{ visibleInput }}</span>
                  <span
                    class="ml-0.5 inline-block h-4 w-0.5 align-middle bg-zinc-900 animate-pulse"
                    aria-hidden="true"
                  ></span>
                </template>
                <span v-else class="text-zinc-400">说你想改的地方，或输入 / 选一个技能...</span>
              </div>
              <div :class="COMPOSER_TOOLBAR_CLASS">
                <span
                  :class="COMPOSER_TOOL_BUTTON_CLASS"
                  class="text-zinc-500"
                  aria-hidden="true"
                >
                  <Plus class="h-4 w-4" stroke-width="1.75" />
                </span>
                <span class="inline-flex h-9 items-center gap-1 rounded-lg px-2 text-[13px] text-zinc-600">
                  <span>DeepSeek</span>
                  <ChevronDown class="h-3.5 w-3.5 text-zinc-400" />
                </span>
                <div class="ml-auto flex items-center">
                  <button
                    type="button"
                    tabindex="-1"
                    :disabled="submitted && !isStreaming"
                    :class="COMPOSER_SEND_CLASS"
                    class="pointer-events-none transition-transform duration-150"
                    :style="sendPulse ? { transform: 'scale(0.92)' } : undefined"
                    aria-hidden="true"
                  >
                    <LoaderCircle v-if="isStreaming" class="h-4 w-4 animate-spin" stroke-width="2" />
                    <ArrowUp v-else class="h-4 w-4" stroke-width="2" />
                  </button>
                </div>
              </div>
            </div>
          </div>

          <!-- 右：真实 A4 简历纸面渲染（固定白纸底与真实排版比例） -->
          <div class="bg-zinc-100/80 p-4 sm:p-6 lg:col-span-7 dark:bg-zinc-900/60">
            <div class="mx-auto max-w-[580px] rounded-md border border-zinc-200/90 bg-[#ffffff] p-5 text-[#374151] shadow-wb-card sm:p-7">
              <!-- 空纸等待态 -->
              <div
                v-if="phase === 0"
                class="flex min-h-[470px] flex-col items-center justify-center gap-2 text-center"
              >
                <Loader2 v-if="submitted" class="h-5 w-5 animate-spin text-[#6b7280]" />
                <Sparkles v-else class="h-5 w-5 text-[#9ca3af]" />
                <p class="text-xs text-[#6b7280]">
                  {{ submitted ? '正在解析你的经历并生成 A4 排版…' : '等待发送后生成简历…' }}
                </p>
              </div>

              <!-- 真实 A4 简历内容（按阶段逐块显现） -->
              <div v-else class="min-h-[470px]">
                <!-- 简历页眉（对齐 classic.html 真实结构，含右侧证件照头像） -->
                <header
                  class="flex items-start justify-between gap-4 pb-3 transition-all duration-300"
                  :style="{ borderBottom: `2px solid ${accentColor}` }"
                >
                  <div class="min-w-0 flex-1">
                    <h3 class="text-[20px] font-bold tracking-tight text-[#111827] leading-tight">
                      {{ currentPreset.resume.name }}
                    </h3>
                    <div class="mt-1 text-[12px] font-semibold text-[#111827]">
                      {{ currentPreset.resume.role }}
                    </div>
                    <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-[#4b5563]">
                      <span class="inline-flex items-center gap-1">
                        <MapPin class="h-3 w-3 shrink-0" :style="{ color: accentColor }" />
                        <span>{{ currentPreset.resume.city }}</span>
                      </span>
                      <span class="inline-flex items-center gap-1 tabular-nums">
                        <Phone class="h-3 w-3 shrink-0" :style="{ color: accentColor }" />
                        <span>{{ currentPreset.resume.phone }}</span>
                      </span>
                      <span class="inline-flex items-center gap-1">
                        <Mail class="h-3 w-3 shrink-0" :style="{ color: accentColor }" />
                        <span>{{ currentPreset.resume.email }}</span>
                      </span>
                      <span class="inline-flex items-center gap-1">
                        <Github class="h-3 w-3 shrink-0" :style="{ color: accentColor }" />
                        <span>{{ currentPreset.resume.github }}</span>
                      </span>
                    </div>
                  </div>
                  <!-- 示例证件照头像（与后端模板预览同源风格） -->
                  <div
                    class="h-[76px] w-[58px] shrink-0 overflow-hidden rounded-[6px] border border-[#e5e7eb]"
                    aria-hidden="true"
                  >
                    <svg viewBox="0 0 160 210" class="h-full w-full" xmlns="http://www.w3.org/2000/svg">
                      <rect width="160" height="210" :fill="currentPreset.avatarBg" />
                      <path d="M18 210 C18 148 40 132 80 132 C120 132 142 148 142 210 Z" :fill="currentPreset.suitColor" />
                      <path d="M56 134 L80 176 L104 134 C90 141 70 141 56 134 Z" fill="#ffffff" />
                      <path d="M74 144 L80 176 L86 144 Z" :fill="accentColor" opacity="0.85" />
                      <rect x="68" y="106" width="24" height="36" rx="8" fill="#ecc9b3" />
                      <circle cx="80" cy="74" r="35" fill="#1f2937" />
                      <circle cx="80" cy="86" r="30" fill="#f7d9c4" />
                      <path d="M50 78 C54 52 106 52 110 78 C100 66 60 66 50 78 Z" fill="#1f2937" />
                    </svg>
                  </div>
                </header>

                <!-- 教育经历 -->
                <div class="mt-3.5 transition-all duration-300">
                  <div class="border-b border-[#e5e7eb] pb-1 text-[12px] font-bold text-[#111827]">
                    教育经历
                  </div>
                  <div class="mt-1.5 flex items-baseline justify-between gap-2 text-[11px]">
                    <span class="font-semibold text-[#111827]">
                      {{ currentPreset.resume.education.school }}
                      <span class="ml-1.5 font-normal text-[#4b5563]">{{ currentPreset.resume.education.major }}</span>
                    </span>
                    <span class="shrink-0 text-[10.5px] text-[#6b7280] tabular-nums">
                      {{ currentPreset.resume.education.period }}
                    </span>
                  </div>
                  <p class="mt-0.5 text-[10.5px] leading-[1.55] text-[#4b5563]">
                    {{ currentPreset.resume.education.courses }}
                  </p>
                </div>

                <!-- 实习经历 -->
                <div
                  class="mt-3.5 transition-all duration-300"
                  :class="phase >= 2 ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-2 pointer-events-none'"
                >
                  <div class="border-b border-[#e5e7eb] pb-1 text-[12px] font-bold text-[#111827]">
                    实习经历
                  </div>
                  <div v-for="exp in currentPreset.resume.internships" :key="exp.company" class="mt-1.5">
                    <div class="flex items-baseline justify-between gap-2 text-[11px]">
                      <span class="font-semibold text-[#111827]">{{ exp.company }} · {{ exp.title }}</span>
                      <span class="shrink-0 text-[10.5px] text-[#6b7280] tabular-nums">{{ exp.period }}</span>
                    </div>
                    <ul class="mt-1 list-disc space-y-0.5 pl-4 text-[10.5px] leading-[1.6] text-[#374151]">
                      <li v-for="b in exp.bullets" :key="b">{{ b }}</li>
                    </ul>
                  </div>
                </div>

                <!-- 项目经历 -->
                <div
                  class="mt-3.5 transition-all duration-300"
                  :class="phase >= 2 ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-2 pointer-events-none'"
                >
                  <div class="border-b border-[#e5e7eb] pb-1 text-[12px] font-bold text-[#111827]">
                    项目经历
                  </div>
                  <div v-for="proj in currentPreset.resume.projects" :key="proj.name" class="mt-1.5">
                    <div class="flex items-baseline justify-between gap-2 text-[11px]">
                      <span class="font-semibold text-[#111827]">{{ proj.name }} · {{ proj.role }}</span>
                      <span class="shrink-0 text-[10.5px] text-[#6b7280] tabular-nums">{{ proj.period }}</span>
                    </div>
                    <div class="mt-0.5 text-[10px] font-medium" :style="{ color: accentColor }">
                      技术栈：{{ proj.stack }}
                    </div>
                    <ul class="mt-1 list-disc space-y-0.5 pl-4 text-[10.5px] leading-[1.6] text-[#374151]">
                      <li v-for="b in proj.bullets" :key="b">{{ b }}</li>
                    </ul>
                  </div>
                </div>

                <!-- 专业技能 + 荣誉奖项 -->
                <div
                  class="mt-3.5 transition-all duration-300"
                  :class="phase >= 3 ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-2 pointer-events-none'"
                >
                  <div class="border-b border-[#e5e7eb] pb-1 text-[12px] font-bold text-[#111827]">
                    专业技能
                  </div>
                  <ul class="mt-1.5 space-y-0.5 text-[10.5px] leading-[1.6] text-[#374151]">
                    <li v-for="skill in currentPreset.resume.skills" :key="skill.label">
                      <span class="font-semibold text-[#111827]">{{ skill.label }}：</span>
                      <span>{{ skill.content }}</span>
                    </li>
                  </ul>

                  <div class="mt-3 border-b border-[#e5e7eb] pb-1 text-[12px] font-bold text-[#111827]">
                    荣誉奖项
                  </div>
                  <p class="mt-1 text-[10.5px] leading-[1.55] text-[#374151]">
                    {{ currentPreset.resume.awards }}
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
