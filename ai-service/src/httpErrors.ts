// Express 4 不捕获 async 路由拒绝，Node 22 默认会将其升级为进程退出；所有 async 路由必须经 runHandler 收口。
import type express from "express";
import type { ChatStreamEvent } from "./agent.js";

export function formatSseEvent(event: ChatStreamEvent): string {
  // JSON.stringify 不转义 U+2028/U+2029，提前转义避免下游按 Unicode 行分隔符拆帧。
  const payload = JSON.stringify(event).replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
  return `event: ${event.type}\ndata: ${payload}\n\n`;
}

export function sendEvent(res: express.Response, event: ChatStreamEvent): void {
  if (res.writableEnded || res.destroyed || res.writable === false) return;
  res.write(formatSseEvent(event));
}

export function sendKeepalive(res: express.Response): boolean {
  if (res.writableEnded || res.destroyed || res.writable === false) return false;
  try {
    res.write(": keepalive\n\n");
    return true;
  } catch {
    return false;
  }
}

export async function runHandler(
  label: string,
  res: express.Response,
  handler: () => Promise<void>,
): Promise<void> {
  try {
    await handler();
  } catch (err) {
    console.error(`[vitaflow-ai] ${label} handler crashed:`, err);
    if (res.headersSent) {
      sendEvent(res, { type: "error", message: "AI 服务内部错误" });
      res.end();
      return;
    }
    res.status(500).json({ type: "error", message: "AI 服务内部错误" });
  }
}
