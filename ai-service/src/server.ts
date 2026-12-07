import "dotenv/config";
import { installCachedLookup } from "./dns-lookup.js";
import { installOutboundFetchGuard } from "./ssrf.js";
// 必须在任何出站请求发生前挂载，拦截 DNS 解析与 BYOK 302 跳转内网。
installCachedLookup();
installOutboundFetchGuard();
import { join } from "node:path";
import { createHash, timingSafeEqual } from "node:crypto";
import express from "express";
import type { ImageContent } from "@earendil-works/pi-ai/compat";
import { modelEffortOf, readCatalog } from "./catalog.js";
import { runChat, runTask, type ChatRuntime } from "./agent.js";
import { reportUsage, reportUsageWithResult, summarizeTurnBilling } from "./billing.js";
import { runHandler, sendEvent, sendKeepalive } from "./httpErrors.js";
import { loadConfig } from "./config.js";
import { createFauxRuntime } from "./faux.js";
import { appendSkillsToPrompt, buildContextPrompt, DEFAULT_SYSTEM_PROMPT, parseSkills, type AiServiceContext } from "./prompt.js";
import { registerCatalogRoutes } from "./routes/catalog.js";
import { noteRoutingFailure, noteRoutingSuccess, resolveRoutingGroup } from "./router.js";
import { acquireByokLease, createRealRuntime, parseByokOverride, registerByokModel, type ThinkingLevelSetting } from "./real.js";
import { appendSkillPrompt, extractSkillCommand, skillPromptBlock } from "./skills.js";
import { buildTaskPrompts, isTaskType, TASK_TYPES } from "./taskPrompts.js";
import { createTurnTrace, reportTrace, versionTag, type TraceMeta } from "./trace.js";

const config = loadConfig();
const AGENT_DIR = join(process.cwd(), ".pi-agent");
const app = express();
const TOKEN_HEADERS = ["authorization", "x-ai-service-token"] as const;
const REQUEST_ID_RE = /^[A-Za-z0-9._-]{1,64}$/;
const activeStreamControllers = new Set<AbortController>();
const inFlightHandlers = new Set<Promise<unknown>>();

function extractRequestId(req: express.Request): string | undefined {
  const raw = req.headers["x-request-id"];
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim();
  return REQUEST_ID_RE.test(trimmed) ? trimmed : undefined;
}

function trackInFlight<T>(task: Promise<T>): Promise<T> {
  inFlightHandlers.add(task);
  return task.finally(() => {
    inFlightHandlers.delete(task);
  });
}

function tokenMatches(provided: string | undefined): boolean {
  const expected = config.serviceToken.trim();
  const supplied = (provided || "").trim();
  if (!expected || !supplied) return false;
  // 哈希到固定 32 字节再常量时间比对，避免长度时序泄漏。
  const a = createHash("sha256").update(supplied).digest();
  const b = createHash("sha256").update(expected).digest();
  return timingSafeEqual(a, b);
}

function authorize(req: express.Request): boolean {
  for (const header of TOKEN_HEADERS) {
    const value = req.headers[header];
    if (typeof value === "string") {
      const candidate = header === "authorization" && value.toLowerCase().startsWith("bearer ")
        ? value.slice("bearer ".length)
        : value;
      if (tokenMatches(candidate)) return true;
    }
  }
  return false;
}

app.use((req, res, next) => {
  const reqId = extractRequestId(req);
  if (reqId) {
    res.setHeader("X-Request-ID", reqId);
  }
  next();
});

// 必须在 express.json 之前鉴权，防止未授权方触发 32MB 请求体解析。
app.use("/v1", (req, res, next) => {
  if (!authorize(req)) {
    res.status(401).json({ type: "error", message: "未授权：需要有效的服务令牌" });
    return;
  }
  next();
});

app.use(express.json({ limit: config.bodyLimitBytes }));

function parseImages(value: unknown): ImageContent[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const images = value
    .filter((item) => item && typeof item === "object")
    .map((item) => {
      const candidate = item as { data?: unknown; mimeType?: unknown };
      if (
        typeof candidate.data !== "string" ||
        typeof candidate.mimeType !== "string" ||
        !candidate.mimeType.startsWith("image/")
      ) {
        return null;
      }
      return { type: "image" as const, data: candidate.data, mimeType: candidate.mimeType };
    })
    .filter((item): item is ImageContent => item !== null);
  return images.length ? images : undefined;
}

// 公开端点不回显 provider/mode 等部署信息。
app.get("/health", (_req, res) => {
  res.json({ status: "ok" });
});

// 供后端启动自检核对超时链与请求体上限。
app.get("/v1/contracts", (req, res) => {
  if (!authorize(req)) {
    res.status(401).json({ type: "error", message: "未授权：需要有效的服务令牌" });
    return;
  }
  res.json({
    turn_timeout_ms: config.turnTimeoutMs,
    body_limit_bytes: config.bodyLimitBytes,
    provider: config.provider,
  });
});

async function resolveGroupRef(
  turnRuntime: ChatRuntime,
  res: express.Response,
  modelRef: string,
  sessionId?: number,
): Promise<string | null> {
  if (turnRuntime.kind !== "real") {
    res.status(400).json({ type: "error", message: "faux 模式不支持路由组" });
    return null;
  }
  const catalog = await readCatalog(AGENT_DIR);
  const resolved = resolveRoutingGroup(catalog, turnRuntime, modelRef, sessionId);
  if (resolved.error || !resolved.ref) {
    res.status(400).json({ type: "error", message: resolved.error ?? "路由组解析失败" });
    return null;
  }
  return resolved.ref;
}

interface ResolvedTurnModel {
  modelRef?: string;
  requestedRef?: string;
  byokActive: boolean;
  thinkingLevel?: ThinkingLevelSetting;
  releaseByokLease: () => void;
}

async function resolveTurnModel(
  turnRuntime: ChatRuntime,
  req: express.Request,
  res: express.Response,
  sessionId?: number,
): Promise<ResolvedTurnModel | null> {
  let modelRef = typeof req.body?.model === "string" && req.body.model.trim() ? req.body.model.trim() : undefined;
  let requestedRef: string | undefined;
  let thinkingLevel: ThinkingLevelSetting | undefined;
  let releaseByokLease: () => void = () => {};

  const rawOverride = req.body?.model_override;
  const hasOverride = rawOverride !== undefined && rawOverride !== null;
  const byok = hasOverride ? parseByokOverride(rawOverride) : undefined;
  if (hasOverride && !byok) {
    // 明确拒绝残缺的 BYOK 配置，绝不静默回退到平台模型消耗平台额度。
    res.status(400).json({ type: "error", message: "自定义模型配置不完整（缺少模型名、接入地址或 API Key）" });
    return null;
  }
  if (byok && turnRuntime.kind === "real") {
    const resolved = await registerByokModel(turnRuntime, byok);
    if (resolved.error) {
      res.status(400).json({ type: "error", message: resolved.error });
      return null;
    }
    modelRef = resolved.modelRef;
    thinkingLevel = resolved.thinkingLevel;
    releaseByokLease = acquireByokLease(turnRuntime, modelRef);
  } else if (modelRef?.startsWith("group/")) {
    const memberRef = await resolveGroupRef(turnRuntime, res, modelRef, sessionId);
    if (!memberRef) return null;
    requestedRef = modelRef;
    modelRef = memberRef;
  }

  return {
    modelRef,
    requestedRef,
    byokActive: Boolean(byok),
    thinkingLevel,
    releaseByokLease,
  };
}

const SSE_KEEPALIVE_MS = 15_000;

function beginSseStream(res: express.Response): { controller: AbortController; stopHeartbeat: () => void } {
  res.status(200);
  res.setHeader("Content-Type", "text/event-stream; charset=utf-8");
  res.setHeader("Cache-Control", "no-cache, no-transform");
  res.setHeader("X-Accel-Buffering", "no");
  res.flushHeaders();

  const controller = new AbortController();
  activeStreamControllers.add(controller);
  let heartbeatTimer: NodeJS.Timeout | undefined;
  const stopHeartbeat = () => {
    activeStreamControllers.delete(controller);
    if (heartbeatTimer !== undefined) {
      clearInterval(heartbeatTimer);
      heartbeatTimer = undefined;
    }
  };
  // 推理/慢工具期间长时间无事件输出时，定期发 SSE 注释行保活，避免代理或读超时误断。
  heartbeatTimer = setInterval(() => {
    if (!sendKeepalive(res)) stopHeartbeat();
  }, SSE_KEEPALIVE_MS);
  heartbeatTimer.unref();

  // Node 22 在 res.end() 正常结束后也会触发 close，仅未写完时视为客户端断开。
  res.on("close", () => {
    stopHeartbeat();
    if (!res.writableFinished) controller.abort("client_disconnect");
  });
  return { controller, stopHeartbeat };
}

async function platformThinkingLevel(modelRef: string): Promise<ThinkingLevelSetting | undefined> {
  try {
    const catalog = await readCatalog(AGENT_DIR);
    const effort = modelEffortOf(catalog, modelRef);
    return effort && effort !== "auto" ? effort : undefined;
  } catch (err) {
    console.error("[vitaflow-ai] 读取模型推理强度失败：", err);
    return undefined;
  }
}

let rebuildChain: Promise<void> = Promise.resolve();

// 串行化热更新，避免并发改目录导致旧快照覆盖新快照。
async function rebuildRuntime(): Promise<void> {
  if (config.provider !== "real") return;
  const run = rebuildChain.then(async () => {
    runtime = await createRealRuntime(AGENT_DIR);
  });
  rebuildChain = run.then(
    () => undefined,
    () => undefined,
  );
  await run;
}

registerCatalogRoutes(app, { config, agentDir: AGENT_DIR, authorize, rebuildRuntime });

async function handleChat(req: express.Request, res: express.Response): Promise<void> {
  console.log(`[vitaflow-ai] chat request received`);
  if (!authorize(req)) {
    res.status(401).json({ type: "error", message: "未授权：需要有效的服务令牌" });
    return;
  }

  const message = typeof req.body?.message === "string" ? req.body.message.trim() : "";
  const images = parseImages(req.body?.images);
  if (!message) {
    res.status(400).json({ type: "error", message: "message 不能为空" });
    return;
  }
  // 快照本轮 runtime，避免目录热更新在 await 间隙替换全局实例导致 BYOK 注册丢失。
  const turnRuntime = runtime;
  const sessionId = Number.isInteger(req.body?.session_id) ? (req.body.session_id as number) : null;
  const resolvedModel = await resolveTurnModel(turnRuntime, req, res, sessionId ?? undefined);
  if (!resolvedModel) return;
  const { modelRef, requestedRef, byokActive, releaseByokLease } = resolvedModel;
  let { thinkingLevel } = resolvedModel;
  let stopHeartbeat = () => {};
  try {
  if (!byokActive && !thinkingLevel && turnRuntime.kind === "real" && modelRef) {
    thinkingLevel = await platformThinkingLevel(modelRef);
  }
  const requestId = extractRequestId(req);
  console.log(`[vitaflow-ai] req_id=${requestId ?? "-"} model=${modelRef ?? "-"} thinking=${thinkingLevel ?? "default"}`);
  const context: AiServiceContext | null =
    typeof req.body?.context === "object" && req.body.context !== null ? req.body.context : null;
  const userId = Number.isInteger(req.body?.user_id) ? req.body.user_id : 0;
  const resumeId = Number.isInteger(req.body?.resume_id) ? req.body.resume_id : 0;
  const turnTicket = typeof req.body?.turn_ticket === "string" ? req.body.turn_ticket : "";
  const skillCommand = extractSkillCommand(message);
  const userMessage = skillCommand ? skillCommand.args || skillCommand.skill.ask : message;
  const skills = parseSkills(req.body?.skills);
  // 技能正文与写作偏好通过 options 交给 buildContextPrompt 排序，确保字段结构排在其前。
  const overridePrompt =
    typeof req.body?.system_prompt === "string" && req.body.system_prompt.trim() ? req.body.system_prompt : "";
  const systemPrompt = overridePrompt
    ? appendSkillsToPrompt(
        skillCommand ? appendSkillPrompt(overridePrompt, skillCommand.skill) : overridePrompt,
        skills,
      )
    : buildContextPrompt(DEFAULT_SYSTEM_PROMPT, context, {
        skills,
        skillBody: skillCommand ? skillPromptBlock(skillCommand.skill) : "",
      });

  const resumeChars = context?.resume?.data ? JSON.stringify(context.resume.data).length : 0;
  const historyTurns = Array.isArray(context?.history) ? context.history.length : 0;
  const modelRefParts = (modelRef ?? "").split("/");
  const triggerRaw = typeof req.body?.trigger === "string" ? req.body.trigger : "";
  const trigger: TraceMeta["trigger"] =
    triggerRaw === "skill_command" || triggerRaw === "free_text" || triggerRaw === "regenerate" || triggerRaw === "question_answer"
      ? triggerRaw
      : skillCommand
        ? "skill_command"
        : "free_text";
  const turnId = Number.isInteger(req.body?.turn_id) ? (req.body.turn_id as number) : null;
  const turnTrace = createTurnTrace({
    user_id: userId,
    resume_id: resumeId,
    turn_id: turnId,
    session_id: sessionId,
    trigger,
    skill: skillCommand ? { id: skillCommand.skill.id, name: skillCommand.skill.name } : null,
    versions: {
      rules: versionTag("r", overridePrompt || DEFAULT_SYSTEM_PROMPT),
      schema: versionTag("s", (context?.resume_fields ?? "").trim()),
      skill: skillCommand?.skill.id ?? null,
      prompt_chars: systemPrompt.length,
      agent: `ai-service@${process.env.npm_package_version ?? "0.1.0"}`,
    },
    model: {
      provider: turnRuntime.kind === "faux" ? "faux" : modelRefParts[0] || "unknown",
      model: turnRuntime.kind === "faux" ? turnRuntime.model?.id ?? "faux" : modelRefParts.slice(1).join("/") || "unknown",
      thinking: thinkingLevel ?? (turnRuntime.kind === "faux" ? "off" : "default"),
    },
    context: {
      resume_chars: resumeChars,
      history_turns: historyTurns,
      summary_chars: (context?.context_summary ?? "").length,
      skills_declared: skills.length,
    },
    input: { chars: userMessage.length, attachments: images?.length ?? 0 },
  });

  const stream = beginSseStream(res);
  const { controller } = stream;
  stopHeartbeat = stream.stopHeartbeat;

  const outcome = await runChat(
    {
      message: userMessage,
      systemPrompt,
      config,
      runtime: turnRuntime,
      modelRef,
      userId,
      resumeId,
      turnTicket,
      sessionId: sessionId ?? undefined,
      images,
      thinkingLevel,
      ...(skillCommand ? { skill: { id: skillCommand.skill.id, name: skillCommand.skill.name } } : {}),
      trace: turnTrace,
      requestId,
    },
    (event) => sendEvent(res, event),
    controller.signal,
  );
  const clientAborted = controller.signal.aborted && controller.signal.reason !== "server_shutdown";
  if (requestedRef && modelRef) {
    if (outcome.failed) noteRoutingFailure(modelRef);
    else noteRoutingSuccess(sessionId ?? undefined, modelRef);
  }
  const feature = skillCommand?.skill.id ?? outcome.firstSkillId ?? "chat";
  const reportDeps = {
    fetch: globalThis.fetch,
    fastapiBaseUrl: config.fastapiBaseUrl,
    serviceToken: config.serviceToken,
    turnTicket,
    requestId,
  };
  const billableUsage = outcome.usage.filter((entry) => entry.provider !== "faux");
  let usageReportPromise: Promise<void> | null = null;
  if (billableUsage.length) {
    const rawUsagePromise = reportUsageWithResult(reportDeps, {
      user_id: userId,
      resume_id: resumeId,
      turn_id: turnId ?? undefined,
      usage: billableUsage,
      feature,
      tool_calls: outcome.toolCalls,
      tool_quality: outcome.toolQuality,
      turn_timing: outcome.timing,
      requested_ref: requestedRef ?? modelRef,
    }).catch((err) => {
      console.error(`[vitaflow-ai] req_id=${requestId ?? "-"} usage report failed:`, err);
      return { ok: false, entries: [] };
    });
    // 正文 result 已先发出，仅成功回合最多等 2.5s 取回真实扣点推送 billing 事件；超时或断连立即关流，后台继续重试入账。
    if (!outcome.failed && !clientAborted && !res.writableEnded) {
      let timer: NodeJS.Timeout | undefined;
      let onAbort: (() => void) | undefined;
      const settled = await Promise.race([
        rawUsagePromise,
        new Promise<null>((resolve) => {
          timer = setTimeout(() => resolve(null), 2500);
          onAbort = () => resolve(null);
          controller.signal.addEventListener("abort", onAbort, { once: true });
        }),
      ]);
      if (timer) clearTimeout(timer);
      if (onAbort) controller.signal.removeEventListener("abort", onAbort);
      const billing = settled?.ok ? summarizeTurnBilling(billableUsage, settled.entries) : null;
      if (billing && !controller.signal.aborted && !res.writableEnded) {
        sendEvent(res, {
          type: "billing",
          data: {
            ...(turnId !== null ? { turn_id: turnId } : {}),
            ...billing,
          },
        });
      }
    }
    usageReportPromise = rawUsagePromise.then((settled) => {
      if (!settled.ok) console.error(`[vitaflow-ai] req_id=${requestId ?? "-"} usage report rejected by FastAPI`);
    });
  }
  stopHeartbeat();
  if (!res.writableEnded) res.end();
  // 整个 handleChat 已挂进 inFlightHandlers，优雅停机会等待此处轨迹与计费回调完成。
  if (usageReportPromise) {
    await usageReportPromise;
  } else if (outcome.failed && turnRuntime.kind !== "faux" && !clientAborted) {
    // 仅上报真实模型失败（含服务端停机中断）供后台统计；用户主动断连且无消耗不算模型失败。
    try {
      const ok = await reportUsage(reportDeps, {
        user_id: userId,
        resume_id: resumeId,
        turn_id: turnId ?? undefined,
        usage: [],
        feature,
        tool_calls: outcome.toolCalls,
        status: "failed",
        error_message: outcome.error,
        tool_quality: outcome.toolQuality,
        turn_timing: outcome.timing,
        requested_ref: requestedRef ?? modelRef,
      });
      if (!ok) console.error(`[vitaflow-ai] req_id=${requestId ?? "-"} failure report rejected by FastAPI`);
    } catch (err) {
      console.error(`[vitaflow-ai] req_id=${requestId ?? "-"} failure report failed:`, err);
    }
  }
  const tracePayload = turnTrace.snapshot();
  if (tracePayload) await reportTrace(reportDeps, tracePayload);
  } finally {
    stopHeartbeat();
    releaseByokLease();
  }
}

app.post("/v1/chat", (req, res) => void trackInFlight(runHandler("chat", res, () => handleChat(req, res))));

// 一次性任务不走 reportUsage 回调，usage 随 result 事件由后端同步结算。
async function handleTask(req: express.Request, res: express.Response): Promise<void> {
  if (!authorize(req)) {
    res.status(401).json({ type: "error", message: "未授权：需要有效的服务令牌" });
    return;
  }
  const task = req.body?.task;
  if (!isTaskType(task)) {
    res.status(400).json({ type: "error", message: `task 必须是 ${TASK_TYPES.join("、")}` });
    return;
  }
  const inputPayload = req.body?.input;
  if (!inputPayload || typeof inputPayload !== "object" || Array.isArray(inputPayload)) {
    res.status(400).json({ type: "error", message: "input 不能为空" });
    return;
  }
  // 快照本轮 runtime，避免目录热更新在 await 间隙替换全局实例导致 BYOK 注册丢失。
  const turnRuntime = runtime;
  const resolvedModel = await resolveTurnModel(turnRuntime, req, res);
  if (!resolvedModel) return;
  const { modelRef: taskModelRef, requestedRef: requestedTaskRef, releaseByokLease } = resolvedModel;
  let stopHeartbeat = () => {};
  try {
    const images = parseImages(req.body?.images);
    const { systemPrompt, message } = buildTaskPrompts(task, {
      ...inputPayload,
      has_images: Boolean(images?.length),
    });

    const stream = beginSseStream(res);
    const { controller } = stream;
    stopHeartbeat = stream.stopHeartbeat;

    let taskSawError = false;
    await runTask(
      { task, message, systemPrompt, config, runtime: turnRuntime, modelRef: taskModelRef, images },
      (event) => {
        if (event.type === "error") taskSawError = true;
        sendEvent(res, event);
      },
      controller.signal,
    );
    if (requestedTaskRef && taskModelRef) {
      if (taskSawError) noteRoutingFailure(taskModelRef);
      else noteRoutingSuccess(undefined, taskModelRef);
    }
    stopHeartbeat();
    res.end();
  } finally {
    stopHeartbeat();
    releaseByokLease();
  }
}

app.post("/v1/task", (req, res) => void trackInFlight(runHandler("task", res, () => handleTask(req, res))));

// 必须挂在所有路由之后：拦截 body 解析错误与同步抛错，避免 Express 回 HTML 堆栈。
app.use((err: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
  const errObj = err as { status?: number; statusCode?: number; type?: string };
  if (res.headersSent) {
    res.end();
    return;
  }
  if (errObj?.type === "entity.too.large" || errObj?.status === 413 || errObj?.statusCode === 413) {
    res.status(413).json({ type: "error", message: "请求体超过大小限制" });
    return;
  }
  if (errObj?.type === "entity.parse.failed" || errObj?.status === 400 || errObj?.statusCode === 400) {
    res.status(400).json({ type: "error", message: "请求体不是合法 JSON" });
    return;
  }
  console.error("[vitaflow-ai] unhandled express error:", err);
  res.status(500).json({ type: "error", message: "AI 服务内部错误" });
});

// 未被 await 的后台拒绝只记日志不退出，避免中断同进程内其他在途回合。
process.on("unhandledRejection", (reason) => {
  console.error("[vitaflow-ai] unhandled promise rejection:", reason);
});

process.on("uncaughtException", (err) => {
  console.error("[vitaflow-ai] uncaught exception, shutting down:", err);
  process.exit(1);
});

let runtime: ChatRuntime;

async function main() {
  runtime = config.provider === "real" ? await createRealRuntime(AGENT_DIR) : await createFauxRuntime();
  const server = app.listen(config.port, () => {
    console.log(`[vitaflow-ai] listening on :${config.port} provider=${config.provider}`);
  });
  let shuttingDown = false;
  const shutdown = (sig: string) => {
    if (shuttingDown) return;
    shuttingDown = true;
    console.log(
      `[vitaflow-ai] received ${sig}, closing gracefully (activeStreams=${activeStreamControllers.size}, inFlight=${inFlightHandlers.size})...`,
    );
    const forceTimer = setTimeout(() => {
      console.error("[vitaflow-ai] graceful shutdown timed out after 15s, forcing exit");
      process.exit(1);
    }, 15_000);
    forceTimer.unref();

    // 标明服务端停机原因：避免 runChat 把停机掐断误判成用户主动取消而扣费。
    for (const ctrl of [...activeStreamControllers]) {
      ctrl.abort("server_shutdown");
    }
    const closePromise = new Promise<void>((resolve) => {
      server.close(() => resolve());
    });
    // 立即释放空闲 Keep-Alive 长连接，避免 server.close 被连接池干等至 15s 强杀。
    if (typeof server.closeIdleConnections === "function") {
      server.closeIdleConnections();
    }
    void (async () => {
      // 等整条处理链路（含 res.end 之后的计费/轨迹回调）全部排空，避免 server.close 先触发丢账。
      while (inFlightHandlers.size > 0) {
        await Promise.allSettled([...inFlightHandlers]);
      }
      await closePromise;
      clearTimeout(forceTimer);
      process.exit(0);
    })();
  };
  process.on("SIGTERM", () => shutdown("SIGTERM"));
  process.on("SIGINT", () => shutdown("SIGINT"));
}

main().catch((err) => {
  console.error("[vitaflow-ai] failed to start:", err);
  process.exit(1);
});
