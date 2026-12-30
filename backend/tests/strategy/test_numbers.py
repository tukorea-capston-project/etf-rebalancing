"""말 속의 숫자 읽기 테스트. 한글 숫자와 두 가지로 읽히는 말을 본다."""

import pytest

from app.strategy.numbers import (
    parse_krw,
    parse_months,
    parse_period,
    says_number,
    says_ratio,
)


@pytest.mark.parametrize(
    ("text", "won"),
    [
        ("오백만원", 5_000_000),
        ("팔백만원이요", 8_000_000),
        ("천이백만원", 12_000_000),
        ("삼천만원", 30_000_000),
        ("이천오백만원 정도", 25_000_000),
        ("천이백삼십만원", 12_300_000),
        ("일억 오천", 150_000_000),
        ("매달 이십만원씩", 200_000),
        ("이만원", 20_000),
        ("오천원", 5_000),
        ("오백 만원", 5_000_000),
        # 숫자가 아닌 글자를 숫자로 읽지 않는다
        ("금액이 천만원", 10_000_000),
        ("돈이 500만원", 5_000_000),
        ("500만 이상", 5_000_000),
        ("삼성전자 100만원", 1_000_000),
        ("30만 2년", 300_000),
        # 지수 이름 뒤의 "만"은 금액이 아니다
        ("S&P500만 담아줘", None),
        ("나스닥100만 넣어줘", None),
        ("S&P500 500만원", 5_000_000),
        ("담아주십시오", None),
        ("이만 줄일게요", None),
    ],
)
def test_한글_금액을_읽는다(text: str, won: int | None) -> None:
    assert parse_krw(text) == won


@pytest.mark.parametrize(
    "text", ["투자금이천만원", "이 천만원", "오 백만원", "수천만원", "몇백만원"]
)
def test_두_가지로_읽히는_금액은_짐작하지_않는다(text: str) -> None:
    assert parse_krw(text) is None


@pytest.mark.parametrize(
    ("text", "months"),
    [
        ("석 달", 3),
        ("육 개월", 6),
        ("십 년은", 120),
        ("일 년 반", 18),
        ("삼 년 육 개월", 42),
        ("반년", 6),
        ("두 해", 24),
        ("몇 년", None),
        ("매달", None),
    ],
)
def test_한글_기간을_읽는다(text: str, months: int | None) -> None:
    assert parse_months(text) == months


@pytest.mark.parametrize(
    ("text", "months"),
    [
        ("매달 하는 걸로", 1),
        ("세 달마다 한 번씩이요", 3),
        ("석 달에 한 번씩", 3),
        ("6개월마다", 6),
        ("반년에 한 번 7월부터", 6),
        ("매년 3월에 한 번씩", 12),
        ("1년에 두 번", 6),
        ("일 년에 네 번", 3),
        ("10년 동안 분기마다", 3),  # 10년은 투자 기간이다
        ("두 달에 한 번", 2),
        ("3년 동안", None),
    ],
)
def test_되풀이하는_간격을_읽는다(text: str, months: float | None) -> None:
    assert parse_period(text) == months


def test_말로_한_비중과_비율을_확인한다() -> None:
    assert says_number("삼십 프로", 30) and not says_number("삼십 프로", 3)
    assert says_ratio("주식 채권 6대4", 60) and says_ratio("7:3", 30)
    assert not says_ratio("6대4", 50)
