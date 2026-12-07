<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue"
import type { ChatTurnBilling } from "@/types/chat"

/**
 * 助手回复顶部的一行元信息：本轮用时 + 真实扣点。
 *
 * 耗时来自两条路：回合结束后是后端落库的 `timing`（total_ms 等，刷新仍在），
 * 流式期间由调用方给出本回合开始时间，本地按 100ms 递增，避免"转圈但不知道
 * 转了多久"。扣点在回复结束后的 `billing` 帧实时落入，刷新后由后端按 turn_id
 * 批量聚合返回；hover 展开分解：首字 / 工具 / 生成 / 输入输出 Token。
 */
const props = defineProps<{
  timing?: Record<string, number | null> | null
  billing?: ChatTurnBilling | null
  streaming?: boolean
  /** 本回合开始的时间戳（流式期间本地计时用）。 */
  startedAt?: number
}>()

const now = ref(Date.now())
let ticker: ReturnType<typeof setInterval> | undefined

function stopTicker() {
  if (ticker) {
    clearInterval(ticker)
    ticker = undefined
  }
}

watch(
  () => props.streaming,
  (streaming) => {
    stopTicker()
    if (streaming) {
      now.value = Date.now()
      ticker = setInterval(() => (now.value = Date.now()), 100)
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopTicker)

function fmt(ms: number) {
  if (ms < 1000) return `${Math.round(ms)}ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`
  const minutes = Math.floor(ms / 60_000)
  const seconds = Math.round((ms % 60_000) / 1000)
  return `${minutes}m ${seconds}s`
}

function fmtTokens(value: number) {
  const num = Number(value || 0)
  if (!Number.isFinite(num) || num <= 0) return "0"
  if (num >= 1000) return `${Number((num / 1000).toFixed(num >= 10_000 ? 1 : 2)).toString()}K`
  return String(Math.round(num))
}

function fmtPoints(value: number) {
  const num = Number(value || 0)
  if (!Number.isFinite(num) || num <= 0) return "0"
  return Number(num.toFixed(2)).toString()
}

const totalMs = computed<number | null>(() => {
  const stored = props.timing?.total_ms
  if (typeof stored === "number") return stored
  if (props.streaming && props.startedAt) return Math.max(0, now.value - props.startedAt)
  return null
})

const billingText = computed(() => {
  if (props.streaming || !props.billing) return ""
  if (props.billing.billing_mode === "byok") return "自带 0 点"
  return `消耗 ${fmtPoints(props.billing.points_used)} 点`
})

const breakdown = computed(() => {
  const parts: string[] = []
  const timing = props.timing
  if (timing) {
    const first = timing.first_token_ms
    const tool = timing.tool_ms
    const total = timing.total_ms
    if (typeof first === "number") parts.push(`首字 ${fmt(first)}`)
    if (typeof tool === "number" && tool > 0) parts.push(`工具 ${fmt(tool)}`)
    if (typeof total === "number" && typeof first === "number") {
      parts.push(`生成 ${fmt(Math.max(0, total - first - (typeof tool === "number" ? tool : 0)))}`)
    }
  }
  const billing = props.billing
  if (!props.streaming && billing && billing.tokens_used > 0) {
    if (billing.input_tokens > 0 || billing.output_tokens > 0) {
      parts.push(`输入 ${fmtTokens(billing.input_tokens)} / 输出 ${fmtTokens(billing.output_tokens)} tokens`)
    } else {
      parts.push(`${fmtTokens(billing.tokens_used)} tokens`)
    }
  }
  return parts.join(" · ")
})
</script>

<template>
  <div
    v-if="totalMs !== null || billingText"
    class="mb-2 flex flex-wrap items-center gap-x-1.5 text-xs leading-none text-zinc-400"
    :title="breakdown || undefined"
  >
    <span v-if="totalMs !== null" class="tabular-nums">{{ streaming ? "已用时" : "用时" }} {{ fmt(totalMs) }}</span>
    <span v-if="totalMs !== null && billingText" aria-hidden="true">·</span>
    <span v-if="billingText" class="tabular-nums">{{ billingText }}</span>
  </div>
</template>
