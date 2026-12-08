<script setup lang="ts">
import { RouterLink } from "vue-router"
import { ArrowRight, FileCheck2, FileUp, KeyRound, Share2 } from "lucide-vue-next"

const guarantees = [
  {
    icon: FileUp,
    title: "多格式导入",
    spec: "PDF / Word / 图片 / JSON",
    desc: "旧简历直接解析导入；导出的 JSON 备份可免费原样还原。",
  },
  {
    icon: KeyRound,
    title: "自带模型 Key",
    spec: "OpenAI / DeepSeek / 通义千问",
    desc: "可填自己的兼容 API Key，密钥加密保存，对话不扣平台点数。",
  },
  {
    icon: FileCheck2,
    title: "标准 PDF 导出",
    spec: "原生分页 · 可选文本",
    desc: "非截图拼接，保留干净文本层，方便招聘系统解析。",
  },
  {
    icon: Share2,
    title: "在线分享链接",
    spec: "支持隐藏联系方式",
    desc: "发给内推或审阅时可隐去手机号和邮箱，随时关闭链接。",
  },
]
</script>

<template>
  <section class="bg-zinc-50/70 py-16 sm:py-24">
    <div class="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
      <div class="max-w-xl">
        <h2 class="text-balance text-2xl font-semibold tracking-tight text-zinc-900 sm:text-3xl">
          导入、改写、导出，顺手好用
        </h2>
      </div>

      <!-- 2×2 构造线网格（与上方演示区块同宽对齐，避免左侧大块留白） -->
      <div class="mt-8 overflow-hidden rounded-2xl border border-zinc-200 bg-white">
        <div class="grid grid-cols-1 divide-y divide-zinc-200/80 sm:grid-cols-2 sm:divide-y-0">
          <div
            v-for="(item, idx) in guarantees"
            :key="item.title"
            class="p-5 sm:p-6"
            :class="[
              idx % 2 === 1 ? 'sm:border-l sm:border-zinc-200/80' : '',
              idx >= 2 ? 'sm:border-t sm:border-zinc-200/80' : '',
            ]"
          >
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <component :is="item.icon" class="h-4 w-4 shrink-0 text-zinc-700" />
                <h3 class="text-sm font-semibold text-zinc-900">{{ item.title }}</h3>
              </div>
              <span class="rounded-md bg-zinc-100 px-2 py-0.5 text-xs text-zinc-600">
                {{ item.spec }}
              </span>
            </div>
            <p class="mt-2.5 text-sm leading-relaxed text-zinc-600">
              {{ item.desc }}
            </p>
          </div>
        </div>
      </div>

      <!-- 收尾行动区 -->
      <div class="mt-10 rounded-2xl border border-zinc-200 bg-white px-6 py-8 sm:mt-12 sm:px-8 sm:py-10">
        <div class="flex flex-col items-start justify-between gap-5 sm:flex-row sm:items-center">
          <h2 class="text-balance text-xl font-semibold tracking-tight text-zinc-900 sm:text-2xl">
            现在就开始整理你的简历
          </h2>
          <div class="flex flex-wrap items-center gap-3">
            <RouterLink
              to="/workspace"
              class="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-wb-primary px-6 text-sm font-semibold !text-white transition-colors duration-100 hover:bg-wb-primary-hover active:scale-[0.98]"
            >
              <span>进入工作区</span>
              <ArrowRight class="h-4 w-4 text-white" />
            </RouterLink>
            <RouterLink
              to="/help"
              class="inline-flex h-11 items-center justify-center rounded-lg border border-zinc-200 bg-white px-5 text-sm font-medium text-zinc-700 transition-colors duration-100 hover:bg-wb-hover hover:text-zinc-950"
            >
              使用指南
            </RouterLink>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
