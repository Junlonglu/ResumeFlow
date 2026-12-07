import { Type } from "typebox";
import { defineTool, type ToolDefinition } from "@earendil-works/pi-coding-agent";
import { categoryGuidance, envelopeCategory, fetchFailureDetail, toolHttpSignal } from "./http.js";
import type { TurnState } from "./state.js";

export const SECTION_LABELS: Record<string, string> = {
  basics: "基本信息",
  summary: "个人简介",
  education: "教育经历",
  skills: "专业技能",
  work: "工作经历",
  projects: "项目经历",
  awards: "荣誉奖项",
  custom_sections: "自定义模块",
  layout: "展示顺序",
};

export interface ResumeToolsDeps {
  fetch: typeof globalThis.fetch;
  fastapiBaseUrl: string;
  serviceToken: string;
  turnTicket: string;
  requestId?: string;
  userId: number;
  resumeId: number;
  /** 缺失时直接报错，禁止让后端回落「最近活跃会话」导致跨标签页拿错守卫上下文。 */
  sessionId?: number;
  state: TurnState;
}

export interface ResumeChange {
  section: string;
  items?: unknown[];
  fields?: unknown;
  removed_ids?: string[];
  item_order?: string[];
}

export interface ResumeMetaUpdate {
  title?: string;
  language?: "zh-CN" | "en" | "en-US";
}

export interface ResumeStyleUpdate {
  template_id?: string;
  template_config?: object;
  fit_one_page?: boolean;
}

interface ToolResult {
  content: Array<{ type: "text"; text: string }>;
  details: Record<string, unknown>;
}

function jsonOrText(body: string, contentType: string | null): unknown {
  if (contentType?.includes("application/json")) {
    try {
      return JSON.parse(body);
    } catch {
      return null;
    }
  }
  return null;
}

export function toUpdates(
  changes: ResumeChange[],
): Array<{ section: string; proposed: unknown; removed_ids?: string[]; item_order?: string[] }> {
  const updates: Array<{ section: string; proposed: unknown; removed_ids?: string[]; item_order?: string[] }> = [];
  for (const change of changes) {
    const section = String((change as { section?: unknown })?.section ?? "").trim();
    if (!section) continue;
    const proposed = change.items ?? change.fields;
    const removed = Array.isArray(change.removed_ids) ? change.removed_ids.filter(Boolean) : [];
    const itemOrder = Array.isArray(change.item_order)
      ? change.item_order.map((item) => String(item ?? "").trim()).filter(Boolean)
      : [];
    const hasProposed = Array.isArray(proposed)
      ? proposed.length > 0
      : Boolean(proposed && typeof proposed === "object" && Object.keys(proposed).length);
    if (!hasProposed && !removed.length && !itemOrder.length) continue;
    updates.push({
      section,
      proposed: proposed ?? [],
      ...(removed.length ? { removed_ids: removed } : {}),
      ...(itemOrder.length ? { item_order: itemOrder } : {}),
    });
  }
  return updates;
}

export function normalizeFragmentIds(value: unknown): number[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<number>();
  const out: number[] = [];
  for (const item of value) {
    const id = Math.trunc(Number(item));
    if (Number.isInteger(id) && id > 0 && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

function mergeSuggestions(previous: string[] | undefined, next: string[]): string[] {
  const merged: string[] = [];
  for (const item of [...(previous ?? []), ...next]) {
    const text = String(item ?? "").trim();
    if (text && !merged.includes(text)) merged.push(text);
  }
  return merged;
}

export function createUpdateResumeTool(deps: ResumeToolsDeps): ToolDefinition {
  return defineTool({
    name: "update_resume",
    label: "修改简历",
    description:
      "把改动写进简历。changes 里每项声明一个模块：列表模块用 items（带 id 是改，不带是新增）、removed_ids（删除）与 item_order（按 id 重排条目顺序），" +
      "custom_sections 修改已有模块时内层 items 也支持按子条目 id 增量修改、removed_item_ids 删除与 item_order 重排；" +
      "对象模块（basics/summary/layout）用 fields（支持传空串 \"\" 或空数组 [] 显式清空字段；basics.field_config 按字段合并 row/order；layout 支持调整 section_order/hidden_sections/section_titles/field_labels/skills_options）；" +
      "也可以传 from_library 导入信息库、meta 修改简历标题或语言、style 切换模板/调排版样式/开启 fit_one_page 压回一页。" +
      "系统会自动在未确认暂存上按 id 叠加并生成待确认修改（用户明确要求放弃前轮改动时传 reset_pending: true），用户点应用后才写入。",
    parameters: Type.Object({
      changes: Type.Optional(
        Type.Array(
          Type.Object(
            {
              section: Type.Union(
                [
                  Type.Literal("basics"),
                  Type.Literal("summary"),
                  Type.Literal("education"),
                  Type.Literal("skills"),
                  Type.Literal("work"),
                  Type.Literal("projects"),
                  Type.Literal("awards"),
                  Type.Literal("custom_sections"),
                  Type.Literal("layout"),
                ],
                { description: "要改的模块" },
              ),
              items: Type.Optional(
                Type.Array(Type.Object({}, { additionalProperties: true }), {
                  description: "列表模块的条目：带 id 表示改这一条，不带 id 表示新增",
                }),
              ),
              fields: Type.Optional(
                Type.Object({}, { additionalProperties: true, description: "对象模块的字段级修改（传空串或空数组可清空）" }),
              ),
              removed_ids: Type.Optional(Type.Array(Type.String(), { description: "要删除的条目 id" })),
              item_order: Type.Optional(
                Type.Array(Type.String(), { description: "列表模块内条目的新顺序（按条目 id 排列）" }),
              ),
            },
            { additionalProperties: false },
          ),
        ),
      ),
      from_library: Type.Optional(
        Type.Array(Type.Union([Type.Number(), Type.String()]), {
          description: "信息库条目 id（来自 search_library），按 id 导入对应模块",
        }),
      ),
      meta: Type.Optional(
        Type.Object(
          {
            title: Type.Optional(Type.String({ description: "新的简历标题（≤100字）" })),
            language: Type.Optional(
              Type.Union([Type.Literal("zh-CN"), Type.Literal("en"), Type.Literal("en-US")], {
                description: "简历语言：zh-CN 或 en",
              }),
            ),
          },
          { additionalProperties: false, description: "修改简历标题或语言" },
        ),
      ),
      style: Type.Optional(
        Type.Object(
          {
            template_id: Type.Optional(Type.String({ description: "切换简历模板 id（见当前版面上下文里的可选模板）" })),
            template_config: Type.Optional(
              Type.Object({}, { additionalProperties: true, description: "局部样式调整：font_family/theme_color/body_font_size/line_height/page_margin_*/section_margin_*/show_avatar/avatar_position 等" }),
            ),
            fit_one_page: Type.Optional(
              Type.Boolean({ description: "传 true 自动收紧字号、行高与页边距以适配一页" }),
            ),
          },
          { additionalProperties: false, description: "调整简历模板或排版样式" },
        ),
      ),
      reset_pending: Type.Optional(
        Type.Boolean({
          description: "默认 false（自动叠加上一轮未应用的暂存修改）；仅当用户明确要求放弃前轮待确认改动时传 true",
        }),
      ),
    }),
    async execute(
      _toolCallId,
      params: {
        changes?: ResumeChange[];
        from_library?: Array<number | string>;
        meta?: ResumeMetaUpdate;
        style?: ResumeStyleUpdate;
        reset_pending?: boolean;
      },
      signal,
    ): Promise<ToolResult> {
      const updates = toUpdates(Array.isArray(params?.changes) ? params.changes : []);
      const fromLibrary = normalizeFragmentIds(params?.from_library);
      const meta =
        params?.meta && typeof params.meta === "object" && Object.keys(params.meta).length ? params.meta : undefined;
      const style =
        params?.style && typeof params.style === "object" && Object.keys(params.style).length ? params.style : undefined;
      const resetPending = params?.reset_pending === true;
      if (!updates.length && !fromLibrary.length && !meta && !style) {
        return {
          content: [
            {
              type: "text",
              text: "没有需要写入的内容。请说明改哪个模块、哪些条目或字段；从信息库导入传 from_library，改标题/语言传 meta，调模板/样式传 style。",
            },
          ],
          details: {
            ok: false,
            category: "business",
            reason: "未提供需要修改的内容",
            reason_code: "empty_proposal",
            reason_path: "changes",
          },
        };
      }
      if (!Number.isInteger(deps.sessionId) || (deps.sessionId ?? 0) <= 0) {
        // 契约错误而不是业务错误：本轮没有会话就无法确定校验用的历史。
        return {
          content: [
            {
              type: "text",
              text: `这次修改没有提交成功：本轮缺少会话标识。${categoryGuidance("infra")}`,
            },
          ],
          details: { ok: false, reason: "missing_session", reason_code: "missing_session", category: "infra" },
        };
      }

      const prevPending = deps.state.pendingChange;
      const effectiveReset = resetPending || (deps.state.resetPending && !prevPending?.optimized_resume_data);
      const url = `${deps.fastapiBaseUrl.replace(/\/+$/, "")}/api/ai/service/tool/update-resume`;
      let resp: Response;
      let rawText: string;
      try {
        resp = await deps.fetch(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-AI-Service-Token": deps.serviceToken,
            "X-Turn-Ticket": deps.turnTicket,
            ...(deps.requestId ? { "X-Request-ID": deps.requestId } : {}),
          },
          body: JSON.stringify({
            user_id: deps.userId,
            resume_id: deps.resumeId,
            session_id: deps.sessionId,
            updates,
            from_library: fromLibrary,
            ...(meta ? { meta } : {}),
            ...(style ? { style } : {}),
            ...(effectiveReset ? { reset_pending: true } : {}),
            // 本轮已有待确认快照且本次未要求重置时带上它及起算基线：同轮第二次改动叠在第一次上面，
            // 且期间若用户手改保存，后端可凭 origin_* 先 rebase 再叠加（RF-019）。
            ...(!resetPending && prevPending?.optimized_resume_data
              ? {
                  base_resume_data: prevPending.optimized_resume_data,
                  ...(typeof prevPending.base_revision === "number" ? { origin_revision: prevPending.base_revision } : {}),
                  ...(prevPending.base_resume_data && typeof prevPending.base_resume_data === "object"
                    ? { origin_resume_data: prevPending.base_resume_data }
                    : {}),
                }
              : {}),
          }),
          signal: toolHttpSignal(signal),
        });
        rawText = await resp.text();
      } catch (err) {
        const detail = fetchFailureDetail(err);
        const reasonCode = err instanceof Error && err.name === "TimeoutError" ? "timeout" : "network_error";
        return {
          content: [
            {
              type: "text",
              text: `这次修改没有提交成功：无法连接校验服务（${detail}）。${categoryGuidance("infra")}`,
            },
          ],
          details: { ok: false, reason: detail, reason_code: reasonCode, category: "infra" },
        };
      }

      const parsed = jsonOrText(rawText, resp.headers.get("content-type"));
      const data = (parsed as { data?: Record<string, unknown> } | null)?.data ?? null;
      if (!resp.ok || !data || data.ok !== true) {
        const reason =
          (typeof data?.reason === "string" && data.reason) ||
          (typeof data?.message === "string" && data.message) ||
          `校验失败（状态码 ${resp.status}）`;
        const category = envelopeCategory(data);
        return {
          content: [{ type: "text", text: `这次修改被拦下了：${reason}。${categoryGuidance(category)}` }],
          details: { ok: false, reason, category },
        };
      }

      if (resetPending) {
        deps.state.resetPending = true;
      }

      if (data.reverted === true) {
        // 撤销后同步置位 resetPending：若同轮后续再次改简历，不能再去捞数据库里的旧暂存。
        deps.state.resetPending = true;
        deps.state.pendingChange = {
          optimized_resume_data: null,
          suggestions: ["已撤销待确认修改"],
          reverted: true,
          reset_pending: true,
        };
        return {
          content: [
            {
              type: "text",
              text: "已撤销之前的待确认修改，恢复为当前简历原状。请简洁告知用户。",
            },
          ],
          details: { ok: true, reverted: true, suggestions: ["已撤销待确认修改"] },
        };
      }

      const freshSuggestions = Array.isArray(data.suggestions)
        ? (data.suggestions as string[]).filter((item) => typeof item === "string")
        : [];
      // 后端已按真实简历计算全量累计 diff 摘要，直接以 freshSuggestions 为准；
      // 仅额外保留同轮前面调用产生的「导入信息库：…」标签，避免重复或滞留旧 diff 摘要。
      const priorImportLabels = resetPending
        ? []
        : (deps.state.pendingChange?.suggestions ?? []).filter((item) => item.startsWith("导入信息库："));
      const suggestions = mergeSuggestions(priorImportLabels, freshSuggestions);
      const baseRevision = typeof data.base_revision === "number" ? data.base_revision : undefined;
      const baseResumeData =
        data.base_resume_data && typeof data.base_resume_data === "object" ? data.base_resume_data : undefined;
      deps.state.pendingChange = {
        optimized_resume_data: data.optimized_resume_data,
        suggestions,
        ...(baseRevision !== undefined ? { base_revision: baseRevision } : {}),
        ...(baseResumeData !== undefined ? { base_resume_data: baseResumeData } : {}),
        ...(deps.state.resetPending ? { reset_pending: true } : {}),
      };
      const summary = suggestions.join("；") || "简历修改";
      return {
        content: [
          {
            type: "text",
            text: `已生成待确认修改：${summary}。请用一两句话告诉用户改了什么，并说明点「应用」后才写入。`,
          },
        ],
        details: { ok: true, optimized_resume_data: data.optimized_resume_data, suggestions },
      };
    },
  });
}
