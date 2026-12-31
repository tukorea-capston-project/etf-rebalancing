import { type FormEvent, useState } from "react";
import { PeriodPicker } from "../backtest/PeriodPicker";
import { problemOf, rangeOf } from "../backtest/period";
import { api } from "../shared/api";
import { useAction, useLoad } from "../shared/hooks";
import { useMarket } from "../shared/market";
import { goTo } from "../shared/route";
import type { DraftView, Period, Question, VersionKey } from "../shared/types";
import { Card, ErrorText, Loading, Stepper } from "../shared/ui";
import { Conditions } from "./Conditions";
import { FlowTab, HoldingsTab, SummaryTab } from "./DraftTabs";
import { QuestionAnswer } from "./QuestionAnswer";
import { SayBox } from "./SayBox";
import { Understood } from "./Understood";

const TABS = [
  ["summary", "요약"],
  ["holdings", "안에 든 종목"],
  ["flow", "운용 흐름"],
  ["conditions", "조건·금액"],
] as const;

const EDIT_EXAMPLES = [
  "채권 빼줘",
  "금 10% 넣어줘",
  "나스닥 비중 30%로 올려줘",
  "분기마다 맞춰줘",
];

export function DraftPage({
  id,
  tab = "summary",
}: {
  id: string;
  tab?: string;
}) {
  const { data: view, error, setData } = useLoad(() => api.draft(id));
  const saying = useAction();
  if (!view) return <Loading error={error} />;
  const { draft } = view;

  function say(text: string) {
    void saying.run(async () => setData(await api.say(id, text)));
  }

  const talk = draft.status !== "확정" && (
    <Card title="고치고 싶은 점이 있나요?">
      <SayBox
        // 문장을 보내고 나면 입력칸을 비웁니다
        key={`${draft.turns.length}/${draft.asked}`}
        label="고치고 싶은 점"
        placeholder="문장으로 말하면 바로 다시 만들어요"
        busy={saying.busy}
        examples={draft.status === "질문중" ? [] : EDIT_EXAMPLES}
        onSend={say}
      />
      <ErrorText>{saying.error}</ErrorText>
    </Card>
  );

  return (
    <>
      <Stepper step={draft.status === "질문중" ? 1 : 2} />
      {draft.turns.map((t) => (
        <p key={t.turn_id} className="bubble">
          {t.text}
        </p>
      ))}
      {draft.asked && <QuestionAnswer key={draft.asked} text={draft.asked} />}
      {draft.status === "질문중" ? (
        <>
          <Ask view={view} busy={saying.busy} onChange={setData} />
          <Understood view={view} />
          {talk}
        </>
      ) : (
        <>
          <Tabs id={id} tab={tab} />
          {tab === "holdings" ? (
            <HoldingsTab draft={draft} />
          ) : tab === "flow" ? (
            <FlowTab view={view} />
          ) : tab === "conditions" ? (
            <Conditions
              draft={draft}
              onSaved={(next) => {
                setData(next);
                goTo("drafts", id);
              }}
            />
          ) : (
            <>
              <Understood
                view={view}
                busy={saying.busy}
                onRemove={draft.status === "확정" ? undefined : say}
              />
              {talk}
              <SummaryTab view={view} />
            </>
          )}
          {tab !== "conditions" && <Finish view={view} busy={saying.busy} />}
        </>
      )}
    </>
  );
}

function Tabs({ id, tab }: { id: string; tab: string }) {
  const current = TABS.some(([key]) => key === tab) ? tab : "summary";
  return (
    <nav className="tabs" aria-label="전략 확인">
      {TABS.map(([key, label]) => (
        <a
          key={key}
          href={key === "summary" ? `#drafts/${id}` : `#drafts/${id}/${key}`}
          aria-current={current === key ? "page" : undefined}
        >
          {label}
        </a>
      ))}
    </nav>
  );
}

// --- 되묻기 (UI-03) -------------------------------------------------------------

function Ask({
  view,
  busy: saying,
  onChange,
}: {
  view: DraftView;
  busy: boolean;
  onChange: (view: DraftView) => void;
}) {
  const { busy, error, run } = useAction();
  const question = view.draft.questions.at(-1);
  if (!question || question.answer !== null) return null;
  return (
    <Card title={question.text}>
      <Answers
        key={question.question_id}
        question={question}
        busy={busy || saying}
        onAnswer={(value) =>
          void run(async () =>
            onChange(
              await api.answer(
                view.draft.draft_id,
                question.question_id,
                value,
              ),
            ),
          )
        }
      />
      <ErrorText>{error}</ErrorText>
    </Card>
  );
}

function Answers({
  question,
  busy,
  onAnswer,
}: {
  question: Question;
  busy: boolean;
  onAnswer: (value: string) => void;
}) {
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    onAnswer(String(new FormData(e.currentTarget).get("answer")));
  }
  if (question.choices.length === 0)
    return (
      <form className="fields" onSubmit={submit}>
        <input
          name="answer"
          aria-label={question.text}
          placeholder={
            question.question_key === "capital" ? "예: 1000만원" : undefined
          }
          required
        />
        <button type="submit" disabled={busy}>
          답하기
        </button>
      </form>
    );
  return (
    <div className="chips">
      {question.choices.map((c) => (
        <button
          key={c.value}
          type="button"
          className="chip"
          disabled={busy}
          onClick={() => onAnswer(c.value)}
        >
          {c.label}
        </button>
      ))}
    </div>
  );
}

// --- 확정하고 백테스트 (UI-04) --------------------------------------------------

function Finish({ view, busy: saying }: { view: DraftView; busy: boolean }) {
  const { draft, base_revision } = view;
  const market = useMarket();
  const { busy, error, run } = useAction();
  const [name, setName] = useState("");
  const [picked, setPicked] = useState<Period | null>(null);
  // 확정은 됐는데 백테스트를 넣지 못했으면, 다시 누를 때 백테스트만 넣습니다
  const [key, setKey] = useState<VersionKey | null>(null);

  if (draft.status === "확정")
    return (
      <div className="actions">
        <p className="note">이미 확정한 전략이에요.</p>
        <a className="button" href="#strategies">
          내 전략 보기
        </a>
      </div>
    );

  const range = market && rangeOf(market);
  const longest = range?.from ? { start: range.from, end: range.to } : null;
  const period = picked ?? longest;

  function confirm() {
    void run(async () => {
      const version = key ?? (await api.confirm(draft.draft_id, name.trim()));
      setKey(version);
      const job = await api.requestBacktest(version, period ?? undefined);
      goTo("backtests", job.id);
    });
  }

  return (
    <Card title="과거에는 어땠을지 확인해 볼까요?">
      {range && period && (
        <PeriodPicker range={range} value={period} onChange={setPicked} />
      )}
      <div className="fields">
        <label>
          전략 이름 (비워 두면 자동으로 정해요)
          <input
            value={name}
            maxLength={50}
            placeholder={base_revision === null ? "예: 섹터 순환" : "지금 이름"}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
      </div>
      <ErrorText>{error}</ErrorText>
      <div className="actions">
        <p className="note">
          {base_revision === null
            ? "전략 v1으로 확정돼요."
            : `v${base_revision}을 고친 새 버전으로 확정돼요.`}{" "}
          확정한 버전은 바뀌지 않아요.
        </p>
        <button
          type="button"
          disabled={
            busy ||
            saying ||
            Boolean(range && period && problemOf(period, range))
          }
          onClick={confirm}
        >
          확정하고 백테스트 →
        </button>
      </div>
    </Card>
  );
}
