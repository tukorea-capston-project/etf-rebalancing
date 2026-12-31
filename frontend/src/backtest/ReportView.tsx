import { useMemo, useState } from "react";
import { day, percent, signedPercent, won } from "../shared/format";
import type { Job, MacroReport, Report, Run, RunResult } from "../shared/types";
import { Card, Segments } from "../shared/ui";
import type { Point } from "./chart";
import { LineChart } from "./LineChart";
import { RobustnessCard } from "./RobustnessCard";
import { TradeTable } from "./TradeTable";

const FEW_TRADES = 10;
const MANY_TRADES = 200;

type Way = "고정비중" | "거시판단";

export function ReportView({ job, report: r }: { job: Job; report: Report }) {
  const [way, setWay] = useState<Way>("고정비중");
  const macro = way === "거시판단" ? r.macro : null;
  const shown: Report = macro ? { ...r, ...macro } : r;
  return (
    <>
      {r.start_adjusted_reason && (
        <p className="notice">{r.start_adjusted_reason}</p>
      )}
      {r.macro && <Compare report={r} macro={r.macro} />}
      {r.macro && (
        <Segments
          label="자세히 볼 운용"
          options={[
            { value: "고정비중", label: "고정비중 운용" },
            { value: "거시판단", label: "거시판단 운용" },
          ]}
          value={way}
          onChange={setWay}
        />
      )}
      <Summary report={shown} />
      <div className="columns">
        <Growth report={r} />
        {shown.yearly && shown.yearly.length > 0 && (
          <Yearly years={shown.yearly} />
        )}
      </div>
      <div className="columns even">
        <Weights job={job} report={shown} />
        <Costs report={shown} />
      </div>
      {job.runs && job.runs.length > 1 && <Runs job={job} runs={job.runs} />}
      {macro ? <Switches macro={macro} /> : <Trades report={r} />}
      {macro && r.robustness && <RobustnessCard robustness={r.robustness} />}
      <p className="note">
        그날까지 알 수 있던 정보만 써서 계산했어요. 과거 결과가 앞으로의 수익을
        보장하지는 않아요.
      </p>
    </>
  );
}

/** 같은 기간·금액·비용으로 돌린 두 운용을 나란히 놓습니다. */
function Compare({
  report: r,
  macro: m,
}: {
  report: Report;
  macro: MacroReport;
}) {
  const count = (x: RunResult) =>
    Object.values(x.rebalances).reduce((sum, n) => sum + n, 0);
  const cost = (x: RunResult) =>
    Object.values(x.costs).reduce((sum, c) => sum + c, 0);
  const ratio = (v: number | null) => (v === null ? "–" : v.toFixed(2));
  const rows: [string, (x: RunResult) => string][] = [
    ["누적 수익률", (x) => signedPercent(x.metrics.total_return)],
    [
      "연평균 수익률",
      (x) => (x.metrics.cagr === null ? "–" : signedPercent(x.metrics.cagr)),
    ],
    ["최대 낙폭", (x) => percent(x.metrics.mdd)],
    ["변동성", (x) => percent(x.metrics.volatility)],
    ["샤프", (x) => ratio(x.metrics.sharpe)],
    ["비용 합계", (x) => won(cost(x))],
    ["리밸런싱", (x) => `${count(x)}회`],
  ];
  const missing = Object.values(m.missing_indicators);
  return (
    <Card title="고정비중과 거시판단 비교">
      <div className="scroll">
        <table className="numbers">
          <thead>
            <tr>
              <th>지표</th>
              <th>고정비중 운용</th>
              <th>거시판단 운용</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, value]) => (
              <tr key={label}>
                <td>{label}</td>
                <td>{value(r)}</td>
                <td>{value(m)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="note">
        {m.active_from
          ? `거시판단은 ${day(m.active_from)}부터 작동했어요.${m.active_from > r.start ? " 그전에는 국면 지표가 모자라 고정비중과 똑같이 움직여요." : ""}`
          : "이 기간에는 국면 지표가 모자라 거시판단이 작동하지 않았어요."}
        {missing.length > 0 &&
          ` 마지막 날에 받지 못해 빼고 판단한 지표: ${missing.join(", ")}.`}
      </p>
    </Card>
  );
}

function Switches({ macro: m }: { macro: MacroReport }) {
  const [all, setAll] = useState(false);
  const latest = useMemo(() => m.switches.toReversed(), [m]);
  const shown = latest.slice(0, all ? MANY_TRADES : FEW_TRADES);
  return (
    <Card title={`국면 전환 ${latest.length.toLocaleString("ko-KR")}번`}>
      <p className="note">이 중 ETF가 바뀐 것은 {m.etf_changes}번이에요.</p>
      {shown.map((s) => (
        <details key={s.record.as_of}>
          <summary>
            <span className="date">{day(s.record.as_of)}</span>{" "}
            {s.notice.split("\n")[0]}
          </summary>
          <p className="lines">{s.notice}</p>
        </details>
      ))}
      {latest.length > FEW_TRADES && (
        <button type="button" className="quiet" onClick={() => setAll(!all)}>
          {all ? "접기" : "더 보기"}
        </button>
      )}
    </Card>
  );
}

function Summary({ report: r }: { report: Report }) {
  const m = r.metrics;
  const value = r.final_value ?? r.points[r.points.length - 1].value;
  const gain = value - r.deposited;
  const fall = r.drawdown;
  const stats: [string, string, string][] = [
    [
      "마지막 날 평가액",
      won(value),
      `넣은 돈 ${won(r.deposited)} · ${gain >= 0 ? "이익" : "손실"} ${won(Math.abs(gain))}`,
    ],
    [
      "누적 수익률 (TWR)",
      signedPercent(m.total_return),
      m.cagr === null
        ? "1년보다 짧아 연평균은 내지 않아요"
        : `연평균(CAGR) ${signedPercent(m.cagr)}`,
    ],
    [
      "최대 낙폭 (MDD)",
      percent(m.mdd),
      fall
        ? `${day(fall.peak)} → ${day(fall.bottom)} · ${
            fall.recovered
              ? `${day(fall.recovered)}에 회복`
              : "아직 회복하지 못했어요"
          }`
        : "고점에서 가장 크게 떨어진 폭이에요",
    ],
    [
      "변동성",
      percent(m.volatility),
      m.sharpe === null
        ? "샤프·소르티노는 CD금리를 수집하면 계산돼요"
        : `샤프 ${m.sharpe.toFixed(2)} · 소르티노 ${m.sortino?.toFixed(2) ?? "–"}`,
    ],
  ];
  return (
    <dl className="stats">
      {stats.map(([label, main, detail]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{main}</dd>
          <dd className="detail">{detail}</dd>
        </div>
      ))}
    </dl>
  );
}

function Growth({ report: r }: { report: Report }) {
  const [shown, setShown] = useState<"수익률" | "평가액">("수익률");
  const rate = shown === "수익률";
  const points = useMemo<Point[]>(
    () => r.points.map((p) => [p.day, rate ? p.total_return : p.value]),
    [r, rate],
  );
  // 두 운용을 함께 그립니다. 고정비중이 늘 첫 번째 선입니다
  const other = useMemo(
    () =>
      r.macro
        ? {
            name: "거시판단",
            values: r.macro.points.map((p) =>
              rate ? p.total_return : p.value,
            ),
          }
        : undefined,
    [r, rate],
  );
  return (
    <Card title={rate ? "누적 수익률" : "평가액"}>
      <Segments
        label="차트에 보일 값"
        options={[
          { value: "수익률", label: "수익률" },
          { value: "평가액", label: "평가액" },
        ]}
        value={shown}
        onChange={setShown}
      />
      <LineChart
        name={other ? "고정비중" : rate ? "누적 수익률" : "평가액"}
        points={points}
        other={other}
        format={rate ? signedPercent : won}
        formatTick={
          rate
            ? (v) => percent(v, Math.abs(v * 100) % 1 > 0.01 ? 1 : 0)
            : (v) => `${Math.round(v / 10_000).toLocaleString("ko-KR")}만`
        }
        zero={rate}
      />
      <p className="note">
        {rate
          ? "넣고 뺀 돈의 영향을 뺀 수익률이에요."
          : "적립금을 넣으면 그만큼 평가액도 늘어요."}
      </p>
    </Card>
  );
}

function Yearly({ years }: { years: NonNullable<Report["yearly"]> }) {
  const largest = Math.max(...years.map((y) => Math.abs(y.total_return)), 0.01);
  return (
    <Card title="해마다의 수익률">
      <ul className="years">
        {years.map((y) => {
          const width = `${(Math.abs(y.total_return) / largest) * 50}%`;
          const up = y.total_return >= 0;
          return (
            <li key={y.year}>
              <span>
                {y.year}
                {y.partial && <small>*</small>}
              </span>
              <span className="track" aria-hidden="true">
                <i
                  data-up={up}
                  style={up ? { left: "50%", width } : { right: "50%", width }}
                />
              </span>
              <b>{signedPercent(y.total_return)}</b>
            </li>
          );
        })}
      </ul>
      {years.some((y) => y.partial) && (
        <p className="note">* 1년을 다 채우지 못한 해예요.</p>
      )}
    </Card>
  );
}

function Weights({ job, report: r }: { job: Job; report: Report }) {
  const confirmed = Object.fromEntries(
    job.strategy.holdings.map((h) => [h.etf_code, h.base]),
  );
  const columns = [confirmed, r.start_weights, r.end_weights];
  const codes = [...new Set(columns.flatMap((c) => Object.keys(c)))];
  const cash = columns.map((c) =>
    Math.max(0, 1 - Object.values(c).reduce((sum, w) => sum + w, 0)),
  );
  const cell = (w: number | undefined) => (w ? percent(w, 0) : "–");
  const changed = Object.keys(confirmed).some((c) => !(c in r.start_weights));
  return (
    <Card title="비중 비교">
      <div className="scroll">
        <table className="numbers">
          <thead>
            <tr>
              <th>ETF</th>
              <th>확인한 전략</th>
              <th>시작한 날</th>
              <th>마지막 날</th>
            </tr>
          </thead>
          <tbody>
            {codes.map((code) => (
              <tr key={code}>
                <td>{r.names[code] ?? code}</td>
                {columns.map((c, i) => (
                  <td key={i}>{cell(c[code])}</td>
                ))}
              </tr>
            ))}
            {cash.some((w) => w >= 0.005) && (
              <tr>
                <td>현금</td>
                {cash.map((w, i) => (
                  <td key={i}>{cell(w >= 0.005 ? w : 0)}</td>
                ))}
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {changed && (
        <p className="note">
          말씀하신 ETF가 아닌 것은 {day(r.start)} 데이터로 다시 골랐어요. 오늘
          고른 ETF로 과거를 사면 결과가 실제보다 좋아 보이기 때문이에요.
        </p>
      )}
      {r.substitutions.map((s) => (
        <p key={s.etf + s.substitute} className="note">
          {r.names[s.etf] ?? s.etf} 대신{" "}
          {s.until ? `${day(s.until)}까지` : "끝까지"}{" "}
          {r.names[s.substitute] ?? s.substitute}를 담았어요. 그때는 담을 수
          없던 ETF예요.
        </p>
      ))}
    </Card>
  );
}

function Costs({ report: r }: { report: Report }) {
  const total = Object.values(r.costs).reduce((sum, c) => sum + c, 0);
  const kinds = Object.entries(r.rebalances)
    .filter(([, n]) => n > 0)
    .map(([kind, n]) => `${kind} ${n}회`);
  const rows: [string, string][] = [
    ["수수료", won(r.costs.fee)],
    ["슬리피지", won(r.costs.slippage)],
    ["세금 (분배금)", won(r.costs.distribution_tax)],
    ["세금 (매매차익)", won(r.costs.gains_tax)],
    ["비용 합계", won(total)],
    ["리밸런싱", kinds.join(" · ") || "없음"],
    ["회전율 (1년)", percent(r.metrics.turnover)],
    ["상장폐지로 바꾼 ETF", `${r.replacements.length}개`],
  ];
  return (
    <Card title="비용과 리밸런싱">
      <table className="numbers">
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <td>{label}</td>
              <td>{value}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="note">수익률은 이 비용을 모두 뺀 값이에요.</p>
    </Card>
  );
}

function Runs({ job, runs }: { job: Job; runs: Run[] }) {
  return (
    <Card title="이 전략의 다른 결과">
      <div className="scroll">
        <table className="numbers">
          <thead>
            <tr>
              <th>기간</th>
              <th>누적 수익률</th>
              <th>연평균</th>
              <th>최대 낙폭</th>
              <th>상태</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((x) => (
              <tr key={x.id} data-current={x.id === job.id}>
                <td>
                  {x.start && x.end ? (
                    <>
                      <span className="date">{day(x.start)} ~</span>{" "}
                      <span className="date">{day(x.end)}</span>
                    </>
                  ) : (
                    "가장 긴 기간"
                  )}
                </td>
                <td>
                  {x.total_return === null
                    ? "–"
                    : signedPercent(x.total_return)}
                </td>
                <td>{x.cagr === null ? "–" : signedPercent(x.cagr)}</td>
                <td>{percent(x.mdd)}</td>
                <td>
                  {x.id === job.id ? (
                    "보는 중"
                  ) : (
                    <a href={`#backtests/${x.id}`}>
                      {x.status === "완료" ? "보기" : x.status}
                    </a>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Trades({ report: r }: { report: Report }) {
  const [all, setAll] = useState(false);
  const latest = useMemo(() => r.trades.toReversed(), [r]);
  const shown = latest.slice(0, all ? MANY_TRADES : FEW_TRADES);
  return (
    <Card title={`매매 기록 ${latest.length.toLocaleString("ko-KR")}건`}>
      <TradeTable trades={shown} report={r} />
      {latest.length > FEW_TRADES && (
        <button type="button" className="quiet" onClick={() => setAll(!all)}>
          {all ? "접기" : "더 보기"}
        </button>
      )}
      {all && latest.length > MANY_TRADES && (
        <p className="note">최근 {MANY_TRADES}건까지 보여 줘요.</p>
      )}
    </Card>
  );
}
