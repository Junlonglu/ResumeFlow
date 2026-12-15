<script setup lang="ts">
import { computed, ref, watch } from "vue"
import { Camera, LoaderCircle, Trash2, Upload, UserRound } from "lucide-vue-next"
import AppDialog from "@/components/ui/dialog/AppDialog.vue"
import Button from "@/components/ui/button/Button.vue"
import AvatarCropperModal from "@/components/editor/AvatarCropperModal.vue"
import type { AvatarItem } from "@/api/avatar"
import { uploadAvatarApi } from "@/api/file"
import { readAvatarFile, useAvatarLibrary } from "@/composables/useAvatarLibrary"
import { AVATAR_MAX_LABEL, avatarObjectName, avatarSrc } from "@/utils/avatar"
import { errorMessage } from "@/utils/errorText"
import { showGlobalToast } from "@/utils/toast"

// 模板是多根（AppDialog + AvatarCropperModal）：关掉自动继承并显式绑到 AppDialog。
defineOptions({ inheritAttrs: false })

const props = defineProps<{
  open: boolean
  /** 当前简历已设置的头像值（对象名或历史 URL）。 */
  currentAvatar?: string | null
  /** 可选：外部直接传入待裁剪图片 URL（例如从对话框附件一键设为头像）。 */
  initialCropUrl?: string | null
  initialCropName?: string | null
}>()

const emit = defineEmits<{
  "update:open": [value: boolean]
  select: [objectName: string]
  remove: []
  "crop-cleared": []
}>()

const fileInputRef = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const { libraryLoading, libraryError, libraryItems, refreshLibrary } = useAvatarLibrary()

const showCropper = ref(false)
const cropImageUrl = ref("")
const cropImageName = ref("avatar.jpg")
const openedDirectlyForCrop = ref(false)

const currentObjectName = computed(() => avatarObjectName(props.currentAvatar))
const currentPreviewUrl = computed(() => avatarSrc(props.currentAvatar))

watch(
  () => [props.open, props.initialCropUrl] as const,
  ([open, initialUrl]) => {
    if (!open) {
      showCropper.value = false
      openedDirectlyForCrop.value = false
      return
    }
    if (initialUrl) {
      cropImageUrl.value = initialUrl
      cropImageName.value = props.initialCropName || "avatar.jpg"
      openedDirectlyForCrop.value = true
      showCropper.value = true
    } else {
      openedDirectlyForCrop.value = false
      void refreshLibrary()
    }
  },
  { immediate: true },
)

function triggerFileSelect() {
  if (uploading.value) return
  fileInputRef.value?.click()
}

async function handleFileSelect(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ""
  if (!file) return
  const dataUrl = await readAvatarFile(file)
  if (!dataUrl) return
  cropImageUrl.value = dataUrl
  cropImageName.value = file.name || "avatar.jpg"
  openedDirectlyForCrop.value = false
  showCropper.value = true
}

async function handleCropped(blob: Blob) {
  uploading.value = true
  try {
    const file = new File([blob], cropImageName.value, { type: "image/jpeg" })
    const result = await uploadAvatarApi(file)
    showCropper.value = false
    openedDirectlyForCrop.value = false
    emit("select", result.object_name)
    emit("crop-cleared")
    emit("update:open", false)
    showGlobalToast("简历头像已更新", "success")
  } catch (error: unknown) {
    showGlobalToast(errorMessage(error, "头像上传失败"), "error")
  } finally {
    uploading.value = false
  }
}

function handleCropCancel() {
  showCropper.value = false
  if (openedDirectlyForCrop.value) {
    openedDirectlyForCrop.value = false
    emit("crop-cleared")
    emit("update:open", false)
  }
}

function pickLibraryAvatar(item: AvatarItem) {
  if (uploading.value) return
  emit("select", item.object_name)
  emit("update:open", false)
  showGlobalToast("已更换简历头像", "success")
}

function handleRemove() {
  if (uploading.value) return
  emit("remove")
  emit("update:open", false)
  showGlobalToast("已移除当前简历头像")
}
</script>

<template>
  <AppDialog
    v-bind="$attrs"
    :open="open && !openedDirectlyForCrop"
    title="设置简历头像"
    description="上传新照片并裁剪，或直接从头像库选择已有照片。"
    max-width-class="max-w-md"
    header-class="border-b border-zinc-100 px-5 py-4"
    body-class="space-y-4 p-5"
    footer-class="flex items-center justify-between gap-2 border-t border-zinc-100 bg-zinc-50 px-5 py-3"
    @update:open="(value) => emit('update:open', value)"
  >
    <template #icon>
      <span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-zinc-900 text-white">
        <Camera class="h-5 w-5" />
      </span>
    </template>

    <input
      ref="fileInputRef"
      type="file"
      accept="image/png,image/jpeg,image/webp"
      class="hidden"
      @change="handleFileSelect"
    />

    <!-- 当前头像 + 上传入口 -->
    <div class="flex items-center gap-4 rounded-xl border border-zinc-200 bg-zinc-50/70 p-3.5">
      <div class="flex h-16 w-12 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-zinc-200 bg-white">
        <img v-if="currentPreviewUrl" :src="currentPreviewUrl" alt="当前头像" class="h-full w-full object-cover" />
        <UserRound v-else class="h-5 w-5 text-zinc-400" />
      </div>
      <div class="min-w-0 flex-1 space-y-1.5">
        <p class="text-[13px] font-medium text-zinc-900">{{ currentPreviewUrl ? "当前已设置头像" : "暂未设置头像" }}</p>
        <p class="text-xs text-zinc-500">支持 JPG / PNG / WebP，单张不超过 {{ AVATAR_MAX_LABEL }}，自动按 5:7 比例裁剪。</p>
      </div>
    </div>

    <div class="flex items-center gap-2">
      <Button class="h-9 flex-1 text-[13px]" :disabled="uploading" @click="triggerFileSelect">
        <LoaderCircle v-if="uploading" class="h-4 w-4 shrink-0 animate-spin" />
        <Upload v-else class="h-4 w-4 shrink-0" />
        {{ uploading ? "上传中..." : "上传本地照片并裁剪" }}
      </Button>
      <Button
        v-if="currentPreviewUrl"
        variant="outline"
        class="h-9 shrink-0 px-3 text-[13px] text-zinc-600 hover:border-red-200 hover:bg-red-50 hover:text-red-600"
        :disabled="uploading"
        @click="handleRemove"
      >
        <Trash2 class="h-4 w-4 shrink-0" />移除
      </Button>
    </div>

    <!-- 头像库 -->
    <div class="space-y-2 border-t border-zinc-100 pt-3.5">
      <div class="flex items-center justify-between text-xs text-zinc-500">
        <span class="font-medium text-zinc-700">从头像库选择</span>
        <span v-if="libraryItems.length">{{ libraryItems.length }} 张可用</span>
      </div>

      <div v-if="libraryLoading" class="flex items-center justify-center py-6 text-xs text-zinc-400">
        <LoaderCircle class="mr-1.5 h-4 w-4 animate-spin" />加载中...
      </div>
      <p v-else-if="libraryError" class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-600">
        {{ libraryError }}
      </p>
      <p v-else-if="!libraryItems.length" class="rounded-lg border border-dashed border-zinc-200 px-3 py-5 text-center text-xs text-zinc-500">
        头像库还是空的，上传一张照片后会自动保存到这里，方便多份简历复用。
      </p>
      <div v-else class="grid max-h-48 grid-cols-5 gap-2 overflow-y-auto p-0.5">
        <button
          v-for="item in libraryItems"
          :key="item.id"
          type="button"
          class="relative aspect-[5/7] overflow-hidden rounded-lg ring-1 ring-zinc-200 transition-transform hover:ring-zinc-400 active:scale-95"
          :class="{ 'ring-2 ring-zinc-900 hover:ring-zinc-900': currentObjectName === item.object_name }"
          :title="item.file_name || '头像'"
          @click="pickLibraryAvatar(item)"
        >
          <img :src="item.url" alt="" loading="lazy" decoding="async" class="h-full w-full object-cover" />
        </button>
      </div>
    </div>

    <template #footer>
      <span class="text-xs text-zinc-400">更换后自动开启头像显示</span>
      <Button variant="outline" class="h-9 px-4 text-[13px]" @click="emit('update:open', false)">关闭</Button>
    </template>
  </AppDialog>

  <AvatarCropperModal
    v-model:open="showCropper"
    :image-url="cropImageUrl"
    :submitting="uploading"
    :keep-open-on-confirm="openedDirectlyForCrop"
    @confirm="handleCropped"
    @cancel="handleCropCancel"
  />
</template>
