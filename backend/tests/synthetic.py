"""테스트용 가상 시세. 실제 시세가 아니다."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np
from sqlmodel import Session, insert

from app.market_data.models import (
    CollectionStatus,
    EtfDailyPrice,
    PriceCollectionLog,
)
from app.market_data.panel import PricePanel, PriceRow


@dataclass(frozen=True)
class FakeEtf:
    code: str
    name: str
    index_name: str | None = None
    volatility: float = 0.01  # 하루 변동 폭
    market_beta: float = 0.0  # 공통 시장 움직임을 따르는 정도
    start_price: float = 10_000
    drift: float = 0.0  # 하루 평균 상승률
    listed: date | None = None
    delisted: date | None = None
    net_assets: float = 1e11
    trade_value: float = 1e9
    trade_swing: float = 0.0  # 거래대금이 평소에서 벗어나는 정도(로그). 0이면 늘 같다


def business_days(start: date, end: date) -> list[date]:
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return [d for d in days if d.weekday() < 5]


def make_panel(
    etfs: Sequence[FakeEtf],
    start: date,
    end: date,
    *,
    seed: int = 1,
    distributions: Mapping[str, Mapping[date, float]] | None = None,
) -> PricePanel:
    days = business_days(start, end)
    # 종목마다 난수를 따로 뽑아, 종목이나 날짜를 더해도 앞의 시세가 바뀌지 않게 한다
    rng = np.random.default_rng(seed)
    market = rng.normal(0, 0.01, len(days))
    rows: list[PriceRow] = []
    for etf in etfs:
        rng = np.random.default_rng([seed, *etf.code.encode()])
        own = etf.drift + rng.normal(0, 1, len(days)) * etf.volatility
        trade_values = _trade_values(etf, len(days), seed)
        prices = etf.start_price * np.exp(np.cumsum(own + etf.market_beta * market))
        for day, price, traded in zip(days, prices, trade_values, strict=True):
            if etf.listed and day < etf.listed:
                continue
            if etf.delisted and day > etf.delisted:
                continue
            close = float(max(round(price), 1))
            rows.append(
                PriceRow(
                    day,
                    etf.code,
                    etf.name,
                    etf.index_name,
                    close,
                    close,
                    etf.net_assets,
                    traded,
                )
            )
    return PricePanel.build(rows, distributions)


def _trade_values(etf: FakeEtf, days: int, seed: int) -> list[float]:
    """몇 달에 걸쳐 관심이 몰렸다 빠지는 거래대금."""
    if not etf.trade_swing:
        return [etf.trade_value] * days
    rng = np.random.default_rng([seed, 1, *etf.code.encode()])
    level, values = 0.0, []
    for shock, noise in rng.normal(0, 1, (days, 2)):
        level = 0.99 * level + 0.14 * shock  # 표준편차 1인 느린 물결
        exponent = etf.trade_swing * level + 0.25 * noise
        values.append(round(etf.trade_value * float(np.exp(exponent))))
    return values


def save_prices(
    session: Session, etfs: Sequence[FakeEtf], start: date, end: date, *, seed: int = 1
) -> int:
    """가상 시세를 DB에 넣는다. 넣은 행 수를 돌려준다."""
    panel = make_panel(etfs, start, end, seed=seed)
    prices = [
        {
            "trade_date": day,
            "code": etf.code,
            "name": etf.name,
            "index_name": etf.index_name,
            "close": int(panel.close[t, panel.index[etf.code]]),
            "nav": float(panel.nav[t, panel.index[etf.code]]),
            "net_assets": int(etf.net_assets),
            "trade_value": int(panel.trade_value[t, panel.index[etf.code]]),
        }
        for t, day in enumerate(panel.days)
        for etf in etfs
        if panel.traded(etf.code, t)
    ]
    logs = [
        {
            "trade_date": day,
            "status": CollectionStatus.BUSINESS_DAY,
            "saved_rows": len(etfs),
            "checked_at": datetime.now(UTC),
            "all_etfs_saved": True,
        }
        for day in panel.days
    ]
    session.execute(insert(EtfDailyPrice), prices)
    session.execute(insert(PriceCollectionLog), logs)
    session.commit()
    return len(prices)


# 기본 묶음 세트(국내 주식·미국 주식·국고채)와 몇 가지 묶음을 채우는 ETF
BASIC_ETFS = [
    FakeEtf("069500", "가상 200", "코스피 200", 0.004, 1.0),
    FakeEtf("229200", "가상 코스닥150", "코스닥 150", 0.012, 0.8),
    FakeEtf("360750", "가상 미국S&P500", "S&P 500", 0.008, 0.4),
    FakeEtf("133690", "가상 미국나스닥100", "NASDAQ 100", 0.011, 0.5),
    FakeEtf("395270", "가상 반도체", "FnGuide K-반도체", 0.012, 1.2),
    FakeEtf("114260", "가상 국고채3년", "KTB 3년", 0.0006, 0.0),
    FakeEtf("148070", "가상 국고채10년", "KTB 10년", 0.003, -0.05),
    FakeEtf("357870", "가상 CD금리투자", "KIS CD금리투자 총수익", 0.00001, 0.0),
    FakeEtf("411060", "가상 금현물", "KRX 금현물지수", 0.008, 0.0),
]
