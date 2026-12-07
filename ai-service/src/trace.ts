// L1 隐私边界：只记录结构与计数，不记录任何简历内容、用户原话或工具入参原文。
import { createHash, randomUUID } from "node:crypto";
import type { ModelUsage } from "./usage.js";

export const TRACE_SCHEMA_VERSION = 1;

export type TraceEventType = "turn_start" | "tool_call" | "tool_result" | "turn_end" | "feedback";

export type ToolReasonCode =
  | "empty_proposal"
  | "no_effective_change"
  | "unknown_field"
  | "unsupported_section"
  | "invalid_proposal"
  | "id_not_found"
  | "skill_not_found"
  | "type_mismatch"
  | "missing_session"
  | "timeout"
  | "network_error"
  | "http_error"
  | "tool_exception"
  | "unknown";

export type TaskSuccessBasis =
  | "turn_error"
  | "all_tools_failed"
  | "tool_failed"
  | "awaiting_decision"
  | "no_tool_call"
  | "unknown";

export interface TraceEvent {
  v: number;
  seq: number;
  type: TraceEventType;
  trace_id: string;
  ts: number;
  t_ms: number;
  [key: string]: unknown;
}

export interface TraceVersions {
  rules: string;
  schema: string;
  skill: string | null;
  prompt_chars: number;
  agent: string;
}

export interface TraceContextShape {
  resume_chars: number;
  history_turns: number;
  summary_chars: number;
  skills_declared: number;
}

export interface TraceMeta {
  user_id: number;
  resume_id: number;
  turn_id: number | null;
  session_id: number | null;
  trigger: "skill_command" | "free_text" | "regenerate" | "question_answer";
  skill: { id: string; name: string } | null;
  versions: TraceVersions;
  model: { provider: string; model: string; thinking: string };
  context: TraceContextShape;
  input: { chars: number; attachments: number };
}

export interface ArgsDigest {
  keys: string[];
  args_chars: number;
  sections?: string[];
  items?: number;
  fields?: number;
  removed?: number;
  from_library?: number;
  query_chars?: number;
  kind?: string;
  count?: number;
  questions?: number;
  skill?: string;
}

export interface TurnTracePayload {
  trace_id: string;
  turn_id: number | null;
  session_id: number | null;
  user_id: number;
  resume_id: number;
  outcome: "ok" | "failed";
  model: string;
  prompt_versions: TraceVersions;
  events: TraceEvent[];
}

export interface ToolCallInput {
  callId: string;
  name: string;
  args: unknown;
}

export interface ToolResultInput {
  callId: string;
  name: string;
  ok: boolean;
  category?: string;
  durationMs?: number;
  reasonChars?: number;
  reasonCode?: ToolReasonCode | null;
  reasonPath?: string | null;
  /** use_skill 成功加载时的规范英文技能 id（如 diagnose / match），不存中文展示名。 */
  skillId?: string | null;
}

export interface TurnEndInput {
  outcome: "ok" | "failed";
  error?: string;
  timing?: Record<string, number | null>;
  usage?: ModelUsage[];
  replyChars: number;
  steps: { tool_calls: number; skills: number; thinking_chars: number };
  taskSuccess?: boolean | null;
  taskSuccessBasis?: TaskSuccessBasis;
}

export interface TurnTracer {
  readonly traceId: string;
  toolCall(input: ToolCallInput): void;
  toolResult(input: ToolResultInput): void;
  setModel(provider: string, model: string): void;
  end(input: TurnEndInput): void;
  snapshot(): TurnTracePayload | null;
}

export function versionTag(prefix: "r" | "s", text: string): string {
  return `${prefix}${createHash("sha256").update(text, "utf8").digest("hex").slice(0, 10)}`;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

export function argsDigest(toolName: string, args: unknown): ArgsDigest {
  const record = asRecord(args);
  const digest: ArgsDigest = {
    keys: Object.keys(record).sort(),
    args_chars: JSON.stringify(args ?? {}).length,
  };

  if (toolName === "update_resume") {
    const changes = Array.isArray(record.changes) ? record.changes : [];
    const sections = new Set<string>();
    let items = 0;
    let fields = 0;
    let removed = 0;
    for (const change of changes) {
      const entry = asRecord(change);
      const section = String(entry.section ?? "").trim();
      if (section) sections.add(section);
      if (Array.isArray(entry.items)) items += entry.items.length;
      const fieldBag = asRecord(entry.fields);
      fields += Object.keys(fieldBag).length;
      if (Array.isArray(entry.removed_ids)) removed += entry.removed_ids.length;
    }
    const metaBag = asRecord(record.meta);
    const metaKeys = Object.keys(metaBag);
    if (metaKeys.length) {
      sections.add("meta");
      fields += metaKeys.length;
    }
    const styleBag = asRecord(record.style);
    const styleKeys = Object.keys(styleBag);
    if (styleKeys.length) {
      sections.add("style");
      fields += styleKeys.length;
    }
    digest.sections = [...sections];
    digest.items = items;
    digest.fields = fields;
    if (removed) digest.removed = removed;
    digest.from_library = Array.isArray(record.from_library) ? record.from_library.length : 0;
    return digest;
  }

  if (toolName === "save_library") {
    const items = Array.isArray(record.items) ? record.items : [];
    digest.items = items.length;
    // 带 id 表示更新已有条目，用于区分新增与更新。
    digest.from_library = items.filter((item) => {
      const id = asRecord(item).id;
      return id !== undefined && id !== null && id !== "";
    }).length;
    return digest;
  }

  if (toolName === "search_library" || toolName === "web_search") {
    digest.query_chars = String(record.query ?? "").trim().length;
    if (toolName === "search_library" && record.kind) digest.kind = String(record.kind).slice(0, 20);
    const count = Number(record.limit ?? record.count);
    if (Number.isFinite(count)) digest.count = count;
    return digest;
  }

  if (toolName === "inspect_resumes") {
    const action = String(record.action ?? "").trim();
    if (action) digest.kind = action.slice(0, 24);
    if (record.query !== undefined) digest.query_chars = String(record.query ?? "").trim().length;
    const count = Number(record.limit);
    if (Number.isFinite(count)) digest.count = count;
    return digest;
  }

  if (toolName === "ask_user") {
    digest.questions = Array.isArray(record.questions) ? record.questions.length : 0;
    return digest;
  }

  if (toolName === "use_skill") {
    digest.skill = String(record.name ?? "").slice(0, 30) || undefined;
    return digest;
  }

  return digest;
}

const SAFE_PATH_RE = /^[a-zA-Z0-9_.\[\]-]+$/;
const SAFE_SKILL_ID_RE = /^[a-zA-Z0-9_-]{1,64}$/;
const ALLOWED_REASON_CODES = new Set<ToolReasonCode>([
  "empty_proposal",
  "no_effective_change",
  "unknown_field",
  "unsupported_section",
  "invalid_proposal",
  "id_not_found",
  "skill_not_found",
  "type_mismatch",
  "missing_session",
  "timeout",
  "network_error",
  "http_error",
  "tool_exception",
  "unknown",
]);

/** 只保留安全的结构路径（字段名 + 数组下标），拒绝携带任何简历原文或用户输入。 */
export function sanitizeReasonPath(path: unknown): string | null {
  if (typeof path !== "string") return null;
  const trimmed = path.trim();
  if (!trimmed || trimmed.length > 200 || !SAFE_PATH_RE.test(trimmed)) return null;
  return trimmed;
}

export function sanitizeSkillId(skillId: unknown): string | null {
  if (typeof skillId !== "string") return null;
  const trimmed = skillId.trim();
  if (!trimmed || !SAFE_SKILL_ID_RE.test(trimmed)) return null;
  return trimmed;
}

function hasNonEmptyItemContent(items: unknown[]): boolean {
  return items.some((item) => {
    const bag = asRecord(item);
    return Object.entries(bag).some(([k, v]) => k !== "id" && String(v ?? "").trim().length > 0);
  });
}

function inferUpdateResumePath(args: unknown, reason: string, code: ToolReasonCode): string | null {
  const record = asRecord(args);
  const changes = Array.isArray(record.changes) ? record.changes : [];
  if (reason.includes("template_config")) return "style.template_config";
  if (reason.includes("模板 ID") || reason.includes("template_id")) return "style.template_id";
  if (reason.includes("简历标题")) return "meta.title";
  if (reason.includes("简历语言")) return "meta.language";
  if (!changes.length) {
    if (Object.keys(asRecord(record.style)).length) return "style";
    if (Object.keys(asRecord(record.meta)).length) return "meta";
    return "changes";
  }

  if (code === "unknown_field") {
    const idxMatch = reason.match(/第\s*(\d+)\s*条记录/);
    const fieldMatch = reason.match(/不支持的字段：([^（(\s]+)/);
    const firstField = fieldMatch?.[1]?.split("、")[0]?.trim();
    const itemIdx = idxMatch ? Math.max(0, Number(idxMatch[1]) - 1) : 0;
    let changeIdx = -1;
    if (firstField) {
      changeIdx = changes.findIndex((item) => {
        const list = asRecord(item).items;
        if (!Array.isArray(list)) return false;
        const target = asRecord(list[itemIdx]);
        return Object.prototype.hasOwnProperty.call(target, firstField);
      });
      if (changeIdx < 0) {
        changeIdx = changes.findIndex((item) => {
          const list = asRecord(item).items;
          return Array.isArray(list) && list.some((row) => Object.prototype.hasOwnProperty.call(asRecord(row), firstField));
        });
      }
    }
    if (changeIdx < 0) {
      changeIdx = Math.max(
        0,
        changes.findIndex((item) => Array.isArray(asRecord(item).items)),
      );
    }
    const suffix = firstField && /^[a-zA-Z0-9_-]+$/.test(firstField) ? `.${firstField}` : "";
    return sanitizeReasonPath(`changes[${changeIdx}].items[${itemIdx}]${suffix}`);
  }

  if (code === "empty_proposal") {
    for (let i = 0; i < changes.length; i++) {
      const entry = asRecord(changes[i]);
      const hasRemoved = Array.isArray(entry.removed_ids) && entry.removed_ids.some((id) => String(id ?? "").trim());
      if (entry.fields !== undefined) {
        const bag = asRecord(entry.fields);
        const keys = Object.keys(bag);
        const emptyKeys = keys.filter((k) => !String(bag[k] ?? "").trim());
        if (!keys.length || emptyKeys.length === keys.length) {
          return sanitizeReasonPath(`changes[${i}].fields`);
        }
      }
      if (entry.items !== undefined) {
        const list = Array.isArray(entry.items) ? entry.items : [];
        if (!hasRemoved && (!list.length || !hasNonEmptyItemContent(list))) {
          return sanitizeReasonPath(`changes[${i}].items`);
        }
      }
      if (entry.fields === undefined && entry.items === undefined && !hasRemoved) {
        return sanitizeReasonPath(`changes[${i}]`);
      }
    }
    return sanitizeReasonPath("changes[0]");
  }

  if (code === "unsupported_section") {
    const secMatch = reason.match(/不支持修改的简历模块：([^\s（(]+)/);
    const badSection = secMatch?.[1]?.trim();
    const changeIdx = badSection
      ? Math.max(
          0,
          changes.findIndex((item) => String(asRecord(item).section ?? "").trim() === badSection),
        )
      : 0;
    return sanitizeReasonPath(`changes[${changeIdx}].section`);
  }

  return sanitizeReasonPath("changes");
}

export interface ToolFailureDiagnosis {
  reasonCode: ToolReasonCode;
  reasonPath: string | null;
  reasonChars: number;
}

/**
 * 把工具失败详情归一成 L1 枚举与结构路径（不含原文、不含字段值）。
 * 覆盖后端校验失败、本地短路分支与工具抛错三种入口。
 */
export function classifyToolFailure(input: {
  toolName: string;
  result: unknown;
  isError: boolean;
  args?: unknown;
}): ToolFailureDiagnosis {
  const res = asRecord(input.result);
  const details = asRecord(res.details);
  const content = Array.isArray(res.content) ? res.content : [];
  const firstTextItem = content.find((item) => asRecord(item).type === "text" && typeof asRecord(item).text === "string");
  const fallbackText = typeof firstTextItem === "object" && firstTextItem ? String(asRecord(firstTextItem).text ?? "") : "";
  const rawReason = typeof details.reason === "string" && details.reason.trim() ? details.reason.trim() : fallbackText.trim();
  const reasonChars = rawReason.length;

  const explicitCode = typeof details.reason_code === "string" ? details.reason_code.trim() : "";
  const explicitPath = sanitizeReasonPath(details.reason_path);
  if (ALLOWED_REASON_CODES.has(explicitCode as ToolReasonCode)) {
    const code = explicitCode as ToolReasonCode;
    return {
      reasonCode: code,
      reasonPath:
        explicitPath ??
        (input.toolName === "update_resume" ? inferUpdateResumePath(input.args, rawReason, code) : null),
      reasonChars,
    };
  }

  let reasonCode: ToolReasonCode = "unknown";
  const lower = rawReason.toLowerCase();
  if (
    rawReason.includes("未提供需要修改的模块内容") ||
    rawReason.includes("未提供需要修改的内容") ||
    rawReason.includes("没有需要写入的内容") ||
    rawReason.includes("没有要保存的内容") ||
    rawReason.includes("没有可保存的信息")
  ) {
    reasonCode = "empty_proposal";
  } else if (rawReason.includes("没有生成实际内容变化") || rawReason.includes("没有产生实际内容变化")) {
    reasonCode = "no_effective_change";
  } else if (rawReason.includes("不支持的字段")) {
    reasonCode = "unknown_field";
  } else if (rawReason.includes("不支持修改的简历模块")) {
    reasonCode = "unsupported_section";
  } else if (rawReason.includes("非法的修改提案")) {
    reasonCode = "invalid_proposal";
  } else if (rawReason.includes("missing_session") || rawReason.includes("缺少会话标识")) {
    reasonCode = "missing_session";
  } else if (rawReason.includes("不存在") || rawReason.includes("找不到") || lower.includes("not found")) {
    reasonCode = "id_not_found";
  } else if (rawReason.includes("超时") || lower.includes("timeout") || lower.includes("abort")) {
    reasonCode = "timeout";
  } else if (
    rawReason.includes("无法连接") ||
    lower.includes("econnrefused") ||
    lower.includes("fetch failed") ||
    lower.includes("network")
  ) {
    reasonCode = "network_error";
  } else if (rawReason.includes("状态码") || /\bhttp\s*[45]\d\d\b/i.test(rawReason)) {
    reasonCode = "http_error";
  } else if (
    rawReason.includes("类型") ||
    rawReason.includes("格式") ||
    lower.includes("invalid_type") ||
    lower.includes("validation failed") ||
    lower.includes("expected ")
  ) {
    reasonCode = "type_mismatch";
  } else if (input.isError) {
    reasonCode = "tool_exception";
  }

  const inferredPath =
    explicitPath ??
    (input.toolName === "update_resume" ? inferUpdateResumePath(input.args, rawReason, reasonCode) : null);

  return { reasonCode, reasonPath: inferredPath, reasonChars };
}

/** 回合级客观任务状态：不把“没报错”当成功，待用户确认与纯咨询回合保持 null。 */
export function computeTaskSuccess(input: {
  outcome: "ok" | "failed";
  toolResults: Array<{ name?: string; ok?: boolean }>;
  hasProposal: boolean;
}): { taskSuccess: boolean | null; taskSuccessBasis: TaskSuccessBasis } {
  if (input.outcome === "failed") {
    return { taskSuccess: false, taskSuccessBasis: "turn_error" };
  }
  const total = input.toolResults.length;
  if (total === 0) {
    return { taskSuccess: null, taskSuccessBasis: "no_tool_call" };
  }
  const failed = input.toolResults.filter((item) => item.ok === false).length;
  if (failed === total) {
    return { taskSuccess: false, taskSuccessBasis: "all_tools_failed" };
  }
  // 仅当存在未在后续同类工具调用中自愈恢复的失败、且回合未产出待确认提案时，才记为 tool_failed。
  const hasUnrecoveredFailure = input.toolResults.some((item, idx) => {
    if (item.ok !== false) return false;
    const later = input.toolResults.slice(idx + 1);
    if (item.name) {
      return !later.some((next) => next.name === item.name && next.ok === true);
    }
    return !later.some((next) => next.ok === true);
  });
  if (hasUnrecoveredFailure && !input.hasProposal) {
    return { taskSuccess: false, taskSuccessBasis: "tool_failed" };
  }
  if (input.hasProposal) {
    return { taskSuccess: null, taskSuccessBasis: "awaiting_decision" };
  }
  return { taskSuccess: null, taskSuccessBasis: "unknown" };
}

function sumUsage(usage: ModelUsage[]): { input: number; output: number; cache_read: number } {
  return usage.reduce(
    (acc, entry) => ({
      input: acc.input + (entry.input_tokens || 0),
      output: acc.output + (entry.output_tokens || 0),
      cache_read: acc.cache_read + (entry.cache_read_tokens || 0),
    }),
    { input: 0, output: 0, cache_read: 0 },
  );
}

export function createTurnTrace(meta: TraceMeta, startedAt = Date.now()): TurnTracer {
  const traceId = randomUUID();
  const events: TraceEvent[] = [];
  let finished: TurnTracePayload | null = null;
  let activeProvider = meta.model.provider;
  let activeModel = meta.model.model;

  const push = (type: TraceEventType, fields: Record<string, unknown>): void => {
    const now = Date.now();
    events.push({
      v: TRACE_SCHEMA_VERSION,
      seq: events.length,
      type,
      trace_id: traceId,
      ts: now,
      t_ms: now - startedAt,
      ...fields,
    });
  };

  push("turn_start", {
    turn_id: meta.turn_id,
    session_id: meta.session_id,
    resume_id: meta.resume_id,
    user_ref: `u:${meta.user_id}`,
    trigger: meta.trigger,
    skill: meta.skill,
    versions: meta.versions,
    model: meta.model,
    context: meta.context,
    input: meta.input,
  });

  return {
    traceId,
    toolCall({ callId, name, args }) {
      push("tool_call", { call_id: callId, name, args_digest: argsDigest(name, args), args_ref: null });
    },
    toolResult({ callId, name, ok, category, durationMs, reasonChars, reasonCode, reasonPath, skillId }) {
      const safePath = sanitizeReasonPath(reasonPath);
      const safeSkillId = ok ? sanitizeSkillId(skillId) : null;
      push("tool_result", {
        call_id: callId,
        name,
        ok,
        category: category ?? null,
        reason_chars: reasonChars ?? 0,
        ...(!ok || reasonCode ? { reason_code: reasonCode ?? "unknown" } : {}),
        ...(safePath ? { reason_path: safePath } : {}),
        ...(safeSkillId ? { skill_id: safeSkillId } : {}),
        ...(durationMs !== undefined ? { duration_ms: durationMs } : {}),
      });
    },
    setModel(provider, model) {
      activeProvider = provider;
      activeModel = model;
      const start = events[0];
      if (start?.type === "turn_start") {
        const current = (start.model ?? {}) as Record<string, unknown>;
        start.model = { ...current, provider, model };
      }
      // 同步更新已生成的终态快照。
      if (finished) finished.model = `${provider}/${model}`;
    },
    end({ outcome, error, timing, usage, replyChars, steps, taskSuccess, taskSuccessBasis }) {
      const resolvedTaskSuccess = taskSuccess !== undefined ? taskSuccess : outcome === "failed" ? false : null;
      const resolvedBasis: TaskSuccessBasis =
        taskSuccessBasis ?? (outcome === "failed" ? "turn_error" : steps.tool_calls === 0 ? "no_tool_call" : "unknown");
      push("turn_end", {
        outcome,
        task_success: resolvedTaskSuccess,
        task_success_basis: resolvedBasis,
        ...(error ? { error: { message: error.slice(0, 400) } } : {}),
        timing: timing ?? null,
        usage: sumUsage(usage ?? []),
        reply_chars: replyChars,
        steps,
      });
      finished = {
        trace_id: traceId,
        turn_id: meta.turn_id,
        session_id: meta.session_id,
        user_id: meta.user_id,
        resume_id: meta.resume_id,
        outcome,
        model: `${activeProvider}/${activeModel}`,
        prompt_versions: meta.versions,
        events: events.map((event) => ({ ...event })),
      };
    },
    snapshot() {
      return finished;
    },
  };
}

export interface TraceReportDeps {
  fetch: typeof globalThis.fetch;
  fastapiBaseUrl: string;
  serviceToken: string;
  turnTicket: string;
  requestId?: string;
}

const MAX_ATTEMPTS = 2;
const RETRY_DELAY_MS = 200;

// 轨迹属分析数据，仅做一次轻重试，避免放大后端压力。
export async function reportTrace(deps: TraceReportDeps, payload: TurnTracePayload): Promise<boolean> {
  const url = `${deps.fastapiBaseUrl.replace(/\/+$/, "")}/api/ai/service/trace`;
  for (let attempt = 0; attempt < MAX_ATTEMPTS; attempt++) {
    let resp: Response;
    try {
      resp = await deps.fetch(url, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-ai-service-token": deps.serviceToken,
          "x-turn-ticket": deps.turnTicket,
          ...(deps.requestId ? { "x-request-id": deps.requestId } : {}),
        },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(5_000),
      });
    } catch (err) {
      if (attempt === MAX_ATTEMPTS - 1) {
        console.error(
          `[vitaflow-ai] trace report dropped (${payload.trace_id}):`,
          err instanceof Error ? err.message : String(err),
        );
        return false;
      }
      await new Promise((resolve) => setTimeout(resolve, RETRY_DELAY_MS));
      continue;
    }
    if (resp.ok) return true;
    // 4xx 是形状/鉴权问题，重试只会得到同样的拒绝。
    if (resp.status !== 429 && resp.status < 500) {
      console.error(`[vitaflow-ai] trace report rejected (status ${resp.status}, trace ${payload.trace_id})`);
      return false;
    }
    if (attempt === MAX_ATTEMPTS - 1) {
      console.error(`[vitaflow-ai] trace report failed after ${MAX_ATTEMPTS} attempts (status ${resp.status})`);
      return false;
    }
    await new Promise((resolve) => setTimeout(resolve, RETRY_DELAY_MS));
  }
  return false;
}
