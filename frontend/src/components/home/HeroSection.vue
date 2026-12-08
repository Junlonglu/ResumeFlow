<script setup lang="ts">
import { RouterLink } from "vue-router"
import { ArrowRight } from "lucide-vue-next"
</script>

<template>
  <section class="border-b border-zinc-200/70 bg-white">
    <div class="mx-auto max-w-4xl px-4 py-16 text-center sm:px-6 sm:py-24 lg:py-28">
      <h1
        data-hero-thesis
        class="text-balance text-4xl font-semibold tracking-tight text-zinc-900 leading-[1.15] sm:text-5xl lg:text-[54px]"
      >
        说出你的经历，<br />剩下的交给简历 Agent。
      </h1>

      <p class="mx-auto mt-5 max-w-xl text-base leading-relaxed text-zinc-600 sm:text-lg">
        聊几句生成完整简历，每条改动你来确认，直接导出标准 PDF。
      </p>

      <div class="mt-8 flex flex-wrap items-center justify-center gap-3">
        <RouterLink
          to="/workspace"
          data-hero-primary-action
          class="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-wb-primary px-6 text-sm font-semibold !text-white transition-colors duration-100 hover:bg-wb-primary-hover active:scale-[0.98]"
        >
          <span>开始创建</span>
          <ArrowRight class="h-4 w-4 text-white" />
        </RouterLink>
        <RouterLink
          to="/templates"
          class="inline-flex h-11 items-center justify-center rounded-lg border border-zinc-200 bg-white px-5 text-sm font-medium text-zinc-800 transition-colors duration-100 hover:bg-wb-hover hover:text-zinc-950"
        >
          查看模板
        </RouterLink>
      </div>

      <p class="mt-8 text-xs text-zinc-500">
        一句话生成简历 · 12 套 PDF 模板 · 逐条确认修改 · 经历跨岗位复用
      </p>
    </div>
  </section>
</template>
