// 백엔드 응답의 모양. 필드의 뜻은 docs/json-files.md를 봅니다.

export type HoldingSource =
  "사용자비중" | "사용자종목" | "묶음비중" | "순위선정" | "생성";

/** 숫자 없이 말한 비중 */
export type Size = "위주" | "조금";
export type SlotSource = "사용자발화" | "질문답변" | "생성" | "기본값";
export type IssueLevel = "차단" | "조정" | "확인" | "경고";
export type Cycle = "월" | "분기" | "반기" | "연";

interface Origin {
  source: SlotSource;
  quote: string | null;
}

export interface Slot<T> extends Origin {
  value: T;
}

export interface Band {
  abs: number;
  rel: number;
}

export interface RebalanceRule {
  condition: "주기" | "밴드" | "혼합";
  cycle: Cycle | null;
  day: number | null;
  start_month: number | null;
  band: Band | null;
}

export interface Amounts {
  capital_krw: number;
  monthly_contribution_krw: number | null;
  monthly_contribution_day: number | null;
}

export interface Issue {
  check_id: string;
  level: IssueLevel;
  message: string;
  quote: string | null;
}

export interface Question {
  question_id: string;
  question_key: string;
  text: string;
  choices: { label: string; value: string }[];
  answer: string | null;
}

export interface Group {
  asset_class: string;
  region: string | null;
  sector: string | null;
}

export interface DraftHolding {
  etf_code: string;
  name: string;
  group: Group;
  percent: number;
  source: HoldingSource;
}

export interface Construction {
  as_of: string;
  candidates: Record<string, string[]>;
  max_correlation: number | null;
  max_pair: [string, string] | null;
  hrp: Record<string, number>;
  volatility: Record<string, number>;
  ranking_text?: string | null;
  ranked?: { etf_code: string; value: string }[]; // 앞선 순서
}

/** 빼 달라고 한 범위. 비어 있는 축은 모두를 뜻합니다. */
export interface Area {
  asset_class: string | null;
  region: string | null;
}

export interface Draft {
  draft_id: string;
  status: "질문중" | "확인대기" | "확정";
  asked?: string | null; // 마지막 문장에 질문이 있었으면 그 문장
  turns: { turn_id: string; text: string }[];
  slots: {
    goal: Slot<string> | null;
    horizon_months: Slot<number> | null;
    capital_krw: Slot<number> | null;
    monthly_contribution_krw: Slot<number> | null;
    monthly_contribution_day: Slot<number> | null;
    cash_percent: Slot<number>;
    rebalance: Slot<RebalanceRule> | null;
    asset_classes: ({
      asset_class: string;
      percent: number | null;
      size?: Size | null;
    } & Origin)[];
    groups: ({
      group: Group;
      action: "포함" | "제외";
      size?: Size | null;
    } & Origin)[];
    etfs: ({
      etf_code: string;
      name: string;
      percent: number | null;
      size?: Size | null;
      action: "포함" | "제외";
    } & Origin)[];
    ranking?: Slot<{ scope: "섹터" | "전체" }> | null;
    risk?: Slot<string> | null;
    excluded_areas?: Area[];
    main_areas?: Area[];
  };
  questions: Question[];
  issues: Issue[];
  holdings: DraftHolding[];
  cash_percent: number;
  construction: Construction | null;
  confirm_text: string | null;
}

export interface DraftView {
  draft: Draft;
  rebalance_text: string | null;
  base_revision: number | null;
  notices: string[];
}

export interface Reply {
  text: string;
  sources: string[]; // 근거로 쓴 사전 항목
}

export interface Strategy {
  portfolio_id: string;
  name: string;
  revision: number;
  created_at: string;
  amounts: Amounts;
  cash: { base: number };
  holdings: { etf_code: string; group: Group; base: number }[];
}

export interface VersionKey {
  portfolio_id: string;
  revision: number;
}

export type JobStatus = "대기" | "실행 중" | "완료" | "실패";

export interface JobSummary {
  id: number;
  status: JobStatus;
  approved_at: string | null;
}

/** 같은 전략을 돌린 결과 하나. */
export interface Run extends JobSummary {
  start: string | null;
  end: string | null;
  total_return: number | null;
  cagr: number | null;
  mdd: number | null;
}

export interface StrategySummary {
  strategy: Strategy;
  backtest: JobSummary | null;
}

export interface Metrics {
  total_return: number;
  mdd: number;
  cagr: number | null;
  volatility: number | null;
  sharpe: number | null;
  sortino: number | null;
  turnover: number | null;
}

export interface Trade {
  day: string;
  code: string;
  quantity: number;
  price: number;
  reason: string;
}

/** 한 번 돌린 결과에서 고정비중 운용과 거시판단 운용이 함께 갖는 칸. */
export interface RunResult {
  metrics: Metrics;
  rebalances: Record<string, number>;
  costs: {
    fee: number;
    slippage: number;
    distribution_tax: number;
    gains_tax: number;
  };
  replacements: { day: string; before: string; after: string | null }[];
  start_weights: Record<string, number>;
  target_weights: Record<string, number>;
  end_weights: Record<string, number>;
  final_value?: number | null;
  yearly?: { year: number; total_return: number; partial: boolean }[];
  drawdown?: { peak: string; bottom: string; recovered: string | null } | null;
  points: { day: string; total_return: number; value: number }[];
}

export interface MacroReport extends RunResult {
  active_from: string | null;
  switches: {
    record: { as_of: string; kind: string; regime_to: Regimes };
    notice: string;
  }[];
  etf_changes: number;
  dropped: number;
  missing_indicators: Record<string, string>; // 지표 ID → 이름
}

export interface Report extends RunResult {
  start: string;
  end: string;
  start_adjusted_reason: string | null;
  substitutions: { etf: string; substitute: string; until: string | null }[];
  deposited: number;
  trades: Trade[];
  names: Record<string, string>; // 종목코드 → 종목명
  groups: Record<string, string>; // 종목코드 → 묶음 이름
  macro?: MacroReport | null;
  robustness?: Robustness | null;
}

export interface VariantMetrics {
  cagr: number;
  mdd: number;
  sharpe: number | null;
  turnover: number;
  switches: number;
}

/** 국면 판단의 기준값을 하나씩 바꿔 돌린 결과와 과최적화 확률. */
export interface Robustness {
  skipped_reason: string | null; // 있으면 계산하지 않은 것입니다
  start: string | null;
  end: string | null;
  chosen: VariantMetrics | null;
  chosen_labels: Record<string, string>; // 항목 → 정한 값
  rows: { name: string; label: string; metrics: VariantMetrics }[];
  pbo: {
    skipped_reason: string | null;
    value: number | null;
    best_sharpe: number | null;
    rest_sharpe: number | null;
    loss_probability: number | null;
  } | null;
}

export interface Job extends JobSummary, VersionKey {
  error: string | null;
  strategy: Strategy;
  rebalance_text: string;
  report: Report | null;
  requested_start?: string | null;
  requested_end?: string | null;
  runs?: Run[]; // 새로 요청한 것부터
}

/** 백테스트 기간. 날짜는 "2024-01-02" 꼴입니다. */
export interface Period {
  start: string;
  end: string;
}

export interface MarketStatus {
  as_of: string;
  backtest_from?: string; // 백테스트를 시작할 수 있는 가장 이른 날
  etf_count: number;
  sample: boolean;
}

export interface User {
  email: string;
}

// --- 운용 (backend/app/trading/router.py) ---

export type Mode = "mock" | "real";
export type OperationStatus = "시작대기" | "운용중" | "청산중" | "종료";

export interface AccountView {
  mode: Mode;
  account_masked: string;
  registered_at: string;
}

export interface HoldingView {
  code: string; // 현금이면 "현금"
  name: string;
  target: number;
  quantity: number;
  value: number;
  weight: number;
}

export interface OperationView {
  status: OperationStatus;
  mode: Mode;
  portfolio_id: string | null;
  revision: number | null;
  backtest_id: number | null;
  strategy_name: string | null;
  macro_enabled: boolean;
  started_on: string | null;
  halt_reason: "이상감지" | "긴급중지" | "서버스위치" | null;
  halt_detail: string | null;
  balance_mismatch: boolean;
  max_sell_ratio: number | null;
  regimes: Partial<Regimes>;
  targets: HoldingView[];
  batch: {
    kind: string;
    status: string;
    order_on: string;
    orders: { code: string; name: string; quantity: number }[];
  } | null;
  events: { at: string; kind: string; text: string }[];
  accounts: AccountView[];
  real_enabled: boolean;
}

export interface BalanceView {
  total: number;
  cash: number;
  holdings: HoldingView[];
}

/** 보유 ETF가 담은 종목을 평가액 기준으로 합친 것. */
export interface LookThrough {
  components: { code: string; name: string; weight: number; etfs: string[] }[];
  etfs: {
    code: string;
    name: string;
    weight: number;
    count: number | null; // 조회하지 못했으면 null
    received: number;
    known: number;
  }[];
  cash: number;
  unknown: number;
}

/** 실행하기 전에 확인받을 내용. */
export interface Preview {
  cautions: string[];
  sells: {
    code: string;
    name: string;
    quantity: number;
    amount: number;
    tax: number;
  }[];
  needs_password: boolean;
}

export interface Mismatch {
  text: string;
  sells: string[];
}

export interface BatchRecord {
  id: number;
  mode: Mode;
  kind: string;
  status: string;
  calculated_on: string;
  order_on: string;
  note: string | null;
  orders: {
    code: string;
    name: string;
    side: string;
    quantity: number;
    price: number;
    filled: number;
    filled_amount: number;
    status: string;
    error: string | null;
  }[];
}

export interface Notice {
  id: number;
  created_at: string;
  subject: string;
  body: string;
}

// --- 거시판단 (backend/app/macro/router.py) ---

export type Axis = "금리" | "미국금리" | "환헤지" | "위험선호";
export type Regimes = Record<Axis, string>;

export interface MacroView {
  as_of: string | null; // 아직 판단하지 않았으면 null
  judged_at: string | null;
  regimes: Partial<Regimes>;
  scores: Partial<Record<Axis, number>>;
  indicators: {
    id: string;
    name: string;
    axes: Axis[];
    value: number | null;
    z: number | null;
    period: string | null;
  }[];
  skipped: string | null;
  history: { as_of: string; kind: string; changes: Partial<Regimes> }[];
}
