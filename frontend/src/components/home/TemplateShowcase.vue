<script setup lang="ts">
import { computed, onMounted, ref } from "vue"
import { RouterLink } from "vue-router"
import { ArrowRight } from "lucide-vue-next"
import { listTemplatesApi, type TemplateItem } from "@/api/template"
import TemplatePreview from "@/components/templates/TemplatePreview.vue"

const templates = ref<TemplateItem[]>([])
const loading = ref(true)
const loadError = ref("")
const activeCategory = ref("全部")

const categories = computed(() => {
  const seen = new Set<string>()
  for (const item of templates.value) {
    if (item.category) seen.add(item.category)
  }
  return ["全部", ...Array.from(seen)]
})

const visibleTemplates = computed(() => {
  const list = activeCategory.value === "全部"
    ? templates.value
    : templates.value.filter((t) => t.category === activeCategory.value)
  return list.slice(0, 4)
})

async function load() {
  loading.value = true
  loadError.value = ""
  try {
    templates.value = await listTemplatesApi()
  } catch {
    loadError.value = "模板加载失败，可重试或前往模板中心查看。"
  } finally {
    loading.value = false
  }
}

onMounted(() => void load())
</script>

<template>
  <section class="border-b border-zinc-200/70 bg-white py-16 sm:py-24">
    <div class="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
      <div class="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div class="max-w-xl">
          <h2 class="text-balance text-2xl font-semibold tracking-tight text-zinc-900 sm:text-3xl">
            12 套排版模板
          </h2>
          <p class="mt-2.5 text-sm leading-relaxed text-zinc-600 sm:text-base">
            网页预览与导出 PDF 保持一致，支持一键适配一页。
          </p>
        </div>
        <RouterLink
          to="/templates"
          class="inline-flex shrink-0 items-center gap-1.5 text-sm font-medium text-wb-link transition-colors hover:underline underline-offset-4"
        >
          <span>全部模板</span>
          <ArrowRight class="h-4 w-4" />
        </RouterLink>
      </div>

      <div
        v-if="!loading && !loadError && categories.length > 1"
        class="mt-6 flex flex-wrap items-center gap-1.5"
        role="tablist"
        aria-label="按风格筛选模板"
      >
        <button
          v-for="cat in categories"
          :key="cat"
          type="button"
          role="tab"
          :aria-selected="activeCategory === cat"
          class="h-8 rounded-md px-3 text-xs transition-colors duration-100"
          :class="activeCategory === cat
            ? 'bg-zinc-900 font-semibold text-white'
            : 'bg-zinc-100 text-zinc-600 hover:bg-zinc-200/70 hover:text-zinc-900'"
          @click="activeCategory = cat"
        >
          {{ cat }}
        </button>
      </div>

      <div v-if="loading" class="mt-8 grid grid-cols-2 gap-4 sm:gap-6 lg:grid-cols-4">
        <div v-for="i in 4" :key="i" class="overflow-hidden rounded-2xl border border-zinc-200 bg-white">
          <div class="aspect-[1/1.05] w-full animate-pulse bg-zinc-100"></div>
          <div class="flex items-center justify-between border-t border-zinc-100 px-4 py-3">
            <div class="h-4 w-20 animate-pulse rounded bg-zinc-100"></div>
            <div class="h-4 w-12 animate-pulse rounded bg-zinc-100"></div>
          </div>
        </div>
      </div>

      <div v-else-if="loadError" class="mt-8 rounded-2xl border border-zinc-200 bg-white px-6 py-10 text-center">
        <p class="text-sm text-zinc-600">{{ loadError }}</p>
        <div class="mt-4 flex justify-center gap-3">
          <button
            type="button"
            class="h-9 rounded-lg border border-zinc-200 bg-white px-4 text-xs font-medium text-zinc-700 hover:bg-wb-hover"
            @click="load"
          >
            重试
          </button>
          <RouterLink
            to="/templates"
            class="inline-flex h-9 items-center rounded-lg bg-wb-primary px-4 text-xs font-semibold !text-white hover:bg-wb-primary-hover"
          >
            前往模板中心
          </RouterLink>
        </div>
      </div>

      <div v-else class="mt-8 grid grid-cols-2 gap-4 sm:gap-6 lg:grid-cols-4">
        <RouterLink
          v-for="item in visibleTemplates"
          :key="item.template_id"
          :to="{ path: '/templates', query: { template: item.template_id } }"
          class="group block overflow-hidden rounded-2xl border border-zinc-200 bg-white transition-colors duration-150 hover:border-zinc-400"
        >
          <div class="relative aspect-[1/1.05] w-full overflow-hidden bg-zinc-50 pointer-events-none">
            <div class="absolute inset-x-0 top-0 w-full transition-transform duration-200 ease-out group-hover:scale-[1.03]">
              <TemplatePreview :html="item.preview_html" bare />
            </div>
            <div class="absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-white via-white/80 to-transparent"></div>
          </div>
          <div class="flex items-center justify-between gap-2 border-t border-zinc-100 px-3.5 py-3 sm:px-4">
            <span class="truncate text-sm font-semibold text-zinc-900">{{ item.name }}</span>
            <span class="shrink-0 rounded-md bg-zinc-100 px-2 py-0.5 text-xs text-zinc-600">
              {{ item.category }}
            </span>
          </div>
        </RouterLink>
      </div>
    </div>
  </section>
</template>
