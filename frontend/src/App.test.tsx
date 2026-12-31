import { renderToString } from "react-dom/server";
import { afterEach, expect, test, vi } from "vitest";
import { ReportView } from "./backtest/ReportView";
import { RobustnessCard } from "./backtest/RobustnessCard";
import demo from "./mocks/demo.json";
import { latestApproved } from "./operation/preview";
import { Accounts } from "./operation/AccountPage";
import { Components } from "./operation/ComponentsPage";
import { LiveDashboard, LiveOrders } from "./operation/LivePages";
import { Dashboard } from "./operation/PreviewPages";
import { Manage } from "./operation/StartPage";
import { RegimeView } from "./regime/RegimePage";
import { api } from "./shared/api";
import { parseRoute } from "./shared/route";
import type {
  DraftView,
  Job,
  OperationView,
  StrategySummary,
} from "./shared/types";
import { toForm, toRequest } from "./strategy/conditionForm";
import { FlowTab, HoldingsTab, SummaryTab } from "./strategy/DraftTabs";
import { toBlocks } from "./strategy/portfolio";
import { AnswerText } from "./strategy/QuestionAnswer";
import { Understood } from "./strategy/Understood";
import { toRows } from "./strategy/rows";

// 백엔드 로직이 만든 실제 응답입니다 (backend/tests/demo_data.py)
const { ready, ranked, job, strategies } = demo as unknown as {
  ready: DraftView;
  ranked: DraftView;
  job: Job;
  strategies: StrategySummary[];
};
const text = (html: string) =>
  html.replaceAll(/<!-- -->|<[^>]*>/g, "").replaceAll("&amp;", "&");

afterEach(() => vi.unstubAllGlobals());

test("블록의 비중 합은 100%다", () => {
  expect(toBlocks(ready.draft).reduce((sum, b) => sum + b.percent, 0)).toBe(
    100,
  );
});

test("백엔드 응답으로 전략 확인 화면이 그려진다", () => {
  const html = text(
    renderToString(
      <>
        <Understood view={ready} />
        <SummaryTab view={ready} />
        <HoldingsTab draft={ready.draft} />
        <FlowTab view={ready} />
      </>,
    ),
  );
  expect(html).toContain(ready.draft.confirm_text);
  for (const h of ready.draft.holdings) expect(html).toContain(h.etf_code);
  expect(html).not.toMatch(/undefined|NaN/);
});

test("백엔드 응답으로 백테스트와 대시보드가 그려진다", () => {
  const report = job.report!;
  const html = text(
    renderToString(
      <>
        <ReportView job={job} report={report} />
        <Dashboard job={job} report={report} />
      </>,
    ),
  );
  expect(html).toContain("마지막 날 평가액");
  expect(html).toContain("해마다의 수익률");
  expect(html).toContain("실제 계좌가 아니에요");
  expect(html).not.toMatch(/undefined|NaN/);
});

test("거시판단 결과가 있으면 두 운용을 나란히 비교한다", () => {
  const html = text(
    renderToString(<ReportView job={job} report={job.report!} />),
  );
  expect(html).toContain("고정비중과 거시판단 비교");
  expect(html).toContain("뉴스 헤드라인 분위기 점수");
  const fixedOnly = text(
    renderToString(
      <ReportView job={job} report={{ ...job.report!, macro: null }} />,
    ),
  );
  expect(fixedOnly).not.toContain("거시판단");
});

const operation: OperationView = {
  status: "운용중",
  mode: "mock",
  portfolio_id: "pf",
  revision: 2,
  backtest_id: 1,
  strategy_name: "전세금",
  macro_enabled: true,
  started_on: "2026-12-01",
  halt_reason: "긴급중지",
  halt_detail: "사용자가 멈췄습니다.",
  balance_mismatch: false,
  max_sell_ratio: null,
  regimes: { 위험선호: "회피" },
  targets: [
    {
      code: "069500",
      name: "가상 200",
      target: 0.9,
      quantity: 0,
      value: 0,
      weight: 0,
    },
    {
      code: "현금",
      name: "현금",
      target: 0.1,
      quantity: 0,
      value: 0,
      weight: 0,
    },
  ],
  batch: {
    kind: "밴드",
    status: "대기",
    order_on: "2026-12-30",
    orders: [{ code: "069500", name: "가상 200", quantity: -3 }],
  },
  events: [{ at: "2026-12-29T07:00:00Z", kind: "정지", text: "멈췄습니다." }],
  accounts: [
    {
      mode: "mock",
      account_masked: "****3456",
      registered_at: "2026-12-01T00:00:00Z",
    },
  ],
  real_enabled: false,
};

test("운용 화면들이 서버 응답으로 그려진다", () => {
  const order = { code: "069500", name: "가상 200", side: "매도", quantity: 3 };
  const html = text(
    renderToString(
      <>
        <LiveDashboard
          operation={operation}
          balance={{ total: 1000, cash: 100, holdings: [] }}
          balanceError={null}
          notices={[]}
        />
        <LiveOrders
          batches={[
            {
              ...operation.batch!,
              id: 1,
              mode: "mock",
              calculated_on: "2026-12-29",
              note: null,
              orders: [
                {
                  ...order,
                  price: 100,
                  filled: 3,
                  filled_amount: 300,
                  status: "끝남",
                  error: null,
                },
              ],
            },
          ]}
        />
        <Manage operation={operation} strategies={strategies} />
        <Accounts operation={operation} />
      </>,
    ),
  );
  expect(html).toContain("자동 주문이 멈춰 있어요 (긴급 중지)");
  expect(html).toContain("가상 200 매도 3주");
  expect(html).toContain("2026.12.29 16:00"); // 한국 시각
  expect(html).toContain("이 서버에서는 실전투자를 켜지 않았어요");
  expect(html).not.toMatch(/undefined|NaN/);
});

test("구성종목 화면은 합친 비중과 받지 못한 부분을 보여 준다", () => {
  const found = {
    components: [
      { code: "005930", name: "삼성전자", weight: 0.2, etfs: ["가", "나"] },
    ],
    etfs: [
      {
        code: "069500",
        name: "가",
        weight: 0.6,
        count: 201,
        received: 30,
        known: 0.8,
      },
      {
        code: "360750",
        name: "나",
        weight: 0.3,
        count: null,
        received: 0,
        known: 0,
      },
    ],
    cash: 0.1,
    unknown: 0.42,
  };
  const html = text(renderToString(<Components found={found} />));
  expect(html).toContain("삼성전자20.0% 가 외 1개");
  expect(html).toContain("받지 못한 부분 42.0%");
  expect(html).toContain("201개 중 30개");
  expect(html).toContain("조회하지 못함");
  const empty = { components: [], etfs: [], cash: 1, unknown: 0 };
  expect(text(renderToString(<Components found={empty} />))).toContain(
    "아직 보유한 ETF가 없어요",
  );
});

test("국면 화면은 받지 못한 지표를 드러낸다", () => {
  const macro = {
    as_of: "2026-12-24",
    judged_at: "2026-12-26T00:00:00Z",
    regimes: {
      금리: "하락",
      미국금리: "중립",
      환헤지: "중립",
      위험선호: "회피",
    },
    scores: { 금리: -1.57 },
    indicators: [
      {
        id: "vkospi",
        name: "VKOSPI",
        axes: ["위험선호" as const],
        value: null,
        z: null,
        period: null,
      },
    ],
    skipped: null,
    history: [{ as_of: "2026-12-04", kind: "정기", changes: { 금리: "하락" } }],
  };
  const html = text(renderToString(<RegimeView macro={macro} switches={[]} />));
  expect(html).toContain("받지 못함");
  expect(html).toContain("2026.12.04정기금리 하락");
  expect(html).not.toMatch(/undefined|NaN/);
  const empty = { ...macro, as_of: null };
  expect(
    text(renderToString(<RegimeView macro={empty} switches={[]} />)),
  ).toContain("아직 국면을 판단하지 않았어요");
});

test("순위로 고른 근거와 반영하지 못한 말을 보여 준다", () => {
  const rows = toRows(ranked);
  const ranking = rows.find((r) => r.label === "순위로 고르기")!;
  expect(ranking.quote).toContain("거래대금 높은 섹터");
  for (const r of ranked.draft.construction!.ranked!)
    expect(ranking.value).toContain(r.value);
  const html = text(
    renderToString(
      <>
        <Understood view={ranked} onRemove={() => {}} />
        <SummaryTab view={ranked} />
      </>,
    ),
  );
  expect(html).toContain("보수 자료가 없어");
  expect(html).toContain("순위 1위");
  expect(html).not.toMatch(/undefined|NaN/);
});

test("말하지 않은 기본 묶음만 빼기 버튼으로 뺄 수 있다", () => {
  const removable = toRows(ranked).filter((r) => r.remove);
  expect(removable.map((r) => r.remove)).toEqual(["국내 채권 빼줘"]);
  expect(removable.every((r) => r.source === "기본값")).toBe(true);
});

test("기준값을 바꿔 본 결과와 과최적화 확률을 보여 준다", () => {
  const { robustness } = job.report!;
  const html = renderToString(<RobustnessCard robustness={robustness!} />);
  expect(robustness!.rows).toHaveLength(22);
  expect(html).toContain("정한 값 그대로");
  expect(html).toContain("성적으로 기준값을 골랐다면");
});

test("견고성 표를 계산하지 못했으면 이유만 보여 준다", () => {
  const html = renderToString(
    <RobustnessCard
      robustness={{
        skipped_reason: "기간이 짧아요.",
        start: null,
        end: null,
        chosen: null,
        chosen_labels: {},
        rows: [],
        pbo: null,
      }}
    />,
  );
  expect(html).toContain("기간이 짧아요.");
  expect(html).not.toContain("<table");
});

test("질문의 답에는 근거로 쓴 사전 항목을 붙인다", () => {
  const html = text(
    renderToString(
      <AnswerText reply={{ text: "답이에요.", sources: ["밴드", "국면"] }} />,
    ),
  );
  expect(html).toContain("찾아본 항목: 밴드, 국면");
  const unknown = renderToString(
    <AnswerText reply={{ text: "사전에 없어요.", sources: [] }} />,
  );
  expect(unknown).not.toContain("찾아본 항목");
});

test("비중 비교의 첫 칸은 종료일 목표가 아니라 확인한 전략이다", () => {
  const holdings = [{ ...job.strategy.holdings[0], base: 0.37 }];
  const html = text(
    renderToString(
      <ReportView
        job={{ ...job, strategy: { ...job.strategy, holdings } }}
        report={job.report!}
      />,
    ),
  );
  expect(html).toContain("37%");
});

test("새 칸이 없는 예전 결과도 그려진다", () => {
  const { yearly, drawdown, final_value, ...old } = job.report!;
  expect([yearly, drawdown, final_value]).not.toContain(undefined);
  const html = renderToString(
    <ReportView job={{ ...job, runs: undefined }} report={old} />,
  );
  expect(html).not.toMatch(/undefined|NaN/);
});

test("조건은 지금 방식에 쓰는 값만 보낸다", () => {
  const form = { ...toForm(ready.draft), cycle: "분기" as const, monthly: 0 };
  const [amounts, band] = toRequest({ ...form, condition: "밴드" });
  expect(band).toMatchObject({ cycle: null, day: null, start_month: null });
  expect(amounts.monthly_contribution_day).toBeNull();
  const cycle = toRequest({ ...form, condition: "주기" })[1];
  expect(cycle.band).toBeNull();
  expect(cycle.start_month).not.toBeNull();
  expect(
    toRequest({ ...form, condition: "주기", cycle: "월" })[1].start_month,
  ).toBeNull();
});

test("가장 최근에 승인한 백테스트를 고른다", () => {
  const at = (id: number, approved_at: string | null) => ({
    ...strategies[0],
    backtest: { id, status: "완료" as const, approved_at },
  });
  expect(latestApproved([at(1, null)])).toBeNull();
  expect(
    latestApproved([
      at(1, "2026-12-01T00:00:00Z"),
      at(2, "2026-12-03T00:00:00Z"),
      at(3, null),
    ]),
  ).toBe(2);
});

test("주소를 화면과 번호로 나눈다", () => {
  expect(parseRoute("")).toEqual(["new"]);
  expect(parseRoute("#drafts/dr_1/flow")).toEqual(["drafts", "dr_1", "flow"]);
});

test("서버의 오류 문장을 그대로 보여 주고, 401이면 로그아웃을 알린다", async () => {
  const dispatchEvent = vi.fn();
  vi.stubGlobal("window", { dispatchEvent });
  vi.stubGlobal("fetch", async () =>
    Response.json({ detail: "로그인이 필요합니다." }, { status: 401 }),
  );
  await expect(api.strategies()).rejects.toThrow("로그인이 필요합니다.");
  expect(dispatchEvent).toHaveBeenCalledOnce();
});
