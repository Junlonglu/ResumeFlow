/**
 * 简历预览分页避让：纯 DOM 布局计算，不再向 iframe 注入可执行 <script>。
 *
 * 配合 `<iframe sandbox="allow-same-origin">`（不含 allow-scripts），
 * 父组件在 iframe `@load` 时通过 `contentDocument` 直接调用本函数，
 * 既保持分页排版与 PDF 一致，又彻底阻断同源 XSS。
 */
function pageHeightPx(doc: Document): number {
  const marker = doc.createElement("div")
  marker.style.cssText = "position:absolute;left:-9999px;top:0;height:297mm;width:1px;pointer-events:none;"
  doc.body.appendChild(marker)
  const height = marker.getBoundingClientRect().height
  marker.remove()
  return height || 1123
}

function cssLengthToPx(value: string, mmPx: number, fallbackPx: number): number {
  const raw = String(value || "").trim()
  if (!raw) return fallbackPx || 0
  const number = Number.parseFloat(raw)
  if (!Number.isFinite(number)) return fallbackPx || 0
  if (raw.includes("px")) return number
  if (raw.includes("mm")) return number * mmPx
  return number * mmPx
}

function clampMargin(value: number, pageHeight: number): number {
  if (!Number.isFinite(value) || value < 0) return 0
  return Math.min(value, pageHeight * 0.35)
}

function pageMetrics(page: HTMLElement, pageHeight: number) {
  const view = page.ownerDocument.defaultView || window
  const style = view.getComputedStyle(page)
  const mmPx = pageHeight / 297
  const firstTop = clampMargin(
    cssLengthToPx(style.getPropertyValue("--page-margin-top"), mmPx, Number.parseFloat(style.paddingTop)),
    pageHeight,
  )
  const firstBottom = clampMargin(
    cssLengthToPx(style.getPropertyValue("--page-margin-bottom"), mmPx, Number.parseFloat(style.paddingBottom)),
    pageHeight,
  )
  const nextTop = clampMargin(cssLengthToPx(style.getPropertyValue("--page-margin-next-top"), mmPx, firstTop), pageHeight)
  const nextBottom = clampMargin(cssLengthToPx(style.getPropertyValue("--page-margin-next-bottom"), mmPx, firstBottom), pageHeight)
  const nextContentHeight = Math.max(pageHeight - nextTop - nextBottom, pageHeight * 0.35)
  return {
    pageHeight,
    firstContentEnd: pageHeight - firstBottom,
    contentHeight: nextContentHeight,
  }
}

function distanceToContentBottom(top: number, metrics: { firstContentEnd: number; contentHeight: number }): number {
  if (top < metrics.firstContentEnd) return metrics.firstContentEnd - top
  const offset = top - metrics.firstContentEnd
  const rest = metrics.contentHeight - (offset % metrics.contentHeight)
  return rest || metrics.contentHeight
}

const PAGE_BREAK_SELECTORS = [
  ".section-title",
  ".item-head",
  ".timeline-section-title",
  ".timeline-item-head",
  ".timeline-sub",
  ".timeline-tech",
  ".tag-row",
  ".rich-text-body p",
  ".rich-text-body li",
].join(",")

export function settleResumePageBreaks(doc: Document | null | undefined): void {
  if (!doc || !doc.body) return
  const page = doc.querySelector(".resume-page") as HTMLElement | null
  if (!page) return
  const pageHeight = pageHeightPx(doc)
  const metrics = pageMetrics(page, pageHeight)
  const view = page.ownerDocument.defaultView || window
  const targets = Array.from(doc.querySelectorAll<HTMLElement>(PAGE_BREAK_SELECTORS))
  targets.forEach((el) => {
    el.style.marginTop = ""
  })
  targets.forEach((el) => {
    const rect = el.getBoundingClientRect()
    if (!rect.height || rect.height > pageHeight * 0.65) return
    const pageRect = page.getBoundingClientRect()
    const top = rect.top - pageRect.top
    if (top < 0) return
    const rest = distanceToContentBottom(top, metrics)
    // <li> 在 @media print 中带 break-inside: avoid，多行要点若被 72px 上限截断会造成页底半行裁切；
    // 在单块高度不超过单页正文 45% 时按真实高度避让，保持屏幕预览与 PDF 分页一致。
    const isAtomicListItem = el.tagName === "LI"
    const guardHeight = isAtomicListItem
      ? Math.min(rect.height, metrics.contentHeight * 0.45)
      : Math.min(rect.height, 72)
    if (rest > 0 && rest < guardHeight + 8) {
      const baseMarginTop = Number.parseFloat(view.getComputedStyle(el).marginTop) || 0
      const targetMargin = baseMarginTop + rest + 1
      el.style.marginTop = `${targetMargin}px`
      // 若与上一兄弟元素的 margin-bottom 发生外边距折叠，仅在确认相对 page 实际产生位移且差值有界时补足，
      // 防止与父容器外边距折叠导致 marginTop 翻倍。
      const afterTop = el.getBoundingClientRect().top - page.getBoundingClientRect().top
      const shortfall = top + rest + 1 - afterTop
      if (afterTop > top + 0.5 && shortfall > 0.5 && shortfall < rest) {
        el.style.marginTop = `${targetMargin + shortfall}px`
      }
    }
  })
}
