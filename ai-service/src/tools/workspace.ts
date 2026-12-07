import { Type } from "typebox";
import { defineTool, type ToolDefinition } from "@earendil-works/pi-coding-agent";
import { categoryGuidance, fetchFailureDetail, toolHttpSignal } from "./http.js";

export interface WorkspaceToolsDeps {
  fetch: typeof globalThis.fetch;
  fastapiBaseUrl: string;
  serviceToken: string;
  turnTicket: string;
  requestId?: string;
  userId: number;
  resumeId: number;
}

interface ToolResult {
  content: Array<{ type: "text"; text: string }>;
  details: Record<string, unknown>;
}

const MAX_TOOL_TEXT_CHARS = 12_000;

function stringifyBounded(payload: unknown): { text: string; truncated: boolean } {
  const serialized = JSON.stringify(payload ?? {});
  if (serialized.length <= MAX_TOOL_TEXT_CHARS) {
    return { text: serialized, truncated: false };
  }
  return {
    text: `${serialized.slice(0, MAX_TOOL_TEXT_CHARS)}…（内容较长已截断，仅展示前 ${MAX_TOOL_TEXT_CHARS} 字符）`,
    truncated: true,
  };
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

export function createWorkspaceTool(deps: WorkspaceToolsDeps): ToolDefinition {
  const base = deps.fastapiBaseUrl.replace(/\/+$/, "");

  return defineTool({
    name: "inspect_resumes",
    label: "查阅简历与版本",
    description:
      "只读查阅同账号下的其他简历或当前简历的历史版本。" +
      "action='list_resumes' 搜索/列出用户其他简历；action='read_resume' 按 target_resume_id 读取另一份简历的内容以便复用；" +
      "action='list_versions' 查看当前简历的历史版本列表；action='diff_version' 按 version_id 对比某个历史版本与当前简历的差异。",
    parameters: Type.Object({
      action: Type.Union(
        [
          Type.Literal("list_resumes"),
          Type.Literal("read_resume"),
          Type.Literal("list_versions"),
          Type.Literal("diff_version"),
        ],
        { description: "查询动作：列出其他简历 / 读取指定简历 / 列出历史版本 / 对比历史版本" },
      ),
      query: Type.Optional(Type.String({ description: "list_resumes 时的标题关键词，留空返回最近编辑的简历" })),
      target_resume_id: Type.Optional(Type.Number({ description: "read_resume 时要读取的简历 id" })),
      version_id: Type.Optional(Type.Number({ description: "diff_version 时要对比的历史版本 id" })),
      limit: Type.Optional(Type.Number({ description: "列表返回条数，默认 8，最多 20" })),
    }),
    async execute(
      _toolCallId,
      params: {
        action?: "list_resumes" | "read_resume" | "list_versions" | "diff_version";
        query?: string;
        target_resume_id?: number;
        version_id?: number;
        limit?: number;
      },
      signal,
    ): Promise<ToolResult> {
      const action = params?.action;
      const limit = Math.max(1, Math.min(Math.trunc(Number(params?.limit) || 8), 20));
      let url = "";
      if (action === "list_resumes") {
        const query = String(params?.query ?? "").trim();
        url =
          `${base}/api/ai/service/tool/resumes/search?user_id=${deps.userId}` +
          `&current_resume_id=${deps.resumeId}&query=${encodeURIComponent(query)}&limit=${limit}`;
      } else if (action === "read_resume") {
        const targetId = Math.trunc(Number(params?.target_resume_id));
        if (!Number.isInteger(targetId) || targetId <= 0) {
          return {
            content: [{ type: "text", text: "请提供有效的 target_resume_id（可先用 list_resumes 获取）。" }],
            details: {
              ok: false,
              category: "validation",
              reason: "缺少 target_resume_id",
              reason_code: "invalid_proposal",
              reason_path: "target_resume_id",
            },
          };
        }
        url =
          `${base}/api/ai/service/tool/resumes/search?user_id=${deps.userId}` +
          `&current_resume_id=${deps.resumeId}&target_resume_id=${targetId}`;
      } else if (action === "list_versions") {
        url =
          `${base}/api/ai/service/tool/resumes/versions?user_id=${deps.userId}` +
          `&resume_id=${deps.resumeId}&limit=${limit}`;
      } else if (action === "diff_version") {
        const versionId = Math.trunc(Number(params?.version_id));
        if (!Number.isInteger(versionId) || versionId <= 0) {
          return {
            content: [{ type: "text", text: "请提供有效的 version_id（可先用 list_versions 获取）。" }],
            details: {
              ok: false,
              category: "validation",
              reason: "缺少 version_id",
              reason_code: "invalid_proposal",
              reason_path: "version_id",
            },
          };
        }
        url =
          `${base}/api/ai/service/tool/resumes/versions?user_id=${deps.userId}` +
          `&resume_id=${deps.resumeId}&version_id=${versionId}`;
      } else {
        return {
          content: [{ type: "text", text: "不支持的查询动作，请使用 list_resumes / read_resume / list_versions / diff_version。" }],
          details: {
            ok: false,
            category: "validation",
            reason: "非法 action",
            reason_code: "invalid_proposal",
            reason_path: "action",
          },
        };
      }

      let resp: Response;
      let rawText: string;
      try {
        resp = await deps.fetch(url, {
          headers: {
            "X-AI-Service-Token": deps.serviceToken,
            "X-Turn-Ticket": deps.turnTicket,
            ...(deps.requestId ? { "X-Request-ID": deps.requestId } : {}),
          },
          signal: toolHttpSignal(signal),
        });
        rawText = await resp.text();
      } catch (err) {
        const detail = fetchFailureDetail(err);
        const reasonCode = err instanceof Error && err.name === "TimeoutError" ? "timeout" : "network_error";
        return {
          content: [{ type: "text", text: `暂时无法读取简历或历史版本（${detail}）。${categoryGuidance("infra")}` }],
          details: { ok: false, category: "infra", reason: detail, reason_code: reasonCode },
        };
      }

      const parsed = jsonOrText(rawText, resp.headers.get("content-type"));
      const data = (parsed as { data?: Record<string, unknown> } | null)?.data ?? null;
      if (!resp.ok || !data) {
        const reason = `查询失败（状态码 ${resp.status}）`;
        return {
          content: [{ type: "text", text: `${reason}。${categoryGuidance("infra")}` }],
          details: { ok: false, category: "infra", reason, reason_code: "http_error" },
        };
      }
      if (data.ok !== true) {
        const reason = typeof data.reason === "string" ? data.reason : "未找到对应记录";
        return {
          content: [{ type: "text", text: reason }],
          details: { ok: false, category: "business", reason },
        };
      }

      if (action === "list_resumes" || action === "list_versions") {
        const items = Array.isArray(data.items) ? data.items : [];
        if (!items.length) {
          const emptyMsg = action === "list_resumes" ? "账号下没有匹配的其他简历。" : "当前简历还没有历史版本快照。";
          return { content: [{ type: "text", text: emptyMsg }], details: { ok: true, action, items: [] } };
        }
        return {
          content: [{ type: "text", text: JSON.stringify(items) }],
          details: { ok: true, action, items, total: data.total ?? items.length },
        };
      }

      const payload = action === "read_resume" ? data.resume : data.version;
      const { text, truncated } = stringifyBounded(payload);
      return {
        content: [{ type: "text", text }],
        details: {
          ok: true,
          action,
          ...(truncated ? { truncated: true } : {}),
          ...(action === "read_resume" ? { resume: payload } : { version: payload }),
        },
      };
    },
  });
}
