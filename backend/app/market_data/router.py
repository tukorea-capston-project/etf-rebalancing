"""시세 상태 API."""

from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth.router import DbSession, UserId
from app.strategy.service import first_backtest_day, load_market

router = APIRouter(prefix="/market", tags=["market_data"])

# 가상 시세(tests/synthetic.py)의 종목명은 모두 이 말로 시작한다
SAMPLE_PREFIX = "예시 "


class MarketStatus(BaseModel):
    as_of: date
    backtest_from: date  # 백테스트를 시작할 수 있는 가장 이른 날
    etf_count: int  # 지금 담을 수 있는 ETF 수
    sample: bool  # 가상 시세인지. 화면에 실제 수익률이 아니라고 알린다


@router.get("")
def status(session: DbSession, user_id: UserId) -> MarketStatus:
    market = load_market(session)
    names = market.directory.names.values()
    return MarketStatus(
        as_of=market.panel.days[-1],
        backtest_from=first_backtest_day(session),
        etf_count=len(market.universe.group_of),
        sample=all(n.startswith(SAMPLE_PREFIX) for n in names),
    )
