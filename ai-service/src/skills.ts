export interface ResumeSkill {
  /** 同时作为计费 feature key。 */
  id: "diagnose" | "match" | "optimize" | "translate" | "greeting";
  name: string;
  description: string;
  argumentHint: string;
  ask: string;
  body: string;
}

export const RESUME_SKILLS: ResumeSkill[] = [
  {
    id: "diagnose",
    name: "诊断",
    description: "体检简历，指出最影响通过率的问题，不改写",
    argumentHint: "",
    ask: "帮我诊断这份简历，指出最影响通过率的问题。",
    body: `只体检问题，不改写，本轮不调用 update_resume。

1. 按招聘方扫读顺序检查：求职方向、经历有无结果、空话堆砌（负责/参与/熟练掌握各类）、时间与格式一致性、技能与经历呼应、篇幅与分页（优先结合「当前版面与自检」里的页数与规则告警）。
2. 项目条目单看：是否只列功能缺约束与兜底；AI/热点名词是否盖过工程主线（架构、存储、并发、稳定性）。
3. 按影响排序输出问题表（≤8 条）：位置（模块+条目）、问题、影响、动作（补证据/改表达/删）。
4. 结尾两句：最适合投什么岗位与最缺什么；点出最值得先改的 1-2 项，让用户指定先改哪项（若有目标 JD 也可直接贴出）。`,
  },
  {
    id: "match",
    name: "JD匹配",
    description: "拆 JD、对证据、标缺口，确认后定向改写",
    argumentHint: "<粘贴岗位描述>",
    ask: "我贴一份 JD，帮我分析匹配度并按岗位优化简历。",
    body: `按 JD 逐条校准简历，结论须有证据。

1. 拆 JD：硬性门槛（学历/年限/地点/必备技能）、职责关键词、加分项、隐含业务背景。
2. 表格逐条对证据，分三类：已有证据 / 表达不到位 / 没有证据；证据列引用简历原文，不转述。
3. 无证据项留作缺口，绝不写成已具备；影响投递的缺口用 ask_user 核实（≤3 个，只问是否做过/有无材料）。
4. 结尾一句判断投递把握与主要短板；若用户要按此 JD 改写（或答完缺口后），先 use_skill("优化改写")，仅改写「表达不到位」条目，缺口不写。`,
  },
  {
    id: "optimize",
    name: "优化改写",
    description: "轻修表达或分层重构经历，不编造事实",
    argumentHint: "<哪段经历或模块，留空=先找重点>",
    ask: "帮我优化改写这份简历。",
    body: `按范围与素材成熟度分流，只改目标部分，不编造事实或数字。

0. 前置路由（命中则先切过去执行，不直接改简历）：
   - 用户附带了完整 JD：先 use_skill("JD匹配") 并按它执行。
   - 未指定模块/经历/原文、非明确要求「只润色表达」，且本会话尚未诊断过：先 use_skill("诊断") 定位问题再改。

1. 分流改写（已指定模块/经历/原文、明确只润色，或承接诊断/JD匹配时）：
   - 简介重「定位+核心能力+最强证据」；技能按能力域归组去重且熟练度对齐经历。
   - A. 表达轻修（只要润色/改通顺，或该段已有清晰场景、动作与结果）：不追问、不动结构与顺序；修错别字、语病、弱动词、空话、过长句、标点混用与篇幅不均。
   - B. 深度重构（经历含糊/缺结果，或项目只列功能/AI 盖过工程主线）：
     · 缺场景目标、动作技术、可核验结果（数字或上线/被沿用/通过评审）时，用 ask_user 一次问齐（≤3 个）。
     · highlight 一句话（≤60 字）：「动作 + 对象 + 方法 + 结果」；动词对齐证据（有决策证据才用主导/设计，否则降级为实现/参与）。
     · description 用 1-2 句交代背景与范围，不复述 highlights。
     · 项目须分层：description 写业务背景与主链路定位；highlights 按「难点与治理 → 解耦与扩展 → 亮点模块」排序，不按功能平铺；有 AI 模块时工程主线（架构、存储、并发、稳定性）排前。
     · 项目 tech_stack 仅重排已有项，顺序「核心框架 → 数据与底层 → 中间件 → AI / 扩展」，不新增名词。

2. 提交：用 update_resume 局部提交（已有条目带原 id，新经历不带 id 新增），未涉及模块不碰；若承接诊断或 JD匹配，只改对应问题项或「表达不到位」条目，缺口不写。回复列出改动处与原因（≤5 条）。`,
  },
  {
    id: "translate",
    name: "翻译",
    description: "整份中英互译，结构与事实不变",
    argumentHint: "<目标语言，留空=中英互换>",
    ask: "把这份简历翻译成英文，结构和事实保持不变。",
    body: `整份中英互译，结构与事实不变，不扩写、删减或润色。

1. 逐模块翻译，保留条目 id、顺序、富文本标签与数字；技术词与公司名用原文或通用译名。
2. 同步翻译 layout.section_titles（覆盖全部模块，section_order 原样带回），并通过 meta 同步切换 language（zh-CN / en）及必要的简历标题。
3. 用 update_resume 一次提交。`,
  },
  {
    id: "greeting",
    name: "开场白",
    description: "生成 Boss直聘 / 微信打招呼消息",
    argumentHint: "<目标岗位或公司，可留空>",
    ask: "帮我写一条投递时的打招呼消息。",
    body: `写一条 Boss直聘 / 微信打招呼消息，只输出正文，不调用写入工具。

1. 80-160 字，三段：身份与方向 → 简历中最硬的量化成果 → 具体诉求；不堆形容词，不复述简历。
2. 优先结合本会话已讨论的目标岗位/公司/JD 调整说法；未提及则按当前简历判断。`,
  },
];

const SKILL_BY_KEY = new Map<string, ResumeSkill>();
for (const skill of RESUME_SKILLS) {
  SKILL_BY_KEY.set(skill.id.toLowerCase(), skill);
  SKILL_BY_KEY.set(skill.name.toLowerCase(), skill);
}

export function findSkill(value: string): ResumeSkill | null {
  const key = (value ?? "").trim().replace(/^\//, "").toLowerCase();
  if (!key) return null;
  return SKILL_BY_KEY.get(key) ?? null;
}

export function skillCatalogLine(): string {
  return RESUME_SKILLS.map((skill) => `${skill.name}（${skill.description}）`).join("；");
}

export function extractSkillCommand(message: string): { skill: ResumeSkill; args: string } | null {
  const text = (message ?? "").trim();
  if (!text.startsWith("/")) return null;
  const match = text.match(/^\/(\S+)\s*([\s\S]*)$/);
  if (!match) return null;
  const skill = findSkill(match[1]);
  if (!skill) return null;
  return { skill, args: match[2].trim() };
}

export function skillPromptBlock(skill: ResumeSkill): string {
  return `# 本轮技能：${skill.name}\n${skill.body}`;
}

export function appendSkillPrompt(basePrompt: string, skill: ResumeSkill): string {
  return `${basePrompt}\n\n${skillPromptBlock(skill)}`;
}
