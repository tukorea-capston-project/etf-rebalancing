import { useState } from "react";
import { api } from "../shared/api";
import { day } from "../shared/format";
import { useAction, useLoad } from "../shared/hooks";
import { HALT, MODE, useOperation } from "../shared/operation";
import type { OperationView, StrategySummary } from "../shared/types";
import { Card, Chip, ErrorText, Loading, Stepper } from "../shared/ui";
import { type Ask, ConfirmCard, HaltNotice } from "./ConfirmCard";

export function StartPage() {
  const { operation, error } = useOperation();
  const strategies = useLoad(api.strategies);
  if (!operation || !strategies.data)
    return <Loading error={error ?? strategies.error} />;
  return <Manage operation={operation} strategies={strategies.data} />;
}

export function Manage({
  operation: o,
  strategies,
}: {
  operation: OperationView;
  strategies: StrategySummary[];
}) {
  const { setOperation } = useOperation();
  const { busy, error, run } = useAction();
  const [ask, setAsk] = useState<Ask | null>(null);
  const [picked, setPicked] = useState<number | null>(null);
  const [macro, setMacro] = useState(true);
  const [liquidate, setLiquidate] = useState(false);

  const idle = o.status === "종료";
  const approved = strategies.filter((s) => s.backtest?.approved_at);
  const account = o.accounts.find((a) => a.mode === o.mode);
  const chosen = approved.find((s) => s.backtest?.id === picked);

  const begin = (id: number) =>
    run(async () =>
      setAsk({
        title: "이 전략으로 운용을 시작할까요?",
        text: "시작하면 정해진 시각에 사람의 승인 없이 자동으로 주문해요.",
        preview: await api.startPreview(id),
        button: "운용 시작",
        go: async () =>
          setOperation(
            await api.start({ backtest_id: id, macro_enabled: macro }),
          ),
      }),
    );
  const change = (id: number) =>
    run(async () =>
      setAsk({
        title: "전략을 바꿀까요?",
        text: "지금 가진 종목을 모두 판 뒤 새 전략으로 시작해요.",
        preview: await api.sellPreview(),
        button: "전략 바꾸기",
        danger: true,
        go: async (password) =>
          setOperation(
            await api.change(
              { backtest_id: id, macro_enabled: macro },
              password,
            ),
          ),
      }),
    );
  const stop = () =>
    run(async () => {
      const preview = await api.sellPreview();
      setAsk({
        title: liquidate ? "모두 팔고 종료할까요?" : "운용을 종료할까요?",
        text: liquidate
          ? "보유 종목을 모두 팔고, 다 팔리면 운용을 종료해요."
          : "자동 주문을 그만두고, 종목과 현금은 계좌에 그대로 둬요.",
        // 팔지 않으면 매도 내역과 비밀번호가 필요 없습니다
        preview: liquidate
          ? preview
          : { ...preview, sells: [], needs_password: false },
        button: liquidate ? "모두 팔고 종료" : "운용 종료",
        danger: true,
        go: async (password) =>
          setOperation(await api.stop(liquidate, password)),
      });
    });

  return (
    <>
      {idle && <Stepper step={4} />}
      <HaltNotice
        reason={o.halt_reason && HALT[o.halt_reason]}
        detail={o.halt_detail}
      />
      <Card title="지금 운용">
        {idle ? (
          <p>운용 중인 전략이 없어요.</p>
        ) : (
          <>
            <p>
              <b>
                {o.strategy_name} v{o.revision}
              </b>{" "}
              <Chip strong>{o.status}</Chip>
            </p>
            <p className="note">
              {MODE[o.mode]} 계좌 {account?.account_masked} · 거시판단{" "}
              {o.macro_enabled ? "사용" : "사용하지 않음"}
              {o.started_on && ` · ${day(o.started_on)} 시작`}
            </p>
          </>
        )}
        {o.status === "청산중" && (
          <button
            type="button"
            className="quiet"
            disabled={busy}
            onClick={() =>
              void run(async () => setOperation(await api.cancelLiquidation()))
            }
          >
            청산 취소
          </button>
        )}
      </Card>
      {!account && (
        <p className="notice">
          {MODE[o.mode]}투자 계좌를 먼저 등록해 주세요.{" "}
          <a href="#account">KIS 계좌 등록하기</a>
        </p>
      )}
      {o.status !== "청산중" && (
        <Card title={idle ? "운용 시작" : "다른 전략으로 바꾸기"}>
          {approved.length === 0 ? (
            <p>
              승인한 백테스트가 없어요.{" "}
              <a href="#strategies">내 전략·백테스트에서 승인하기</a>
            </p>
          ) : (
            <fieldset className="stacked">
              <legend className="sr-only">운용할 전략</legend>
              {approved.map(({ strategy: s, backtest }) => (
                <label key={backtest!.id} className="check">
                  <input
                    type="radio"
                    name="strategy"
                    checked={picked === backtest!.id}
                    onChange={() => setPicked(backtest!.id)}
                  />
                  {s.name} v{s.revision}
                  <small>
                    {day(backtest!.approved_at!.slice(0, 10))} 승인
                    {o.backtest_id === backtest!.id && !idle && " · 운용 중"}
                  </small>
                </label>
              ))}
              <label className="check">
                <input
                  type="checkbox"
                  checked={macro}
                  onChange={(e) => setMacro(e.target.checked)}
                />
                거시판단 사용
                <small>국면이 바뀌면 묶음 안의 ETF와 비중을 조절해요</small>
              </label>
            </fieldset>
          )}
          <button
            type="button"
            disabled={busy || !chosen || !account}
            onClick={() => {
              const id = chosen!.backtest!.id;
              void (idle ? begin(id) : change(id));
            }}
          >
            {idle ? "운용 시작" : "전략 바꾸기"}
          </button>
        </Card>
      )}
      {!idle && o.status !== "청산중" && (
        <Card title="운용 종료">
          <label className="check">
            <input
              type="checkbox"
              checked={liquidate}
              onChange={(e) => setLiquidate(e.target.checked)}
            />
            보유 종목을 모두 팔고 종료
          </label>
          <button
            type="button"
            className="quiet"
            disabled={busy}
            onClick={() => void stop()}
          >
            운용 종료
          </button>
        </Card>
      )}
      <ErrorText>{error}</ErrorText>
      {ask && <ConfirmCard ask={ask} onClose={() => setAsk(null)} />}
    </>
  );
}
