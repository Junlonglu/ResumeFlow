// 工具不直接写库，本轮产出的三类待确认状态独立累积，随 result 事件交由 FastAPI 落库。
export interface PendingChange {
  optimized_resume_data: unknown;
  suggestions: string[];
  base_revision?: number | null;
  base_resume_data?: unknown;
  reset_pending?: boolean;
  reverted?: boolean;
}

export interface AskedQuestion {
  question: string;
  hint?: string;
}

export interface TurnState {
  pendingChange: PendingChange | null;
  pendingFragments: Array<Record<string, unknown>> | null;
  askedQuestions: AskedQuestion[] | null;
  /** 同轮内只要有任意一次 update_resume 传了 reset_pending，整轮均记住，落库时不继承前轮旧提案。 */
  resetPending: boolean;
}

export function createTurnState(): TurnState {
  return { pendingChange: null, pendingFragments: null, askedQuestions: null, resetPending: false };
}
