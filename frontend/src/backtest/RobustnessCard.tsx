import { day, percent, signedPercent } from "../shared/format";
import type { Robustness, VariantMetrics } from "../shared/types";
import { Card } from "../shared/ui";

const ratio = (v: number | null) => (v === null ? "–" : v.toFixed(2));

/** 정한 값보다 연평균 수익률이 얼마나 달라졌는지(%p). */
function gap(value: number, chosen: number) {
  const points = (value - chosen) * 100;
  if (Math.abs(points) < 0.05) return "같음";
  return `${points > 0 ? "+" : "−"}${Math.abs(points).toFixed(1)}%p`;
}

export function RobustnessCard({ robustness: r }: { robustness: Robustness }) {
  if (r.skipped_reason || !r.chosen || !r.start || !r.end)
    return (
      <Card title="기준값을 바꿔 본 결과">
        <p>{r.skipped_reason}</p>
      </Card>
    );
  const { chosen } = r;
  const all = [chosen, ...r.rows.map((x) => x.metrics)].map((m) => m.cagr);
  const cells = (m: VariantMetrics) => (
    <>
      <td>{percent(m.mdd)}</td>
      <td>{ratio(m.sharpe)}</td>
      <td>{percent(m.turnover, 0)}</td>
      <td>{m.switches}번</td>
    </>
  );
  return (
    <Card title="기준값을 바꿔 본 결과">
      <p>
        국면을 판단하는 기준값을 하나씩 바꿔 거시판단 운용을 {r.rows.length}번
        더 돌렸어요. 연평균 수익률은 {signedPercent(Math.min(...all))}에서{" "}
        {signedPercent(Math.max(...all))} 사이였어요.
      </p>
      <div className="scroll">
        <table className="numbers">
          <thead>
            <tr>
              <th>기준값</th>
              <th>바꾼 값</th>
              <th>연평균</th>
              <th>차이</th>
              <th>최대 낙폭</th>
              <th>샤프</th>
              <th>회전율</th>
              <th>국면 전환</th>
            </tr>
          </thead>
          <tbody>
            <tr data-current>
              <td>정한 값 그대로</td>
              <td>–</td>
              <td>{signedPercent(chosen.cagr)}</td>
              <td>–</td>
              {cells(chosen)}
            </tr>
            {r.rows.map((x, i) => (
              <tr key={`${x.name}/${x.label}`}>
                <td>
                  {x.name !== r.rows[i - 1]?.name && (
                    <>
                      {x.name} <small>{r.chosen_labels[x.name]}</small>
                    </>
                  )}
                </td>
                <td>{x.label}</td>
                <td>{signedPercent(x.metrics.cagr)}</td>
                <td>{gap(x.metrics.cagr, chosen.cagr)}</td>
                {cells(x.metrics)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="note">
        모든 경우를 함께 계산할 수 있는 {day(r.start)} ~ {day(r.end)} 결과라
        위의 거시판단 결과와 다를 수 있어요. 기준값은 결과를 보기 전에 정한
        것이고, 더 좋게 나온 값으로 바꾸지 않아요.
      </p>
      {r.pbo && <Overfitting pbo={r.pbo} />}
    </Card>
  );
}

function Overfitting({ pbo }: { pbo: NonNullable<Robustness["pbo"]> }) {
  return (
    <>
      <h3>성적으로 기준값을 골랐다면</h3>
      {pbo.value === null ? (
        <p>과최적화 확률은 계산하지 않았어요. {pbo.skipped_reason}</p>
      ) : (
        <>
          <p>
            기간의 절반에서 1등이던 값이 나머지 절반에서는 중간 이하였던 경우가{" "}
            <b>{percent(pbo.value, 0)}</b>예요(과최적화 확률). 1등의 샤프 지수는
            평균 {ratio(pbo.best_sharpe)}에서 {ratio(pbo.rest_sharpe)}로
            달라졌고, 나머지 절반에서 CD금리보다 못한 경우는{" "}
            {percent(pbo.loss_probability, 0)}였어요.
          </p>
          <p className="note">
            기준값끼리 결과가 비슷하면 1등이 운으로 갈려 이 확률이 높게 나와요.
            샤프 지수가 얼마나 떨어졌는지와 함께 보세요.
          </p>
        </>
      )}
    </>
  );
}
