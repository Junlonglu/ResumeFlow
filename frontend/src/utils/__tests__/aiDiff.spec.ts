import { describe, expect, it } from "vitest"
import {
  BASICS_CUSTOM_FIELDS_ENTRY_KEY,
  BASICS_FIELD_ORDER_ENTRY_KEY,
  FIELD_LABELS_ENTRY_KEY,
  HIDDEN_SECTIONS_ENTRY_KEY,
  ITEM_ORDER_ENTRY_KEY,
  META_LANGUAGE_ENTRY_KEY,
  META_STYLE_ENTRY_KEY,
  META_TEMPLATE_ENTRY_KEY,
  META_TITLE_ENTRY_KEY,
  RESUME_META_KEY,
  RESUME_SETTINGS_SECTION_KEY,
  SECTION_ORDER_ENTRY_KEY,
  SECTION_TITLE_ENTRY_KEY,
  SKILLS_OPTIONS_ENTRY_KEY,
  buildSelectedResumeData,
  diffResume,
  diffSection,
  entryPayloadOf,
  sectionEntriesForReview,
  sectionValue,
} from "@/utils/aiDiff"
import { composeEntry, reviewFieldRows } from "@/utils/reviewDraft"

function resumeFixture() {
  return {
    basics: { name: "张三", title: "后端工程师", email: "a@b.com" },
    summary: { content: "<p>三年后端经验</p>" },
    work: [
      { company: "甲公司", position: "后端", start_date: "2022-01", highlights: ["负责订单服务"] },
      { company: "乙公司", position: "实习", start_date: "2021-06", highlights: ["参与报表"] },
    ] as Array<{ company: string; position: string; start_date: string; highlights: string[] }>,
    skills: { items: ["Redis", "MySQL"] },
    layout: { section_titles: { work: "工作经历" } as Record<string, string> },
  }
}

describe("sectionValue", () => {
  it("优先取同名字段", () => {
    expect(sectionValue({ work: [1] }, "work")).toEqual([1])
  })

  it("回落到自定义模块", () => {
    const data = { custom_sections: [{ id: "c1", title: "论文" }] }
    expect(sectionValue(data, "c1")).toMatchObject({ title: "论文" })
  })

  it("空数据返回 undefined", () => {
    expect(sectionValue(null, "work")).toBeUndefined()
  })
})

describe("diffSection", () => {
  it("新增条目识别为 added", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work.push({ company: "丙公司", position: "高级后端", start_date: "2024-03", highlights: ["主导重构"] })
    const changes = diffSection("work", before.work, after.work)
    expect(changes).toHaveLength(1)
    expect(changes[0]).toMatchObject({ kind: "added", entryKey: "丙公司" })
  })

  it("删除条目识别为 removed", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work = after.work.filter((item) => item.company !== "乙公司")
    const changes = diffSection("work", before.work, after.work)
    expect(changes).toHaveLength(1)
    expect(changes[0]).toMatchObject({ kind: "removed", entryKey: "乙公司" })
  })

  it("同一条目内容变化识别为 modified，且前后文本都带出", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work[0].highlights = ["负责订单服务，QPS 从 800 提升到 3200"]
    const changes = diffSection("work", before.work, after.work)
    expect(changes).toHaveLength(1)
    expect(changes[0].kind).toBe("modified")
    expect(changes[0].after).toContain("3200")
    expect(changes[0].before).toContain("负责订单服务")
  })

  it("内容没变就不产出变更项", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    expect(diffSection("work", before.work, after.work)).toEqual([])
  })
})

describe("sectionEntriesForReview", () => {
  it("未变更条目单独归集，不混进变更列表", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work[0].highlights = ["负责订单服务，QPS 3200"]
    const { changes, unchanged } = sectionEntriesForReview("work", before, after)
    expect(changes.some((item) => item.entryKey === "甲公司")).toBe(true)
    expect(unchanged.map((item) => item.key)).toEqual(["乙公司"])
  })

  it("模块标题变化生成可勾选的 __title__ 变更", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.layout.section_titles.work = "实习与工作经历"
    const { changes } = sectionEntriesForReview("work", before, after)
    const titleChange = changes.find((item) => item.entryKey === SECTION_TITLE_ENTRY_KEY)
    expect(titleChange).toMatchObject({ kind: "modified", before: "工作经历", after: "实习与工作经历" })
  })
})

describe("buildSelectedResumeData", () => {
  it("只应用勾选的条目，其余保持原样", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work[0].highlights = ["新版描述"]
    after.work[1].highlights = ["另一段新版描述"]
    const sections = diffResume(before, after)
    const selected = sections
      .flatMap((section) => section.changes)
      .filter((change) => change.entryKey === "甲公司")
      .map((change) => change.id)

    const merged = buildSelectedResumeData(before, after, selected, sections)
    expect(merged.work[0].highlights).toEqual(["新版描述"])
    expect(merged.work[1].highlights).toEqual(["参与报表"])
  })

  it("全选时结果等于提案本身（主按钮与整包快照等价）", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.summary.content = "<p>五年后端经验</p>"
    after.work[0].highlights = ["新版描述"]
    after.work[1].position = "高级后端"
    const sections = diffResume(before, after)
    const all = sections.flatMap((section) => section.changes).map((change) => change.id)

    // 「应用」主按钮默认走全选合并；这条不变量保证它与旧的整包写入等价，
    // 二者只在「提案之后用户又改过」时才产生差异（那正是要保留的部分）。
    expect(buildSelectedResumeData(before, after, all, sections)).toEqual(after)
  })

  it("不修改传入的原始数据", () => {
    const before = resumeFixture()
    const snapshot = JSON.stringify(before)
    const after = resumeFixture()
    after.summary.content = "<p>五年后端经验</p>"
    const sections = diffResume(before, after)
    const all = sections.flatMap((section) => section.changes).map((change) => change.id)
    buildSelectedResumeData(before, after, all, sections)
    expect(JSON.stringify(before)).toBe(snapshot)
  })

  it("取消勾选时结果等于原数据", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work[0].highlights = ["新版描述"]
    const sections = diffResume(before, after)
    const merged = buildSelectedResumeData(before, after, [], sections)
    expect(merged.work).toEqual(before.work)
  })

  it("人工微调过的条目以覆盖值为准，其余字段不受影响", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work[0].highlights = ["AI 写的版本"]
    after.work[0].position = "高级后端"
    const sections = diffResume(before, after)
    const change = sections.flatMap((section) => section.changes).find((item) => item.entryKey === "甲公司")!
    const overrides = { [change.id]: { ...after.work[0], highlights: ["我自己改的版本"] } }

    const merged = buildSelectedResumeData(before, after, [change.id], sections, overrides)
    expect(merged.work[0].highlights).toEqual(["我自己改的版本"])
    expect(merged.work[0].position).toBe("高级后端")
    expect(merged.work[1]).toEqual(before.work[1])
  })

  it("微调时改了条目标识字段也能落到正确位置", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work[0].highlights = ["AI 版本"]
    const sections = diffResume(before, after)
    const change = sections.flatMap((section) => section.changes).find((item) => item.entryKey === "甲公司")!
    const overrides = { [change.id]: { ...after.work[0], company: "甲公司（已改名）" } }

    const merged = buildSelectedResumeData(before, after, [change.id], sections, overrides)
    expect(merged.work).toHaveLength(2)
    expect(merged.work[0].company).toBe("甲公司（已改名）")
    expect(merged.work[1].company).toBe("乙公司")
  })

  it("只勾模块标题时不动该模块正文", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.layout.section_titles.work = "实习与工作经历"
    after.layout.section_titles.summary = "个人总结"
    after.summary.content = "<p>五年经验</p>"
    const sections = diffResume(before, after)
    const titleOnly = sections
      .flatMap((section) => section.changes)
      .filter((change) => change.entryKey === SECTION_TITLE_ENTRY_KEY)
      .map((change) => change.id)
    expect(titleOnly).toHaveLength(2)

    const merged = buildSelectedResumeData(before, after, titleOnly, sections)
    expect(merged.layout.section_titles).toMatchObject({ work: "实习与工作经历", summary: "个人总结" })
    expect(merged.summary.content).toBe(before.summary.content)
  })

  it("模块标题也能人工微调", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.layout.section_titles.work = "实习与工作经历"
    const sections = diffResume(before, after)
    const change = sections.flatMap((section) => section.changes).find((item) => item.entryKey === SECTION_TITLE_ENTRY_KEY)!

    const merged = buildSelectedResumeData(before, after, [change.id], sections, { [change.id]: "实习 / 工作经历" })
    expect(merged.layout.section_titles.work).toBe("实习 / 工作经历")
  })
})

describe("entryPayloadOf", () => {
  it("列表模块按条目标识取原值", () => {
    const data = resumeFixture()
    expect(entryPayloadOf(data, "work", "乙公司")).toMatchObject({ company: "乙公司" })
  })

  it("个人简介把 content 拆出来", () => {
    const data = resumeFixture()
    expect(entryPayloadOf(data, "summary", "summary")).toBe("<p>三年后端经验</p>")
  })

  it("整段模块（基本信息）返回自身", () => {
    const data = resumeFixture()
    expect(entryPayloadOf(data, "basics", "basics")).toMatchObject({ name: "张三" })
  })

  it("标题项返回标题字符串", () => {
    const data = resumeFixture()
    expect(entryPayloadOf(data, "work", SECTION_TITLE_ENTRY_KEY)).toBe("工作经历")
  })
})

describe("同名条目", () => {
  const twin = () => ({
    education: [
      { school: "华南农业大学", major: "信息管理与信息系统", degree: "本科" },
      { school: "华南农业大学", major: "计算机技术", degree: "硕士" },
    ],
  })

  it("同校两段学历不会被当成同一条互相比对", () => {
    expect(diffSection("education", twin().education, twin().education)).toEqual([])
  })

  it("只改其中一段时，另一段不被覆盖", () => {
    const before = twin()
    const after = twin()
    after.education[1].degree = "硕士（保研）"
    const sections = diffResume(before, after)
    const all = sections.flatMap((section) => section.changes).map((change) => change.id)
    const merged = buildSelectedResumeData(before, after, all, sections) as typeof before
    expect(merged.education[0].degree).toBe("本科")
    expect(merged.education[1].degree).toBe("硕士（保研）")
    expect(merged.education).toHaveLength(2)
  })
})

describe("diffResume", () => {
  it("没有差异时返回空数组", () => {
    const before = resumeFixture()
    expect(diffResume(before, resumeFixture())).toEqual([])
  })

  it("多个模块同时变化时逐段返回", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.summary.content = "<p>五年经验</p>"
    after.skills.items = ["Redis", "MySQL", "Kafka"]
    const sections = diffResume(before, after)
    const keys = sections.map((section) => section.key)
    expect(keys).toContain("summary")
    expect(keys).toContain("skills")
  })

  it("支持模块顺序、模块显隐（含清空为 []）、字段名与技能展示方式的审阅与勾选", () => {
    const before = resumeFixture() as any
    before.layout.section_order = ["basics", "summary", "work", "skills"]
    before.layout.hidden_sections = ["awards"]
    before.layout.skills_options = { show_keywords: true, description_inline: false }
    const after = JSON.parse(JSON.stringify(before))
    after.layout.section_order = ["basics", "work", "summary", "skills"]
    after.layout.hidden_sections = []
    after.layout.field_labels = { work: { company: "机构" } }
    after.layout.skills_options = { show_keywords: true, description_inline: true }

    const sections = diffResume(before, after)
    const settings = sections.find((s) => s.key === RESUME_SETTINGS_SECTION_KEY)
    expect(settings).toBeDefined()
    const keys = settings!.changes.map((c) => c.entryKey)
    expect(keys).toEqual(
      expect.arrayContaining([
        SECTION_ORDER_ENTRY_KEY,
        HIDDEN_SECTIONS_ENTRY_KEY,
        FIELD_LABELS_ENTRY_KEY,
        SKILLS_OPTIONS_ENTRY_KEY,
      ]),
    )

    const partialIds = settings!.changes
      .filter((c) => c.entryKey === SECTION_ORDER_ENTRY_KEY || c.entryKey === HIDDEN_SECTIONS_ENTRY_KEY)
      .map((c) => c.id)
    const merged = buildSelectedResumeData(before, after, partialIds, sections) as any
    expect(merged.layout.section_order).toEqual(after.layout.section_order)
    expect(merged.layout.hidden_sections).toEqual([])
    expect(merged.layout.skills_options.description_inline).toBe(false)
  })

  it("支持基本信息字段顺序与自定义字段独立勾选，不覆盖未勾选正文", () => {
    const before = resumeFixture() as any
    before.basics.field_config = {
      phone: { label: "电话", row: 1, order: 1 },
      email: { label: "邮箱", row: 1, order: 2 },
    }
    before.basics.custom_fields = [{ id: "cf_1", label: "年龄", value: "24岁", row: 1, order: 3 }]
    const after = JSON.parse(JSON.stringify(before))
    after.basics.email = "new@b.com"
    after.basics.field_config.email = { label: "邮箱", row: 2, order: 1 }
    after.basics.custom_fields.push({ id: "cf_2", label: "微信", value: "wx001", row: 2, order: 2 })

    const sections = diffResume(before, after)
    const basicsSection = sections.find((s) => s.key === "basics")!
    const orderChange = basicsSection.changes.find((c) => c.entryKey === BASICS_FIELD_ORDER_ENTRY_KEY)!
    const customChange = basicsSection.changes.find((c) => c.entryKey === BASICS_CUSTOM_FIELDS_ENTRY_KEY)!
    expect(orderChange).toBeDefined()
    expect(customChange).toBeDefined()

    const merged = buildSelectedResumeData(before, after, [orderChange.id, customChange.id], sections) as any
    expect(merged.basics.email).toBe("a@b.com")
    expect(merged.basics.field_config.email.row).toBe(2)
    expect(merged.basics.custom_fields).toHaveLength(2)
  })

  it("支持列表模块条目展示顺序变化与按勾选重排", () => {
    const before = resumeFixture()
    const after = resumeFixture()
    after.work = [after.work[1], after.work[0]]

    const sections = diffResume(before, after)
    const workSection = sections.find((s) => s.key === "work")!
    const orderChange = workSection.changes.find((c) => c.entryKey === ITEM_ORDER_ENTRY_KEY)!
    expect(orderChange).toBeDefined()

    const applied = buildSelectedResumeData(before, after, [orderChange.id], sections)
    expect(applied.work.map((w) => w.company)).toEqual(["乙公司", "甲公司"])

    const skipped = buildSelectedResumeData(before, after, [], sections)
    expect(skipped.work.map((w) => w.company)).toEqual(["甲公司", "乙公司"])
  })

  it("支持 _meta（标题/语言/模板/排版样式）审阅、微调标题与按勾选带回", () => {
    const before = resumeFixture()
    const after = {
      ...resumeFixture(),
      [RESUME_META_KEY]: {
        title: "Senior Backend Resume",
        language: "en-US",
        template_id: "compact_matrix",
        template_config: { line_height: 1.38, theme_color: "#1e3a8a" },
      },
    }
    const sections = diffResume(before, after, {
      title: "后端简历",
      language: "zh-CN",
      template_id: "tech",
      template_config: { line_height: 1.5, theme_color: "#2563eb" },
    })
    const settings = sections.find((s) => s.key === RESUME_SETTINGS_SECTION_KEY)!
    expect(settings.changes.map((c) => c.entryKey)).toEqual(
      expect.arrayContaining([
        META_TITLE_ENTRY_KEY,
        META_LANGUAGE_ENTRY_KEY,
        META_TEMPLATE_ENTRY_KEY,
        META_STYLE_ENTRY_KEY,
      ]),
    )
    const titleChange = settings.changes.find((c) => c.entryKey === META_TITLE_ENTRY_KEY)!
    const styleChange = settings.changes.find((c) => c.entryKey === META_STYLE_ENTRY_KEY)!
    const merged = buildSelectedResumeData(before, after, [titleChange.id, styleChange.id], sections, {
      [titleChange.id]: "Custom Title",
    }) as any
    expect(merged[RESUME_META_KEY]).toEqual({
      title: "Custom Title",
      template_config: { line_height: 1.38, theme_color: "#1e3a8a" },
    })
  })

  it("微调其中一条亮点时保留同条目其他亮点的 <strong> 富文本标记", () => {
    const entry = {
      id: "work_1",
      company: "甲公司",
      highlights: ["将延迟降低 <strong>40%</strong>", "重构消息队列"],
    }
    const rows = reviewFieldRows(entry)
    const updated = composeEntry(entry, rows, {
      highlights: "将延迟降低 40%\n重构分布式消息队列",
    }) as typeof entry
    expect(updated.highlights).toEqual(["将延迟降低 <strong>40%</strong>", "重构分布式消息队列"])
  })

  it("排版样式 diff 中模块间距按 px 展示、页边距按 mm 展示", () => {
    const before = resumeFixture()
    const after = {
      ...resumeFixture(),
      [RESUME_META_KEY]: {
        template_config: {
          section_margin_top: 6,
          section_title_margin_bottom: 4,
          page_margin_top: 10,
        },
      },
    }
    const sections = diffResume(before, after, {
      template_config: {
        section_margin_top: 12,
        section_title_margin_bottom: 8,
        page_margin_top: 16,
      },
    })
    const styleCard = sections
      .find((s) => s.key === RESUME_SETTINGS_SECTION_KEY)
      ?.changes.find((c) => c.entryKey === META_STYLE_ENTRY_KEY)
    expect(styleCard).toBeDefined()
    expect(styleCard!.after).toContain("模块上间距：6px")
    expect(styleCard!.after).toContain("模块标题间距：4px")
    expect(styleCard!.after).toContain("首页上边距：10mm")
    expect(styleCard!.after).not.toContain("6mm")
  })

  it("原简历无自定义字段时，取消勾选自定义字段卡片不会将其泄漏写入", () => {
    const before = resumeFixture() as any
    const after = JSON.parse(JSON.stringify(before))
    after.basics.title = "高级后端工程师"
    after.basics.custom_fields = [{ id: "cf_1", label: "微信", value: "wx_1", row: 1, order: 5 }]
    after.basics.field_config = { phone: { label: "电话", row: 2, order: 1 } }

    const sections = diffResume(before, after)
    const basicsSection = sections.find((s) => s.key === "basics")!
    const contentChange = basicsSection.changes.find(
      (c) => c.entryKey !== BASICS_CUSTOM_FIELDS_ENTRY_KEY && c.entryKey !== BASICS_FIELD_ORDER_ENTRY_KEY,
    )!
    const merged = buildSelectedResumeData(before, after, [contentChange.id], sections) as any
    expect(merged.basics.title).toBe("高级后端工程师")
    expect(merged.basics.custom_fields).toBeUndefined()
    expect(merged.basics.field_config).toBeUndefined()
  })

  it("仅调整 basics.custom_fields 的行号/顺序时也能生成字段顺序 diff 并正确应用", () => {
    const before = resumeFixture() as any
    before.basics.custom_fields = [{ id: "cf_1", label: "年龄", value: "25岁", row: 1, order: 4 }]
    const after = JSON.parse(JSON.stringify(before))
    after.basics.custom_fields = [{ id: "cf_1", label: "年龄", value: "25岁", row: 2, order: 1 }]

    const sections = diffResume(before, after)
    const basicsSection = sections.find((s) => s.key === "basics")!
    const orderChange = basicsSection.changes.find((c) => c.entryKey === BASICS_FIELD_ORDER_ENTRY_KEY)!
    expect(orderChange).toBeDefined()

    const merged = buildSelectedResumeData(before, after, [orderChange.id], sections) as any
    expect(merged.basics.custom_fields[0].row).toBe(2)
    expect(merged.basics.custom_fields[0].order).toBe(1)
  })
})
