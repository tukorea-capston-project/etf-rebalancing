import { useState } from "react";
import { REASON } from "../backtest/reason";
import { api } from "../shared/api";
import { CASH } from "../shared/colors";
import { day, moment, percent, won } from "../shared/format";
import { useLoad } from "../shared/hooks";
import { HALT, MODE, useOperation } from "../shared/operation";
import type {
  BalanceView,
  BatchRecord,
  Notice,
  OperationView,
} from "../shared/types";
import { Card, Chip, ErrorText, Loading, Segments } from "../shared/ui";
import { HaltNotice } from "./ConfirmCard";
import { DashboardPreview, OrdersPreview } from "./PreviewPages";

export function DashboardPage() {
  const { operation, error } = useOperation();
  if (!operation) return <Loading error={error} />;
  return operation.status === "종료" ? (
    <DashboardPreview />
  ) : (
    <Live operation={operation} />
  );
}

function Live({ operation }: { operation: OperationView }) {
  const balance = useLoad(api.balance);
  const notices = useLoad(api.notices);
  return (
    <LiveDashboard
      operation={operation}
      balance={balance.data}
      balanceError={balance.error}
      notices={notices.data ?? []}
    />
  );
}

export function LiveDashboard({
  operation: o,
  balance,
  balanceError,
  notices,
}: {
  operation: OperationView;
  balance: BalanceView | null;
  balanceError: string | null;
  notices: Notice[];
}) {
  const stats: [string, string][] = [
    ["평가액", balance ? won(balance.total) : "–"],
    ["현금", balance ? won(balance.cash) : "–"],
    ["운용 시작", o.started_on ? day(o.started_on) : "–"],
    ["모드", `${MODE[o.mode]}투자`],
  ];
  return (
    <>
      <HaltNotice
        reason={o.halt_reason && HALT[o.halt_reason]}
        detail={o.halt_detail}
      />
      <h1>
        {o.strategy_name} <small>v{o.revision}</small>{" "}
        <Chip strong>{o.status}</Chip>
      </h1>
      {o.status === "시작대기" && (
        <p className="notice">
          다음 영업일 아침에 첫 목표 비중을 정하고 14:30부터 사요.
        </p>
      )}
      <ErrorText>{balanceError}</ErrorText>
      <dl className="stats">
        {stats.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <div className="columns even">
        <WeightsCard operation={o} balance={balance} />
        <Card title="다음 주문">
          {o.batch ? (
            <>
              <p>
                {day(o.batch.order_on)} 14:30 ·{" "}
                {REASON[o.batch.kind] ?? o.batch.kind}{" "}
                <Chip>{o.batch.status}</Chip>
              </p>
              <ul className="plain">
                {o.batch.orders.map((x) => (
                  <li key={x.code}>
                    {x.name} {x.quantity > 0 ? "매수" : "매도"}{" "}
                    {Math.abs(x.quantity).toLocaleString("ko-KR")}주
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p>예정된 주문이 없어요. 영업일 16:00마다 조건을 확인해요.</p>
          )}
          <p>
            <a href="#orders">주문 기록 보기</a>
          </p>
        </Card>
        <Card title="운용 이력">
          <ul className="issues">
            {o.events.slice(0, 10).map((e, i) => (
              <li key={i}>
                <Chip>{e.kind}</Chip>
                <span>
                  <small>{moment(e.at)}</small>
                  <br />
                  {e.text}
                </span>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="알림">
          {notices.length === 0 && <p>아직 보낸 알림이 없어요.</p>}
          {notices.slice(0, 10).map((n) => (
            <details key={n.id}>
              <summary>
                {n.subject} <small>{moment(n.created_at)}</small>
              </summary>
              <p className="lines">{n.body}</p>
            </details>
          ))}
        </Card>
      </div>
    </>
  );
}

function WeightsCard({
  operation: o,
  balance,
}: {
  operation: OperationView;
  balance: BalanceView | null;
}) {
  const held = new Map(balance?.holdings.map((h) => [h.code, h]));
  const rows = [
    ...o.targets.filter((t) => t.code !== CASH),
    // 목표에는 없지만 아직 팔지 않은 종목
    ...(balance?.holdings.filter(
      (h) => !o.targets.some((t) => t.code === h.code),
    ) ?? []),
  ].map((r) => ({
    code: r.code,
    name: r.name,
    target: r.target,
    now: held.get(r.code)?.weight ?? 0,
  }));
  rows.push({
    code: CASH,
    name: CASH,
    target: o.targets.find((t) => t.code === CASH)?.target ?? 0,
    now: balance?.total ? balance.cash / balance.total : 0,
  });
  const largest = Math.max(...rows.flatMap((r) => [r.now, r.target]), 0.01);
  return (
    <Card title="현재 비중 / 목표 비중">
      {o.targets.length === 0 ? (
        <p>아직 목표 비중을 정하지 않았어요.</p>
      ) : (
        <>
          <ul className="bars">
            {rows.map((r) => (
              <li key={r.code}>
                <span>{r.name}</span>
                <span className="track">
                  <i
                    style={{
                      width: `${(r.now / largest) * 100}%`,
                      background:
                        r.code === CASH ? "var(--cash)" : "var(--series-1)",
                    }}
                  />
                  <em style={{ left: `${(r.target / largest) * 100}%` }} />
                </span>
                <span>
                  {balance ? percent(r.now) : "–"} / 목표 {percent(r.target, 0)}
                </span>
              </li>
            ))}
          </ul>
          <p className="note">세로선이 목표 비중이에요.</p>
        </>
      )}
    </Card>
  );
}

export function OrdersPage() {
  const { data, error } = useLoad(api.orders);
  if (!data) return <Loading error={error} />;
  return data.length === 0 ? <OrdersPreview /> : <LiveOrders batches={data} />;
}

export function LiveOrders({ batches }: { batches: BatchRecord[] }) {
  const [kind, setKind] = useState("모두");
  const kinds = [...new Set(batches.map((b) => b.kind))];
  const shown = batches.filter((b) => kind === "모두" || b.kind === kind);
  return (
    <>
      <Segments
        label="종류"
        options={["모두", ...kinds].map((k) => ({
          value: k,
          label: REASON[k] ?? k,
        }))}
        value={kind}
        onChange={setKind}
      />
      {shown.map((b) => (
        <Card
          key={b.id}
          title={`${day(b.order_on)} ${REASON[b.kind] ?? b.kind}`}
        >
          <p>
            <Chip>{b.status}</Chip>{" "}
            <small>
              {MODE[b.mode]} · {day(b.calculated_on)} 계산
            </small>
          </p>
          {b.note && <p>{b.note}</p>}
          {b.orders.length === 0 ? (
            <p className="note">보낸 주문이 없어요.</p>
          ) : (
            <div className="scroll">
              <table className="numbers">
                <thead>
                  <tr>
                    <th>ETF</th>
                    <th>주문</th>
                    <th>지정가</th>
                    <th>체결</th>
                    <th>체결 금액</th>
                    <th>상태</th>
                  </tr>
                </thead>
                <tbody>
                  {b.orders.map((x, i) => (
                    <tr key={i}>
                      <td>{x.name}</td>
                      <td>
                        {x.side} {x.quantity.toLocaleString("ko-KR")}주
                      </td>
                      <td>{won(x.price)}</td>
                      <td>{x.filled.toLocaleString("ko-KR")}주</td>
                      <td>{won(x.filled_amount)}</td>
                      <td>{x.error ?? x.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      ))}
    </>
  );
}
