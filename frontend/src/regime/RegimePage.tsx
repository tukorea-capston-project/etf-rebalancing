import { api } from "../shared/api";
import { day } from "../shared/format";
import { useLoad } from "../shared/hooks";
import { useOperation } from "../shared/operation";
import type { Axis, MacroView } from "../shared/types";
import { Card, Chip, Loading } from "../shared/ui";

const AXES: Record<Axis, [name: string, about: string]> = {
  금리: ["금리", "국내 금리가 오르는지 내리는지. 채권 만기를 고를 때 써요."],
  미국금리: ["미국 금리", "미국 금리의 방향. 미국 채권을 고를 때 써요."],
  환헤지: ["환헤지", "환율 위험을 막는 편이 나은지. 해외 ETF를 고를 때 써요."],
  위험선호: [
    "위험선호",
    "시장이 위험을 피하는 분위기인지. 주식 ETF를 고를 때 써요.",
  ],
};

/** 금통위 정책 방향은 숫자가 아니라 마지막으로 바뀐 방향입니다. */
function stance(value: number) {
  if (value === 0) return "아직 전환 없음";
  return value > 0 ? "긴축" : "완화";
}

export function RegimePage() {
  const { data, error } = useLoad(api.macro);
  const { operation } = useOperation();
  if (!data) return <Loading error={error} />;
  return (
    <RegimeView
      macro={data}
      switches={(operation?.events ?? []).filter((e) => e.kind === "국면전환")}
    />
  );
}

export function RegimeView({
  macro: m,
  switches,
}: {
  macro: MacroView;
  switches: { at: string; text: string }[];
}) {
  if (!m.as_of)
    return (
      <Card title="아직 국면을 판단하지 않았어요">
        <p>국면 지표를 처음 수집한 다음 영업일 아침부터 판단해요.</p>
      </Card>
    );
  const missing = m.indicators.filter((i) => i.value === null);
  return (
    <>
      <p className="note">
        {day(m.as_of)}까지의 지표로 판단했어요. 시장 전체에 하나인 판단이라 모든
        전략이 같은 국면을 써요.
      </p>
      {m.skipped && (
        <p className="notice">
          {day(m.as_of)}에는 판단을 건너뛰고 이전 국면을 유지했어요. {m.skipped}
        </p>
      )}
      <dl className="stats">
        {(Object.keys(AXES) as Axis[]).map((axis) => (
          <div key={axis}>
            <dt>{AXES[axis][0]}</dt>
            <dd>{m.regimes[axis] ?? "중립"}</dd>
            <dd className="detail">
              {m.scores[axis] !== undefined &&
                `점수 ${m.scores[axis].toFixed(2)} · `}
              {AXES[axis][1]}
            </dd>
          </div>
        ))}
      </dl>
      <Card title="국면 지표">
        <div className="scroll">
          <table className="numbers">
            <thead>
              <tr>
                <th>지표</th>
                <th>영향을 주는 축</th>
                <th>평소와 다른 정도</th>
                <th>기준일</th>
              </tr>
            </thead>
            <tbody>
              {m.indicators.map((i) => (
                <tr key={i.id}>
                  <td>{i.name}</td>
                  <td>{i.axes.map((a) => AXES[a][0]).join(", ") || "–"}</td>
                  <td className={i.value === null ? "pending" : undefined}>
                    {i.value === null
                      ? "받지 못함"
                      : i.id === "bok_statement"
                        ? stance(i.value)
                        : i.z === null
                          ? `값 ${i.value.toFixed(2)}`
                          : i.z.toFixed(2)}
                  </td>
                  <td>{i.period ? day(i.period) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="note">
          0이면 평소 수준이고, 0에서 멀수록 평소와 달라요.
          {missing.length > 0 && " 받지 못한 지표는 빼고 판단해요."}
        </p>
      </Card>
      {switches.length > 0 && (
        <Card title="내 포트폴리오에서 바뀐 것">
          {switches.map((s, i) => (
            <p key={i} className="lines">
              {s.text}
            </p>
          ))}
        </Card>
      )}
      <Card title="국면이 바뀐 날">
        {m.history.length === 0 ? (
          <p>아직 바뀐 적이 없어요.</p>
        ) : (
          <ul className="issues">
            {m.history.slice(0, 20).map((h) => (
              <li key={h.as_of}>
                <span className="date">{day(h.as_of)}</span>
                <Chip>{h.kind}</Chip>
                <span>
                  {(Object.entries(h.changes) as [Axis, string][])
                    .map(([axis, state]) => `${AXES[axis][0]} ${state}`)
                    .join(", ")}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}
