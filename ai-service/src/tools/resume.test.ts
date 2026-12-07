/**
 * update_resume：唯一的写入工具。
 *
 * 这里盯两件事：一是「不管模型怎么摆参数，发出去的只有一种形状」——change 归一成
 * FastAPI 的 updates；二是「工具只生成待确认修改，不宣称已写入」。
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { createUpdateResumeTool, normalizeFragmentIds, toUpdates } from "./resume.js";
import { createTurnState } from "./state.js";

interface Captured {
  url: string;
  body: any;
}

function buildTool(respond: () => Response | Promise<Response>, sessionId: number | null = 55) {
  const calls: Captured[] = [];
  const state = createTurnState();
  const tool = createUpdateResumeTool({
    fetch: (async (url: string, init: RequestInit) => {
      calls.push({ url: String(url), body: JSON.parse(String(init.body)) });
      return respond();
    }) as typeof fetch,
    fastapiBaseUrl: "http://api.test",
    serviceToken: "token",
    turnTicket: "test-ticket",
    userId: 7,
    resumeId: 9,
    sessionId: sessionId ?? undefined,
    state,
  });
  return { tool, calls, state };
}

function ok(suggestions: string[]) {
  return new Response(JSON.stringify({ data: { ok: true, optimized_resume_data: { basics: {} }, suggestions } }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

describe("toUpdates", () => {
  it("maps items to proposed and keeps removed_ids", () => {
    assert.deepEqual(
      toUpdates([{ section: "work", items: [{ id: "work_1", company: "A" }] }]),
      [{ section: "work", proposed: [{ id: "work_1", company: "A" }] }],
    );
    assert.deepEqual(toUpdates([{ section: "awards", removed_ids: ["award_1"] }]), [
      { section: "awards", proposed: [], removed_ids: ["award_1"] },
    ]);
  });

  it("maps fields for object sections (basics is just another section)", () => {
    assert.deepEqual(toUpdates([{ section: "basics", fields: { location: "深圳" } }]), [
      { section: "basics", proposed: { location: "深圳" } },
    ]);
    // 显式清空字段（空串 / 空数组）与 item_order 重排都必须保留
    assert.deepEqual(
      toUpdates([
        { section: "basics", fields: { expected_salary: "" } },
        { section: "layout", fields: { hidden_sections: [] } },
        { section: "work", item_order: ["work_2", "work_1"] },
      ]),
      [
        { section: "basics", proposed: { expected_salary: "" } },
        { section: "layout", proposed: { hidden_sections: [] } },
        { section: "work", proposed: [], item_order: ["work_2", "work_1"] },
      ],
    );
  });

  it("allows meta/style-only updates without changes[]", async () => {
    const { tool, calls } = buildTool(() => ok(["已修改：简历模板（紧凑矩阵）"]));
    const result: any = await tool.execute(
      "call_style",
      {
        meta: { title: "Senior Resume", language: "en-US" },
        style: { template_id: "compact_matrix", fit_one_page: true },
      } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(result.details.ok, true);
    assert.deepEqual(calls[0].body.meta, { title: "Senior Resume", language: "en-US" });
    assert.deepEqual(calls[0].body.style, { template_id: "compact_matrix", fit_one_page: true });
  });

  it("drops empty changes so an accidental call cannot stage nothing", () => {
    assert.deepEqual(toUpdates([{ section: "work", items: [] }, { section: "" as never }, { section: "skills" }]), []);
  });
});

describe("normalizeFragmentIds", () => {
  it("keeps positive numbers and drops junk", () => {
    assert.deepEqual(normalizeFragmentIds([3, "9", 0, -1, "x"]), [3, 9]);
    assert.deepEqual(normalizeFragmentIds(undefined), []);
  });
});

describe("update_resume", () => {
  it("posts the unified body and records the pending change", async () => {
    const { tool, calls, state } = buildTool(() => ok(["已修改：工作经历（1 条）"]));
    const result: any = await tool.execute(
      "call_1",
      { changes: [{ section: "work", items: [{ id: "work_1", description: "x" }] }], from_library: [3] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );

    assert.equal(calls[0].url, "http://api.test/api/ai/service/tool/update-resume");
    assert.deepEqual(calls[0].body, {
      user_id: 7,
      resume_id: 9,
      session_id: 55,
      updates: [{ section: "work", proposed: [{ id: "work_1", description: "x" }] }],
      from_library: [3],
    });
    assert.equal(result.details.ok, true);
    assert.deepEqual(state.pendingChange, {
      optimized_resume_data: { basics: {} },
      suggestions: ["已修改：工作经历（1 条）"],
    });
    assert.match(String(result.content[0].text), /点「应用」后才写入/);
  });

  it("refuses to call the backend without a session (no silent fallback)", async () => {
    const { tool, calls, state } = buildTool(() => ok(["x"]), null);
    const result: any = await tool.execute(
      "call_session",
      { changes: [{ section: "basics", fields: { location: "深圳" } }] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(calls.length, 0);
    assert.equal(result.details.ok, false);
    assert.equal(result.details.reason, "missing_session");
    assert.equal(state.pendingChange, null);
  });

  it("stacks a second call on the pending snapshot, forwards origin baseline, and avoids stale diff summaries", async () => {
    const originResume = { basics: { name: "张三", location: "广州" }, work: [{ id: "w1", position: "后端" }] };
    // 第一次：导入信息库 + 改工作经历，后端返回整份快照与起算基线。
    const first = new Response(
      JSON.stringify({
        data: {
          ok: true,
          optimized_resume_data: { basics: { name: "张三", location: "广州" }, work: [{ id: "w1", position: "实习生" }] },
          suggestions: ["导入信息库：蓝桥杯", "已修改：工作经历（1 条）"],
          base_revision: 3,
          base_resume_data: originResume,
        },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
    // 第二次：后端已按真实简历返回全量累计 diff 摘要，不再拼接旧 diff 摘要但保留同轮导入标签。
    const second = new Response(
      JSON.stringify({
        data: {
          ok: true,
          optimized_resume_data: { basics: { name: "张三", location: "深圳" }, work: [{ id: "w1", position: "实习生" }] },
          suggestions: ["已修改：工作经历（1 条）", "已修改：基本信息（所在城市）"],
          base_revision: 3,
          base_resume_data: originResume,
        },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
    const queue = [first, second];
    const { tool, calls, state } = buildTool(() => queue.shift()!);
    const execute = (changes: unknown) =>
      tool.execute("call_x", { changes } as never, undefined as never, undefined as never, undefined as never);

    await execute([{ section: "work", items: [{ id: "w1", position: "实习生" }] }]);
    assert.equal(calls[0].body.base_resume_data, undefined);
    const secondResult: any = await execute([{ section: "basics", fields: { location: "深圳" } }]);
    assert.deepEqual(calls[1].body.base_resume_data, {
      basics: { name: "张三", location: "广州" },
      work: [{ id: "w1", position: "实习生" }],
    });
    assert.equal(calls[1].body.origin_revision, 3);
    assert.deepEqual(calls[1].body.origin_resume_data, originResume);
    assert.deepEqual(state.pendingChange?.optimized_resume_data, {
      basics: { name: "张三", location: "深圳" },
      work: [{ id: "w1", position: "实习生" }],
    });
    assert.deepEqual(state.pendingChange?.base_resume_data, originResume);
    assert.deepEqual(state.pendingChange?.suggestions, [
      "导入信息库：蓝桥杯",
      "已修改：工作经历（1 条）",
      "已修改：基本信息（所在城市）",
    ]);
    assert.match(String(secondResult.content[0].text), /工作经历（1 条）/);
  });

  it("does not call the backend when there is nothing to change", async () => {
    const { tool, calls, state } = buildTool(() => ok([]));
    const result: any = await tool.execute("call_2", { changes: [] } as never, undefined as never, undefined as never, undefined as never);
    assert.equal(calls.length, 0);
    assert.equal(result.details.ok, false);
    assert.equal(state.pendingChange, null);
  });

  it("surfaces a validation verdict instead of pretending success", async () => {
    const { tool, state } = buildTool(
      () =>
        new Response(JSON.stringify({ data: { ok: false, category: "business", reason: "检测到方案包含未提供的量化结果" } }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    );
    const result: any = await tool.execute(
      "call_3",
      { changes: [{ section: "work", items: [{ description: "提升 30%" }] }] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(result.details.ok, false);
    assert.equal(result.details.category, "business");
    assert.match(String(result.content[0].text), /检测到方案包含未提供的量化结果/);
    assert.equal(state.pendingChange, null);
  });

  it("reports an unreachable backend as infra failure", async () => {
    const state = createTurnState();
    const tool = createUpdateResumeTool({
      fetch: (async () => {
        throw new Error("ECONNREFUSED");
      }) as typeof fetch,
      fastapiBaseUrl: "http://api.test",
      serviceToken: "token",
      turnTicket: "test-ticket",
      userId: 1,
      resumeId: 1,
      sessionId: 1,
      state,
    });
    const result: any = await tool.execute(
      "call_4",
      { from_library: [1] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(result.details.category, "infra");
    assert.match(String(result.content[0].text), /ECONNREFUSED/);
  });

  it("remembers reset_pending across multiple calls in the same turn", async () => {
    const first = new Response(
      JSON.stringify({
        data: {
          ok: true,
          optimized_resume_data: { basics: { name: "张三" }, work: [{ id: "w1", position: "后端" }] },
          suggestions: ["已修改：工作经历（1 条）"],
          base_revision: 5,
        },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
    const second = new Response(
      JSON.stringify({
        data: {
          ok: true,
          optimized_resume_data: { basics: { name: "张三", location: "杭州" }, work: [{ id: "w1", position: "后端" }] },
          suggestions: ["已修改：工作经历（1 条）", "已修改：基本信息（所在城市）"],
          base_revision: 5,
        },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
    const queue = [first, second];
    const { tool, calls, state } = buildTool(() => queue.shift()!);

    await tool.execute(
      "c_reset_1",
      { changes: [{ section: "work", items: [{ id: "w1", position: "后端" }] }], reset_pending: true } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(calls[0].body.reset_pending, true);
    assert.equal(calls[0].body.base_resume_data, undefined);

    // 同轮第二次不传 reset_pending：叠在第一次结果上，但整轮 reset_pending 标记依然保留。
    await tool.execute(
      "c_reset_2",
      { changes: [{ section: "basics", fields: { location: "杭州" } }] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(calls[1].body.reset_pending, undefined);
    assert.deepEqual(calls[1].body.base_resume_data, {
      basics: { name: "张三" },
      work: [{ id: "w1", position: "后端" }],
    });
    assert.equal(state.resetPending, true);
    assert.equal(state.pendingChange?.reset_pending, true);
    assert.equal(state.pendingChange?.base_revision, 5);
  });

  it("handles reverted responses when stacked changes cancel back to real resume", async () => {
    const { tool, state } = buildTool(
      () =>
        new Response(
          JSON.stringify({ data: { ok: true, reverted: true, suggestions: ["已撤销待确认修改"] } }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
    );
    const result: any = await tool.execute(
      "c_revert",
      { changes: [{ section: "basics", fields: { location: "广州" } }] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(result.details.ok, true);
    assert.equal(result.details.reverted, true);
    assert.equal(state.resetPending, true);
    assert.equal(state.pendingChange?.reverted, true);
    assert.equal(state.pendingChange?.optimized_resume_data, null);
  });

  it("sends reset_pending on a subsequent call in the same turn after a revert so old draft never resurrects", async () => {
    const queue = [
      new Response(JSON.stringify({ data: { ok: true, reverted: true, suggestions: ["已撤销待确认修改"] } }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
      new Response(
        JSON.stringify({
          data: {
            ok: true,
            optimized_resume_data: { summary: { content: "新简介" } },
            suggestions: ["已修改：个人简介内容"],
            base_revision: 4,
            base_resume_data: { summary: { content: "旧简介" } },
          },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    ];
    const { tool, calls, state } = buildTool(() => queue.shift()!);

    await tool.execute(
      "c_rev_1",
      { changes: [{ section: "basics", fields: { location: "广州" } }] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    await tool.execute(
      "c_rev_2",
      { changes: [{ section: "summary", fields: { content: "新简介" } }] } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );

    assert.equal(calls[1].body.reset_pending, true, "撤销后同轮再次修改必须传 reset_pending，防止复活旧暂存");
    assert.equal(calls[1].body.base_resume_data, undefined);
    assert.deepEqual(state.pendingChange?.suggestions, ["已修改：个人简介内容"]);
    assert.equal(state.pendingChange?.reset_pending, true);
  });
});
