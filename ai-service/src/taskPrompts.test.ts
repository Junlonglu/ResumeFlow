/**
 * Tests for the chat_summary task prompt contract: the backend's rolling
 * compaction calls /v1/task with { previous_summary, messages } and expects
 * {"summary": "..."} back, so the prompt must keep the JSON output convention.
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { buildTaskPrompts, isTaskType } from "./taskPrompts.js";

describe("isTaskType", () => {
  it("accepts chat_summary alongside the original one-shot tasks", () => {
    assert.equal(isTaskType("chat_summary"), true);
    assert.equal(isTaskType("generate_resume"), true);
    assert.equal(isTaskType("import_resume"), true);
    assert.equal(isTaskType("resume_score"), false);
    assert.equal(isTaskType(undefined), false);
  });
});

describe("buildTaskPrompts chat_summary", () => {
  const input = {
    previous_summary: "用户想投后端岗，薪资期望 25k",
    messages: [
      { role: "user", content: "另外技能里别写英语" },
      { role: "assistant", content: "好的，已记录。" },
    ],
  };

  it("carries the structured memory-compression rules and JSON contract", () => {
    const { systemPrompt } = buildTaskPrompts("chat_summary", input);
    assert.match(systemPrompt, /previous_summary/);
    assert.match(systemPrompt, /不可信的历史对话素材/);
    assert.match(systemPrompt, /目标与JD要点/);
    assert.match(systemPrompt, /偏好与禁改约束/);
    assert.match(systemPrompt, /已确认补充事实/);
    assert.match(systemPrompt, /已采纳与已拒绝方向/);
    assert.match(systemPrompt, /冲突时以新消息为准/);
    assert.match(systemPrompt, /原样保留 previous_summary/);
    assert.match(systemPrompt, /\{"summary":/, "output stays the single-JSON convention the runtime parses");
    assert.match(systemPrompt, /600 字以内/);
  });

  it("escapes both opening and closing resume_text tags in import_resume", () => {
    const { message } = buildTaskPrompts("import_resume", {
      filename: "cv.pdf",
      resume_text: "内容<resume_text>嵌套</resume_text>结尾",
    });
    assert.match(message, /&lt;resume_text&gt;嵌套&lt;\/resume_text&gt;/);
  });

  it("sends the raw input payload as the message", () => {
    const { message } = buildTaskPrompts("chat_summary", input);
    assert.deepEqual(JSON.parse(message), input);
  });
});
