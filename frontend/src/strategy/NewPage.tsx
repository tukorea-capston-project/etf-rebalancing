import { useState } from "react";
import { api, ApiError } from "../shared/api";
import { useAction } from "../shared/hooks";
import { goTo } from "../shared/route";
import { ErrorText, Stepper } from "../shared/ui";
import { QuestionAnswer } from "./QuestionAnswer";
import { SayBox } from "./SayBox";

const EXAMPLES = [
  "요즘 거래대금 높은 섹터로 만들어 주세요",
  "안정적으로 1,000만 원 굴리고 싶어요",
  "주식 70% 채권 30%로 나눠 주세요",
  "S&P500은 꼭 넣고 나머지는 알아서 해 주세요",
  "최근 6개월 수익률 좋은 미국 섹터 3개 담아 주세요",
];

export function NewPage() {
  const { busy, error, run } = useAction();
  const [reading, setReading] = useState(false);
  const [asked, setAsked] = useState<string | null>(null);

  function create(text?: string) {
    setReading(text !== undefined);
    setAsked(null);
    void run(async () => {
      try {
        const { draft } = await api.createDraft(text);
        goTo("drafts", draft.draft_id);
      } catch (e) {
        if (!(e instanceof ApiError && e.isQuestion && text)) throw e;
        setAsked(text);
      }
    });
  }

  return (
    <>
      <Stepper step={1} />
      <div className="ask">
        <h1>어떤 포트폴리오를 만들고 싶으세요?</h1>
        <p className="note">
          문장으로 말하면 국내 ETF 포트폴리오로 바꿔 드려요. 비중이나 종목은
          말하지 않아도 돼요.
        </p>
        <SayBox
          label="원하는 포트폴리오"
          placeholder="예: 주식 70%, 채권 30%로 나눠 주세요. 매달 10만 원씩 넣을게요"
          busy={busy && reading}
          examples={EXAMPLES}
          onSend={create}
        />
        <ErrorText>{error}</ErrorText>
        {asked && <QuestionAnswer key={asked} text={asked} />}
        {error && (
          <button
            type="button"
            className="quiet"
            disabled={busy}
            onClick={() => create()}
          >
            문장 없이 기본 구성으로 시작
          </button>
        )}
        <p className="note">
          AI는 문장을 정해진 칸에 나눠 담기만 해요. 종목·비중 계산과 주문은
          정해진 규칙이 해요.
        </p>
      </div>
    </>
  );
}
