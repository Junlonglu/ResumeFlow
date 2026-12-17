/**
 * 为简历预览 iframe 注入移动端防 Font Boosting / 自动折行保护样式与 viewport meta。
 *
 * 移动端浏览器（如夸克/UC U4 内核、部分 Android WebView）遇到无 viewport meta 的宽 iframe 时，
 * 会启用桌面网页文本自适应折行，导致正文在 A4 页面约 50% 宽度处提前换行。
 * 统一由本函数在 @media screen 下注入，避免编辑器预览与公开分享页各自维护一份副本。
 */
const MOBILE_PREVIEW_VIEWPORT_META = '<meta name="viewport" content="width=device-width, initial-scale=1">'

const MOBILE_PREVIEW_ANTI_BOOST_CSS = `
  html, body {
    -webkit-text-size-adjust: none !important;
    text-size-adjust: none !important;
  }
  .resume-page,
  .resume-page p,
  .resume-page li,
  .resume-page div {
    -webkit-text-size-adjust: none !important;
    text-size-adjust: none !important;
    max-height: 999999px;
  }
`

export function injectResumePreviewScreenStyle(html: string, extraScreenCss: string): string {
  const viewportMeta = /<meta\s+name=["']viewport["']/i.test(html) ? "" : MOBILE_PREVIEW_VIEWPORT_META
  const headPatch = `
    ${viewportMeta}
    <style>
      @media screen {
        ${MOBILE_PREVIEW_ANTI_BOOST_CSS}
        ${extraScreenCss}
      }
    </style>
  `
  return html.includes("</head>") ? html.replace("</head>", `${headPatch}</head>`) : `${headPatch}${html}`
}
