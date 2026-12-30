"""백테스트 요청·조회·승인 API와 내 전략 목록."""

from datetime import date, datetime
from typing import Self

from fastapi import APIRouter
from pydantic import BaseModel, Field, model_validator

from app.auth.router import DbSession, UserId
from app.backtest import jobs
from app.backtest.models import BacktestJob, JobStatus
from app.backtest.report import BacktestReport
from app.core.messages import InputError
from app.strategy.confirm import rebalance_text
from app.strategy.schema import Strategy
from app.strategy.service import get_version, list_versions

router = APIRouter(tags=["backtest"])


class BacktestRequest(BaseModel):
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def _check_period(self) -> Self:
        if self.start and self.end and self.start >= self.end:
            raise InputError("시작일을 종료일보다 앞으로 정해 주세요.")
        return self


class JobSummary(BaseModel):
    id: int
    status: JobStatus
    approved_at: datetime | None


class RunSummary(JobSummary):
    """기간을 바꿔 돌린 결과를 나란히 비교할 때 쓴다."""

    start: date | None
    end: date | None
    total_return: float | None = None
    cagr: float | None = None
    mdd: float | None = None


class JobView(JobSummary):
    portfolio_id: str
    revision: int
    error: str | None
    strategy: Strategy
    rebalance_text: str
    report: BacktestReport | None
    requested_start: date | None = None
    requested_end: date | None = None
    runs: list[RunSummary] = Field(default_factory=list)


class StrategySummary(BaseModel):
    strategy: Strategy
    backtest: JobSummary | None  # 승인한 것이 있으면 그것, 없으면 가장 최근 것


def _summary(job: BacktestJob) -> JobSummary:
    assert job.id is not None
    return JobSummary(
        id=job.id, status=JobStatus(job.status), approved_at=job.approved_at
    )


def _run(job: BacktestJob) -> RunSummary:
    result = job.result or {}
    metrics = result.get("metrics", {})
    return RunSummary(
        **_summary(job).model_dump(),
        start=result.get("start", job.start),
        end=result.get("end", job.end),
        total_return=metrics.get("total_return"),
        cagr=metrics.get("cagr"),
        mdd=metrics.get("mdd"),
    )


def _view(session: DbSession, job: BacktestJob) -> JobView:
    version = get_version(session, job.user_id, job.portfolio_id, job.revision)
    strategy = Strategy.model_validate(version.data)
    return JobView(
        **_summary(job).model_dump(),
        portfolio_id=job.portfolio_id,
        revision=job.revision,
        error=job.error,
        strategy=strategy,
        rebalance_text=rebalance_text(strategy.rules.rebalance),
        report=BacktestReport.model_validate(job.result) if job.result else None,
        requested_start=job.start,
        requested_end=job.end,
        runs=[_run(j) for j in jobs.list_runs(session, job)],
    )


@router.get("/strategies")
def list_strategies(session: DbSession, user_id: UserId) -> list[StrategySummary]:
    chosen: dict[tuple[str, int], BacktestJob] = {}
    for job in jobs.list_jobs(session, user_id):
        key = (job.portfolio_id, job.revision)
        if key not in chosen or (job.approved_at and not chosen[key].approved_at):
            chosen[key] = job
    return [
        StrategySummary(
            strategy=Strategy.model_validate(v.data),
            backtest=_summary(job)
            if (job := chosen.get((v.portfolio_id, v.revision)))
            else None,
        )
        for v in list_versions(session, user_id)
    ]


@router.post("/strategies/{portfolio_id}/{revision}/backtests", status_code=202)
def request_backtest(
    portfolio_id: str,
    revision: int,
    body: BacktestRequest,
    session: DbSession,
    user_id: UserId,
) -> JobView:
    job = jobs.request_backtest(
        session, user_id, portfolio_id, revision, body.start, body.end
    )
    return _view(session, job)


@router.get("/backtests/{job_id}")
def get_backtest(job_id: int, session: DbSession, user_id: UserId) -> JobView:
    return _view(session, jobs.get_job(session, user_id, job_id))


@router.post("/backtests/{job_id}/approve")
def approve(job_id: int, session: DbSession, user_id: UserId) -> JobView:
    return _view(session, jobs.approve(session, user_id, job_id))
