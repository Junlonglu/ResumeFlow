<script setup lang="ts">
import { computed, ref, onBeforeUnmount, watch, nextTick } from 'vue'
import Cropper from 'cropperjs'
import 'cropperjs/dist/cropper.css'
import Button from '@/components/ui/button/Button.vue'
import AppDialog from '@/components/ui/dialog/AppDialog.vue'
import { LoaderCircle } from 'lucide-vue-next'
import { showGlobalToast } from '@/utils/toast'

const props = defineProps<{
  open: boolean
  imageUrl: string
  /** 外部正在上传裁剪结果时保持禁用与加载态。 */
  submitting?: boolean
  /** 为 true 时确认后不自动关闭，由父组件上传完成后关闭（失败可重试）。 */
  keepOpenOnConfirm?: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  cancel: []
  confirm: [blob: Blob]
}>()

const imageRef = ref<HTMLImageElement | null>(null)
let cropper: Cropper | null = null
const isCropping = ref(false)
const isBusy = computed(() => isCropping.value || Boolean(props.submitting))
const imgCrossOrigin = computed(() =>
  props.imageUrl && !props.imageUrl.startsWith('data:') && !props.imageUrl.startsWith('blob:')
    ? 'anonymous'
    : undefined
)

const initializeCropper = () => {
  if (cropper) {
    cropper.destroy()
    cropper = null
  }
  if (!imageRef.value) return
  cropper = new Cropper(imageRef.value, {
    aspectRatio: 5 / 7,
    viewMode: 1,
    dragMode: 'move',
    autoCropArea: 0.9,
    restore: false,
    guides: true,
    center: true,
    highlight: false,
    cropBoxMovable: true,
    cropBoxResizable: true,
    toggleDragModeOnDblclick: false,
  })
}

watch(
  () => props.open,
  async (newVal) => {
    if (newVal && props.imageUrl) {
      await nextTick()
      initializeCropper()
    } else {
      if (cropper) {
        cropper.destroy()
        cropper = null
      }
    }
  }
)

onBeforeUnmount(() => {
  if (cropper) {
    cropper.destroy()
    cropper = null
  }
})

function handleCancel() {
  if (isBusy.value) return
  emit('cancel')
  emit('update:open', false)
}

function handleConfirm() {
  if (!cropper || isBusy.value) return
  isCropping.value = true
  try {
    const canvas = cropper.getCroppedCanvas({
      width: 500, // Export resolution
      height: 700,
      fillColor: '#fff',
      imageSmoothingEnabled: true,
      imageSmoothingQuality: 'high',
    })
    if (!canvas) {
      isCropping.value = false
      showGlobalToast('图片尚未加载完成，请稍后重试', 'error')
      return
    }
    canvas.toBlob(
      (blob) => {
        isCropping.value = false
        if (!blob) {
          showGlobalToast('图片裁剪失败，请尝试重新上传本地图片', 'error')
          return
        }
        emit('confirm', blob)
        if (!props.keepOpenOnConfirm) {
          emit('update:open', false)
        }
      },
      'image/jpeg',
      0.9
    )
  } catch {
    isCropping.value = false
    showGlobalToast('图片裁剪失败，请尝试重新上传本地图片', 'error')
  }
}
</script>

<template>
  <AppDialog
    :open="open"
    title="裁剪头像"
    description="拖拽调整位置，固定 5:7 比例以适配简历"
    :show-close="false"
    :overlay-close="false"
    max-width-class="max-w-md"
    header-class="border-b border-zinc-100"
    body-class="bg-zinc-50 flex items-center justify-center min-h-[40vh] max-h-[60vh] overflow-hidden"
    footer-class="flex items-center justify-end gap-3 border-t border-zinc-100 bg-white px-5 py-4"
    @update:open="(value) => !value && handleCancel()"
  >
    <img ref="imageRef" :src="imageUrl" :crossorigin="imgCrossOrigin" alt="Cropper target" class="block max-w-full" />

    <template #footer>
      <Button variant="outline" class="h-10 px-5" @click="handleCancel" :disabled="isBusy">取消</Button>
      <Button class="h-10 px-5" @click="handleConfirm" :disabled="isBusy">
        <LoaderCircle v-if="isBusy" class="mr-2 h-4 w-4 animate-spin" />
        {{ props.submitting ? '上传中...' : '确认裁剪' }}
      </Button>
    </template>
  </AppDialog>
</template>
