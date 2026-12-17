import { afterEach, describe, expect, it, vi } from "vitest"
import { settleResumePageBreaks } from "../resumePagination"

function mockMarkerHeight(height = 1123) {
  const origCreate = document.createElement.bind(document)
  return vi.spyOn(document, "createElement").mockImplementation((tagName: string, options?: ElementCreationOptions) => {
    const el = origCreate(tagName, options)
    if (tagName.toLowerCase() === "div") {
      el.getBoundingClientRect = () =>
        ({ top: 0, bottom: height, height, width: 1, left: 0, right: 1, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    }
    return el
  })
}

describe("settleResumePageBreaks", () => {
  afterEach(() => {
    vi.restoreAllMocks()
    document.body.innerHTML = ""
  })

  it("将跨页的 4 行要点（>72px）整体推到下一页，保留 CSS baseMarginTop 并补足兄弟外边距折叠差值", () => {
    document.body.innerHTML = `
      <style>.rich-text-body li { margin-top: 2px; }</style>
      <main class="resume-page" style="--page-margin-top: 14; --page-margin-bottom: 14;">
        <div class="rich-text-body">
          <ul>
            <li id="item-cross">跨页四行要点</li>
          </ul>
        </div>
      </main>
    `
    mockMarkerHeight(1123)
    const page = document.querySelector<HTMLElement>(".resume-page")!
    const li = document.querySelector<HTMLElement>("#item-cross")!

    page.getBoundingClientRect = () =>
      ({ top: 0, bottom: 1400, height: 1400, width: 794, left: 0, right: 794, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect

    const baseTop = 990 // 距 firstContentEnd (~1070.06) 还有 ~80.06px，li 高 88px（会截断最后一行）
    li.getBoundingClientRect = () => {
      const applied = Number.parseFloat(li.style.marginTop || "0")
      // 模拟 CSS 默认 2px，且与上一兄弟元素 8px margin-bottom 发生外边距折叠：只有超出 8px 的部分才产生净下移
      const shift = applied > 0 ? Math.max(0, applied - 8) : 0
      const top = baseTop + shift
      return { top, bottom: top + 88, height: 88, width: 670, left: 0, right: 670, x: 0, y: top, toJSON: () => ({}) } as DOMRect
    }

    settleResumePageBreaks(document)
    const firstMargin = li.style.marginTop
    expect(li.getBoundingClientRect().top).toBeGreaterThanOrEqual(1070.5)

    // 连续调用两次必须保持幂等，不能叠加漂移
    settleResumePageBreaks(document)
    expect(li.style.marginTop).toBe(firstMargin)
  })

  it("元素相对 page 未产生位移（如与父容器外边距折叠）时不翻倍追加 marginTop", () => {
    document.body.innerHTML = `
      <main class="resume-page" style="--page-margin-top: 14; --page-margin-bottom: 14;">
        <div class="rich-text-body">
          <ul>
            <li id="item-stuck">固定位置要点</li>
          </ul>
        </div>
      </main>
    `
    mockMarkerHeight(1123)
    const page = document.querySelector<HTMLElement>(".resume-page")!
    const li = document.querySelector<HTMLElement>("#item-stuck")!

    page.getBoundingClientRect = () =>
      ({ top: 0, bottom: 1400, height: 1400, width: 794, left: 0, right: 794, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    // 无论 marginTop 设多少，相对 page 的 top 始终不变
    li.getBoundingClientRect = () =>
      ({ top: 1020, bottom: 1108, height: 88, width: 670, left: 0, right: 670, x: 0, y: 1020, toJSON: () => ({}) }) as DOMRect

    settleResumePageBreaks(document)

    // rest ≈ 50.06，目标为 rest + 1 ≈ 51.06px，不应翻倍为 ~102px
    const applied = Number.parseFloat(li.style.marginTop)
    expect(applied).toBeGreaterThan(50)
    expect(applied).toBeLessThan(60)
  })
})
