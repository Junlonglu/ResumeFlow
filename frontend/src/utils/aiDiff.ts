export type DiffKind = "added" | "modified" | "removed"

export interface DiffItem {
  id: string
  kind: DiffKind
  sectionKey: string
  entryKey: string
  title: string
  before?: string
  after?: string
}

export interface SectionDiff {
  key: string
  title: string
  changes: DiffItem[]
}

interface ComparableEntry {
  key: string
  title: string
  text: string
  compareText: string
}

/**
 * 简历数据是动态 JSON：整份数据、自定义模块条目、对象型 section 都是「字符串键 → 未知值」。
 * 这些 helper 把 unknown 收窄成可安全访问的结构，替代原来的裸 any——字段是否存在、
 * 是什么类型，由运行时判断，编译器不再假定「什么都有」。
 */
type DataRecord = Record<string, unknown>

function asRecord(value: unknown): DataRecord | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? (value as DataRecord) : null
}

function asArray(value: unknown): unknown[] | null {
  return Array.isArray(value) ? value : null
}

function layoutOf(data: unknown): DataRecord | null {
  return asRecord(asRecord(data)?.layout)
}

function sectionTitlesOf(data: unknown): DataRecord | null {
  return asRecord(layoutOf(data)?.section_titles)
}

function sectionOrderOf(data: unknown): string[] {
  const order = asArray(layoutOf(data)?.section_order) || []
  return order.filter((item): item is string => typeof item === "string" && Boolean(item))
}

function customSectionsOf(data: unknown): unknown[] {
  return asArray(asRecord(data)?.custom_sections) || []
}

function customSectionIdsOf(data: unknown): string[] {
  return customSectionsOf(data)
    .map((item) => asRecord(item)?.id)
    .filter((id): id is string => typeof id === "string" && Boolean(id))
}

const builtInTitles: Record<string, string> = {
  basics: "基本信息",
  summary: "个人简介",
  education: "教育经历",
  skills: "专业技能",
  work: "实习/工作经历",
  projects: "项目经历",
  awards: "荣誉奖项",
}

const ignoredKeys = new Set(["id", "avatar", "field_config", "layout", "custom_fields", "preset_type"])
const fieldOrder = [
  "name",
  "title",
  "phone",
  "email",
  "status",
  "location",
  "highest_degree",
  "website",
  "github",
  "expected_salary",
  "school",
  "major",
  "degree",
  "company",
  "organization",
  "institution",
  "issuer",
  "publisher",
  "platform",
  "position",
  "role",
  "level",
  "score",
  "award",
  "start_date",
  "end_date",
  "date",
  "credential_id",
  "url",
  "tech_stack",
  "research_area",
  "keywords",
  "description",
  "content",
  "highlights",
]
const fieldOrderMap = new Map(fieldOrder.map((key, index) => [key, index]))
const fieldLabels: Record<string, string> = {
  basics: "基本信息",
  summary: "个人简介",
  education: "教育经历",
  skills: "专业技能",
  work: "实习/工作经历",
  projects: "项目经历",
  awards: "荣誉奖项",
  section_type: "模块类型",
  section_title: "模块标题",
  section_content: "模块内容",
  name: "名称",
  title: "标题",
  phone: "电话",
  email: "邮箱",
  status: "当前状态",
  location: "所在城市",
  highest_degree: "最高学历",
  website: "个人网站",
  github: "代码仓库",
  expected_salary: "期望薪资",
  custom_sections: "自定义模块",
  company: "公司",
  organization: "组织",
  institution: "机构",
  issuer: "颁发机构",
  publisher: "期刊/专利号/会议",
  platform: "平台",
  position: "职位",
  role: "角色",
  level: "水平",
  score: "成绩",
  award: "奖项",
  school: "学校",
  major: "专业",
  degree: "学历",
  credential_id: "证书编号",
  url: "链接",
  start_date: "开始时间",
  end_date: "结束时间",
  date: "时间",
  description: "说明",
  content: "内容",
  keywords: "关键词",
  highlights: "亮点",
  tech_stack: "技术栈",
  research_area: "研究领域",
}

function compact(value: unknown): string {
  const text = String(value ?? "")
  if (!/<[a-z][\s\S]*>/i.test(text)) return text.trim()
  const doc = new DOMParser().parseFromString(text, "text/html")
  doc.body.querySelectorAll("br").forEach((node) => node.replaceWith("\n"))
  doc.body.querySelectorAll("p,div,li,blockquote,h1,h2,h3,h4").forEach((node) => node.append("\n"))
  return (doc.body.textContent || "").replace(/\n{3,}/g, "\n\n").trim()
}

function splitTagText(value: unknown) {
  if (Array.isArray(value)) return value.map((item) => compact(item)).filter(Boolean)
  return String(value ?? "")
    .split(/[,，、;；\n\r]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function formatFieldValue(key: string, value: unknown) {
  if (key === "keywords" || key === "tech_stack") return splitTagText(value).join(", ")
  return plain(value)
}

function orderedEntries(value: Record<string, unknown>) {
  return Object.entries(value)
    .filter(([key, item]) => !ignoredKeys.has(key) && formatFieldValue(key, item))
    .sort(([left], [right]) => {
      const leftRank = fieldOrderMap.get(left) ?? 999
      const rightRank = fieldOrderMap.get(right) ?? 999
      if (leftRank !== rightRank) return leftRank - rightRank
      return left.localeCompare(right)
    })
}

function plain(value: unknown): string {
  if (value === undefined || value === null) return ""
  if (typeof value === "string" || typeof value === "number") return compact(value)
  if (Array.isArray(value)) return value.map(plain).filter(Boolean).join("\n")
  if (typeof value === "object") {
    return orderedEntries(value as Record<string, unknown>)
      .map(([key, item]) => {
        const text = formatFieldValue(key, item)
        return text ? `${label(key)}：${text}` : ""
      })
      .filter(Boolean)
      .join("\n")
  }
  return compact(value)
}

function label(key: string) {
  return fieldLabels[key] || key
}

/** 审阅端「微调」表单要用的字段标签与排序，与 diff 展示共用一份来源。 */
export function fieldLabelOf(key: string) {
  return label(key)
}

export function fieldRankOf(key: string) {
  return fieldOrderMap.get(key) ?? 999
}

export function isIgnoredField(key: string) {
  return ignoredKeys.has(key)
}

/** 把任意结构化值摊平成与 diff 一致的纯文本（HTML → 文本、数组换行、字段加标签）。 */
export function plainTextOf(value: unknown) {
  return plain(value)
}

/** 文本里是否带富文本标记：带标记的字段在微调框里只展示摊平文本，写入时才落纯文本。 */
export function containsMarkup(value: unknown) {
  return typeof value === "string" && /<[a-z][\s\S]*>/i.test(value)
}

export function localizeFieldText(value: string) {
  let result = value
  Object.entries(fieldLabels)
    .sort((a, b) => b[0].length - a[0].length)
    .forEach(([key, fieldLabel]) => {
      result = result.replace(new RegExp(`(?<![A-Za-z0-9_])${key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![A-Za-z0-9_])`, "g"), fieldLabel)
    })
  return result
}

function adviceText(value: unknown): string {
  if (value === undefined || value === null) return ""
  if (Array.isArray(value)) return value.map(adviceText).filter(Boolean).join("；")
  if (typeof value === "object") {
    const item = value as Record<string, unknown>
    const candidate = item.content || item.description || item.text || item.message || item.suggestion
    return candidate === undefined ? "" : adviceText(candidate)
  }
  return compact(value)
}

function stripAdvicePrefix(value: string) {
  return value.replace(/^\s*[-*•]?\s*\d+\s*[.、)]\s*/, "").trim()
}

function isInternalAdvice(value: string) {
  const text = value.toLowerCase()
  return [
    /\b(json|schema|pydantic|resume_data|optimized_resume_data|section_content|section_type|section_title|keywords|tech_stack)\b/i,
    /(字段|属性|key|键名).*(格式|类型|统一|规范|兼容|数组|字符串|对象|结构)/,
    /(数组|字符串|对象|json|结构化).*(格式|形式|字段|解析|兼容)/i,
    /(逗号分隔|分隔的字符串|数组形式|列表形式|数据结构|数据格式)/,
    /(简历解析习惯|ats解析|解析兼容|解析器|可解析)/i,
  ].some((pattern) => pattern.test(text))
}

export function normalizeAiAdviceList(items: unknown[]) {
  const advice = items
    .map((item) => stripAdvicePrefix(adviceText(item)))
    .filter(Boolean)
    .filter((item) => !isInternalAdvice(item))
    .map(localizeFieldText)
    .map(stripAdvicePrefix)
    .filter(Boolean)
  return [...new Set(advice)]
}

function normalizeForCompare(value: string) {
  return value.replace(/\s+/g, " ").replace(/[，。；;,.]/g, "").trim()
}

function compareValue(value: unknown): string {
  if (value === undefined || value === null) return ""
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return normalizeForCompare(String(value))
  if (Array.isArray(value)) {
    const items = value.map(compareValue).filter(Boolean)
    const primitiveLike = value.every((item) => item === undefined || item === null || typeof item !== "object")
    return (primitiveLike ? items.sort() : items).join("|")
  }
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .filter(([key]) => !ignoredKeys.has(key))
      .map(([key, item]) => [key, compareFieldValue(key, item)] as const)
      .filter(([, item]) => item)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => `${key}:${item}`)
      .join("|")
  }
  return normalizeForCompare(String(value))
}

function compareFieldValue(key: string, value: unknown) {
  if (key === "keywords" || key === "tech_stack") {
    return splitTagText(value).map(normalizeForCompare).filter(Boolean).sort().join("|")
  }
  return compareValue(value)
}

/** 条目标识：按字段优先级取第一个非空值，保持原来的 `a || b || …` 语义。 */
function itemIdentity(item: unknown): string {
  const record = asRecord(item)
  if (!record) return ""
  return compact(
    record.name || record.company || record.organization || record.school || record.title ||
      record.position || record.role || record.publisher || record.platform,
  )
}

function itemTitle(item: unknown, index: number, fallback: string) {
  return itemIdentity(item) || `${fallback} ${index + 1}`
}

function itemKey(item: unknown, index: number) {
  return itemIdentity(item) || `item_${index}`
}

/**
 * 同名条目按出现次序加后缀：同一所学校读两个学位、两段同名实习都会撞 `itemKey`，
 * 不加后缀 diff 会把两条互相错配（结果是「本科那条被硕士那条覆盖」）。
 */
function keyedEntries(list: unknown[]) {
  const seen = new Map<string, number>()
  return list.map((item, index) => {
    const base = itemKey(item, index)
    const count = (seen.get(base) || 0) + 1
    seen.set(base, count)
    return { item, key: count === 1 ? base : `${base}#${count}` }
  })
}

/** 同一套后缀规则作用到已算好的条目上（toEntries 已经按顺序映射）。 */
function uniqueEntryKeys(entries: ComparableEntry[]) {
  const seen = new Map<string, number>()
  return entries.map((entry) => {
    const count = (seen.get(entry.key) || 0) + 1
    seen.set(entry.key, count)
    return count === 1 ? entry : { ...entry, key: `${entry.key}#${count}` }
  })
}

function sectionTitle(data: unknown, key: string) {
  const title = sectionTitlesOf(data)?.[key]
  const custom = customSectionsOf(data).find((item) => asRecord(item)?.id === key)
  return (
    (typeof title === "string" && title) ||
    builtInTitles[key] ||
    (asRecord(custom)?.title as string) ||
    "自定义模块"
  )
}

export interface ResumeCurrentMeta {
  title?: string
  language?: string
  template_id?: string
  template_config?: Record<string, unknown>
}

export const RESUME_META_KEY = "_meta"
export const RESUME_SETTINGS_SECTION_KEY = "__resume_settings__"
export const SECTION_ORDER_ENTRY_KEY = "__section_order__"
export const HIDDEN_SECTIONS_ENTRY_KEY = "__hidden_sections__"
export const FIELD_LABELS_ENTRY_KEY = "__field_labels__"
export const SKILLS_OPTIONS_ENTRY_KEY = "__skills_options__"
export const ITEM_ORDER_ENTRY_KEY = "__item_order__"
export const BASICS_FIELD_ORDER_ENTRY_KEY = "__basics_field_config__"
export const BASICS_CUSTOM_FIELDS_ENTRY_KEY = "__basics_custom_fields__"
export const META_TITLE_ENTRY_KEY = "__meta_title__"
export const META_LANGUAGE_ENTRY_KEY = "__meta_language__"
export const META_TEMPLATE_ENTRY_KEY = "__meta_template__"
export const META_STYLE_ENTRY_KEY = "__meta_style__"

const TEMPLATE_LABELS: Record<string, string> = {
  classic: "经典单栏",
  tech: "技术岗位",
  modern: "现代双栏",
  blue_timeline: "蓝色时间轴",
  minimal_light: "极简明亮",
  minimal_mono: "极简单色",
  modern_clean: "现代清新",
  elegant_line: "优雅线型",
  editorial_serif: "编辑部衬线",
  executive_panel: "商务简报",
  portfolio_cards: "作品集卡片",
  compact_matrix: "紧凑矩阵",
}

const FONT_LABELS: Record<string, string> = {
  "vf-sans": "简洁黑体",
  "vf-serif": "正式宋体",
  "vf-rounded": "温和圆体",
  "vf-kai": "文雅楷体",
}

const AVATAR_POS_LABELS: Record<string, string> = {
  left: "靠左",
  center: "居中",
  right: "靠右",
}

const STYLE_LABELS: Record<string, string> = {
  theme_color: "主题色",
  bg_color: "背景色",
  font_family: "字体",
  name_font_size: "姓名字号",
  name_font_color: "姓名颜色",
  title_font_size: "标题字号",
  title_font_color: "标题颜色",
  body_font_size: "正文字号",
  body_font_color: "正文颜色",
  icon_color: "图标颜色",
  header_icon_color: "页眉图标颜色",
  line_height: "正文行高",
  page_margin_top: "首页上边距",
  page_margin_right: "右边距",
  page_margin_bottom: "首页下边距",
  page_margin_left: "左边距",
  next_page_margin_top: "续页上边距",
  next_page_margin_bottom: "续页下边距",
  section_margin_top: "模块上间距",
  section_margin_bottom: "模块下间距",
  section_title_margin_bottom: "模块标题间距",
  show_avatar: "显示头像",
  avatar_position: "头像位置",
}

const BASIC_LAYOUT_FIELD_LABELS: Record<string, string> = {
  phone: "电话",
  email: "邮箱",
  status: "当前状态",
  location: "所在城市",
  highest_degree: "最高学历",
  website: "个人网站",
  github: "代码仓库",
  expected_salary: "期望薪资",
}

const BASIC_DEFAULT_POS: Record<string, { row: number; order: number }> = {
  phone: { row: 1, order: 1 },
  email: { row: 1, order: 2 },
  status: { row: 1, order: 3 },
  location: { row: 1, order: 4 },
  highest_degree: { row: 2, order: 1 },
  website: { row: 2, order: 2 },
  github: { row: 2, order: 3 },
  expected_salary: { row: 2, order: 4 },
}

const READONLY_SPECIAL_ENTRY_KEYS = new Set([
  SECTION_ORDER_ENTRY_KEY,
  HIDDEN_SECTIONS_ENTRY_KEY,
  FIELD_LABELS_ENTRY_KEY,
  SKILLS_OPTIONS_ENTRY_KEY,
  ITEM_ORDER_ENTRY_KEY,
  BASICS_FIELD_ORDER_ENTRY_KEY,
  BASICS_CUSTOM_FIELDS_ENTRY_KEY,
  META_LANGUAGE_ENTRY_KEY,
  META_TEMPLATE_ENTRY_KEY,
  META_STYLE_ENTRY_KEY,
])

function metaOf(data: unknown): DataRecord | null {
  return asRecord(asRecord(data)?.[RESUME_META_KEY])
}

function hiddenSectionsOf(data: unknown): string[] {
  const hidden = asArray(layoutOf(data)?.hidden_sections) || []
  return hidden.filter((item): item is string => typeof item === "string" && Boolean(item) && item !== "basics")
}

function formatBasicsFieldOrder(basics: DataRecord | null): string {
  const cfg = asRecord(basics?.field_config) || {}
  const rows = new Map<number, Array<{ label: string; order: number }>>()
  for (const key of Object.keys(BASIC_DEFAULT_POS)) {
    const item = asRecord(cfg[key])
    if (item && item.visible === false) continue
    const fallback = BASIC_DEFAULT_POS[key]
    const row = typeof item?.row === "number" ? item.row : fallback.row
    const order = typeof item?.order === "number" ? item.order : fallback.order
    const text = (typeof item?.label === "string" && item.label.trim()) || BASIC_LAYOUT_FIELD_LABELS[key] || key
    const list = rows.get(row) || []
    list.push({ label: text, order })
    rows.set(row, list)
  }
  const customFields = asArray(basics?.custom_fields) || []
  customFields.forEach((raw, idx) => {
    const item = asRecord(raw)
    if (!item) return
    const text = compact(item.label || item.value)
    if (!text) return
    const row = typeof item.row === "number" ? item.row : 1
    const order = typeof item.order === "number" ? item.order : 1000 + idx
    const list = rows.get(row) || []
    list.push({ label: text, order })
    rows.set(row, list)
  })
  return [...rows.entries()]
    .sort(([a], [b]) => a - b)
    .map(([row, list]) => {
      const names = list
        .sort((a, b) => a.order - b.order)
        .map((entry) => entry.label)
        .join(" · ")
      return `第 ${row} 行：${names}`
    })
    .join("\n")
}

function formatCustomFields(basics: DataRecord | null): string {
  const list = asArray(basics?.custom_fields) || []
  return list
    .map((raw) => {
      const item = asRecord(raw)
      if (!item) return ""
      const k = compact(item.label)
      const v = compact(item.value)
      if (!k && !v) return ""
      return k && v ? `${k}：${v}` : k || v
    })
    .filter(Boolean)
    .join("\n")
}

function formatSectionOrderList(order: string[], data: unknown): string {
  return order.map((key, idx) => `${idx + 1}. ${sectionTitle(data, key)}`).join("\n")
}

function formatHiddenSections(hidden: string[], data: unknown): string {
  if (!hidden.length) return "全部模块显示"
  return `隐藏模块：${hidden.map((key) => sectionTitle(data, key)).join("、")}`
}

function formatFieldLabelsMap(labels: DataRecord | null, data: unknown): string {
  if (!labels) return ""
  return Object.entries(labels)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([secKey, rawMap]) => {
      const map = asRecord(rawMap)
      if (!map) return ""
      const pairs = Object.entries(map)
        .filter(([, v]) => typeof v === "string" && v.trim())
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, v]) => `${label(k)}→${String(v).trim()}`)
      return pairs.length ? `${sectionTitle(data, secKey)}：${pairs.join("、")}` : ""
    })
    .filter(Boolean)
    .join("\n")
}

function formatSkillsOptions(opts: DataRecord | null): string {
  const showKeywords = opts?.show_keywords !== false
  const descInline = opts?.description_inline === true
  return `显示关键词标签：${showKeywords ? "是" : "否"}\n说明与分类同行：${descInline ? "是" : "否"}`
}

function formatLanguageLabel(lang: unknown): string {
  return String(lang || "zh-CN").toLowerCase().startsWith("en") ? "英文（en）" : "中文（zh-CN）"
}

function formatStyleValue(key: string, val: unknown): string {
  if (val === undefined || val === null) return "默认"
  if (key === "font_family") return FONT_LABELS[String(val)] || String(val)
  if (key === "avatar_position") return AVATAR_POS_LABELS[String(val)] || String(val)
  if (key === "show_avatar") return val ? "显示" : "隐藏"
  if (key.includes("font_size") || key.includes("section_")) return `${val}px`
  if (key.includes("page_margin")) return `${val}mm`
  if (key === "line_height") return `${val} 倍`
  return String(val)
}

function basicsExtraDiffItems(currentData: unknown, nextData: unknown): DiffItem[] {
  const beforeBasics = asRecord(sectionValue(currentData, "basics"))
  const afterBasics = asRecord(sectionValue(nextData, "basics"))
  if (!beforeBasics && !afterBasics) return []
  const items: DiffItem[] = []

  const beforeOrderText = formatBasicsFieldOrder(beforeBasics)
  const afterOrderText = formatBasicsFieldOrder(afterBasics)
  if (beforeOrderText !== afterOrderText) {
    items.push({
      id: `basics:${BASICS_FIELD_ORDER_ENTRY_KEY}:modified`,
      kind: "modified",
      sectionKey: "basics",
      entryKey: BASICS_FIELD_ORDER_ENTRY_KEY,
      title: "基本信息字段顺序",
      before: beforeOrderText,
      after: afterOrderText,
    })
  }

  const beforeCustom = formatCustomFields(beforeBasics)
  const afterCustom = formatCustomFields(afterBasics)
  if (beforeCustom !== afterCustom) {
    const kind: DiffKind = !beforeCustom ? "added" : !afterCustom ? "removed" : "modified"
    items.push({
      id: `basics:${BASICS_CUSTOM_FIELDS_ENTRY_KEY}:${kind}`,
      kind,
      sectionKey: "basics",
      entryKey: BASICS_CUSTOM_FIELDS_ENTRY_KEY,
      title: "自定义信息字段",
      ...(beforeCustom ? { before: beforeCustom } : {}),
      ...(afterCustom ? { after: afterCustom } : {}),
    })
  }
  return items
}

function listOrderDiffItem(
  sectionKey: string,
  currentValue: unknown,
  nextValue: unknown,
  fallbackTitle: string,
): DiffItem | null {
  const curRecord = asRecord(currentValue)
  const nextRecord = asRecord(nextValue)
  const curList = curRecord && Array.isArray(curRecord.items) ? curRecord.items : asArray(currentValue)
  const nextList = nextRecord && Array.isArray(nextRecord.items) ? nextRecord.items : asArray(nextValue)
  if (!curList || !nextList || curList.length < 2 || nextList.length < 2) return null

  const curEntries = keyedEntries(curList)
  const nextEntries = keyedEntries(nextList)
  const sharedKeys = new Set(curEntries.map((e) => e.key).filter((k) => nextEntries.some((n) => n.key === k)))
  if (sharedKeys.size < 2) return null

  const curRel = curEntries.filter((e) => sharedKeys.has(e.key))
  const nextRel = nextEntries.filter((e) => sharedKeys.has(e.key))
  const sameOrder = curRel.every((entry, idx) => entry.key === nextRel[idx]?.key)
  if (sameOrder) return null

  return {
    id: `${sectionKey}:${ITEM_ORDER_ENTRY_KEY}:modified`,
    kind: "modified",
    sectionKey,
    entryKey: ITEM_ORDER_ENTRY_KEY,
    title: "条目展示顺序",
    before: curEntries.map((e, i) => `${i + 1}. ${itemTitle(e.item, i, fallbackTitle)}`).join("\n"),
    after: nextEntries.map((e, i) => `${i + 1}. ${itemTitle(e.item, i, fallbackTitle)}`).join("\n"),
  }
}

function settingsAndLayoutSectionDiff(
  currentData: unknown,
  optimizedData: unknown,
  currentMeta?: ResumeCurrentMeta,
): SectionDiff | null {
  const changes: DiffItem[] = []
  const nextMeta = metaOf(optimizedData)

  if (typeof nextMeta?.title === "string" && nextMeta.title.trim()) {
    const beforeTitle = (currentMeta?.title || "").trim()
    const afterTitle = nextMeta.title.trim()
    if (beforeTitle !== afterTitle) {
      changes.push({
        id: `${RESUME_SETTINGS_SECTION_KEY}:${META_TITLE_ENTRY_KEY}:modified`,
        kind: "modified",
        sectionKey: RESUME_SETTINGS_SECTION_KEY,
        entryKey: META_TITLE_ENTRY_KEY,
        title: "简历标题",
        before: beforeTitle || "（未命名简历）",
        after: afterTitle,
      })
    }
  }

  if (typeof nextMeta?.language === "string" && nextMeta.language.trim()) {
    const beforeLang = formatLanguageLabel(currentMeta?.language || "zh-CN")
    const afterLang = formatLanguageLabel(nextMeta.language)
    if (beforeLang !== afterLang) {
      changes.push({
        id: `${RESUME_SETTINGS_SECTION_KEY}:${META_LANGUAGE_ENTRY_KEY}:modified`,
        kind: "modified",
        sectionKey: RESUME_SETTINGS_SECTION_KEY,
        entryKey: META_LANGUAGE_ENTRY_KEY,
        title: "简历语言",
        before: beforeLang,
        after: afterLang,
      })
    }
  }

  if (typeof nextMeta?.template_id === "string" && nextMeta.template_id.trim()) {
    const beforeTpl = (currentMeta?.template_id || "classic").trim()
    const afterTpl = nextMeta.template_id.trim()
    if (beforeTpl !== afterTpl) {
      changes.push({
        id: `${RESUME_SETTINGS_SECTION_KEY}:${META_TEMPLATE_ENTRY_KEY}:modified`,
        kind: "modified",
        sectionKey: RESUME_SETTINGS_SECTION_KEY,
        entryKey: META_TEMPLATE_ENTRY_KEY,
        title: "简历模板",
        before: TEMPLATE_LABELS[beforeTpl] || beforeTpl,
        after: TEMPLATE_LABELS[afterTpl] || afterTpl,
      })
    }
  }

  const nextStyleCfg = asRecord(nextMeta?.template_config)
  if (nextStyleCfg && Object.keys(nextStyleCfg).length) {
    const beforeCfg = currentMeta?.template_config || {}
    const beforeLines: string[] = []
    const afterLines: string[] = []
    for (const [key, afterVal] of Object.entries(nextStyleCfg)) {
      if (key === "template_id") continue
      const beforeVal = beforeCfg[key]
      if (beforeVal === afterVal) continue
      const fieldName = STYLE_LABELS[key] || key
      beforeLines.push(`${fieldName}：${formatStyleValue(key, beforeVal)}`)
      afterLines.push(`${fieldName}：${formatStyleValue(key, afterVal)}`)
    }
    if (afterLines.length) {
      changes.push({
        id: `${RESUME_SETTINGS_SECTION_KEY}:${META_STYLE_ENTRY_KEY}:modified`,
        kind: "modified",
        sectionKey: RESUME_SETTINGS_SECTION_KEY,
        entryKey: META_STYLE_ENTRY_KEY,
        title: "排版样式",
        before: beforeLines.join("\n"),
        after: afterLines.join("\n"),
      })
    }
  }

  const curOrder = sectionOrderOf(currentData)
  const nextOrder = sectionOrderOf(optimizedData)
  if (curOrder.length && nextOrder.length) {
    const shared = new Set(curOrder.filter((k) => nextOrder.includes(k)))
    const curRel = curOrder.filter((k) => shared.has(k))
    const nextRel = nextOrder.filter((k) => shared.has(k))
    if (curRel.length >= 2 && curRel.some((k, idx) => k !== nextRel[idx])) {
      changes.push({
        id: `${RESUME_SETTINGS_SECTION_KEY}:${SECTION_ORDER_ENTRY_KEY}:modified`,
        kind: "modified",
        sectionKey: RESUME_SETTINGS_SECTION_KEY,
        entryKey: SECTION_ORDER_ENTRY_KEY,
        title: "模块展示顺序",
        before: formatSectionOrderList(curOrder, currentData),
        after: formatSectionOrderList(nextOrder, optimizedData),
      })
    }
  }

  const curHidden = hiddenSectionsOf(currentData)
  const nextHidden = hiddenSectionsOf(optimizedData)
  if (JSON.stringify([...curHidden].sort()) !== JSON.stringify([...nextHidden].sort())) {
    changes.push({
      id: `${RESUME_SETTINGS_SECTION_KEY}:${HIDDEN_SECTIONS_ENTRY_KEY}:modified`,
      kind: "modified",
      sectionKey: RESUME_SETTINGS_SECTION_KEY,
      entryKey: HIDDEN_SECTIONS_ENTRY_KEY,
      title: "模块显示状态",
      before: formatHiddenSections(curHidden, currentData),
      after: formatHiddenSections(nextHidden, optimizedData),
    })
  }

  const curFieldLabels = asRecord(layoutOf(currentData)?.field_labels)
  const nextFieldLabels = asRecord(layoutOf(optimizedData)?.field_labels)
  const beforeLabelsText = formatFieldLabelsMap(curFieldLabels, currentData)
  const afterLabelsText = formatFieldLabelsMap(nextFieldLabels, optimizedData)
  if (beforeLabelsText !== afterLabelsText) {
    changes.push({
      id: `${RESUME_SETTINGS_SECTION_KEY}:${FIELD_LABELS_ENTRY_KEY}:modified`,
      kind: "modified",
      sectionKey: RESUME_SETTINGS_SECTION_KEY,
      entryKey: FIELD_LABELS_ENTRY_KEY,
      title: "字段显示名称",
      before: beforeLabelsText || "默认字段名",
      after: afterLabelsText || "默认字段名",
    })
  }

  const curSkillsOpts = asRecord(layoutOf(currentData)?.skills_options)
  const nextSkillsOpts = asRecord(layoutOf(optimizedData)?.skills_options)
  if (
    nextSkillsOpts &&
    (Boolean(curSkillsOpts?.show_keywords !== false) !== Boolean(nextSkillsOpts.show_keywords !== false) ||
      Boolean(curSkillsOpts?.description_inline === true) !== Boolean(nextSkillsOpts.description_inline === true))
  ) {
    changes.push({
      id: `${RESUME_SETTINGS_SECTION_KEY}:${SKILLS_OPTIONS_ENTRY_KEY}:modified`,
      kind: "modified",
      sectionKey: RESUME_SETTINGS_SECTION_KEY,
      entryKey: SKILLS_OPTIONS_ENTRY_KEY,
      title: "技能展示方式",
      before: formatSkillsOptions(curSkillsOpts),
      after: formatSkillsOptions(nextSkillsOpts),
    })
  }

  if (!changes.length) return null
  return { key: RESUME_SETTINGS_SECTION_KEY, title: "简历设置与排版", changes }
}

export const SECTION_TITLE_ENTRY_KEY = "__title__"

function titleDiffItem(sectionKey: string, currentData: unknown, nextData: unknown): DiffItem | null {
  const before = sectionTitlesOf(currentData)?.[sectionKey]
  const after = sectionTitlesOf(nextData)?.[sectionKey]
  const beforeText = typeof before === "string" ? before.trim() : ""
  const afterText = typeof after === "string" ? after.trim() : ""
  if (!afterText || beforeText === afterText) return null
  if (!beforeText) {
    return { id: `${sectionKey}:${SECTION_TITLE_ENTRY_KEY}:added`, kind: "added", sectionKey, entryKey: SECTION_TITLE_ENTRY_KEY, title: "模块标题", after: afterText }
  }
  return { id: `${sectionKey}:${SECTION_TITLE_ENTRY_KEY}:modified`, kind: "modified", sectionKey, entryKey: SECTION_TITLE_ENTRY_KEY, title: "模块标题", before: beforeText, after: afterText }
}

export function sectionValue(data: unknown, key: string): unknown {
  const record = asRecord(data)
  if (!record) return undefined
  if (record[key] !== undefined) return record[key]
  return customSectionsOf(data).find((item) => asRecord(item)?.id === key)
}

/**
 * 审阅「微调」的起点：从提案里取出这一条的结构化原值。
 * 标题项返回标题字符串；列表里找不到就退回整段值，避免微调框空白。
 */
export function entryPayloadOf(data: unknown, sectionKey: string, entryKey: string): unknown {
  if (READONLY_SPECIAL_ENTRY_KEYS.has(entryKey)) return undefined
  if (entryKey === META_TITLE_ENTRY_KEY) {
    const title = metaOf(data)?.title
    return typeof title === "string" ? title : ""
  }
  if (entryKey === SECTION_TITLE_ENTRY_KEY) {
    const title = sectionTitlesOf(data)?.[sectionKey]
    return typeof title === "string" ? title : ""
  }
  const value = sectionValue(data, sectionKey)
  if (sectionKey === "summary") {
    const record = asRecord(value)
    return record && "content" in record ? record.content : value
  }
  const record = asRecord(value)
  const list = record && Array.isArray(record.items) ? record.items : asArray(value)
  if (!list) return value
  const matched = keyedEntries(list).find((entry) => entry.key === entryKey)
  return matched ? matched.item : value
}

function hasSection(data: unknown, key: string) {
  const record = asRecord(data)
  if (!record) return false
  if (Object.prototype.hasOwnProperty.call(record, key)) return true
  return customSectionsOf(data).some((item) => asRecord(item)?.id === key)
}

function toEntries(sectionKey: string, value: unknown, fallbackTitle: string): ComparableEntry[] {
  if (sectionKey === "summary") {
    const content = asRecord(value)?.content ?? value
    const text = plain(content)
    return text ? [{ key: "summary", title: fallbackTitle, text, compareText: compareValue(content) }] : []
  }
  const record = asRecord(value)
  if (record && Array.isArray(record.items)) {
    return uniqueEntryKeys(
      record.items.map((item, index) => ({
        key: itemKey(item, index),
        title: itemTitle(item, index, "条目"),
        text: plain(item),
        compareText: compareValue(item),
      })),
    )
  }
  if (Array.isArray(value)) {
    return uniqueEntryKeys(
      value.map((item, index) => ({
        key: itemKey(item, index),
        title: itemTitle(item, index, fallbackTitle),
        text: plain(item),
        compareText: compareValue(item),
      })),
    )
  }
  const text = plain(value)
  return text ? [{ key: sectionKey, title: fallbackTitle, text, compareText: compareValue(value) }] : []
}

function cloneData<T>(value: T): T {
  return JSON.parse(JSON.stringify(value ?? null))
}

function replaceListEntry(current: unknown[], next: unknown[], override: unknown, entryKey: string, kind: DiffKind) {
  const currentIndex = keyedEntries(current).findIndex((entry) => entry.key === entryKey)
  if (kind === "removed" && override === undefined) {
    return currentIndex === -1 ? current : current.filter((_, index) => index !== currentIndex)
  }
  // 人工微调过的那条直接作为载荷，不再从提案里按 key 找——用户可能把标识字段一起改了。
  const payload = override !== undefined ? override : keyedEntries(next).find((entry) => entry.key === entryKey)?.item
  if (payload === undefined) return current
  if (currentIndex === -1) return [...current, cloneData(payload)]
  const result = [...current]
  result[currentIndex] = cloneData(payload)
  return result
}

function setSectionValue(data: DataRecord, sectionKey: string, value: unknown) {
  if (Object.prototype.hasOwnProperty.call(data, sectionKey) || builtInTitles[sectionKey]) {
    data[sectionKey] = value
    return
  }
  const customs = asArray(data.custom_sections) || []
  const index = customs.findIndex((item) => asRecord(item)?.id === sectionKey)
  if (value === undefined) {
    if (index >= 0) {
      customs.splice(index, 1)
      data.custom_sections = customs
    }
    return
  }
  if (index >= 0) {
    customs[index] = value
  } else {
    customs.push(value)
  }
  data.custom_sections = customs
}

/**
 * 勾选 + 微调的合并结果。
 *
 * `overrides` 的键是 DiffItem.id，值是审阅卡里人工改过的结构化条目（标题项是字符串）。
 * 有覆盖值时以覆盖值为准，其余沿用提案数据——这样「先改再应用」不会两套数据打架：
 * 预览、落库走的都是这一个函数。
 */
function reorderMergedList(mergedList: unknown[], nextList: unknown[]): unknown[] {
  const mergedKeyed = keyedEntries(mergedList)
  const nextKeys = keyedEntries(nextList).map((entry) => entry.key)
  const byKey = new Map(mergedKeyed.map((entry) => [entry.key, entry.item]))
  const ordered: unknown[] = []
  const placed = new Set<string>()
  for (const key of nextKeys) {
    if (placed.has(key) || !byKey.has(key)) continue
    ordered.push(byKey.get(key))
    placed.add(key)
  }
  for (const entry of mergedKeyed) {
    if (!placed.has(entry.key)) ordered.push(entry.item)
  }
  return ordered
}

export function buildSelectedResumeData<T>(
  currentData: T,
  optimizedData: unknown,
  selectedIds: string[],
  sections: SectionDiff[],
  overrides: Record<string, unknown> = {},
): T {
  const selected = new Set(selectedIds)
  const result = cloneData(currentData || {}) as DataRecord
  const next = cloneData(optimizedData || {}) as DataRecord
  const selectedSpecial = new Set<string>()
  const reorderedSections = new Set<string>()

  sections.forEach((section) => {
    if (section.key === RESUME_SETTINGS_SECTION_KEY) {
      section.changes.forEach((change) => {
        if (selected.has(change.id)) selectedSpecial.add(change.entryKey)
      })
      return
    }
    section.changes.forEach((change) => {
      if (!selected.has(change.id)) return
      if (change.entryKey === SECTION_TITLE_ENTRY_KEY) return
      if (change.entryKey === ITEM_ORDER_ENTRY_KEY) {
        reorderedSections.add(section.key)
        return
      }
      if (change.entryKey === BASICS_FIELD_ORDER_ENTRY_KEY) {
        selectedSpecial.add(BASICS_FIELD_ORDER_ENTRY_KEY)
        return
      }
      if (change.entryKey === BASICS_CUSTOM_FIELDS_ENTRY_KEY) {
        selectedSpecial.add(BASICS_CUSTOM_FIELDS_ENTRY_KEY)
        return
      }
      const override = overrides[change.id]
      const currentValue = sectionValue(result, section.key)
      const nextValue = sectionValue(next, section.key)
      const currentArray = asArray(currentValue)
      const nextArray = asArray(nextValue)
      if (currentArray || nextArray) {
        setSectionValue(result, section.key, replaceListEntry(currentArray || [], nextArray || [], override, change.entryKey, change.kind))
        return
      }
      const currentRecord = asRecord(currentValue)
      const nextRecord = asRecord(nextValue)
      if (currentRecord && nextRecord && Array.isArray(currentRecord.items) && Array.isArray(nextRecord.items)) {
        setSectionValue(result, section.key, {
          ...currentRecord,
          ...nextRecord,
          items: replaceListEntry(currentRecord.items, nextRecord.items, override, change.entryKey, change.kind),
        })
        return
      }
      if (section.key === "basics") {
        // basics 内容勾选时保留当前 field_config / custom_fields，由独立变更卡分别控制；
        // 原简历缺少对应键时显式删除，防止未勾选的新增字段泄漏进入结果。
        const nextBasics = cloneData(override !== undefined ? override : nextValue)
        if (asRecord(nextBasics)) {
          const targetBasics = nextBasics as DataRecord
          if (currentRecord && currentRecord.field_config !== undefined) {
            targetBasics.field_config = cloneData(currentRecord.field_config)
          } else {
            delete targetBasics.field_config
          }
          if (currentRecord && currentRecord.custom_fields !== undefined) {
            targetBasics.custom_fields = cloneData(currentRecord.custom_fields)
          } else {
            delete targetBasics.custom_fields
          }
        }
        setSectionValue(result, section.key, nextBasics)
        return
      }
      if (change.kind === "removed") {
        setSectionValue(result, section.key, section.key === "summary" ? { content: "" } : undefined)
      } else if (section.key === "summary" && typeof (override !== undefined ? override : nextValue) === "string") {
        setSectionValue(result, section.key, { content: String(override !== undefined ? override : nextValue) })
      } else {
        setSectionValue(result, section.key, cloneData(override !== undefined ? override : nextValue))
      }
    })
  })

  // basics 的字段顺序与自定义字段按独立变更卡合并
  const nextBasics = asRecord(next.basics)
  if (nextBasics && (selectedSpecial.has(BASICS_FIELD_ORDER_ENTRY_KEY) || selectedSpecial.has(BASICS_CUSTOM_FIELDS_ENTRY_KEY))) {
    const resultBasics = asRecord(result.basics) || {}
    if (selectedSpecial.has(BASICS_FIELD_ORDER_ENTRY_KEY)) {
      if (nextBasics.field_config !== undefined) {
        resultBasics.field_config = cloneData(nextBasics.field_config)
      }
      // 仅勾选字段顺序而未勾选自定义字段内容时，同步已有自定义字段的 row/order 排版变更。
      if (!selectedSpecial.has(BASICS_CUSTOM_FIELDS_ENTRY_KEY) && Array.isArray(resultBasics.custom_fields) && Array.isArray(nextBasics.custom_fields)) {
        const nextById = new Map<string, DataRecord>()
        const nextByLabel = new Map<string, DataRecord>()
        for (const raw of nextBasics.custom_fields) {
          const item = asRecord(raw)
          if (!item) continue
          const id = compact(item.id)
          const lbl = compact(item.label)
          if (id) nextById.set(id, item)
          if (lbl && !nextByLabel.has(lbl)) nextByLabel.set(lbl, item)
        }
        resultBasics.custom_fields = resultBasics.custom_fields.map((raw) => {
          const item = asRecord(raw)
          if (!item) return raw
          const matched = nextById.get(compact(item.id)) || nextByLabel.get(compact(item.label))
          if (!matched) return item
          return {
            ...item,
            ...(typeof matched.row === "number" ? { row: matched.row } : {}),
            ...(typeof matched.order === "number" ? { order: matched.order } : {}),
          }
        })
      }
    }
    if (selectedSpecial.has(BASICS_CUSTOM_FIELDS_ENTRY_KEY) && nextBasics.custom_fields !== undefined) {
      resultBasics.custom_fields = cloneData(nextBasics.custom_fields)
    }
    result.basics = resultBasics
  }

  // 勾选「条目展示顺序」的列表模块按提案顺序重排
  reorderedSections.forEach((sectionKey) => {
    const curVal = sectionValue(result, sectionKey)
    const nextVal = sectionValue(next, sectionKey)
    const curRec = asRecord(curVal)
    const nextRec = asRecord(nextVal)
    if (curRec && nextRec && Array.isArray(curRec.items) && Array.isArray(nextRec.items)) {
      setSectionValue(result, sectionKey, { ...curRec, items: reorderMergedList(curRec.items, nextRec.items) })
    } else if (Array.isArray(curVal) && Array.isArray(nextVal)) {
      setSectionValue(result, sectionKey, reorderMergedList(curVal, nextVal))
    }
  })

  const nextLayout = layoutOf(next)
  if (nextLayout && selected.size > 0) {
    const currentLayout = layoutOf(result) || {}
    // 模块标题按勾选逐项合并（翻译/重命名标题可单独取消）
    const titleChanges = sections
      .flatMap((section) => section.changes)
      .filter((change) => change.entryKey === SECTION_TITLE_ENTRY_KEY && selected.has(change.id))
    const mergedTitles: DataRecord = { ...(asRecord(currentLayout.section_titles) || {}) }
    const nextTitles = asRecord(nextLayout.section_titles) || {}
    for (const change of titleChanges) {
      const override = overrides[change.id]
      const title = typeof override === "string" && override.trim() ? override.trim() : nextTitles[change.sectionKey]
      if (title !== undefined) mergedTitles[change.sectionKey] = title
    }

    const currentOrder = Array.isArray(currentLayout.section_order) ? [...(currentLayout.section_order as string[])] : []
    const nextOrder = Array.isArray(nextLayout.section_order) ? (nextLayout.section_order as string[]) : []
    const selectedSectionKeys = new Set(
      sections
        .filter((s) => s.key !== RESUME_SETTINGS_SECTION_KEY && s.changes.some((c) => selected.has(c.id)))
        .map((s) => s.key),
    )

    let mergedOrder: string[]
    if (selectedSpecial.has(SECTION_ORDER_ENTRY_KEY) && nextOrder.length) {
      const presentKeys = new Set([...currentOrder, ...selectedSectionKeys])
      mergedOrder = nextOrder.filter((key) => presentKeys.has(key))
      for (const key of currentOrder) {
        if (!mergedOrder.includes(key)) mergedOrder.push(key)
      }
    } else {
      mergedOrder = [...currentOrder]
      for (const key of nextOrder) {
        if (selectedSectionKeys.has(key) && !mergedOrder.includes(key)) {
          mergedOrder.push(key)
        }
      }
    }

    const nextLayoutResult: DataRecord = {
      ...currentLayout,
      ...(mergedOrder.length ? { section_order: mergedOrder } : {}),
      section_titles: mergedTitles,
    }
    if (selectedSpecial.has(HIDDEN_SECTIONS_ENTRY_KEY) && Array.isArray(nextLayout.hidden_sections)) {
      nextLayoutResult.hidden_sections = cloneData(nextLayout.hidden_sections)
    }
    if (selectedSpecial.has(FIELD_LABELS_ENTRY_KEY) && nextLayout.field_labels !== undefined) {
      nextLayoutResult.field_labels = cloneData(nextLayout.field_labels)
    }
    if (selectedSpecial.has(SKILLS_OPTIONS_ENTRY_KEY) && nextLayout.skills_options !== undefined) {
      nextLayoutResult.skills_options = cloneData(nextLayout.skills_options)
    }
    result.layout = nextLayoutResult
  }

  // 元信息与模板样式 `_meta` 按勾选合并（未勾选不带入预览与落库）
  const nextMeta = metaOf(next)
  if (nextMeta) {
    const mergedMeta: DataRecord = {}
    const titleChange = sections
      .find((s) => s.key === RESUME_SETTINGS_SECTION_KEY)
      ?.changes.find((c) => c.entryKey === META_TITLE_ENTRY_KEY)
    if (selectedSpecial.has(META_TITLE_ENTRY_KEY) && nextMeta.title !== undefined) {
      const override = titleChange ? overrides[titleChange.id] : undefined
      mergedMeta.title = typeof override === "string" && override.trim() ? override.trim() : nextMeta.title
    }
    if (selectedSpecial.has(META_LANGUAGE_ENTRY_KEY) && nextMeta.language !== undefined) {
      mergedMeta.language = nextMeta.language
    }
    if (selectedSpecial.has(META_TEMPLATE_ENTRY_KEY) && nextMeta.template_id !== undefined) {
      mergedMeta.template_id = nextMeta.template_id
    }
    if (selectedSpecial.has(META_STYLE_ENTRY_KEY) && nextMeta.template_config !== undefined) {
      mergedMeta.template_config = cloneData(nextMeta.template_config)
    }
    if (Object.keys(mergedMeta).length) {
      result[RESUME_META_KEY] = mergedMeta
    } else {
      delete result[RESUME_META_KEY]
    }
  } else {
    delete result[RESUME_META_KEY]
  }

  return result as T
}

export function diffSection(sectionKey: string, currentValue: unknown, nextValue: unknown, title = builtInTitles[sectionKey] || "当前模块"): DiffItem[] {
  const currentEntries = toEntries(sectionKey, currentValue, title)
  const nextEntries = toEntries(sectionKey, nextValue, title)
  const currentMap = new Map(currentEntries.map((item) => [item.key, item]))
  const nextMap = new Map(nextEntries.map((item) => [item.key, item]))
  const changes: DiffItem[] = []

  nextEntries.forEach((item) => {
    const before = currentMap.get(item.key)
    if (!before) {
      changes.push({ id: `${sectionKey}:${item.key}:added`, kind: "added", sectionKey, entryKey: item.key, title: item.title, after: item.text })
      return
    }
    if (before.compareText !== item.compareText) {
      changes.push({ id: `${sectionKey}:${item.key}:modified`, kind: "modified", sectionKey, entryKey: item.key, title: item.title, before: before.text, after: item.text })
    }
  })

  currentEntries.forEach((item) => {
    if (!nextMap.has(item.key)) changes.push({ id: `${sectionKey}:${item.key}:removed`, kind: "removed", sectionKey, entryKey: item.key, title: item.title, before: item.text })
  })

  return changes
}

export interface UnchangedEntry {
  key: string
  title: string
  text: string
}

/** 审阅模式用：变更（含模块标题）+ 未变更条目（提案前后一致，含提案后用户手动改过导致的零差异）。 */
export function sectionEntriesForReview(sectionKey: string, currentData: unknown, nextData: unknown, title?: string): { changes: DiffItem[]; unchanged: UnchangedEntry[] } {
  if (sectionKey === RESUME_SETTINGS_SECTION_KEY) {
    return { changes: [], unchanged: [] }
  }
  const resolvedTitle = title || sectionTitle(currentData, sectionKey) || sectionTitle(nextData, sectionKey)
  const currentValue = sectionValue(currentData, sectionKey)
  const nextValue = sectionValue(nextData, sectionKey)
  const currentEntries = toEntries(sectionKey, currentValue, resolvedTitle)
  const nextEntries = toEntries(sectionKey, nextValue, resolvedTitle)
  const currentMap = new Map(currentEntries.map((item) => [item.key, item]))
  const nextMap = new Map(nextEntries.map((item) => [item.key, item]))
  const extraChanges =
    sectionKey === "basics"
      ? basicsExtraDiffItems(currentData, nextData)
      : [listOrderDiffItem(sectionKey, currentValue, nextValue, resolvedTitle)].filter((item): item is DiffItem => item !== null)
  const changes = [
    titleDiffItem(sectionKey, currentData, nextData),
    ...diffSection(sectionKey, currentValue, nextValue, resolvedTitle),
    ...extraChanges,
  ].filter((item): item is DiffItem => item !== null)
  const changedKeys = new Set(changes.map((item) => item.entryKey))
  const unchanged: UnchangedEntry[] = []
  nextEntries.forEach((item) => {
    const before = currentMap.get(item.key)
    if (!before || changedKeys.has(item.key)) return
    unchanged.push({ key: item.key, title: item.title, text: item.text })
  })
  currentEntries.forEach((item) => {
    if (nextMap.has(item.key) || changedKeys.has(item.key)) return
    unchanged.push({ key: item.key, title: item.title, text: item.text })
  })
  return { changes, unchanged }
}

export function diffResume(currentData: unknown, optimizedData: unknown, currentMeta?: ResumeCurrentMeta): SectionDiff[] {
  if (!currentData || !optimizedData) return []
  const order = [
    ...new Set([
      "basics",
      ...sectionOrderOf(currentData),
      ...sectionOrderOf(optimizedData),
      "summary",
      "education",
      "skills",
      "work",
      "projects",
      "awards",
      ...customSectionIdsOf(currentData),
      ...customSectionIdsOf(optimizedData),
    ]),
  ].filter(Boolean)

  const contentSections = order
    .filter((key) => hasSection(currentData, key) || hasSection(optimizedData, key))
    .map((key) => {
      const title = sectionTitle(optimizedData, key) || sectionTitle(currentData, key)
      const currentVal = sectionValue(currentData, key)
      const nextVal = sectionValue(optimizedData, key)
      const extraChanges =
        key === "basics"
          ? basicsExtraDiffItems(currentData, optimizedData)
          : [listOrderDiffItem(key, currentVal, nextVal, title)].filter((item): item is DiffItem => item !== null)
      return {
        key,
        title,
        changes: [
          titleDiffItem(key, currentData, optimizedData),
          ...diffSection(key, currentVal, nextVal, title),
          ...extraChanges,
        ].filter((item): item is DiffItem => item !== null),
      }
    })
    .filter((section) => section.changes.length)

  const settingsSection = settingsAndLayoutSectionDiff(currentData, optimizedData, currentMeta)
  return settingsSection ? [...contentSections, settingsSection] : contentSections
}
