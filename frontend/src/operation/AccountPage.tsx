import { useState } from "react";
import { type AccountInput, api } from "../shared/api";
import { moment } from "../shared/format";
import { useAction } from "../shared/hooks";
import { MODE, useOperation } from "../shared/operation";
import type { Mode, OperationView } from "../shared/types";
import { Card, Chip, ErrorText, Loading } from "../shared/ui";
import { type Ask, ConfirmCard } from "./ConfirmCard";

const NO_SELLS = { sells: [], needs_password: false };

export function AccountPage() {
  const { operation, error } = useOperation();
  if (!operation) return <Loading error={error} />;
  return <Accounts operation={operation} />;
}

export function Accounts({ operation }: { operation: OperationView }) {
  const [ask, setAsk] = useState<Ask | null>(null);
  return (
    <>
      <ModeCard operation={operation} onAsk={setAsk} />
      {ask && <ConfirmCard ask={ask} onClose={() => setAsk(null)} />}
      <div className="columns even">
        <Account mode="mock" operation={operation} onAsk={setAsk} />
        <Account mode="real" operation={operation} onAsk={setAsk} />
      </div>
    </>
  );
}

interface Props {
  operation: OperationView;
  onAsk: (ask: Ask) => void;
}

function ModeCard({ operation: o, onAsk }: Props) {
  const { setOperation } = useOperation();
  const to: Mode = o.mode === "mock" ? "real" : "mock";
  const missing = !o.accounts.some((a) => a.mode === to);
  const locked = to === "real" && !o.real_enabled;
  const running = o.status !== "종료";
  return (
    <Card title="투자 모드">
      <p>
        지금은 <Chip strong>{MODE[o.mode]}투자</Chip>예요.
      </p>
      <button
        type="button"
        className="quiet"
        disabled={missing || locked}
        onClick={() =>
          onAsk({
            title: `${MODE[to]}투자로 바꿀까요?`,
            text: running
              ? `지금 전략을 ${MODE[to]} 계좌에서 새로 시작해요. ${MODE[o.mode]} 계좌의 종목은 그대로 둬요.`
              : undefined,
            preview: {
              ...NO_SELLS,
              cautions:
                to === "real"
                  ? ["실제 돈으로 사람의 승인 없이 자동 주문이 나가요."]
                  : [],
              needs_password: to === "real",
            },
            button: `${MODE[to]}투자로 바꾸기`,
            danger: to === "real",
            go: async (password) =>
              setOperation(await api.switchMode(to, password)),
          })
        }
      >
        {MODE[to]}투자로 바꾸기
      </button>
      {locked ? (
        <p className="note">이 서버에서는 실전투자를 켜지 않았어요.</p>
      ) : (
        missing && (
          <p className="note">{MODE[to]}투자 계좌를 먼저 등록해 주세요.</p>
        )
      )}
    </Card>
  );
}

function Account({ mode, operation: o, onAsk }: Props & { mode: Mode }) {
  const { reload } = useOperation();
  const account = o.accounts.find((a) => a.mode === mode);
  const title = `${MODE[mode]}투자 계좌`;
  if (!account)
    return (
      <Card title={title}>
        <Register mode={mode} />
      </Card>
    );
  const using = o.mode === mode && o.status !== "종료";
  return (
    <Card title={title}>
      <p>
        계좌 <b>{account.account_masked}</b>
      </p>
      <p className="note">{moment(account.registered_at)} 등록</p>
      <button
        type="button"
        className="quiet"
        onClick={() =>
          onAsk({
            title: `${title}를 지울까요?`,
            preview: {
              ...NO_SELLS,
              cautions:
                using && mode === "real"
                  ? ["실전 운용을 멈추고 모의투자로 바꿔요."]
                  : [],
            },
            button: "계좌 지우기",
            danger: true,
            go: async () => {
              await api.deleteAccount(mode);
              await reload();
            },
          })
        }
      >
        계좌 지우기
      </button>
    </Card>
  );
}

const EMPTY: AccountInput = { app_key: "", app_secret: "", account_no: "" };

function Register({ mode }: { mode: Mode }) {
  const { reload } = useOperation();
  const { busy, error, run } = useAction();
  const [form, setForm] = useState(EMPTY);
  const field = (name: keyof AccountInput, label: string, hidden: boolean) => (
    <label>
      {label}
      <input
        type={hidden ? "password" : "text"}
        autoComplete="off"
        required
        value={form[name]}
        onChange={(e) => setForm({ ...form, [name]: e.target.value.trim() })}
      />
    </label>
  );
  return (
    <form
      className="period"
      onSubmit={(e) => {
        e.preventDefault();
        void run(async () => {
          await api.registerAccount(mode, form);
          setForm(EMPTY);
          await reload();
        });
      }}
    >
      {field("app_key", "앱키 (App Key)", true)}
      {field("app_secret", "앱시크릿 (App Secret)", true)}
      {field("account_no", "계좌번호 10자리 (뒤 두 자리는 상품코드)", false)}
      <p className="note">
        한국투자증권 KIS Developers에서 {MODE[mode]}투자용으로 발급받은 값을
        적어 주세요. 암호화해 저장하고 화면에 다시 보여 주지 않아요.
        {mode === "mock" &&
          " 계좌번호는 실제 계좌가 아니라 모의투자를 신청하고 받은 번호예요."}
      </p>
      <ErrorText>{error}</ErrorText>
      <button type="submit" disabled={busy}>
        {busy ? "확인하는 중" : "계좌 등록"}
      </button>
    </form>
  );
}
