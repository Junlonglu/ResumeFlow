<script setup lang="ts">
import { computed, onBeforeUnmount } from "vue"
import { ArrowLeft, FileCheck2, Maximize2, Minimize2, RefreshCw, ZoomIn, ZoomOut } from "lucide-vue-next"
import { preloadPdfjs } from "@/utils/pdfjsLoader"

const props = withDefaults(
  defineProps<{
    scale: number
    autoFit?: boolean
    pageCount?: number
    mode?: "html" | "pdf"
    showModeToggle?: boolean
    pdfLoading?: boolean
    showOnePageFit?: boolean
  }>(),
  {
    mode: "html",
    showModeToggle: false,
    pdfLoading: false,
    showOnePageFit: false,
  },
)
defineEmits<{
  zoomIn: []
  zoomOut: []
  fit: []
  "update:mode": [mode: "html" | "pdf"]
  refreshPdf: []
  fitOnePage: []
}>()

const percent = computed(() => Math.round(props.scale * 100))

let preloadTimer: ReturnType<typeof setTimeout> | null = null

function cancelPdfPreload() {
  if (preloadTimer !== null) {
    clearTimeout(preloadTimer)
    preloadTimer = null
  }
}

function schedulePdfPreload() {
  cancelPdfPreload()
  // 鼠标短暂停留后再预加载，避免从工具栏划过时误触发大体积 pdf.js 下载。
  preloadTimer = setTimeout(() => {
    preloadTimer = null
    preloadPdfjs()
  }, 150)
}

function preloadPdfjsNow() {
  cancelPdfPreload()
  preloadPdfjs()
}

onBeforeUnmount(cancelPdfPreload)
</script>

<template>
  <div class="@container flex h-12 shrink-0 items-center justify-between gap-2 border-b border-zinc-200 bg-white px-3 md:px-4">
    <div class="min-w-0 flex-1">
      <div
        v-scroll-hint
        data-preview-toolbar-actions
        class="flex items-center gap-1.5 overflow-x-auto @[560px]:gap-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        <template v-if="showModeToggle">
          <template v-if="mode === 'html'">
            <span class="hidden shrink-0 text-[13px] font-medium text-zinc-700 whitespace-nowrap @[460px]:inline">实时预览</span>
            <span v-if="pageCount" class="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-xs font-medium tabular-nums text-zinc-600 whitespace-nowrap">共 {{ pageCount }} 页</span>
            <button
              v-if="showOnePageFit && pageCount && pageCount > 1"
              type="button"
              class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 text-xs font-medium text-amber-800 transition-colors hover:bg-amber-100 whitespace-nowrap"
              title="自动收紧行高、页边距与模块间距，快速压回一页（可随时撤销）"
              @click="$emit('fitOnePage')"
            >
              <Minimize2 class="h-3 w-3 shrink-0" />
              <span>一键一页</span>
            </button>
            <button
              type="button"
              class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 text-xs font-medium text-zinc-700 transition-colors hover:border-zinc-300 hover:bg-zinc-50 hover:text-zinc-900 whitespace-nowrap"
              title="生成与最终导出完全一致的 PDF，导出前可点此核对分页与排版"
              @pointerenter="schedulePdfPreload"
              @pointerleave="cancelPdfPreload"
              @pointerdown="preloadPdfjsNow"
              @focus="preloadPdfjsNow"
              @click="$emit('update:mode', 'pdf')"
            >
              <FileCheck2 class="h-3.5 w-3.5 shrink-0 text-zinc-500" stroke-width="1.75" />
              <span>核对 PDF<span class="hidden @[560px]:inline"> 效果</span></span>
            </button>
          </template>
          <template v-else>
            <button
              type="button"
              class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 text-xs font-medium text-zinc-700 transition-colors hover:border-zinc-300 hover:bg-zinc-50 hover:text-zinc-900 whitespace-nowrap"
              title="返回编辑时的实时预览"
              @click="$emit('update:mode', 'html')"
            >
              <ArrowLeft class="h-3.5 w-3.5 shrink-0" stroke-width="1.75" />
              <span>返回<span class="hidden @[560px]:inline">实时预览</span></span>
            </button>
            <span class="shrink-0 rounded bg-emerald-50 px-1.5 py-0.5 text-xs font-medium text-emerald-700 whitespace-nowrap">
              PDF 导出效果
            </span>
            <span v-if="pageCount" class="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-xs font-medium tabular-nums text-zinc-600 whitespace-nowrap">共 {{ pageCount }} 页</span>
            <button
              type="button"
              class="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-900 disabled:opacity-40"
              :disabled="pdfLoading"
              title="重新生成 PDF 导出效果"
              aria-label="重新生成 PDF 导出效果"
              @click="$emit('refreshPdf')"
            >
              <RefreshCw class="h-3.5 w-3.5" :class="{ 'animate-spin': pdfLoading }" stroke-width="1.75" />
            </button>
          </template>
        </template>
        <template v-else>
          <span class="shrink-0 text-[13px] font-medium text-zinc-500 whitespace-nowrap">简历预览</span>
          <span v-if="pageCount" class="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-xs font-medium tabular-nums text-zinc-600 whitespace-nowrap">共 {{ pageCount }} 页</span>
        </template>
        <span class="hidden truncate text-xs font-normal tabular-nums text-zinc-400 @[700px]:inline">A4 · 210 × 297mm</span>
      </div>
    </div>
    <div class="flex shrink-0 items-center gap-0.5">
      <button
        type="button"
        class="flex h-7 w-7 items-center justify-center rounded-md text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-900 active:scale-95 disabled:opacity-30 disabled:hover:bg-transparent"
        :disabled="scale <= 0.35"
        aria-label="缩小预览"
        @click="$emit('zoomOut')"
      >
        <ZoomOut class="h-4 w-4" stroke-width="1.75" />
      </button>
      <span class="w-10 text-center text-xs font-medium tabular-nums text-zinc-500 @[560px]:w-11">{{ percent }}%</span>
      <button
        type="button"
        class="flex h-7 w-7 items-center justify-center rounded-md text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-900 active:scale-95 disabled:opacity-30 disabled:hover:bg-transparent"
        :disabled="scale >= 1.5"
        aria-label="放大预览"
        @click="$emit('zoomIn')"
      >
        <ZoomIn class="h-4 w-4" stroke-width="1.75" />
      </button>
      <span class="mx-1 h-4 w-px bg-zinc-200"></span>
      <button
        type="button"
        class="flex h-7 items-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors whitespace-nowrap"
        :class="autoFit ? 'bg-zinc-100 text-zinc-900' : 'text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800'"
        :aria-pressed="autoFit ? 'true' : 'false'"
        aria-label="适应宽度"
        title="适应宽度"
        @click="$emit('fit')"
      >
        <Maximize2 class="h-3.5 w-3.5" stroke-width="1.75" />
        <span class="hidden @[560px]:inline">适应宽度</span>
      </button>
    </div>
  </div>
</template>
