import { useState } from "react";
import { api } from "../shared/api";
import { percent } from "../shared/format";
import { useLoad } from "../shared/hooks";
import type { LookThrough } from "../shared/types";
import { Card, Loading } from "../shared/ui";

const FIRST = 20;

export function ComponentsPage() {
  const { data, error } = useLoad(api.components);
  if (!data) return <Loading error={error} />;
  return <Components found={data} />;
}

export function Components({ found }: { found: LookThrough }) {
  if (found.etfs.length === 0)
    return (
      <Card title="구성종목 보기">
        <p>아직 보유한 ETF가 없어요. 운용을 시작해 ETF를 사면 보여 드려요.</p>
      </Card>
    );
  return (
    <>
      <Shares found={found} />
      <Coverage etfs={found.etfs} />
    </>
  );
}

function Shares({ found }: { found: LookThrough }) {
  const [all, setAll] = useState(false);
  const { components } = found;
  const shown = all ? components : components.slice(0, FIRST);
  const largest = Math.max(...components.map((c) => c.weight), 0.001);
  return (
    <Card title="평가액에서 종목마다 차지하는 비중">
      {components.length === 0 ? (
        <p>보유한 ETF의 구성종목을 받지 못했어요.</p>
      ) : (
        <ul className="bars">
          {shown.map((c) => (
            <li key={c.code}>
              <span>{c.name}</span>
              <span className="track">
                <i
                  style={{
                    width: `${(c.weight / largest) * 100}%`,
                    background: "var(--series-1)",
                  }}
                />
              </span>
              <span>
                {percent(c.weight)}{" "}
                <small>
                  {c.etfs[0]}
                  {c.etfs.length > 1 && ` 외 ${c.etfs.length - 1}개`}
                </small>
              </span>
            </li>
          ))}
        </ul>
      )}
      {components.length > FIRST && (
        <button type="button" className="quiet" onClick={() => setAll(!all)}>
          {all ? "줄여 보기" : `${components.length}개 모두 보기`}
        </button>
      )}
      <p className="note">
        현금 {percent(found.cash)}, 내용을 받지 못한 부분{" "}
        {percent(found.unknown)}예요. 여러 ETF가 같은 종목을 담으면 합쳤어요.
      </p>
    </Card>
  );
}

function Coverage({ etfs }: { etfs: LookThrough["etfs"] }) {
  return (
    <Card title="ETF마다 받은 구성종목">
      <div className="scroll">
        <table className="numbers">
          <thead>
            <tr>
              <th>ETF</th>
              <th>평가액 비중</th>
              <th>받은 종목</th>
              <th>ETF에서 차지하는 비중</th>
            </tr>
          </thead>
          <tbody>
            {etfs.map((e) => (
              <tr key={e.code}>
                <td>{e.name}</td>
                <td>{percent(e.weight)}</td>
                <td>
                  {e.count === null
                    ? "조회하지 못함"
                    : `${e.count}개 중 ${e.received}개`}
                </td>
                <td>{percent(e.known, 0)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="note">
        한국투자증권이 주는 자료예요. ETF마다 비중이 큰 30개까지 오고, 해외
        주식·채권·선물은 거의 오지 않아요.
      </p>
    </Card>
  );
}
