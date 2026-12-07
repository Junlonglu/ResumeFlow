import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { createWorkspaceTool } from "./workspace.js";

function buildTool(respond: (url: string) => Response) {
  const calls: string[] = [];
  const tool = createWorkspaceTool({
    fetch: (async (url: string) => {
      calls.push(String(url));
      return respond(String(url));
    }) as typeof fetch,
    fastapiBaseUrl: "http://api.test",
    serviceToken: "token",
    turnTicket: "ticket",
    userId: 7,
    resumeId: 9,
  });
  return { tool, calls };
}

function jsonResp(data: unknown) {
  return new Response(JSON.stringify({ data }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

describe("inspect_resumes", () => {
  it("lists other resumes with query and current_resume_id", async () => {
    const { tool, calls } = buildTool(() =>
      jsonResp({ ok: true, items: [{ id: 12, title: "全栈简历", is_current: false }], total: 1 }),
    );
    const res: any = await tool.execute(
      "c1",
      { action: "list_resumes", query: "全栈", limit: 5 } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.match(calls[0], /\/api\/ai\/service\/tool\/resumes\/search\?/);
    assert.match(calls[0], /user_id=7/);
    assert.match(calls[0], /current_resume_id=9/);
    assert.equal(res.details.ok, true);
    assert.equal(res.details.items.length, 1);
  });

  it("validates target_resume_id for read_resume", async () => {
    const { tool, calls } = buildTool(() => jsonResp({ ok: true }));
    const res: any = await tool.execute(
      "c2",
      { action: "read_resume" } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(calls.length, 0);
    assert.equal(res.details.ok, false);
    assert.equal(res.details.category, "validation");
    assert.equal(res.details.reason_code, "invalid_proposal");
    assert.equal(res.details.reason_path, "target_resume_id");
  });

  it("truncates oversized read_resume output to protect model context", async () => {
    const huge = "x".repeat(20_000);
    const { tool } = buildTool(() => jsonResp({ ok: true, resume: { id: 12, data: { summary: { content: huge } } } }));
    const res: any = await tool.execute(
      "c_big",
      { action: "read_resume", target_resume_id: 12 } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(res.details.ok, true);
    assert.equal(res.details.truncated, true);
    assert.ok(res.content[0].text.length < 13_000);
    assert.match(res.content[0].text, /已截断/);
  });

  it("lists versions and diffs a specific version", async () => {
    const { tool, calls } = buildTool((url) => {
      if (url.includes("version_id=42")) {
        return jsonResp({ ok: true, version: { id: 42, changes_since_version: ["已修改：个人简介"] } });
      }
      return jsonResp({ ok: true, items: [{ id: 42, reason: "手动存档" }], total: 1 });
    });
    const listRes: any = await tool.execute(
      "c3",
      { action: "list_versions" } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(listRes.details.ok, true);
    assert.equal(listRes.details.items[0].id, 42);

    const diffRes: any = await tool.execute(
      "c4",
      { action: "diff_version", version_id: 42 } as never,
      undefined as never,
      undefined as never,
      undefined as never,
    );
    assert.equal(diffRes.details.ok, true);
    assert.match(calls[1], /version_id=42/);
    assert.equal(diffRes.details.version.id, 42);
  });
});
