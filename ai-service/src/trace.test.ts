import test from "node:test";
import assert from "node:assert/strict";
import {
  argsDigest,
  classifyToolFailure,
  computeTaskSuccess,
  createTurnTrace,
  reportTrace,
  sanitizeReasonPath,
  sanitizeSkillId,
  versionTag,
  type TraceMeta,
} from "./trace.js";

const meta: TraceMeta = {
  user_id: 7,
  resume_id: 42,
  turn_id: 123,
  session_id: 9,
  trigger: "free_text",
  skill: null,
  versions: { rules: "r0000000000", schema: "s1111111111", skill: null, prompt_chars: 6377, agent: "ai-service@test" },
  model: { provider: "deepseek", model: "deepseek-v4-flash", thinking: "off" },
  context: { resume_chars: 5292, history_turns: 6, summary_chars: 0, skills_declared: 2 },
  input: { chars: 22, attachments: 0 },
};

test("versionTag is stable, prefixed and text-sensitive", () => {
  assert.equal(versionTag("r", "abc"), versionTag("r", "abc"));
  assert.notEqual(versionTag("r", "abc"), versionTag("r", "abd"));
  assert.notEqual(versionTag("r", "abc"), versionTag("s", "abc"), "rules 与 schema 必须能区分");
  assert.match(versionTag("s", "abc"), /^s[0-9a-f]{10}$/);
});

test("argsDigest summarises update_resume without leaking any content", () => {
  const digest = argsDigest("update_resume", {
    changes: [
      { section: "basics", fields: { name: "张三", phone: "13800000000" } },
      { section: "work", items: [{ id: "w1", company: "某公司" }, { company: "另一家" }] },
      { section: "work", removed_ids: ["w9"] },
    ],
    from_library: [11, 12],
  });

  assert.deepEqual(digest.sections, ["basics", "work"], "同模块出现两次只记一次");
  assert.equal(digest.items, 2);
  assert.equal(digest.fields, 2);
  assert.equal(digest.removed, 1);
  assert.equal(digest.from_library, 2);
  assert.ok(digest.args_chars > 0);
  assert.deepEqual(digest.keys, ["changes", "from_library"]);

  const serialized = JSON.stringify(digest);
  assert.ok(!serialized.includes("张三"), "轨迹里不能出现简历内容");
  assert.ok(!serialized.includes("某公司"));
});

test("argsDigest distinguishes new library items from updates", () => {
  const digest = argsDigest("save_library", {
    items: [{ payload: { title: "新项目" } }, { id: 8, payload: { title: "旧项目" } }],
  });
  assert.equal(digest.items, 2);
  assert.equal(digest.from_library, 1, "带 id 的才是更新已有条目");
});

test("argsDigest covers the remaining tools", () => {
  assert.equal(argsDigest("search_library", { query: "字节跳动", kind: "work", limit: 3 }).query_chars, 4);
  assert.equal(argsDigest("search_library", { query: "字节跳动", kind: "work", limit: 3 }).kind, "work");
  assert.equal(argsDigest("web_search", { query: "行业薪酬", count: 5 }).count, 5);
  assert.equal(argsDigest("ask_user", { questions: [{ question: "a" }, { question: "b" }] }).questions, 2);
  assert.equal(argsDigest("use_skill", { name: "诊断" }).skill, "诊断");
  assert.deepEqual(
    argsDigest("inspect_resumes", { action: "list_resumes", query: "后端", limit: 5 }),
    {
      keys: ["action", "limit", "query"],
      args_chars: JSON.stringify({ action: "list_resumes", query: "后端", limit: 5 }).length,
      kind: "list_resumes",
      query_chars: 2,
      count: 5,
    },
  );
  const styleDigest = argsDigest("update_resume", {
    meta: { title: "新标题" },
    style: { template_id: "tech", fit_one_page: true },
  });
  assert.deepEqual(styleDigest.sections, ["meta", "style"]);
  assert.equal(styleDigest.fields, 3);
  assert.ok(!JSON.stringify(styleDigest).includes("新标题"));
  assert.deepEqual(argsDigest("unknown_tool", { x: 1 }).keys, ["x"]);
});

test("createTurnTrace emits an ordered event stream and only snapshots after end", () => {
  const trace = createTurnTrace(meta, Date.now() - 1000);

  assert.equal(trace.snapshot(), null, "没收到 turn_end 就不该落盘");

  trace.toolCall({ callId: "c1", name: "search_library", args: { query: "支付" } });
  trace.toolResult({ callId: "c1", name: "search_library", ok: true, durationMs: 820 });
  trace.end({
    outcome: "ok",
    timing: { first_token_ms: 537, tool_ms: 820, total_ms: 4200 },
    usage: [
      { provider: "deepseek", model: "m", requests: 2, input_tokens: 6000, output_tokens: 300, cache_read_tokens: 2500, cache_write_tokens: 0, total_tokens: 6300 },
      { provider: "deepseek", model: "m", requests: 1, input_tokens: 100, output_tokens: 20, cache_read_tokens: 60, cache_write_tokens: 0, total_tokens: 120 },
    ],
    replyChars: 412,
    steps: { tool_calls: 1, skills: 0, thinking_chars: 0 },
  });

  const payload = trace.snapshot();
  assert.ok(payload);
  assert.equal(payload.events.length, 4);
  assert.deepEqual(payload.events.map((event) => event.type), ["turn_start", "tool_call", "tool_result", "turn_end"]);
  assert.deepEqual(payload.events.map((event) => event.seq), [0, 1, 2, 3], "seq 必须连续单调");
  assert.equal(payload.events[0].turn_id, 123);
  assert.equal((payload.events[0].versions as { rules: string }).rules, "r0000000000");

  const turnEnd = payload.events[3] as unknown as Record<string, unknown>;
  assert.equal(turnEnd.outcome, "ok");
  assert.equal(turnEnd.task_success, null);
  assert.equal(turnEnd.task_success_basis, "unknown");
  assert.equal(turnEnd.reply_chars, 412);
  assert.deepEqual(turnEnd.usage, { input: 6100, output: 320, cache_read: 2560 });
  assert.ok((payload.events[2].t_ms as number) >= (payload.events[1].t_ms as number));
});

test("classifyToolFailure maps backend and local failures into L1 reason_code without leaking values", () => {
  const emptyFields = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    args: { changes: [{ section: "basics", fields: { phone: "" } }] },
    result: { details: { ok: false, category: "business", reason: "未提供需要修改的模块内容" } },
  });
  assert.equal(emptyFields.reasonCode, "empty_proposal");
  assert.equal(emptyFields.reasonPath, "changes[0].fields");
  assert.equal(emptyFields.reasonChars, "未提供需要修改的模块内容".length);

  const unknownField = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    args: { changes: [{ section: "work", items: [{ company_name: "某机密公司" }] }] },
    result: {
      details: {
        ok: false,
        category: "validation",
        reason: "第 1 条记录包含不支持的字段：company_name（该模块支持的字段：company, description）",
      },
    },
  });
  assert.equal(unknownField.reasonCode, "unknown_field");
  assert.equal(unknownField.reasonPath, "changes[0].items[0].company_name");
  assert.ok(!JSON.stringify(unknownField).includes("某机密公司"));

  const localShortCircuit = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    result: {
      details: {
        ok: false,
        category: "business",
        reason: "未提供需要修改的内容",
        reason_code: "empty_proposal",
        reason_path: "changes",
      },
    },
  });
  assert.equal(localShortCircuit.reasonCode, "empty_proposal");
  assert.equal(localShortCircuit.reasonPath, "changes");
  assert.ok(localShortCircuit.reasonChars > 0);

  assert.equal(sanitizeReasonPath("changes[0].fields"), "changes[0].fields");
  assert.equal(sanitizeReasonPath("包含中文简历内容"), null);

  const workspaceValidation = classifyToolFailure({
    toolName: "inspect_resumes",
    isError: false,
    args: { action: "read_resume" },
    result: {
      details: {
        ok: false,
        category: "validation",
        reason: "缺少 target_resume_id",
        reason_code: "invalid_proposal",
        reason_path: "target_resume_id",
      },
    },
  });
  assert.equal(workspaceValidation.reasonCode, "invalid_proposal");
  assert.equal(workspaceValidation.reasonPath, "target_resume_id");

  const styleErr = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    args: { style: { template_id: "bad_tpl" } },
    result: {
      details: {
        ok: false,
        category: "validation",
        reason: "不支持的模板 ID：bad_tpl",
      },
    },
  });
  assert.equal(styleErr.reasonPath, "style.template_id");
});

test("classifyToolFailure locates the failing entry across multiple update_resume changes", () => {
  const unknownOnSecond = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    args: {
      changes: [
        { section: "work", items: [{ company: "合法公司" }] },
        { section: "projects", items: [{ project_title: "非法字段名" }] },
      ],
    },
    result: {
      details: {
        ok: false,
        category: "validation",
        reason: "第 1 条记录包含不支持的字段：project_title（该模块支持的字段：name, description）",
      },
    },
  });
  assert.equal(unknownOnSecond.reasonCode, "unknown_field");
  assert.equal(unknownOnSecond.reasonPath, "changes[1].items[0].project_title");

  const emptyOnSecond = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    args: {
      changes: [
        { section: "work", items: [{ id: "work_1", company: "有内容" }] },
        { section: "basics", fields: { phone: "   " } },
      ],
    },
    result: {
      details: { ok: false, category: "business", reason: "未提供需要修改的模块内容" },
    },
  });
  assert.equal(emptyOnSecond.reasonCode, "empty_proposal");
  assert.equal(emptyOnSecond.reasonPath, "changes[1].fields");

  const badSectionOnSecond = classifyToolFailure({
    toolName: "update_resume",
    isError: false,
    args: {
      changes: [
        { section: "work", items: [{ company: "合法" }] },
        { section: "hobbies", items: [{ name: "篮球" }] },
      ],
    },
    result: {
      details: { ok: false, category: "validation", reason: "不支持修改的简历模块：hobbies" },
    },
  });
  assert.equal(badSectionOnSecond.reasonCode, "unsupported_section");
  assert.equal(badSectionOnSecond.reasonPath, "changes[1].section");
});

test("computeTaskSuccess does not mark tool-failed turns as ok", () => {
  assert.deepEqual(
    computeTaskSuccess({ outcome: "ok", toolResults: [{ ok: false }, { ok: false }], hasProposal: false }),
    { taskSuccess: false, taskSuccessBasis: "all_tools_failed" },
  );
  assert.deepEqual(
    computeTaskSuccess({ outcome: "ok", toolResults: [{ ok: true }, { ok: false }], hasProposal: false }),
    { taskSuccess: false, taskSuccessBasis: "tool_failed" },
  );
  assert.deepEqual(
    computeTaskSuccess({ outcome: "ok", toolResults: [{ ok: true }], hasProposal: true }),
    { taskSuccess: null, taskSuccessBasis: "awaiting_decision" },
  );
  assert.deepEqual(
    computeTaskSuccess({ outcome: "ok", toolResults: [], hasProposal: false }),
    { taskSuccess: null, taskSuccessBasis: "no_tool_call" },
  );
  assert.deepEqual(
    computeTaskSuccess({ outcome: "failed", toolResults: [], hasProposal: false }),
    { taskSuccess: false, taskSuccessBasis: "turn_error" },
  );
  // 同类工具首次失败、后续重试成功应视为自愈，不误标为 tool_failed
  assert.deepEqual(
    computeTaskSuccess({
      outcome: "ok",
      toolResults: [
        { name: "search_library", ok: false },
        { name: "search_library", ok: true },
      ],
      hasProposal: false,
    }),
    { taskSuccess: null, taskSuccessBasis: "unknown" },
  );
  // 失败的工具未被同类调用恢复（转而调用了其他工具），仍记为 tool_failed
  assert.deepEqual(
    computeTaskSuccess({
      outcome: "ok",
      toolResults: [
        { name: "update_resume", ok: false },
        { name: "ask_user", ok: true },
      ],
      hasProposal: false,
    }),
    { taskSuccess: false, taskSuccessBasis: "tool_failed" },
  );
});

test("toolResult persists reason_code and reason_path on failure", () => {
  const trace = createTurnTrace(meta);
  trace.toolCall({ callId: "c1", name: "update_resume", args: { changes: [{ section: "basics", fields: {} }] } });
  trace.toolResult({
    callId: "c1",
    name: "update_resume",
    ok: false,
    category: "business",
    reasonChars: 12,
    reasonCode: "empty_proposal",
    reasonPath: "changes[0].fields",
    durationMs: 45,
  });
  trace.end({
    outcome: "ok",
    replyChars: 20,
    steps: { tool_calls: 1, skills: 0, thinking_chars: 0 },
    taskSuccess: false,
    taskSuccessBasis: "all_tools_failed",
  });
  const payload = trace.snapshot();
  assert.ok(payload);
  const resultEvent = payload.events[2] as Record<string, unknown>;
  assert.equal(resultEvent.ok, false);
  assert.equal(resultEvent.reason_code, "empty_proposal");
  assert.equal(resultEvent.reason_path, "changes[0].fields");
  assert.equal(resultEvent.reason_chars, 12);
  const endEvent = payload.events[3] as Record<string, unknown>;
  assert.equal(endEvent.task_success, false);
  assert.equal(endEvent.task_success_basis, "all_tools_failed");
});

test("toolResult persists canonical skill_id only for successful use_skill and classifies missing skill", () => {
  const trace = createTurnTrace(meta);
  trace.toolCall({ callId: "s1", name: "use_skill", args: { name: "诊断" } });
  trace.toolResult({ callId: "s1", name: "use_skill", ok: true, skillId: "diagnose", durationMs: 3 });
  trace.toolCall({ callId: "s2", name: "use_skill", args: { name: "不存在" } });
  trace.toolResult({
    callId: "s2",
    name: "use_skill",
    ok: false,
    category: "validation",
    reasonChars: 6,
    reasonCode: "skill_not_found",
    reasonPath: "name",
    skillId: "should_ignore",
    durationMs: 2,
  });
  trace.end({ outcome: "ok", replyChars: 10, steps: { tool_calls: 0, skills: 2, thinking_chars: 0 } });
  const payload = trace.snapshot();
  assert.ok(payload);

  const okSkill = payload.events[2] as Record<string, unknown>;
  assert.equal(okSkill.skill_id, "diagnose");
  const badSkill = payload.events[4] as Record<string, unknown>;
  assert.equal(badSkill.skill_id, undefined);
  assert.equal(badSkill.reason_code, "skill_not_found");
  assert.equal(badSkill.reason_path, "name");

  assert.equal(sanitizeSkillId("diagnose"), "diagnose");
  assert.equal(sanitizeSkillId("诊断"), null);

  const diagnosed = classifyToolFailure({
    toolName: "use_skill",
    isError: false,
    result: {
      details: {
        ok: false,
        category: "validation",
        reason: "没有这个技能",
        reason_code: "skill_not_found",
        reason_path: "name",
      },
    },
  });
  assert.equal(diagnosed.reasonCode, "skill_not_found");
  assert.equal(diagnosed.reasonPath, "name");
});

test("a failed turn keeps the error message but truncates it", () => {
  const trace = createTurnTrace(meta);
  trace.end({ outcome: "failed", error: "x".repeat(1000), replyChars: 0, steps: { tool_calls: 0, skills: 0, thinking_chars: 0 } });
  const payload = trace.snapshot();
  assert.ok(payload);
  const turnEnd = payload.events[1] as unknown as Record<string, unknown>;
  assert.equal(turnEnd.outcome, "failed");
  assert.equal((turnEnd.error as { message: string }).message.length, 400);
});

function fakeFetch(responses: Array<{ status: number }>) {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const impl = (async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const next = responses[Math.min(calls.length - 1, responses.length - 1)];
    return new Response(null, { status: next.status });
  }) as unknown as typeof globalThis.fetch;
  return { calls, impl };
}

const deps = (fetchImpl: typeof globalThis.fetch) => ({
  fetch: fetchImpl,
  fastapiBaseUrl: "http://127.0.0.1:8000/",
  serviceToken: "tok",
  turnTicket: "test-ticket",
});

function payloadOf(traceEvents = 2) {
  const trace = createTurnTrace(meta);
  for (let i = 0; i < traceEvents - 2; i++) trace.toolCall({ callId: `c${i}`, name: "update_resume", args: {} });
  trace.end({ outcome: "ok", replyChars: 1, steps: { tool_calls: 0, skills: 0, thinking_chars: 0 } });
  const payload = trace.snapshot();
  assert.ok(payload);
  return payload;
}

test("reportTrace posts the whole turn to the FastAPI trace endpoint", async () => {
  const { calls, impl } = fakeFetch([{ status: 200 }]);
  assert.equal(await reportTrace(deps(impl), payloadOf()), true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "http://127.0.0.1:8000/api/ai/service/trace");
  assert.equal((calls[0].init?.headers as Record<string, string>)["x-ai-service-token"], "tok");
});

test("reportTrace retries a 5xx once and gives up without throwing", async () => {
  const { calls, impl } = fakeFetch([{ status: 503 }]);
  assert.equal(await reportTrace(deps(impl), payloadOf()), false);
  assert.equal(calls.length, 2, "只做一次廉价重试");
});

test("reportTrace does not retry a 4xx (shape or auth rejection)", async () => {
  const { calls, impl } = fakeFetch([{ status: 422 }]);
  assert.equal(await reportTrace(deps(impl), payloadOf()), false);
  assert.equal(calls.length, 1);
});

test("a network failure is swallowed — the turn already reached the user", async () => {
  const failing = (async () => {
    throw new Error("ECONNREFUSED");
  }) as unknown as typeof globalThis.fetch;
  assert.equal(await reportTrace(deps(failing), payloadOf()), false);
});
