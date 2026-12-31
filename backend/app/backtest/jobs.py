"""백테스트 대기열. 접수·조회·승인은 API 서버가, 실행은 백테스트 워커가 부른다."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlmodel import Session, col, select, update

from app.backtest.models import BacktestJob, JobStatus
from app.backtest.report import make_report
from app.backtest.robustness import Robustness, VariantScores, check_robustness
from app.backtest.service import (
    BacktestError,
    BacktestResult,
    MacroInputs,
    load_backtest_config,
    run_backtest,
)
from app.macro.indicators import latest_fetch, load_indicators
from app.macro.regimes import MacroPolicy
from app.market_data.cache import NoPriceDataError, get_panel
from app.market_data.indicators import average_rate
from app.portfolio.construction import ConstructionError
from app.strategy.config import load_policy
from app.strategy.schema import Strategy
from app.strategy.service import NotFoundError, get_version
from app.strategy.universe import load_universe_rules

logger = logging.getLogger(__name__)


class ApprovalError(Exception):
    """승인할 수 없다. 메시지를 사용자에게 보여 준다."""


def request_backtest(
    session: Session,
    user_id: int,
    portfolio_id: str,
    revision: int,
    start: date | None = None,
    end: date | None = None,
) -> BacktestJob:
    """작업을 넣는다. 같은 작업이 아직 끝나지 않았으면 그 작업을 돌려준다."""
    get_version(session, user_id, portfolio_id, revision)  # 소유자 확인
    waiting = session.exec(
        select(BacktestJob).where(
            BacktestJob.portfolio_id == portfolio_id,
            BacktestJob.revision == revision,
            col(BacktestJob.start).is_not_distinct_from(start),
            col(BacktestJob.end).is_not_distinct_from(end),
            col(BacktestJob.status).in_([JobStatus.WAITING, JobStatus.RUNNING]),
        )
    ).first()
    if waiting:
        return waiting
    job = BacktestJob(
        user_id=user_id,
        portfolio_id=portfolio_id,
        revision=revision,
        start=start,
        end=end,
        requested_at=datetime.now(UTC),
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def get_job(
    session: Session, user_id: int, job_id: int, *, lock: bool = False
) -> BacktestJob:
    query = select(BacktestJob).where(
        BacktestJob.id == job_id, BacktestJob.user_id == user_id
    )
    job = session.exec(query.with_for_update() if lock else query).one_or_none()
    if job is None:
        raise NotFoundError
    return job


def list_runs(session: Session, job: BacktestJob) -> Sequence[BacktestJob]:
    """같은 전략 버전을 돌린 작업. 새로 요청한 것부터."""
    return session.exec(
        select(BacktestJob)
        .where(
            BacktestJob.user_id == job.user_id,
            BacktestJob.portfolio_id == job.portfolio_id,
            BacktestJob.revision == job.revision,
        )
        .order_by(col(BacktestJob.id).desc())
        .limit(20)
    ).all()


def list_jobs(session: Session, user_id: int) -> Sequence[BacktestJob]:
    """새로 요청한 것부터."""
    return session.exec(
        select(BacktestJob)
        .where(BacktestJob.user_id == user_id)
        .order_by(col(BacktestJob.id).desc())
    ).all()


def approve(session: Session, user_id: int, job_id: int) -> BacktestJob:
    job = get_job(session, user_id, job_id, lock=True)
    if job.status != JobStatus.DONE:
        raise ApprovalError("완료된 백테스트만 승인할 수 있습니다.")
    if job.approved_at is None:
        job.approved_at = datetime.now(UTC)
        session.add(job)
    session.commit()
    session.refresh(job)
    return job


# --- 워커 ---------------------------------------------------------------------


def requeue_interrupted(session: Session) -> None:
    """워커가 죽어 "실행 중"으로 남은 작업을 처음부터 다시 실행한다."""
    session.exec(
        update(BacktestJob)
        .where(col(BacktestJob.status) == JobStatus.RUNNING)
        .values(status=JobStatus.WAITING)
    )
    session.commit()


def run_next(session: Session) -> bool:
    """대기 중인 작업 하나를 실행한다. 없으면 False."""
    job = session.exec(
        select(BacktestJob)
        .where(BacktestJob.status == JobStatus.WAITING)
        .order_by(col(BacktestJob.id))
        .limit(1)
        .with_for_update(skip_locked=True)
    ).one_or_none()
    if job is None:
        session.rollback()
        return False
    job.status = JobStatus.RUNNING
    session.add(job)
    session.commit()
    session.refresh(job)
    try:
        job.result = _run(session, job)
        job.status = JobStatus.DONE
    except (BacktestError, ConstructionError, NoPriceDataError) as e:
        job.status, job.error = JobStatus.FAILED, str(e)
    except Exception:
        logger.exception("백테스트 %s 실패", job.id)
        session.rollback()
        job.status = JobStatus.FAILED
        job.error = "백테스트를 실행하는 중에 오류가 났습니다."
    job.finished_at = datetime.now(UTC)
    session.add(job)
    session.commit()
    return True


def _run(session: Session, job: BacktestJob) -> dict[str, object]:
    version = get_version(session, job.user_id, job.portfolio_id, job.revision)
    strategy = Strategy.model_validate(version.data)
    panel, rules, policy = get_panel(session), load_universe_rules(), load_policy()

    config, weeks = load_backtest_config(), policy.construction.selection_weeks

    def risk_free(start: date, end: date) -> float | None:
        return average_rate(session, "cd91", start, end)

    def run(macro: MacroInputs | None) -> BacktestResult:
        return run_backtest(
            panel,
            strategy,
            rules,
            config=config,
            selection_weeks=weeks,
            start=job.start,
            end=job.end,
            risk_free=risk_free,
            macro=macro,
        )

    fixed = run(None)
    market = _market_inputs(session, panel.days, policy.macro)
    followed: BacktestResult | None = None
    robustness: Robustness | None = None
    missing: list[str] = []
    if market:
        inputs, scores = market.inputs, market.scores
        followed = run(inputs)
        missing = inputs.judgements[fixed.end].assessment.missing
        if followed.macro_active_from:
            robustness = check_robustness(
                panel,
                strategy,
                rules,
                scores,
                policy.macro,
                config=config,
                selection_weeks=weeks,
                start=job.start,
                end=job.end,
                risk_free=risk_free,
            )
    report = make_report(
        fixed,
        panel,
        rules,
        strategy,
        followed,
        missing,
        robustness,
    )
    return report.model_dump(mode="json")


@dataclass(frozen=True)
class _Market:
    """전 기간의 국면 판단. 전략과 관계없이 같다."""

    inputs: MacroInputs
    scores: VariantScores  # 기준값을 바꿔 볼 때 쓸 축 점수


_inputs: tuple[object, _Market] | None = None


def _market_inputs(
    session: Session, days: list[date], policy: MacroPolicy
) -> _Market | None:
    """시세나 지표가 새로 들어올 때만 다시 계산한다."""
    global _inputs
    version = (days[-1], len(days), latest_fetch(session))
    if version[-1] is None:
        return None
    if _inputs is None or _inputs[0] != version:
        data = load_indicators(session)
        _inputs = (
            version,
            _Market(
                MacroInputs.build(data, days, policy),
                VariantScores(data, days),
            ),
        )
    return _inputs[1]
