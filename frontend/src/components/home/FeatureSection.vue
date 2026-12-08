<script setup lang="ts">
import { computed, ref } from "vue"
import { Check, History, Layers, RotateCcw, ShieldCheck, Sparkles } from "lucide-vue-next"

type SkillId = "rewrite" | "jd" | "diagnose"

interface DemoSkill {
  id: SkillId
  command: string
  prompt: string
  sectionLabel: string
  before: string
  after: string
  guardNote: string
}

const skills: DemoSkill[] = [
  {
    id: "rewrite",
    command: "/重写经历",
    prompt: "把这段实习写具体一点，突出技术细节",
    sectionLabel: "实习经历 · 启明实验室",
    before: "负责公司知识库检索模块的开发和优化，参与接口联调和日常维护。",
    after: "重构知识库混合检索链路（向量 + 关键词），补充回归测试与耗时埋点，缩短问答首字等待并稳定上线。",
    guardNote: "仅更新当前条目，其余模块保持原样",
  },
  {
    id: "jd",
    command: "/JD匹配",
    prompt: "按后端实习 JD 突出 FastAPI、MySQL 与缓存",
    sectionLabel: "专业技能",
    before: "熟悉 Python、数据库和常用 Web 框架，了解前端开发，有项目经验。",
    after: "熟练使用 Python / FastAPI 开发异步接口；掌握 MySQL 索引排查与 Redis 缓存限频；可协同 Vue 3 联调。",
    guardNote: "仅重排既有技能，未改动其他经历",
  },
  {
    id: "diagnose",
    command: "/诊断",
    prompt: "标出面试时最容易被追问的空话",
    sectionLabel: "项目经历 · 校园活动平台",
    before: "独立完成高并发抢票系统设计，性能大幅提升，获得老师和同学一致好评。",
    after: "实现校园活动报名与名额扣减模块，用 Redis 原子扣减防超卖，通过本地压测验证并发下的库存一致性。",
    guardNote: "去掉空泛形容词，保留可自证细节",
  },
]

const activeSkillId = ref<SkillId>("rewrite")
const appliedMap = ref<Record<SkillId, boolean>>({
  rewrite: false,
  jd: false,
  diagnose: false,
})
const snapshotCount = ref(1)

const currentSkill = computed(
  () => skills.find((s) => s.id === activeSkillId.value) ?? skills[0],
)
const isCurrentApplied = computed(() => appliedMap.value[activeSkillId.value])

function toggleApply() {
  const id = activeSkillId.value
  const next = !appliedMap.value[id]
  appliedMap.value = { ...appliedMap.value, [id]: next }
  if (next) snapshotCount.value += 1
}

const resumeBullets = computed(() => ({
  internship: appliedMap.value.rewrite ? skills[0].after : skills[0].before,
  skills: appliedMap.value.jd ? skills[1].after : skills[1].before,
  project: appliedMap.value.diagnose ? skills[2].after : skills[2].before,
}))

type RoleKey = "ai" | "frontend" | "backend"

interface AtomicFragment {
  id: string
  kind: string
  title: string
  detail: string
  roles: RoleKey[]
}

const roles: { id: RoleKey; label: string; targetTitle: string }[] = [
  { id: "ai", label: "AI 应用实习", targetTitle: "AI 应用实习简历" },
  { id: "frontend", label: "前端实习", targetTitle: "前端实习简历" },
  { id: "backend", label: "后端实习", targetTitle: "后端实习简历" },
]

const fragments: AtomicFragment[] = [
  {
    id: "edu",
    kind: "教育",
    title: "软件工程（本科）· 2026 届",
    detail: "数据结构、操作系统、数据库原理",
    roles: ["ai", "frontend", "backend"],
  },
  {
    id: "rag",
    kind: "实习",
    title: "企业知识库混合检索优化",
    detail: "向量 + 关键词召回与回归测试",
    roles: ["ai", "backend"],
  },
  {
    id: "diff-ui",
    kind: "项目",
    title: "文档审阅台前端实现",
    detail: "Vue 3 + TypeScript 逐条对比视图",
    roles: ["ai", "frontend"],
  },
  {
    id: "redis",
    kind: "项目",
    title: "校园活动报名防超卖",
    detail: "FastAPI + Redis 原子扣减",
    roles: ["backend"],
  },
  {
    id: "design-sys",
    kind: "技能",
    title: "Tailwind CSS 与暗色主题",
    detail: "语义变量封装与响应式布局",
    roles: ["frontend"],
  },
]

const selectedRole = ref<RoleKey>("ai")
const selectedIds = ref<string[]>(
  fragments.filter((f) => f.roles.includes("ai")).map((f) => f.id),
)

const activeRoleMeta = computed(
  () => roles.find((r) => r.id === selectedRole.value) ?? roles[0],
)

function selectRole(roleId: RoleKey) {
  selectedRole.value = roleId
  selectedIds.value = fragments.filter((f) => f.roles.includes(roleId)).map((f) => f.id)
}

function isSelected(id: string) {
  return selectedIds.value.includes(id)
}

function toggleFragment(id: string) {
  if (selectedIds.value.includes(id)) {
    selectedIds.value = selectedIds.value.filter((item) => item !== id)
  } else {
    selectedIds.value = [...selectedIds.value, id]
  }
}

const matchedFragments = computed(() =>
  fragments.filter((f) => selectedIds.value.includes(f.id)),
)
</script>

<template>
  <!-- 区块一：Flow Agent 逐条审阅台（从首屏移至此处，留足阅读与交互空间） -->
  <section class="border-b border-zinc-200/70 bg-zinc-50/70 py-16 sm:py-24">
    <div class="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
      <div class="max-w-xl">
        <h2 class="text-balance text-2xl font-semibold tracking-tight text-zinc-900 sm:text-3xl">
          改哪条，你说了算
        </h2>
        <p class="mt-2.5 text-sm leading-relaxed text-zinc-600 sm:text-base">
          Flow Agent 给出对比建议，点应用才写入简历，不满意随时撤回。
        </p>
      </div>

      <div class="mt-8 overflow-hidden rounded-2xl border border-zinc-200 bg-white">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200/80 px-4 py-3 sm:px-5">
          <div class="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="切换斜杠技能示例">
            <button
              v-for="skill in skills"
              :key="skill.id"
              type="button"
              role="tab"
              :aria-selected="activeSkillId === skill.id"
              class="inline-flex h-8 items-center rounded-md px-3 text-xs transition-colors duration-100"
              :class="activeSkillId === skill.id
                ? 'bg-zinc-900 font-semibold text-white'
                : 'text-zinc-600 hover:bg-wb-hover hover:text-zinc-900'"
              @click="activeSkillId = skill.id"
            >
              {{ skill.command }}
            </button>
          </div>
          <div class="flex items-center gap-2 text-xs text-zinc-500">
            <span class="inline-flex items-center gap-1 rounded-md bg-zinc-100 px-2 py-0.5 text-xs text-zinc-600">
              <History class="h-3.5 w-3.5 text-zinc-500" />
              <span class="tabular-nums">快照 v{{ snapshotCount }}</span>
            </span>
            <span class="rounded-md border border-zinc-200 bg-white px-2 py-0.5 text-xs text-zinc-500">
              示例数据
            </span>
          </div>
        </div>

        <div class="grid grid-cols-1 divide-y divide-zinc-200/80 md:grid-cols-12 md:divide-x md:divide-y-0">
          <!-- 左：待确认变更 -->
          <div class="flex flex-col justify-between p-4 sm:p-6 md:col-span-6">
            <div>
              <div class="flex items-center justify-between gap-2">
                <span class="inline-flex items-center gap-1.5 text-xs font-semibold text-zinc-900">
                  <Sparkles class="h-3.5 w-3.5 text-zinc-700" />
                  <span>待确认变更</span>
                </span>
                <span
                  class="rounded-md px-2 py-0.5 text-xs font-medium transition-colors duration-150"
                  :class="isCurrentApplied
                    ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300'
                    : 'bg-zinc-100 text-zinc-600'"
                >
                  {{ isCurrentApplied ? '已写入' : '待确认' }}
                </span>
              </div>

              <p class="mt-3 rounded-lg bg-zinc-50 px-3 py-2 text-xs text-zinc-600">
                「{{ currentSkill.prompt }}」
              </p>

              <div class="mt-3.5 space-y-2.5 rounded-xl border border-zinc-200/80 bg-zinc-50/40 p-3.5">
                <div class="text-xs font-medium text-zinc-500">{{ currentSkill.sectionLabel }}</div>
                <div class="rounded-lg bg-red-50/70 px-3 py-2 text-xs leading-relaxed text-red-700 line-through decoration-red-400/70 dark:bg-red-950/50 dark:text-red-300 dark:decoration-red-400/60">
                  {{ currentSkill.before }}
                </div>
                <div class="rounded-lg bg-emerald-50/80 px-3 py-2 text-xs leading-relaxed text-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-300">
                  {{ currentSkill.after }}
                </div>
              </div>
            </div>

            <div class="mt-5 space-y-3 border-t border-zinc-100 pt-4">
              <div class="flex items-center gap-1.5 text-xs text-zinc-500">
                <ShieldCheck class="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                <span>{{ currentSkill.guardNote }}</span>
              </div>
              <button
                type="button"
                class="inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-lg text-xs font-semibold transition-colors duration-100 active:scale-[0.98]"
                :class="isCurrentApplied
                  ? 'border border-zinc-200 bg-white text-zinc-700 hover:bg-wb-hover'
                  : 'bg-wb-primary text-white hover:bg-wb-primary-hover'"
                @click="toggleApply"
              >
                <RotateCcw v-if="isCurrentApplied" class="h-3.5 w-3.5" />
                <Check v-else class="h-3.5 w-3.5" />
                <span>{{ isCurrentApplied ? '撤回此条修改' : '应用到右侧简历' }}</span>
              </button>
            </div>
          </div>

          <!-- 右：实时简历纸面 -->
          <div class="bg-zinc-50/70 p-4 sm:p-6 md:col-span-6">
            <div class="h-full rounded-xl border border-zinc-200/90 bg-white p-5">
              <div class="flex items-baseline justify-between gap-2 border-b border-zinc-900 pb-2.5">
                <div class="min-w-0">
                  <div class="text-base font-semibold tracking-tight text-zinc-900">林知行</div>
                  <div class="mt-0.5 text-[11px] text-zinc-500">上海 · 2026 届软件工程本科</div>
                </div>
                <span class="shrink-0 whitespace-nowrap text-[11px] text-zinc-500">A4 预览</span>
              </div>

              <div class="mt-4 space-y-3.5">
                <div
                  class="rounded-lg p-2.5 -mx-2.5 transition-all duration-200"
                  :class="activeSkillId === 'rewrite'
                    ? (appliedMap.rewrite ? 'bg-emerald-50/70 ring-1 ring-emerald-200/80 dark:bg-emerald-950/40 dark:ring-emerald-800/70' : 'bg-zinc-100/80 ring-1 ring-zinc-200')
                    : ''"
                >
                  <div class="flex items-center justify-between text-xs font-semibold text-zinc-900">
                    <span>实习经历 · 启明实验室</span>
                    <span class="font-normal text-zinc-500 tabular-nums">2025.06 - 2025.10</span>
                  </div>
                  <p class="mt-1 text-xs leading-relaxed text-zinc-700">
                    {{ resumeBullets.internship }}
                  </p>
                </div>

                <div
                  class="rounded-lg p-2.5 -mx-2.5 transition-all duration-200"
                  :class="activeSkillId === 'diagnose'
                    ? (appliedMap.diagnose ? 'bg-emerald-50/70 ring-1 ring-emerald-200/80 dark:bg-emerald-950/40 dark:ring-emerald-800/70' : 'bg-zinc-100/80 ring-1 ring-zinc-200')
                    : ''"
                >
                  <div class="flex items-center justify-between text-xs font-semibold text-zinc-900">
                    <span>项目经历 · 校园活动平台</span>
                    <span class="font-normal text-zinc-500 tabular-nums">2025.03 - 2025.05</span>
                  </div>
                  <p class="mt-1 text-xs leading-relaxed text-zinc-700">
                    {{ resumeBullets.project }}
                  </p>
                </div>

                <div
                  class="rounded-lg p-2.5 -mx-2.5 transition-all duration-200"
                  :class="activeSkillId === 'jd'
                    ? (appliedMap.jd ? 'bg-emerald-50/70 ring-1 ring-emerald-200/80 dark:bg-emerald-950/40 dark:ring-emerald-800/70' : 'bg-zinc-100/80 ring-1 ring-zinc-200')
                    : ''"
                >
                  <div class="text-xs font-semibold text-zinc-900">专业技能</div>
                  <p class="mt-1 text-xs leading-relaxed text-zinc-700">
                    {{ resumeBullets.skills }}
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- 区块二：原子信息库按岗位组合 + 安全与快照 -->
  <section class="border-b border-zinc-200/70 bg-white py-16 sm:py-24">
    <div class="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
      <div class="max-w-xl">
        <h2 class="text-balance text-2xl font-semibold tracking-tight text-zinc-900 sm:text-3xl">
          经历存一次，按岗位组合
        </h2>
        <p class="mt-2.5 text-sm leading-relaxed text-zinc-600 sm:text-base">
          把实习、项目和技能放进信息库，投不同方向时直接勾选导入。
        </p>
      </div>

      <div class="mt-8 overflow-hidden rounded-2xl border border-zinc-200 bg-white">
        <div class="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200/80 px-4 py-3 sm:px-5">
          <div class="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="切换目标岗位示例">
            <button
              v-for="role in roles"
              :key="role.id"
              type="button"
              role="tab"
              :aria-selected="selectedRole === role.id"
              class="h-8 rounded-md px-3 text-xs transition-colors duration-100"
              :class="selectedRole === role.id
                ? 'bg-zinc-900 font-semibold text-white'
                : 'bg-zinc-100 text-zinc-700 hover:bg-zinc-200/70'"
              @click="selectRole(role.id)"
            >
              {{ role.label }}
            </button>
          </div>
          <span class="rounded-md bg-zinc-100 px-2 py-0.5 text-xs text-zinc-500">示例数据</span>
        </div>

        <div class="grid grid-cols-1 divide-y divide-zinc-200/80 lg:grid-cols-12 lg:divide-x lg:divide-y-0">
          <!-- 左：信息库 -->
          <div class="p-4 sm:p-6 lg:col-span-7">
            <div class="mb-3 flex items-center justify-between">
              <span class="inline-flex items-center gap-1.5 text-xs font-semibold text-zinc-900">
                <Layers class="h-4 w-4 text-zinc-600" />
                <span>信息库</span>
              </span>
              <span class="text-xs text-zinc-500 tabular-nums">
                已选 {{ matchedFragments.length }} / {{ fragments.length }}
              </span>
            </div>
            <ul class="space-y-2">
              <li v-for="item in fragments" :key="item.id">
                <button
                  type="button"
                  :aria-pressed="isSelected(item.id)"
                  class="flex w-full items-start justify-between gap-3 rounded-xl border px-3.5 py-2.5 text-left transition-colors duration-150"
                  :class="isSelected(item.id)
                    ? 'border-zinc-300 bg-zinc-50/90 hover:border-zinc-400'
                    : 'border-zinc-200/70 bg-white hover:border-zinc-300 hover:bg-wb-hover'"
                  @click="toggleFragment(item.id)"
                >
                  <div class="min-w-0">
                    <div class="flex items-center gap-2">
                      <span
                        class="rounded-md px-1.5 py-0.5 text-xs font-medium"
                        :class="isSelected(item.id)
                          ? 'bg-zinc-200/70 text-zinc-700'
                          : 'bg-zinc-100 text-zinc-500'"
                      >
                        {{ item.kind }}
                      </span>
                      <span
                        class="truncate text-sm font-semibold"
                        :class="isSelected(item.id) ? 'text-zinc-900' : 'text-zinc-600'"
                      >
                        {{ item.title }}
                      </span>
                    </div>
                    <p class="mt-1 text-xs text-zinc-500">{{ item.detail }}</p>
                  </div>
                  <span
                    class="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md border transition-colors duration-100"
                    :class="isSelected(item.id)
                      ? 'border-zinc-900 bg-zinc-900 text-white'
                      : 'border-zinc-300 bg-white text-transparent'"
                    aria-hidden="true"
                  >
                    <Check class="h-3 w-3" />
                  </span>
                </button>
              </li>
            </ul>
          </div>

          <!-- 右：组合结果 -->
          <div class="bg-zinc-50/50 p-4 sm:p-6 lg:col-span-5">
            <div class="mb-3 flex items-center justify-between">
              <span class="text-xs font-semibold text-zinc-900">{{ activeRoleMeta.targetTitle }}</span>
              <span class="text-xs text-zinc-500">点击左侧自由增删</span>
            </div>
            <div class="rounded-xl border border-zinc-200 bg-white p-4">
              <div class="border-b border-zinc-100 pb-2.5 text-sm font-semibold text-zinc-900">
                林知行
              </div>
              <div v-if="matchedFragments.length > 0" class="mt-3 space-y-2.5">
                <div
                  v-for="item in matchedFragments"
                  :key="item.id"
                  class="rounded-lg bg-zinc-50/80 px-3 py-2"
                >
                  <div class="flex items-center justify-between gap-2">
                    <span class="text-xs font-semibold text-zinc-900">{{ item.title }}</span>
                    <span class="shrink-0 text-xs text-zinc-500">{{ item.kind }}</span>
                  </div>
                  <p class="mt-0.5 text-xs text-zinc-600">{{ item.detail }}</p>
                </div>
              </div>
              <div v-else class="mt-3 rounded-lg border border-dashed border-zinc-200 px-3 py-6 text-center text-xs text-zinc-500">
                点击左侧条目加入这份简历
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 下方双栏：只改你要改的 + 随时回滚 -->
      <div class="mt-6 grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div class="rounded-2xl border border-zinc-200 bg-zinc-50/50 p-6">
          <div class="flex items-center gap-2">
            <ShieldCheck class="h-4 w-4 text-zinc-800" />
            <h3 class="text-sm font-semibold text-zinc-900">只改你选中的部分</h3>
          </div>
          <p class="mt-2 text-sm leading-relaxed text-zinc-600">
            AI 按条目提交增量修改，未点名的内容不会被覆盖；所有改动都需要你确认后才写入简历。
          </p>
        </div>

        <div class="rounded-2xl border border-zinc-200 bg-zinc-50/50 p-6">
          <div class="flex items-center gap-2">
            <History class="h-4 w-4 text-zinc-800" />
            <h3 class="text-sm font-semibold text-zinc-900">自动留存历史版本</h3>
          </div>
          <p class="mt-2 text-sm leading-relaxed text-zinc-600">
            每次采纳 AI 改写前自动备份快照，随时对比历史差异并一键回滚，不用担心改坏或丢稿。
          </p>
        </div>
      </div>
    </div>
  </section>
</template>
