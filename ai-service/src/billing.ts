// 全链路唯一的重试点（避免多层重试相乘放大流量）；全部失败时输出 RECONCILE 结构化日志供人工补账。
import type { TurnTiming } from "./agent.js";
import type { ToolQualityStep } from "./tools/labels.js";
import type { ModelUsage } from "./usage.js";

export interface UsageReportDeps {
  fetch: typeof globalThis.fetch;
  fastapiBaseUrl: string;
  serviceToken: string;
  /** 回合票据：绑定用户与回合身份，缺失即 401。 */
  turnTicket: string;
  requestId?: string;
}

export interface UsageReportPayload {
  user_id: number;
  resume_id: number;
  /** 被回复的用户消息 id，后端作为计费幂等键避免重试重复扣点。 */
  turn_id?: number;
  usage: ModelUsage[];
  feature?: string;
  tool_calls?: number;
  tool_quality?: ToolQualityStep[];
  turn_timing?: TurnTiming;
  status?: "failed";
  error_message?: string;
  /** 路由解析前的原始引用（如 group/x），供后端按组策略结算。 */
  requested_ref?: string;
}

const MAX_ATTEMPTS = 3;
const BASE_BACKOFF_MS = 300;

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const MAX_RETRY_AFTER_MS = 10_000;

function backoffMs(attempt: number, retryAfterHeader: string | null): number {
  const retryAfterSeconds = retryAfterHeader ? Number(retryAfterHeader) : NaN;
  if (Number.isFinite(retryAfterSeconds) && retryAfterSeconds >= 0) {
    return Math.min(retryAfterSeconds * 1000, MAX_RETRY_AFTER_MS);
  }
  return BASE_BACKOFF_MS * 2 ** attempt + Math.floor(Math.random() * 150);
}

function retryableStatus(status: number): boolean {
  return status === 429 || status >= 500;
}

function usageSummary(usage: ModelUsage[]): string {
  return usage
    .map((entry) => `${entry.provider}/${entry.model}:in=${entry.input_tokens},out=${entry.output_tokens},total=${entry.total_tokens}`)
    .join(";");
}

export interface UsageReportEntry {
  model_ref?: string;
  points_used?: number;
  tokens_used?: number;
  billing_mode?: string;
  billed?: boolean;
  error?: string;
}

export interface UsageReportResult {
  ok: boolean;
  entries: UsageReportEntry[];
}

export interface TurnBillingSummary {
  points_used: number;
  tokens_used: number;
  input_tokens: number;
  output_tokens: number;
  billing_mode: "platform" | "byok";
}

function isSettledEntry(entry: UsageReportEntry): boolean {
  if (!entry || typeof entry !== "object") return false;
  if (entry.error) return false;
  if (entry.billing_mode === "byok") return true;
  return entry.billed === true;
}

export function summarizeTurnBilling(usage: ModelUsage[], entries: UsageReportEntry[]): TurnBillingSummary | null {
  // 无有效结算条目或存在扣费失败（HTTP 200 但 billed=false/error）时不推送假 0 点账单。
  if (!entries.length || !entries.every(isSettledEntry)) return null;

  let pointsUsed = 0;
  let entryTokensUsed = 0;
  for (const entry of entries) {
    const val = Number(entry.points_used ?? 0);
    if (Number.isFinite(val)) pointsUsed += val;
    const tok = Number(entry.tokens_used ?? 0);
    if (Number.isFinite(tok) && tok > 0) entryTokensUsed += Math.round(tok);
  }
  let inputTokens = 0;
  let outputTokens = 0;
  for (const item of usage) {
    inputTokens += Number(item.input_tokens || 0);
    outputTokens += Number(item.output_tokens || 0);
  }
  const hasPlatformEntry = entries.some((entry) => entry.billing_mode === "platform");
  const hasByokEntry = entries.some((entry) => entry.billing_mode === "byok");
  const allUsageByok = usage.length > 0 && usage.every((item) => item.provider.toLowerCase().startsWith("byok-"));
  const billingMode: "platform" | "byok" = hasPlatformEntry
    ? "platform"
    : hasByokEntry || allUsageByok
      ? "byok"
      : "platform";
  return {
    points_used: Math.round(pointsUsed * 100) / 100,
    // 优先使用后端结算返回的 tokens_used，兜底用 input + output，与后端 build_token_usage 口径保持一致。
    tokens_used: entryTokensUsed > 0 ? entryTokensUsed : inputTokens + outputTokens,
    input_tokens: inputTokens,
    output_tokens: outputTokens,
    billing_mode: billingMode,
  };
}

async function parseUsageEntries(resp: Response): Promise<UsageReportEntry[]> {
  try {
    const body = (await resp.json()) as { code?: unknown; data?: { entries?: unknown }; entries?: unknown } | null;
    if (typeof body?.code === "number" && body.code !== 200) return [];
    const raw = body?.data?.entries ?? body?.entries;
    return Array.isArray(raw) ? (raw as UsageReportEntry[]) : [];
  } catch {
    return [];
  }
}

export async function reportUsageWithResult(deps: UsageReportDeps, payload: UsageReportPayload): Promise<UsageReportResult> {
  const url = `${deps.fastapiBaseUrl.replace(/\/+$/, "")}/api/ai/service/usage`;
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
        // 对话流已发完，限定超时避免挂起占住请求收尾。
        signal: AbortSignal.timeout(10_000),
      });
    } catch (err) {
      if (attempt === MAX_ATTEMPTS - 1) {
        console.error(
          `[vitaflow-ai] RECONCILE usage report unreachable after ${MAX_ATTEMPTS} attempts:`,
          JSON.stringify({ user_id: payload.user_id, resume_id: payload.resume_id, turn_id: payload.turn_id, feature: payload.feature, usage: usageSummary(payload.usage), error: String(err) }),
        );
        return { ok: false, entries: [] };
      }
      await delay(backoffMs(attempt, null));
      continue;
    }
    if (resp.ok) {
      return { ok: true, entries: await parseUsageEntries(resp) };
    }
    // 4xx 属鉴权或结构错误，重试无意义，直接放弃。
    if (!retryableStatus(resp.status)) {
      console.error(`[vitaflow-ai] usage report rejected by FastAPI (status ${resp.status})`);
      return { ok: false, entries: [] };
    }
    if (attempt === MAX_ATTEMPTS - 1) {
      console.error(
        `[vitaflow-ai] RECONCILE usage report failed after ${MAX_ATTEMPTS} attempts (last status ${resp.status}):`,
        JSON.stringify({ user_id: payload.user_id, resume_id: payload.resume_id, turn_id: payload.turn_id, feature: payload.feature, usage: usageSummary(payload.usage) }),
      );
      return { ok: false, entries: [] };
    }
    await delay(backoffMs(attempt, resp.headers.get("retry-after")));
  }
  return { ok: false, entries: [] };
}

export async function reportUsage(deps: UsageReportDeps, payload: UsageReportPayload): Promise<boolean> {
  const result = await reportUsageWithResult(deps, payload);
  return result.ok;
}
