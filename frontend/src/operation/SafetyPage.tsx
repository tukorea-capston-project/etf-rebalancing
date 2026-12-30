import { useState } from "react";
import { api, ApiError } from "../shared/api";
import { percent } from "../shared/format";
import { useAction } from "../shared/hooks";
import { HALT, useOperation } from "../shared/operation";
import type { OperationView } from "../shared/types";
import { Card, Chip, ErrorText, Loading } from "../shared/ui";
import { type Ask, ConfirmCard } from "./ConfirmCard";

export function SafetyPage() {
  const { operation, error } = useOperation();
  if (!operation) return <Loading error={error} />;
  return (
    <>
      <Halt operation={operation} />
      <SellLimit operation={operation} />
      <Card title="주문 전에 자동으로 확인하는 것">
        <ul className="plain">
          <li>주문을 계산한 날의 종가가 빠짐없이 있는지</li>
          <li>목표 비중의 합이 100%이고 전략에 잘못된 값이 없는지</li>
          <li>계좌의 보유 종목과 수량이 시스템의 기록과 같은지</li>
          <li>한 번에 파는 금액이 위에서 정한 상한 안인지</li>
        </ul>
        <p className="note">
          하나라도 걸리면 그 회차의 주문을 하나도 보내지 않고 멈춘 뒤 알려
          드려요.
        </p>
      </Card>
    </>
  );
}

function Halt({ operation: o }: { operation: OperationView }) {
  const { setOperation, reload } = useOperation();
  const { busy, error, run } = useAction();
  const [ask, setAsk] = useState<Ask | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const stop = () =>
    run(async () => {
      const { cancelled } = await api.emergencyStop();
      setMessage(
        cancelled
          ? "자동 주문을 멈췄어요. 체결되지 않은 주문은 없어요."
          : "자동 주문을 멈췄어요. 남은 주문은 취소하는 중이에요.",
      );
      await reload();
    });
  const resume = () =>
    run(async () => {
      setMessage(null);
      try {
        setOperation(await api.resume(false));
      } catch (e) {
        if (!(e instanceof ApiError && e.needsConfirmation)) throw e;
        const found = await api.mismatch();
        setAsk({
          title: "지금 계좌의 종목을 그대로 받아들일까요?",
          text: found ? `시스템의 기록과 달라요: ${found.text}` : e.message,
          preview: {
            cautions: found?.sells.length
              ? [`재개하면 다음 종목을 팔아요: ${found.sells.join(", ")}`]
              : [],
            sells: [],
            needs_password: false,
          },
          button: "받아들이고 재개",
          go: async () => setOperation(await api.resume(true)),
        });
      }
    });

  return (
    <>
      <Card title="자동 주문">
        {o.halt_reason ? (
          <>
            <p>
              <Chip strong>멈춤</Chip> {HALT[o.halt_reason]}
            </p>
            {o.halt_detail && <p>{o.halt_detail}</p>}
            <p className="note">
              재개하면 그날 16:00에 계산해 다음 영업일에 목표 비중으로 맞춰요.
            </p>
            <button type="button" disabled={busy} onClick={() => void resume()}>
              자동 주문 재개
            </button>
          </>
        ) : o.status === "종료" ? (
          <p>운용 중인 전략이 없어서 나갈 주문이 없어요.</p>
        ) : (
          <>
            <p>
              <Chip>작동 중</Chip> 정해진 시각에 자동으로 주문해요.
            </p>
            <button
              type="button"
              className="danger"
              disabled={busy}
              onClick={() => void stop()}
            >
              긴급 중지
            </button>
            <p className="note">
              누르면 바로 멈추고 체결되지 않은 주문을 취소해요. 가진 종목은 팔지
              않아요.
            </p>
          </>
        )}
        {message && <p role="status">{message}</p>}
        <ErrorText>{error}</ErrorText>
      </Card>
      {ask && <ConfirmCard ask={ask} onClose={() => setAsk(null)} />}
    </>
  );
}

function SellLimit({ operation: o }: { operation: OperationView }) {
  const { setOperation } = useOperation();
  const { busy, error, run } = useAction();
  const [text, setText] = useState(
    o.max_sell_ratio === null ? "" : String(Math.round(o.max_sell_ratio * 100)),
  );
  const value = Number(text);
  const valid = text === "" || (value >= 1 && value <= 100);
  return (
    <Card title="한 회차 매도 상한">
      <p>
        한 번에 파는 금액이 평가액의 이 비율을 넘으면 주문하지 않고 멈춰요.
        비우면 쓰지 않아요.
      </p>
      <form
        className="fields"
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () =>
            setOperation(
              await api.setSellLimit(text === "" ? null : value / 100),
            ),
          );
        }}
      >
        <label>
          매도 상한 (%)
          <input
            type="number"
            min={1}
            max={100}
            step={1}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        <button type="submit" className="quiet" disabled={busy || !valid}>
          저장
        </button>
      </form>
      <p className="note">
        지금:{" "}
        {o.max_sell_ratio === null
          ? "사용하지 않음"
          : `평가액의 ${percent(o.max_sell_ratio, 0)}`}
      </p>
      <ErrorText>{error}</ErrorText>
    </Card>
  );
}
