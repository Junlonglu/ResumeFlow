type PdfJsModule = typeof import("pdfjs-dist/legacy/build/pdf.mjs")

let pdfjsPromise: Promise<PdfJsModule> | null = null
let preloadedWorkerHref = ""

function prefetchWorkerScript(href: string) {
  if (!href || preloadedWorkerHref === href || typeof document === "undefined") return
  preloadedWorkerHref = href
  // ?url 导入只返回静态路径字符串，worker 脚本本体默认要等 getDocument() 创建 Worker 时才下载。
  // 挂一个 modulepreload，让 worker 与 pdf.js、后端 /preview-pdf 完全并行下载并进入浏览器缓存。
  const link = document.createElement("link")
  link.rel = "modulepreload"
  link.href = href
  document.head.appendChild(link)
}

export function loadPdfjs(): Promise<PdfJsModule> {
  if (!pdfjsPromise) {
    const workerImport = import("pdfjs-dist/legacy/build/pdf.worker.min.mjs?url").then((worker) => {
      prefetchWorkerScript(worker.default)
      return worker
    })
    pdfjsPromise = Promise.all([import("pdfjs-dist/legacy/build/pdf.mjs"), workerImport])
      .then(([pdfjs, worker]) => {
        pdfjs.GlobalWorkerOptions.workerSrc = worker.default
        return pdfjs
      })
      .catch((err) => {
        pdfjsPromise = null
        throw err
      })
  }
  return pdfjsPromise
}

export function preloadPdfjs(): void {
  void loadPdfjs().catch(() => undefined)
}
