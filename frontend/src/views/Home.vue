<script setup lang="ts">
import { RouterLink } from "vue-router"
import HeroSection from "@/components/home/HeroSection.vue"
import AgentGenerateShowcase from "@/components/home/AgentGenerateShowcase.vue"
import TemplateShowcase from "@/components/home/TemplateShowcase.vue"
import FeatureSection from "@/components/home/FeatureSection.vue"
import WorkflowSection from "@/components/home/WorkflowSection.vue"

const icpRecord = (import.meta.env.VITE_ICP_RECORD || "粤ICP备2024268318号").trim()
</script>

<template>
  <main class="flex-1 bg-white">
    <HeroSection />
    <AgentGenerateShowcase />
    <TemplateShowcase />
    <FeatureSection />
    <WorkflowSection />
  </main>
  <footer class="border-t border-zinc-200 bg-white px-4 py-8 sm:px-6 sm:py-10">
    <div class="mx-auto flex max-w-7xl flex-col items-start justify-between gap-5 sm:flex-row sm:items-center">
      <div>
        <p class="text-sm font-semibold text-zinc-900">ResumeFlow 简历流</p>
        <p class="mt-1 text-xs text-zinc-500">在线简历编辑、Flow Agent 生成与逐条审阅、PDF 排版</p>
      </div>
      <nav aria-label="页脚导航" class="flex flex-wrap items-center gap-x-6 gap-y-2 text-xs font-medium text-zinc-600">
        <RouterLink to="/workspace" class="transition-colors hover:text-zinc-950">进入工作区</RouterLink>
        <RouterLink to="/templates" class="transition-colors hover:text-zinc-950">模板中心</RouterLink>
        <RouterLink to="/help" class="transition-colors hover:text-zinc-950">帮助中心</RouterLink>
        <RouterLink to="/login" class="transition-colors hover:text-zinc-950">登录 / 注册</RouterLink>
      </nav>
    </div>
    <div class="mx-auto mt-6 flex max-w-7xl flex-col items-center justify-between gap-2 border-t border-zinc-200/70 pt-4 text-xs text-zinc-500 sm:flex-row">
      <span>&copy; 2026 ResumeFlow</span>
      <a
        v-if="icpRecord"
        href="https://beian.miit.gov.cn/"
        target="_blank"
        rel="noopener noreferrer"
        class="transition-colors hover:text-zinc-900"
      >
        {{ icpRecord }}
      </a>
    </div>
  </footer>
</template>
