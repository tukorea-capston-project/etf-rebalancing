// 화면이 서버와 이야기하는 유일한 곳입니다.
import type {
  AccountView,
  Amounts,
  BalanceView,
  BatchRecord,
  DraftView,
  Job,
  LookThrough,
  MacroView,
  MarketStatus,
  Mismatch,
  Mode,
  Notice,
  OperationView,
  Period,
  Preview,
  RebalanceRule,
  Reply,
  StrategySummary,
  User,
  VersionKey,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  /** 내용을 확인하면 다시 보낼 수 있는 거절인지 */
  readonly needsConfirmation: boolean;
  /** 만들 내용 없이 질문만 있는 문장이라 거절한 것인지 */
  readonly isQuestion: boolean;

  constructor(
    status: number,
    message: string,
    needsConfirmation = false,
    isQuestion = false,
  ) {
    super(message);
    this.status = status;
    this.needsConfirmation = needsConfirmation;
    this.isQuestion = isQuestion;
  }
}

/** 로그인이 풀리면 창에 보내는 이벤트. App이 받아 로그인 화면을 보여 줍니다. */
export const SIGNED_OUT = "signed-out";

async function call<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "서버에 연결할 수 없어요. 잠시 뒤 다시 해 주세요.");
  }
  if (response.status === 204) return undefined as T;
  const data: unknown = await response.json().catch(() => null);
  if (response.ok) return data as T;
  // 로그인 실패도 401이지만 그때는 이미 로그인 화면입니다
  if (response.status === 401) window.dispatchEvent(new Event(SIGNED_OUT));
  const failure = data as {
    detail?: unknown;
    needs_confirmation?: boolean;
    question?: boolean;
  } | null;
  const detail = failure?.detail;
  throw new ApiError(
    response.status,
    typeof detail === "string"
      ? detail
      : "서버에 문제가 생겼어요. 백엔드가 켜져 있는지 확인해 주세요.",
    failure?.needs_confirmation === true,
    failure?.question === true,
  );
}

const version = (key: VersionKey) =>
  `/strategies/${encodeURIComponent(key.portfolio_id)}/${key.revision}`;

const operate = (action: string, body?: unknown) =>
  call<OperationView>("POST", `/trading/operation/${action}`, body);

export interface AccountInput {
  app_key: string;
  app_secret: string;
  account_no: string;
}

export const api = {
  me: () => call<User>("GET", "/auth/me"),
  signUp: (email: string, password: string) =>
    call<User>("POST", "/auth/signup", { email, password }),
  logIn: (email: string, password: string) =>
    call<User>("POST", "/auth/login", { email, password }),
  logOut: () => call<void>("POST", "/auth/logout"),

  market: () => call<MarketStatus>("GET", "/market"),

  ask: (text: string) => call<Reply>("POST", "/questions", { text }),
  /** 문장이 없으면 LLM 없이 기본 묶음으로 시작합니다. */
  createDraft: (text?: string) =>
    call<DraftView>("POST", "/drafts", { text: text ?? null }),
  draft: (id: string) => call<DraftView>("GET", `/drafts/${id}`),
  say: (id: string, text: string) =>
    call<DraftView>("POST", `/drafts/${id}/messages`, { text }),
  answer: (id: string, question_id: string, value: string) =>
    call<DraftView>("POST", `/drafts/${id}/answers`, { question_id, value }),
  setConditions: (id: string, amounts: Amounts, rebalance: RebalanceRule) =>
    call<DraftView>("PUT", `/drafts/${id}/conditions`, { amounts, rebalance }),
  confirm: (id: string, name?: string) =>
    call<VersionKey>("POST", `/drafts/${id}/confirm`, { name: name || null }),

  strategies: () => call<StrategySummary[]>("GET", "/strategies"),
  edit: (key: VersionKey) => call<DraftView>("POST", `${version(key)}/edit`),
  /** 기간이 없으면 계산할 수 있는 가장 긴 기간으로 돌립니다. */
  requestBacktest: (key: VersionKey, period?: Period) =>
    call<Job>("POST", `${version(key)}/backtests`, {
      start: period?.start ?? null,
      end: period?.end ?? null,
    }),
  backtest: (id: number) => call<Job>("GET", `/backtests/${id}`),
  approve: (id: number) => call<Job>("POST", `/backtests/${id}/approve`),

  macro: () => call<MacroView>("GET", "/macro"),

  registerAccount: (mode: Mode, account: AccountInput) =>
    call<AccountView[]>("PUT", `/trading/accounts/${mode}`, account),
  deleteAccount: (mode: Mode) =>
    call<AccountView[]>("DELETE", `/trading/accounts/${mode}`),
  operation: () => call<OperationView>("GET", "/trading/operation"),
  balance: () => call<BalanceView>("GET", "/trading/balance"),
  components: () => call<LookThrough>("GET", "/trading/components"),
  orders: () => call<BatchRecord[]>("GET", "/trading/orders"),
  notices: () => call<Notice[]>("GET", "/trading/notices"),
  startPreview: (backtest_id: number) =>
    call<Preview>(
      "GET",
      `/trading/operation/start-preview?backtest_id=${backtest_id}`,
    ),
  /** 청산하거나 전략을 바꾸면 팔게 되는 내역 */
  sellPreview: () => call<Preview>("GET", "/trading/operation/sell-preview"),
  start: (body: { backtest_id: number; macro_enabled: boolean }) =>
    operate("start", { ...body, confirmed: true }),
  change: (
    body: { backtest_id: number; macro_enabled: boolean },
    password: string | null,
  ) => operate("change", { ...body, confirmed: true, password }),
  stop: (liquidate: boolean, password: string | null) =>
    operate("stop", { liquidate, confirmed: true, password }),
  cancelLiquidation: () => operate("cancel-liquidation"),
  /** 미체결 주문까지 모두 취소했으면 cancelled가 참입니다. */
  emergencyStop: () =>
    call<{ cancelled: boolean }>("POST", "/trading/operation/emergency-stop"),
  mismatch: () => call<Mismatch | null>("GET", "/trading/operation/mismatch"),
  resume: (accept_balance: boolean) => operate("resume", { accept_balance }),
  switchMode: (mode: Mode, password: string | null) =>
    operate("mode", { mode, confirmed: true, password }),
  setSellLimit: (max_sell_ratio: number | null) =>
    call<OperationView>("PUT", "/trading/operation/settings", {
      max_sell_ratio,
    }),
};

export function messageOf(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : "화면에 문제가 생겼어요. 새로 고쳐 주세요.";
}
