import { useState } from "react";
import { won } from "../shared/format";
import { useAction } from "../shared/hooks";
import type { Preview } from "../shared/types";
import { Card, ErrorText } from "../shared/ui";

export interface Ask {
  title: string;
  text?: string;
  preview: Preview;
  button: string;
  danger?: boolean;
  go: (password: string | null) => Promise<void>;
}

/** 실행하기 전에 무엇이 일어나는지 보여 주고 확인받습니다. */
export function ConfirmCard({
  ask,
  onClose,
}: {
  ask: Ask;
  onClose: () => void;
}) {
  const { busy, error, run } = useAction();
  const [password, setPassword] = useState("");
  const { preview } = ask;
  const tax = preview.sells.reduce((sum, s) => sum + s.tax, 0);
  return (
    <form
      className="card confirm"
      aria-label={ask.title}
      onSubmit={(e) => {
        e.preventDefault();
        void run(async () => {
          await ask.go(preview.needs_password ? password : null);
          onClose();
        });
      }}
    >
      <h2>{ask.title}</h2>
      {ask.text && <p>{ask.text}</p>}
      {preview.cautions.map((text) => (
        <p key={text} className="notice">
          {text}
        </p>
      ))}
      {preview.sells.length > 0 && (
        <>
          <div className="scroll">
            <table className="numbers">
              <thead>
                <tr>
                  <th>팔 종목</th>
                  <th>수량</th>
                  <th>예상 금액</th>
                  <th>예상 세금</th>
                </tr>
              </thead>
              <tbody>
                {preview.sells.map((s) => (
                  <tr key={s.code}>
                    <td>{s.name}</td>
                    <td>{s.quantity.toLocaleString("ko-KR")}주</td>
                    <td>{won(s.amount)}</td>
                    <td>{won(s.tax)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="note">
            마지막 종가로 셈한 값이라 실제 금액은 달라질 수 있어요. 예상 세금은
            모두 {won(tax)}이에요.
          </p>
        </>
      )}
      {preview.needs_password && (
        <div className="fields">
          <label>
            로그인 비밀번호
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
        </div>
      )}
      <ErrorText>{error}</ErrorText>
      <div className="actions">
        <button
          type="button"
          className="quiet"
          disabled={busy}
          onClick={onClose}
        >
          그만두기
        </button>
        <button
          type="submit"
          className={ask.danger ? "danger" : undefined}
          disabled={busy}
        >
          {ask.button}
        </button>
      </div>
    </form>
  );
}

/** 운용 화면 어디에서나 정지 상태를 먼저 보여 줍니다. */
export function HaltNotice({
  reason,
  detail,
}: {
  reason: string | null;
  detail: string | null;
}) {
  return (
    reason && (
      <Card>
        <p role="alert">
          <b>자동 주문이 멈춰 있어요 ({reason}).</b> {detail}
        </p>
        <p>
          <a href="#safety">안전장치에서 확인하고 재개하기</a>
        </p>
      </Card>
    )
  );
}
