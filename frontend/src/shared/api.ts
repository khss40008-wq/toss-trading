export type Page<T> = { items: T[]; next_cursor: string | number | null };
export type Session = { username: string; csrf_token?: string };
export type Strategy = { id: string; slug: string; display_name: string; status: string };
export type Version = { id: string; version: number; parameters_json: { short_window: number; long_window: number } };
export type Dataset = { id: string; seed: number; content_hash: string; source_id?: string; symbols?: string[] };
export type Instrument = { id: string; symbol: string; name: string; currency: string; market: string; source_id?: string };
export type Candle = { as_of: string; bar_start_at?: string; collected_at: string; open: string; high: string; low: string; close: string; volume?: string; quality_status: string; rights_status: string };
export type Account = { id: string; strategy_id: string; status: string; recovery_state: string; initial_cash: string; cash?: string; reserved_cash?: string };
export type Policy = { id: string; version: number; allowed_symbols_json: string[]; max_order_amount: string };
export type PaperRun = { id: string; account_id: string; state: string; last_evaluated_at: string | null };
export type Order = { id: string; account_id: string; instrument_id?: string; symbol?: string; side: string; quantity: string; filled_quantity: string; limit_price: string; status: string; submitted_at?: string };
export type Position = { instrument_id: string; symbol?: string; quantity: string; average_cost: string; realized_pnl: string };
export type Ledger = { id: string; event_type: string; cash_delta: string; reserved_cash_delta: string; occurred_at: string; order_id?: string; instrument_id?: string; quantity_delta?: string };
export type Job = { id: string; kind: string; status: string; attempts: number; created_at: string };
export type SystemEvent = { id: string; kind: string; severity: string; message_code: string; occurred_at: string };
export type RiskEvent = { id: string; code: string; decision: string; occurred_at: string };
export type Backtest = { id: string; status: string; failure_code: string | null; summary?: {
  metrics: { total_return: string; cagr: string | null; max_drawdown: string; win_rate: string | null; closed_trade_count: number };
  equity_curve: { at: string; equity: string }[]; final_cash: string; final_quantity: string;
} };
export type Trade = { id: string; sequence: number; side: string; quantity: string; price: string; fee: string; fill_at: string };

const errors: Record<string, string> = {
  AUTH_REQUIRED: "관리자 로그인이 필요합니다.", FORBIDDEN: "이 요청을 승인할 수 없습니다. 다시 로그인해 주세요.",
  INVALID_REQUEST: "입력값을 확인해 주세요.", CONFLICT: "현재 상태나 기존 요청과 충돌합니다.",
  SAFETY_BLOCKED: "안전 조건에 따라 요청을 차단했습니다.", UNAVAILABLE: "서버에서 처리 결과를 확인하지 못했습니다.",
  RATE_LIMITED: "요청이 너무 많습니다. 잠시 후 다시 시도해 주세요.",
};

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(errors[code] ?? "요청을 처리할 수 없습니다.");
  }
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/v1${path}`, { ...options, credentials: "same-origin" });
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, data.code ?? "UNKNOWN");
  return data as T;
}

export async function command<T>(path: string, token: string, data?: unknown, method = "POST", key: string = crypto.randomUUID()): Promise<T> {
  return request<T>(path, {
    method,
    headers: { "Content-Type": "application/json", "X-CSRF-Token": token, "Idempotency-Key": key },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
}

export async function login(username: string, password: string): Promise<Session> {
  const pre = await request<{ csrf_token: string }>("/session/csrf");
  try {
    return await request<Session>("/session", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": pre.csrf_token },
      body: JSON.stringify({ username, password }),
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) throw new Error("관리자 아이디 또는 비밀번호가 일치하지 않습니다.");
    throw error;
  }
}

export function krTime(value: string | null) {
  return value ? new Intl.DateTimeFormat("ko-KR", {
    dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Seoul",
  }).format(new Date(value)) : "—";
}

export function decimalText(value: string | undefined | null) {
  if (value === undefined || value === null) return "—";
  const [whole, fraction] = value.split(".");
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ? `.${fraction}` : "");
}
