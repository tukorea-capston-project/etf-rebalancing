import { api } from "../shared/api";
import { day, percent, won } from "../shared/format";
import { useAction, useLoad } from "../shared/hooks";
import { goTo } from "../shared/route";
import type { StrategySummary } from "../shared/types";
import { Card, Chip, ErrorText, Loading } from "../shared/ui";

export function StrategiesPage() {
  const { data, error } = useLoad(api.strategies);
  if (!data) return <Loading error={error} />;
  if (data.length === 0)
    return (
      <Card title="아직 확정한 전략이 없어요">
        <p>
          <a href="#new">새 전략 만들기</a>에서 문장으로 시작해 보세요.
        </p>
      </Card>
    );
  return data.map((s) => (
    <StrategyCard
      key={`${s.strategy.portfolio_id}/${s.strategy.revision}`}
      summary={s}
    />
  ));
}

function StrategyCard({ summary }: { summary: StrategySummary }) {
  const { strategy: s, backtest } = summary;
  const { busy, error, run } = useAction();
  return (
    <Card title={`${s.name} v${s.revision}`}>
      <div className="chips">
        <Chip strong={Boolean(backtest?.approved_at)}>
          {backtest?.approved_at
            ? "승인"
            : backtest
              ? `백테스트 ${backtest.status}`
              : "백테스트 필요"}
        </Chip>
        <Chip>초기 {won(s.amounts.capital_krw)}</Chip>
        {s.holdings.map((h) => (
          <Chip key={h.etf_code}>
            {[h.group.region, h.group.asset_class, h.group.sector]
              .filter(Boolean)
              .join(" ")}{" "}
            {percent(h.base, 0)}
          </Chip>
        ))}
      </div>
      <ErrorText>{error}</ErrorText>
      <div className="actions">
        <p className="note">{day(s.created_at.slice(0, 10))} 확정</p>
        <button
          type="button"
          className="quiet"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const { draft } = await api.edit(s);
              goTo("drafts", draft.draft_id);
            })
          }
        >
          고쳐서 새 버전 만들기
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const id = backtest?.id ?? (await api.requestBacktest(s)).id;
              goTo("backtests", id);
            })
          }
        >
          {backtest ? "백테스트 보기" : "백테스트 하기"}
        </button>
      </div>
    </Card>
  );
}
