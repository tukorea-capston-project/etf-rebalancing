import { useEffect, useState } from "react";
import { api } from "../shared/api";
import { day } from "../shared/format";
import { useAction, useLoad } from "../shared/hooks";
import { useMarket } from "../shared/market";
import { goTo } from "../shared/route";
import type { Job, Period } from "../shared/types";
import { Card, Chip, ErrorText, Loading, Stepper } from "../shared/ui";
import { PeriodPicker } from "./PeriodPicker";
import { lengthOf, problemOf, rangeOf } from "./period";
import { ReportView } from "./ReportView";

const POLL_MS = 1500;

export function BacktestPage({ id }: { id: number }) {
  const { data: job, error, setData } = useLoad(() => api.backtest(id));
  const refresh = useAction();
  const { run } = refresh;
  const waiting = job?.status === "대기" || job?.status === "실행 중";

  useEffect(() => {
    if (!waiting) return;
    // 응답을 받은 뒤 다음 조회를 예약해서 느린 서버에 요청이 쌓이지 않게 합니다
    const timer = setTimeout(
      () => void run(async () => setData(await api.backtest(id))),
      POLL_MS,
    );
    return () => clearTimeout(timer);
  }, [waiting, job, id, run, setData]);

  if (!job) return <Loading error={error} />;
  return (
    <>
      <Stepper step={3} />
      <Heading job={job} />
      {waiting && (
        <Card title="백테스트를 돌리고 있어요">
          <p role="status">
            상태: <b>{job.status}</b>. 끝나면 결과가 바로 나와요. 다른 화면에
            다녀와도 돼요.
          </p>
          <ErrorText>{refresh.error}</ErrorText>
          {refresh.error && (
            <button
              type="button"
              className="quiet"
              onClick={() => setData({ ...job })}
            >
              다시 확인
            </button>
          )}
        </Card>
      )}
      {job.status === "실패" && (
        <Card title="이 기간으로는 계산하지 못했어요">
          <ErrorText>{job.error}</ErrorText>
        </Card>
      )}
      {!waiting && <Rerun key={job.id} job={job} />}
      {job.report && <ReportView job={job} report={job.report} />}
      {!waiting && <Actions job={job} onApproved={setData} />}
    </>
  );
}

function periodOf(job: Job): Period | null {
  const start = job.report?.start ?? job.requested_start;
  const end = job.report?.end ?? job.requested_end;
  return start && end ? { start, end } : null;
}

function Heading({ job }: { job: Job }) {
  const period = periodOf(job);
  return (
    <div>
      <h1>
        {job.strategy.name} <small>v{job.revision}</small>
      </h1>
      {period && (
        <p className="note">
          {day(period.start)} ~ {day(period.end)} · {lengthOf(period)} ·{" "}
          {job.rebalance_text}
        </p>
      )}
    </div>
  );
}

/** 기간만 바꿔 같은 전략을 다시 돌립니다. */
function Rerun({ job }: { job: Job }) {
  const market = useMarket();
  const { busy, error, run } = useAction();
  const [picked, setPicked] = useState<Period | null>(null);
  if (!market) return null;
  const range = rangeOf(market);
  const now = periodOf(job);
  const value = picked ??
    now ?? { start: range.from ?? range.to, end: range.to };
  return (
    <Card title="백테스트 기간">
      <PeriodPicker range={range} value={value} onChange={setPicked} />
      <ErrorText>{error}</ErrorText>
      {picked && (
        <button
          type="button"
          disabled={busy || problemOf(value, range) !== null}
          onClick={() =>
            void run(async () =>
              goTo("backtests", (await api.requestBacktest(job, value)).id),
            )
          }
        >
          이 기간으로 다시 계산
        </button>
      )}
    </Card>
  );
}

function Actions({
  job,
  onApproved,
}: {
  job: Job;
  onApproved: (job: Job) => void;
}) {
  const { busy, error, run } = useAction();
  return (
    <>
      <ErrorText>{error}</ErrorText>
      <div className="actions">
        <p className="note">승인한 버전만 운용을 시작할 수 있어요.</p>
        <button
          type="button"
          className="quiet"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const { draft } = await api.edit(job);
              goTo("drafts", draft.draft_id);
            })
          }
        >
          전략 고치기
        </button>
        {job.approved_at ? (
          <>
            <Chip strong>승인함</Chip>
            <a className="button" href="#start">
              운용 시작으로 →
            </a>
          </>
        ) : (
          job.status === "완료" && (
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                void run(async () => onApproved(await api.approve(job.id)))
              }
            >
              승인하기
            </button>
          )
        )}
      </div>
    </>
  );
}
