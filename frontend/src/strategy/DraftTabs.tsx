import { colorOf } from "../shared/colors";
import { day, percent, won } from "../shared/format";
import type { Draft, DraftView } from "../shared/types";
import { Card } from "../shared/ui";
import { type Block, groupOrder, toBlocks } from "./portfolio";

export function SummaryTab({ view }: { view: DraftView }) {
  const { draft } = view;
  const blocks = toBlocks(draft);
  const order = groupOrder(draft);
  return (
    <>
      <div className="columns">
        <Card title="포트폴리오">
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>묶음</th>
                  <th>대표 ETF</th>
                  <th>비중</th>
                  <th>출처</th>
                </tr>
              </thead>
              <tbody>
                {blocks.map((b) => (
                  <tr key={b.key}>
                    <td>
                      <i style={{ background: colorOf(b.group, order) }} />
                      {b.group}
                    </td>
                    <td>
                      {b.key === "cash" ? (
                        "—"
                      ) : (
                        <>
                          {b.name} <small>{b.key}</small>
                        </>
                      )}
                    </td>
                    <td>{b.percent}%</td>
                    <td>{b.source}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="note">
            말씀하지 않은 종목은 서로 덜 닮은 ETF로(minimax), 말씀하지 않은
            비중은 위험이 고르게 나뉘게(HRP) 계산했어요.
          </p>
        </Card>
        <div className="stacked">
          <Card title="만들어지는 과정">
            <BlockStack blocks={blocks} order={order} />
          </Card>
          <Card title="전략 다이어그램">
            <Diagram draft={draft} />
          </Card>
        </div>
      </div>
    </>
  );
}

function BlockStack({ blocks, order }: { blocks: Block[]; order: string[] }) {
  return (
    <div className="split">
      <ol className="stack" aria-label="포트폴리오 비중">
        {blocks.map((b, i) => (
          <li
            key={b.key}
            style={{
              flexGrow: b.percent,
              background: colorOf(b.group, order),
              animationDelay: `${i * 220}ms`,
            }}
          >
            <span className="sr-only">
              {b.name} {b.percent}%
            </span>
          </li>
        ))}
      </ol>
      <ul className="legend" aria-hidden="true">
        {blocks.toReversed().map((b) => (
          <li key={b.key}>
            <span>{b.name}</span>
            <b>{b.percent}%</b>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** 투자금이 자산군, ETF로 나뉘는 모습. 형태는 아직 정하지 않은 잠정 모양입니다. */
function Diagram({ draft }: { draft: Draft }) {
  const classes = new Map<string, Draft["holdings"]>();
  for (const h of draft.holdings) {
    const list = classes.get(h.group.asset_class) ?? [];
    classes.set(h.group.asset_class, [...list, h]);
  }
  return (
    <div className="tree">
      <b>{won(draft.slots.capital_krw?.value ?? 0)}</b>
      <ul>
        {[...classes].map(([name, holdings]) => (
          <li key={name}>
            <b>
              {name} {holdings.reduce((sum, h) => sum + h.percent, 0)}%
            </b>
            <ul>
              {holdings.map((h) => (
                <li key={h.etf_code}>
                  {h.name} {h.percent}%
                </li>
              ))}
            </ul>
          </li>
        ))}
        {draft.cash_percent > 0 && (
          <li>
            <b>현금 {draft.cash_percent}%</b>
          </li>
        )}
      </ul>
    </div>
  );
}

export function HoldingsTab({ draft }: { draft: Draft }) {
  const c = draft.construction;
  if (!c) return null;
  const names = Object.fromEntries(
    draft.holdings.map((h) => [h.etf_code, h.name]),
  );
  const name = (code: string) => names[code] ?? code;
  return (
    <>
      <Card title="고른 ETF">
        <p className="note">{day(c.as_of)}까지의 시세로 계산했어요.</p>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>ETF</th>
                <th>변동성</th>
                <th>제한 전 비중</th>
                <th>최종 비중</th>
              </tr>
            </thead>
            <tbody>
              {draft.holdings.map((h) => (
                <tr key={h.etf_code}>
                  <td>
                    {h.name} <small>{h.etf_code}</small>
                  </td>
                  <td>{percent(c.volatility[h.etf_code] ?? null)}</td>
                  <td>{percent(c.hrp[h.etf_code] ?? null)}</td>
                  <td>{h.percent}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="note">
          덜 출렁이는 ETF에 비중을 더 준 뒤, 한 종목을 5~50%에 맞춰요.
        </p>
      </Card>
      <Card title="묶음마다 비교한 후보">
        <ul className="plain">
          {Object.entries(c.candidates).map(([group, codes]) => (
            <li key={group}>
              <b>{group}</b> 후보 {codes.length}개 중{" "}
              {codes
                .filter((x) => names[x])
                .map(name)
                .join(", ") || "—"}
            </li>
          ))}
        </ul>
        {c.max_pair && c.max_correlation !== null && (
          <p>
            고른 조합에서 가장 비슷한 두 ETF는 {name(c.max_pair[0])},{" "}
            {name(c.max_pair[1])}이고 상관계수는 {c.max_correlation.toFixed(2)}
            예요.
          </p>
        )}
      </Card>
    </>
  );
}

export function FlowTab({ view }: { view: DraftView }) {
  return (
    <Card title="운용 흐름">
      <ol className="steps">
        <li>
          <b>시작하는 날</b> 그날 데이터로 종목과 비중을 다시 계산하고 전체를
          사요.
        </li>
        <li>
          <b>평소</b> {view.rebalance_text}.
        </li>
        <li>
          <b>돈이 들어오면</b> 적립금과 분배금은 리밸런싱 조건과 관계없이 바로
          투자해요.
        </li>
        <li>
          <b>계산한 다음 영업일 14:30</b> 매도하고 나서 매수해요.
        </li>
      </ol>
      <p className="note">
        지금은 이 흐름을 백테스트로만 확인할 수 있어요. 국면 판단과 실제 주문은
        아직 연결되지 않았어요.
      </p>
    </Card>
  );
}
