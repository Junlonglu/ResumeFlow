<script setup lang="ts">
/**
 * AI 任务面板。
 *
 * 定位为「计费、客诉与排障的底层事实表」：谁、什么时候、调了什么功能、用了什么模型、
 * 扣了多少点、计费状态是否正常、为什么失败、Agent 轨迹如何决策。
 *
 * 任务类型、子指令、计费状态与计费来源全部由后端 `/admin/ai-tasks/meta` 下发，
 * 未来新增 AI 任务类型或对话技能时前端无需硬编码改动。
 */
import { computed, ref } from "vue"
import { ArrowUpRight, Download, GitBranch, RefreshCw, Search } from "lucide-vue-next"
import AppDialog from "@/components/ui/dialog/AppDialog.vue"
import SegmentedTabs from "@/components/ui/tabs/SegmentedTabs.vue"
import Select from "@/components/ui/select/Select.vue"
import Button from "@/components/ui/button/Button.vue"
import AdminListCard from "@/components/admin/AdminListCard.vue"
import {
  exportAdminAiTasksApi,
  getAdminAiTaskTraceApi,
  getAdminAiTasksApi,
  type AdminAiTask,
  type AdminAiTaskTraceDetail,
} from "@/api/admin"
import { useAdminPagedList } from "@/composables/useAdminPagedList"
import {
  aiTaskFeatureText,
  aiTaskModuleText,
  aiTaskResumeText,
  billingModeText,
  billingStatusClass,
  billingStatusText,
  formatDate,
  formatMs,
  formatNumber,
  formatTokenNumber,
  modelDisplay,
  modelSecondaryText,
  statusClass,
  statusText,
  tokenUsage,
} from "@/utils/adminFormat"
import { useAdminModelFilter } from "@/composables/useAdminModelFilter"
import { useAdminAiTasksMeta } from "@/composables/useAdminAiTasksMeta"
import { traceEventDetail, traceEventDuration, traceEventLabel } from "@/utils/adminTraceFormat"
import { errorMessage } from "@/utils/errorText"
import { showGlobalToast } from "@/utils/toast"

const props = defineProps<{ refreshToken?: number; initialQuery?: Record<string, string> }>()
const emit = defineEmits<{
  navigate: [payload: { section: string; query?: Record<string, string | undefined> }]
}>()

const exporting = ref(false)
const initQ = props.initialQuery || {}
const keyword = ref(initQ.keyword || "")
const hasAllViewFilter =
  initQ.view === "all"
  || keyword.value.trim().length > 0
  || Boolean(initQ.billing_status)
  || (Boolean(initQ.status) && initQ.status !== "failed")
const initialView = hasAllViewFilter ? "all" : "failed"
const view = ref<"failed" | "all">(initQ.status === "failed" && !initQ.billing_status ? "failed" : initialView)
const statusFilter = ref(initQ.status && initQ.status !== "failed" ? initQ.status : "")
const billingStatusFilter = ref(initQ.billing_status || "")
const billingModeFilter = ref(initQ.billing_mode || "")
const typeFilter = ref(initQ.task_type || "")
const featureFilter = ref(initQ.feature || "")
const modelFilter = ref(initQ.model || "")
const rangeFilter = ref(initQ.range || (keyword.value ? "all" : "7d"))
const detail = ref<AdminAiTask | null>(null)
const traceLoading = ref(false)
const traceError = ref("")
const traceDetail = ref<AdminAiTaskTraceDetail | null>(null)

const statusOptions = [
  { label: "全部状态", value: "" },
  { label: "成功", value: "success" },
  { label: "失败", value: "failed" },
  { label: "处理中", value: "pending" },
]

const rangeOptions = [
  { label: "近 7 天", value: "7d" },
  { label: "今天", value: "today" },
  { label: "近 30 天", value: "30d" },
  { label: "近 90 天", value: "90d" },
  { label: "全部时间", value: "all" },
]

const viewItems = computed(() => [
  { value: "failed", label: "异常" },
  { value: "all", label: "全部" },
])

const { options: modelOptions, ensureLoaded: ensureModels } = useAdminModelFilter()
const {
  taskTypeOptions,
  billingStatusOptions,
  billingModeOptions,
  featuresForTaskType,
  hasTraceForTaskType,
  ensureLoaded: ensureMeta,
} = useAdminAiTasksMeta()

const featureOptions = computed(() => featuresForTaskType(typeFilter.value))

function onTypeChange() {
  if (!featureOptions.value.some((opt) => opt.value === featureFilter.value)) {
    featureFilter.value = ""
  }
  load(1)
}

function queryParams(): Record<string, unknown> {
  const isAbnormal = view.value === "failed"
  return {
    abnormal: isAbnormal ? true : undefined,
    status: !isAbnormal && statusFilter.value ? statusFilter.value : undefined,
    billing_status: !isAbnormal && billingStatusFilter.value ? billingStatusFilter.value : undefined,
    billing_mode: billingModeFilter.value || undefined,
    task_type: typeFilter.value || undefined,
    feature: featureFilter.value || undefined,
    model: modelFilter.value || undefined,
    range: rangeFilter.value,
    keyword: keyword.value.trim() || undefined,
  }
}

let traceSeq = 0

const { data, loading, error, pageSize, load, changePageSize } = useAdminPagedList<AdminAiTask>({
  fetchPage: (page, page_size) => getAdminAiTasksApi({ page, page_size, ...queryParams() }),
  errorFallback: "AI 任务加载失败",
  refreshToken: () => props.refreshToken,
  beforeFirstLoad: async () => {
    await Promise.all([ensureModels(), ensureMeta()])
  },
})

function isByok(item: AdminAiTask): boolean {
  return (item.billing_mode || item.input_data?.billing_mode) === "byok" || item.input_data?.byok === true
}

function hasAbnormalBilling(item: AdminAiTask): boolean {
  return item.billing_status === "unbilled" || item.billing_status === "failed"
}

function abnormalSummary(item: AdminAiTask): string {
  if (item.error_message) return item.error_message
  if (item.status === "success" && hasAbnormalBilling(item)) {
    return `已交付但${item.billing_status_label || billingStatusText(item.billing_status)}`
  }
  return "—"
}

function closeDetail() {
  ++traceSeq
  detail.value = null
  traceLoading.value = false
  traceError.value = ""
  traceDetail.value = null
}

async function openDetail(item: AdminAiTask) {
  ++traceSeq
  detail.value = item
  traceLoading.value = false
  traceDetail.value = null
  traceError.value = ""
  if (hasTraceForTaskType(item.task_type) || item.turn_id) {
    await loadTrace(item.id)
  }
}

async function loadTrace(taskId: number) {
  const seq = ++traceSeq
  traceLoading.value = true
  traceError.value = ""
  try {
    const res = await getAdminAiTaskTraceApi(taskId)
    if (seq === traceSeq && detail.value?.id === taskId) {
      traceDetail.value = res
    }
  } catch (err: unknown) {
    if (seq === traceSeq && detail.value?.id === taskId) {
      traceError.value = errorMessage(err, "决策轨迹加载失败")
    }
  } finally {
    if (seq === traceSeq && detail.value?.id === taskId) {
      traceLoading.value = false
    }
  }
}

function switchView(value: string) {
  view.value = value as "failed" | "all"
  load(1)
}

function drillToUser(userId: number) {
  closeDetail()
  emit("navigate", { section: "users", query: { keyword: String(userId) } })
}

function drillToUserTransactions(userId: number) {
  closeDetail()
  emit("navigate", { section: "point-transactions", query: { user_id: String(userId) } })
}

async function exportCsv() {
  if (exporting.value) return
  exporting.value = true
  try {
    const text = await exportAdminAiTasksApi(queryParams())
    // 后端已带 UTF-8 BOM，Excel 直接打开中文列名不会乱码
    const blob = new Blob([text], { type: "text/csv;charset=utf-8" })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement("a")
    anchor.href = url
    anchor.download = "ai-tasks.csv"
    anchor.click()
    URL.revokeObjectURL(url)
    showGlobalToast("已导出当前筛选结果")
  } catch (err: unknown) {
    showGlobalToast(errorMessage(err, "导出失败"), "error")
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <AdminListCard
    :loading="loading"
    :error="error"
    :empty="!data.items.length"
    :page="data.page"
    :total="data.total"
    :page-size="pageSize"
    @update:page="load($event)"
    @update:page-size="changePageSize"
  >
    <template #filters>
      <div class="mb-4 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div class="flex flex-wrap items-center gap-2">
          <SegmentedTabs :model-value="view" :items="viewItems" label="视图" @update:model-value="switchView" />
          <div class="relative w-full sm:w-52">
            <Search class="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-400" />
            <input
              v-model="keyword"
              class="h-10 w-full rounded-lg border border-zinc-200 bg-white pl-9 pr-3 text-sm outline-none focus:border-zinc-400"
              placeholder="用户名 / 邮箱 / 任务或回合 ID"
              @keyup.enter="load(1)"
            />
          </div>
          <div class="w-full sm:w-28">
            <Select v-model="rangeFilter" :options="rangeOptions" placeholder="近 7 天" class="h-10 w-full rounded-lg" @change="load(1)" />
          </div>
          <div v-if="view === 'all'" class="w-full sm:w-28">
            <Select v-model="statusFilter" :options="statusOptions" placeholder="全部状态" class="h-10 w-full rounded-lg" @change="load(1)" />
          </div>
          <div v-if="view === 'all'" class="w-full sm:w-32">
            <Select v-model="billingStatusFilter" :options="billingStatusOptions" placeholder="全部计费状态" class="h-10 w-full rounded-lg" @change="load(1)" />
          </div>
          <div class="w-full sm:w-36">
            <Select v-model="typeFilter" :options="taskTypeOptions" placeholder="全部功能" class="h-10 w-full rounded-lg" @change="onTypeChange" />
          </div>
          <div v-if="featureOptions.length" class="w-full sm:w-32">
            <Select v-model="featureFilter" :options="featureOptions" placeholder="全部指令" class="h-10 w-full rounded-lg" @change="load(1)" />
          </div>
          <div class="w-full sm:w-32">
            <Select v-model="billingModeFilter" :options="billingModeOptions" placeholder="全部计费来源" class="h-10 w-full rounded-lg" @change="load(1)" />
          </div>
          <div class="w-full sm:w-40">
            <Select v-model="modelFilter" :options="modelOptions" placeholder="全部模型" class="h-10 w-full rounded-lg" @change="load(1)" />
          </div>
          <Button size="sm" class="h-10 px-4" @click="load(1)">查询</Button>
        </div>
        <Button variant="outline" size="sm" :disabled="exporting || !data.total" @click="exportCsv">
          <Download class="h-4 w-4" />{{ exporting ? "导出中..." : "导出 CSV" }}
        </Button>
      </div>
    </template>

    <table class="w-full min-w-[920px] text-left text-sm">
      <thead>
        <tr class="border-b border-zinc-100 bg-zinc-50 text-xs whitespace-nowrap text-zinc-500">
          <th class="px-4 py-2.5 font-medium">时间</th>
          <th class="px-4 py-2.5 font-medium">用户 / 简历</th>
          <th class="px-4 py-2.5 font-medium">AI 功能</th>
          <th class="px-4 py-2.5 font-medium">模型</th>
          <th class="px-4 py-2.5 font-medium">扣点 / Token</th>
          <th class="px-4 py-2.5 font-medium">状态 / 耗时</th>
          <th v-if="view === 'failed'" class="px-4 py-2.5 font-medium">异常摘要</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="item in data.items"
          :key="item.id"
          class="cursor-pointer border-b border-zinc-50 transition-colors last:border-0 hover:bg-wb-hover"
          tabindex="0"
          @click="openDetail(item)"
          @keydown.enter.prevent="openDetail(item)"
        >
          <td class="px-4 py-3 whitespace-nowrap text-zinc-500">{{ formatDate(item.create_time) }}</td>
          <td class="max-w-[180px] px-4 py-3">
            <p class="truncate font-medium text-zinc-800">{{ item.username }}</p>
            <p class="mt-0.5 truncate text-xs text-zinc-400">
              {{ aiTaskResumeText(item) }}
            </p>
          </td>
          <td class="max-w-[180px] px-4 py-3">
            <p class="truncate text-zinc-800">{{ aiTaskFeatureText(item) }}</p>
            <p v-if="aiTaskModuleText(item) !== '—'" class="mt-0.5 truncate text-xs text-zinc-400">{{ aiTaskModuleText(item) }}</p>
          </td>
          <td class="w-[200px] px-4 py-3">
            <p class="truncate text-zinc-800" :title="modelDisplay(item).display">{{ modelDisplay(item).display || "—" }}</p>
            <p v-if="modelSecondaryText(item)" class="mt-0.5 truncate text-xs text-zinc-400" :title="modelDisplay(item).raw">
              {{ modelSecondaryText(item) }}
            </p>
          </td>
          <td class="px-4 py-3 whitespace-nowrap">
            <div class="flex items-center gap-1.5">
              <span class="tabular-nums text-zinc-800">{{ formatNumber(item.points_used) }} 点</span>
              <span v-if="isByok(item)" class="rounded bg-emerald-50 px-1.5 py-0.5 text-xs font-medium text-emerald-700">自带模型</span>
              <span
                v-if="item.billing_status && (hasAbnormalBilling(item) || item.billing_status === 'refunded')"
                class="rounded px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset"
                :class="billingStatusClass(item.billing_status)"
              >{{ item.billing_status_label || billingStatusText(item.billing_status) }}</span>
            </div>
            <p class="mt-0.5 text-xs tabular-nums text-zinc-400">{{ formatTokenNumber(tokenUsage(item).total) }} tokens</p>
          </td>
          <td class="px-4 py-3 whitespace-nowrap">
            <span class="rounded-md px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset" :class="statusClass(item.status)">{{ statusText(item.status) }}</span>
            <p class="mt-1 text-xs tabular-nums text-zinc-400">{{ formatMs(item.duration_ms) }}</p>
          </td>
          <td v-if="view === 'failed'" class="max-w-[240px] px-4 py-3">
            <p class="truncate text-[13px] text-red-600" :title="abnormalSummary(item)">{{ abnormalSummary(item) }}</p>
          </td>
        </tr>
      </tbody>
    </table>

    <template #empty>
      <div class="flex flex-col items-center justify-center gap-2 py-16">
        <p class="text-sm text-zinc-400">{{ view === "failed" ? "这段时间没有异常任务" : "没有符合条件的任务" }}</p>
        <button v-if="view === 'failed'" type="button" class="text-[13px] text-zinc-500 underline-offset-2 hover:text-zinc-900 hover:underline" @click="switchView('all')">
          查看全部记录
        </button>
      </div>
    </template>

    <template #dialogs>
      <AppDialog
        :open="!!detail"
        title="任务详情"
        max-width-class="max-w-2xl"
        body-class="px-5 py-4 overflow-y-auto"
        @update:open="(val) => { if (!val) closeDetail() }"
      >
        <template v-if="detail">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-[15px] font-semibold text-zinc-900">{{ aiTaskFeatureText(detail) }}</h3>
              <span class="rounded-md px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset" :class="statusClass(detail.status)">{{ statusText(detail.status) }}</span>
              <span
                v-if="detail.billing_status"
                class="rounded-md px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset"
                :class="billingStatusClass(detail.billing_status)"
              >{{ detail.billing_status_label || billingStatusText(detail.billing_status) }}</span>
              <span v-if="isByok(detail)" class="rounded-md bg-emerald-50 px-1.5 py-0.5 text-xs font-medium text-emerald-700">自带模型</span>
              <span class="text-xs tabular-nums text-zinc-400">#{{ detail.id }}</span>
            </div>
            <div class="flex items-center gap-3 text-xs">
              <button type="button" class="inline-flex items-center gap-0.5 font-medium text-zinc-600 hover:text-zinc-900" @click="drillToUser(detail.user_id)">
                查用户<ArrowUpRight class="h-3 w-3" />
              </button>
              <button type="button" class="inline-flex items-center gap-0.5 font-medium text-zinc-600 hover:text-zinc-900" @click="drillToUserTransactions(detail.user_id)">
                查流水<ArrowUpRight class="h-3 w-3" />
              </button>
            </div>
          </div>

          <dl class="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 text-[13px] sm:grid-cols-2">
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">用户</dt><dd class="min-w-0 truncate text-zinc-800">{{ detail.username }}（#{{ detail.user_id }}）</dd></div>
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">简历</dt><dd class="min-w-0 truncate text-zinc-800">{{ aiTaskResumeText(detail) }}</dd></div>
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">模型</dt><dd class="min-w-0 truncate text-zinc-800" :title="modelDisplay(detail).raw">{{ modelDisplay(detail).display || "—" }}</dd></div>
            <div class="flex gap-2">
              <dt class="w-16 shrink-0 text-zinc-400">回合</dt>
              <dd class="min-w-0 truncate font-mono text-zinc-800">
                <template v-if="detail.turn_id">Turn #{{ detail.turn_id }}<span v-if="detail.turn_slot !== null && detail.turn_slot !== undefined" class="text-zinc-400"> · 槽位 {{ detail.turn_slot }}</span></template>
                <template v-else>—</template>
              </dd>
            </div>
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">耗时</dt><dd class="text-zinc-800 tabular-nums">{{ formatMs(detail.duration_ms) }}</dd></div>
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">来源</dt><dd class="text-zinc-800">{{ detail.billing_mode_label || billingModeText(detail.billing_mode || (isByok(detail) ? "byok" : "platform")) }}</dd></div>
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">创建</dt><dd class="text-zinc-800">{{ formatDate(detail.create_time) }}</dd></div>
            <div class="flex gap-2"><dt class="w-16 shrink-0 text-zinc-400">更新</dt><dd class="text-zinc-800">{{ formatDate(detail.update_time) }}</dd></div>
          </dl>

          <div class="mt-4 rounded-lg bg-zinc-50 p-3">
            <p class="text-xs text-zinc-500">计费与用量</p>
            <div class="mt-1.5 flex flex-wrap items-baseline gap-x-5 gap-y-1 text-[13px]">
              <span class="text-zinc-800">扣点 <strong class="tabular-nums">{{ formatNumber(detail.points_used) }}</strong></span>
              <span class="text-zinc-800">Token <strong class="tabular-nums">{{ formatTokenNumber(tokenUsage(detail).total) }}</strong></span>
              <span class="text-zinc-500">入 <strong class="tabular-nums text-zinc-800">{{ formatTokenNumber(tokenUsage(detail).input) }}</strong></span>
              <span class="text-zinc-500">出 <strong class="tabular-nums text-zinc-800">{{ formatTokenNumber(tokenUsage(detail).output) }}</strong></span>
            </div>
            <div v-if="detail.input_data?.turn_timing" class="mt-2 flex flex-wrap items-baseline gap-x-5 gap-y-1 border-t border-zinc-200/70 pt-2 text-xs text-zinc-500">
              <span>首字 <strong class="tabular-nums text-zinc-700">{{ formatMs(detail.input_data.turn_timing.first_token_ms) }}</strong></span>
              <span>工具 <strong class="tabular-nums text-zinc-700">{{ formatMs(detail.input_data.turn_timing.tool_ms) }}</strong></span>
              <span>总计 <strong class="tabular-nums text-zinc-700">{{ formatMs(detail.input_data.turn_timing.total_ms) }}</strong></span>
            </div>
          </div>

          <div v-if="detail.error_message" class="mt-4">
            <p class="text-xs text-zinc-500">错误信息</p>
            <pre class="mt-1.5 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-red-50 p-3 text-xs leading-relaxed text-red-700">{{ detail.error_message }}</pre>
          </div>

          <div v-if="hasTraceForTaskType(detail.task_type) || detail.turn_id" class="mt-4 rounded-lg border border-zinc-200 bg-white p-3.5">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5 text-xs font-semibold text-zinc-800">
                <GitBranch class="h-3.5 w-3.5 text-zinc-500" />
                <span>Agent 决策轨迹</span>
                <span v-if="detail.turn_id" class="font-mono font-normal text-zinc-400">Turn #{{ detail.turn_id }}</span>
              </div>
              <button
                v-if="!traceLoading && !traceDetail"
                type="button"
                class="text-xs font-medium text-zinc-600 underline-offset-2 hover:text-zinc-900 hover:underline"
                @click="loadTrace(detail.id)"
              >
                加载轨迹
              </button>
            </div>

            <div v-if="traceLoading" class="mt-3 flex items-center gap-2 text-xs text-zinc-400">
              <RefreshCw class="h-3.5 w-3.5 animate-spin" />正在查询回合轨迹…
            </div>
            <p v-else-if="traceError" class="mt-2 text-xs text-red-600">{{ traceError }}</p>
            <template v-else-if="traceDetail?.trace">
              <div class="mt-2.5 flex flex-wrap items-center gap-2 text-xs text-zinc-500">
                <span class="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-xs text-zinc-700">{{ traceDetail.trace.trace_id.slice(0, 12) }}</span>
                <span v-if="traceDetail.trace.outcome" class="rounded bg-zinc-100 px-1.5 py-0.5 text-zinc-700">结果：{{ traceDetail.trace.outcome }}</span>
                <span class="tabular-nums">共 {{ traceDetail.trace.event_count }} 个事件</span>
                <template v-if="traceDetail.trace.prompt_versions">
                  <span
                    v-for="(ver, key) in traceDetail.trace.prompt_versions"
                    :key="key"
                    class="rounded border border-zinc-200 bg-zinc-50 px-1.5 py-0.5 font-mono text-xs text-zinc-600"
                  >{{ key }}={{ ver }}</span>
                </template>
              </div>
              <ol v-if="traceDetail.trace.events.length" class="mt-3 max-h-60 space-y-1.5 overflow-auto pr-1">
                <li
                  v-for="(evt, idx) in traceDetail.trace.events"
                  :key="idx"
                  class="flex items-start justify-between gap-2 rounded-md border border-zinc-100 bg-zinc-50/70 px-2.5 py-2 text-xs"
                >
                  <div class="min-w-0 flex-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span class="font-mono text-xs text-zinc-400">{{ idx + 1 }}.</span>
                      <span class="font-medium text-zinc-800">{{ traceEventLabel(evt) }}</span>
                      <span
                        v-if="evt.ok === false || evt.outcome === 'failed'"
                        class="rounded bg-red-50 px-1.5 py-0.5 text-xs font-medium text-red-700"
                      >{{ evt.category || "失败" }}</span>
                      <span
                        v-else-if="evt.ok === true || evt.outcome === 'ok'"
                        class="rounded bg-emerald-50 px-1.5 py-0.5 text-xs font-medium text-emerald-700"
                      >成功</span>
                    </div>
                    <p v-if="traceEventDetail(evt)" class="mt-1 break-words text-xs text-zinc-600">{{ traceEventDetail(evt) }}</p>
                  </div>
                  <span v-if="traceEventDuration(evt) !== null" class="shrink-0 font-mono text-xs tabular-nums text-zinc-500">
                    {{ formatMs(traceEventDuration(evt)) }}
                  </span>
                </li>
              </ol>
              <p v-else class="mt-2 text-xs text-zinc-400">该轨迹未记录细粒度事件。</p>
            </template>
            <p v-else-if="traceDetail" class="mt-2 text-xs text-zinc-400">未找到关联的 Agent 轨迹（非对话任务或尚未落库）。</p>
          </div>
        </template>
      </AppDialog>
    </template>
  </AdminListCard>
</template>
