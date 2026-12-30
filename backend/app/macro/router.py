"""국면 조회 API. 시장 상태는 사용자와 관계없이 하나다."""

from datetime import date, datetime

from fastapi import APIRouter
from pydantic import BaseModel
from sqlmodel import col, select

from app.auth.router import DbSession, UserId
from app.macro.indicators import INDICATOR_AXES, INDICATOR_NAMES
from app.macro.models import MarketState
from app.macro.regimes import Axis
from app.macro.service import latest_state, read

router = APIRouter(prefix="/macro", tags=["macro"])


class IndicatorView(BaseModel):
    id: str
    name: str
    axes: list[Axis]
    value: float | None  # 받지 못했으면 None
    z: float | None
    period: date | None


class RegimeChange(BaseModel):
    as_of: date
    kind: str
    changes: dict[Axis, str]


class MacroView(BaseModel):
    as_of: date | None  # 아직 판단하지 않았으면 None
    judged_at: datetime | None = None
    regimes: dict[Axis, str] = {}
    scores: dict[Axis, float] = {}
    indicators: list[IndicatorView] = []
    skipped: str | None = None
    history: list[RegimeChange] = []


@router.get("")
def get_macro(session: DbSession, _: UserId) -> MacroView:
    state = latest_state(session)
    if state is None:
        return MacroView(as_of=None)
    rows = session.exec(
        select(MarketState).order_by(col(MarketState.as_of).desc()).limit(400)
    )
    history = [
        RegimeChange(
            as_of=j.as_of,
            kind=j.kind,
            changes={a: j.after.names()[a] for a in j.changed_axes},
        )
        for j in map(read, rows)
        if j.changed_axes
    ]
    now = read(state)
    readings = now.assessment.readings
    # 판단을 건너뛴 날이면 마지막으로 읽은 지표가 없다
    return MacroView(
        as_of=state.as_of,
        judged_at=state.judged_at,
        regimes=now.after.names(),
        scores=now.assessment.scores,
        indicators=[
            IndicatorView(
                id=i,
                name=name,
                axes=list(INDICATOR_AXES.get(i, ())),
                value=readings[i].value if i in readings else None,
                z=readings[i].z if i in readings else None,
                period=readings[i].period if i in readings else None,
            )
            for i, name in INDICATOR_NAMES.items()
        ],
        skipped=state.skipped,
        history=history[:50],
    )
