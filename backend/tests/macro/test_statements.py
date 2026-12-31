"""금통위 결정문의 정책 방향 테스트. 규칙은 docs/macro.md 금통위 결정문."""

from datetime import UTC, date, datetime, time

import pytest
from sqlmodel import Session

from app.core.clock import KST
from app.macro.indicators import assess, latest_fetch, load_indicators
from app.macro.regimes import Axis
from app.macro.statements import load_stances
from app.market_data.models import PolicyStatement
from app.market_data.statements import RateDecision, rate_decision
from app.strategy.config import load_policy
from tests.macro.fakes import save_indicators

HOLD = "금융통화위원회는 한국은행 기준금리를 현 수준(연 3.50%)에서 유지하기로 하였다."
CUT = "금융통화위원회는 한국은행 기준금리를 현재의 3.50%에서 3.25%로 하향 조정하기로 하였다."
RAISE = "금융통화위원회는 기준금리를 3.50%에서 3.75%로 상향 조정하기로 하였다."


def add(db: Session, day: date, text: str) -> None:
    db.add(
        PolicyStatement(
            meeting_date=day,
            title="통화정책방향",
            text=text,
            file_type="pdf",
            released_at=datetime.combine(day, time(18), KST),
            fetched_at=datetime(2030, 1, 1, tzinfo=UTC),
        )
    )
    db.commit()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (HOLD, RateDecision.HOLD),
        (CUT, RateDecision.CUT),
        (RAISE, RateDecision.RAISE),
        ("콜금리(무담보 익일물 기준) 목표를 연 3.75%에서\n연 4.00%로 상향", "인상"),
        ("한국은행 기준금리 인하 및 공개시장조작 대상증권 확대", "인하"),
        ("세계경제는 완만한 회복세를 이어갔다.", None),
    ],
)
def test_금리_결정을_본문에서_뽑는다(text: str, expected: str | None) -> None:
    assert rate_decision(text) == expected


def test_금리를_바꾼_방향을_다음에_바꿀_때까지_유지한다(db: Session) -> None:
    texts = (HOLD, RAISE, HOLD, "금리 결정을 뽑을 수 없는 글", CUT)
    for month, text in enumerate(texts, start=1):
        add(db, date(2024, month, 11), text)
    assert [s.direction for s in load_stances(db)] == [0, 1, 1, 1, -1]


def test_금리_축에_정책_방향이_들어가고_발표_전에는_모른다(db: Session) -> None:
    policy = load_policy().macro
    save_indicators(db, date(2014, 1, 1), date(2024, 12, 31))
    fetched = latest_fetch(db)
    add(db, date(2012, 1, 12), HOLD)
    add(db, date(2024, 10, 11), CUT)
    # 결정문이 새로 들어오면 백테스트가 국면을 다시 계산한다
    assert fetched and latest_fetch(db) != fetched
    data = load_indicators(db)
    day = date(2024, 10, 11)

    def at(hour: int):
        return assess(data.view(day, datetime.combine(day, time(hour), KST)), policy)

    before, after = at(17), at(19)
    assert before.readings["bok_statement"].value == 0
    assert after.readings["bok_statement"].value == -1
    assert after.readings["bok_statement"].period == day
    assert after.scores[Axis.RATE] < before.scores[Axis.RATE]
    assert after.scores[Axis.RISK] == before.scores[Axis.RISK]
    assert after.missing == ["news_mood"]
