import { useMemo, useState } from "react";
import type { Point } from "../backtest/chart";
import { LineChart } from "../backtest/LineChart";
import { REASON } from "../backtest/reason";
import { TradeTable } from "../backtest/TradeTable";
import { CASH, colorOf } from "../shared/colors";
import { percent, signedPercent, won } from "../shared/format";
import { useLoad } from "../shared/hooks";
import type { Job, Report } from "../shared/types";
import { Card, Loading, Segments } from "../shared/ui";
import { loadPreview } from "./preview";

const MAX_ROWS = 100;

/** 운용하기 전에 보여 주는, 승인한 백테스트 결과. */
export function DashboardPreview() {
  const { data, error } = useLoad(loadPreview);
  if (!data) return <Loading error={error} />;
  if (!data.job?.report) return <NoPreview />;
  return <Dashboard job={data.job} report={data.job.report} />;
}

export function OrdersPreview() {
  const { data, error } = useLoad(loadPreview);
  if (!data) return <Loading error={error} />;
  if (!data.job?.report) return <NoPreview />;
  return <Orders job={data.job} report={data.job.report} />;
}

function NoPreview() {
  return (
    <Card title="아직 운용 중인 전략이 없어요">
      <p>
        <a href="#strategies">내 전략·백테스트</a>에서 백테스트를 승인하면, 그
        결과를 여기에서 미리 볼 수 있어요. 운용을 시작하면 실제 계좌로 바뀌어요.
      </p>
    </Card>
  );
}

function PreviewNote({ job }: { job: Job }) {
  return (
    <p className="notice">
      실제 계좌가 아니에요. 승인한 {job.strategy.name} v{job.revision}의
      백테스트 결과예요. <a href="#start">운용을 시작</a>하면 실제 운용 기록으로
      바뀌어요.
    </p>
  );
}

export function Dashboard({ job, report: r }: { job: Job; report: Report }) {
  const points = useMemo<Point[]>(
    () => r.points.map((p) => [p.day, p.value]),
    [r],
  );
  const last = r.points[r.points.length - 1];
  const codes = [
    ...new Set([
      ...Object.keys(r.start_weights),
      ...Object.keys(r.end_weights),
    ]),
  ];
  const order = [...new Set(codes.map((c) => r.groups[c]))];
  const cashOf = (weights: Record<string, number>) =>
    Math.max(0, 1 - Object.values(weights).reduce((sum, w) => sum + w, 0));
  const rows = [
    ...codes.map((c) => ({
      key: c,
      name: r.names[c] ?? c,
      group: r.groups[c],
      now: r.end_weights[c] ?? 0,
      target: r.start_weights[c] ?? 0,
    })),
    {
      key: "cash",
      name: CASH,
      group: CASH,
      now: cashOf(r.end_weights),
      target: cashOf(r.start_weights),
    },
  ];
  const largest = Math.max(...rows.flatMap((w) => [w.now, w.target]));
  const stats: [string, string][] = [
    ["평가액", won(last.value)],
    ["누적 수익률 (TWR)", signedPercent(r.metrics.total_return)],
    ["넣은 돈", won(r.deposited)],
    ["최대 낙폭", percent(r.metrics.mdd)],
  ];
  return (
    <>
      <PreviewNote job={job} />
      <dl className="stats">
        {stats.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <div className="columns even">
        <Card title="평가액 추이">
          <LineChart
            name="평가액"
            points={points}
            format={won}
            zero={false}
            formatTick={(v) => `${Math.round(v / 10000).toLocaleString()}만`}
          />
        </Card>
        <Card title="마지막 날 비중 / 목표 비중">
          <ul className="bars">
            {rows.map((w) => (
              <li key={w.key}>
                <span>{w.name}</span>
                <span className="track">
                  <i
                    style={{
                      width: `${(w.now / largest) * 100}%`,
                      background: colorOf(w.group, order),
                    }}
                  />
                  <em style={{ left: `${(w.target / largest) * 100}%` }} />
                </span>
                <span>
                  {percent(w.now, 0)} / 목표 {percent(w.target, 0)}
                </span>
              </li>
            ))}
          </ul>
          <p className="note">세로선이 목표 비중이에요.</p>
        </Card>
        <Card title="최근 리밸런싱·주문">
          <TradeTable trades={r.trades.slice(-5).toReversed()} report={r} />
          <p>
            <a href="#orders">전체 기록 보기</a>
          </p>
        </Card>
        <Card title="자동 운용 흐름">
          <ol className="steps">
            <li>영업일 16:00 · 리밸런싱 계산</li>
            <li>다음 영업일 아침 · 국면 판단</li>
            <li>그날 14:30 · 주문, 결과는 이메일로</li>
          </ol>
        </Card>
      </div>
    </>
  );
}

function Orders({ job, report }: { job: Job; report: Report }) {
  const [kind, setKind] = useState("모두");
  const kinds = [...new Set(report.trades.map((t) => t.reason))];
  const trades = report.trades
    .filter((t) => kind === "모두" || t.reason === kind)
    .toReversed();
  return (
    <>
      <PreviewNote job={job} />
      <Card title="리밸런싱·주문 기록">
        <Segments
          label="종류"
          options={["모두", ...kinds].map((k) => ({
            value: k,
            label: REASON[k] ?? k,
          }))}
          value={kind}
          onChange={setKind}
        />
        <TradeTable trades={trades.slice(0, MAX_ROWS)} report={report} />
        <p className="note">
          {trades.length > MAX_ROWS
            ? `모두 ${trades.length}건 중 최근 ${MAX_ROWS}건이에요.`
            : `모두 ${trades.length}건이에요.`}
        </p>
      </Card>
    </>
  );
}
