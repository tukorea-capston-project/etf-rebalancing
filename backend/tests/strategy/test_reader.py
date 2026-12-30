"""원문 읽기 테스트. 모델 없이 문장만 보고 넣기·빼기·비중을 읽는다."""

import pytest

from app.strategy.config import load_catalog
from app.strategy.reader import (
    Action,
    Kind,
    Mention,
    read_mentions,
    read_money,
    says_only,
)

IN, OUT = Action.INCLUDE, Action.EXCLUDE


def read(text: str) -> list[Mention]:
    return read_mentions(text, load_catalog())


def actions(text: str) -> dict[str, tuple[Action | None, int | None]]:
    return {m.word: (m.action, m.percent) for m in read(text)}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 올리고 낮추는 것은 빼는 것이 아니다
        ("나스닥 비중 35%로 올려줘", {"나스닥": (IN, 35)}),
        ("나스닥을 25%에서 35%로 올려줘", {"나스닥": (IN, 35)}),
        ("국채 삼십 프로로 낮춰줘", {"국채": (IN, 30)}),
        ("나스닥 0%로 해줘", {"나스닥": (OUT, None)}),
        # 바꾸기
        ("금 대신 은으로 바꿔줘", {"금": (OUT, None), "은": (IN, None)}),
        ("금을 달러로 바꿔줘", {"금": (OUT, None), "달러": (IN, None)}),
        (
            "금이랑 달러를 원유로 바꿔줘",
            {"금": (OUT, None), "달러": (OUT, None), "원유": (IN, None)},
        ),
        (
            "코스닥은 됐고 대신 조선을 10% 담아줘",
            {"코스닥": (OUT, None), "조선": (IN, 10)},
        ),
        # 빼기
        ("금이랑 달러는 빼줘", {"금": (OUT, None), "달러": (OUT, None)}),
        ("금은 담지 말고 은은 5% 넣어줘", {"금": (OUT, None), "은": (IN, 5)}),
        ("금은 빼지 말고 나스닥만 30%로 해줘", {"금": (IN, None), "나스닥": (IN, 30)}),
        ("코스닥은 안 좋아서 빼줘", {"코스닥": (OUT, None)}),
        ("나스닥 20%는 빼고 금 넣어줘", {"나스닥": (OUT, None), "금": (IN, None)}),
        ("나스닥 은 빼줘", {"나스닥": (OUT, None)}),  # 띄어 쓴 조사
        ("달러 넣고 삼성전자는 빼줘", {"달러": (IN, None)}),
        ("나스닥은 그대로 두고 나머지는 빼줘", {"나스닥": (IN, None)}),
        ("채권은 싫어요", {"채권": (OUT, None)}),
        ("나스닥을 빼고 싶진 않아요", {"나스닥": (IN, None)}),
        ("코스피 담았던 거 빼줘", {"코스피": (OUT, None)}),
        ("금은 필요없고 달러는 필요해요", {"금": (OUT, None), "달러": (IN, None)}),
        ("은행에 10% 담아줘", {"은행": (IN, 10)}),
        ("금리가 걱정이라 금은 5%만 줄일래", {"금": (IN, -5)}),
        # "부담"의 담은 담아 달라는 말이 아니다
        ("나스닥은 부담돼서 빼줘", {"나스닥": (OUT, None)}),
        ("부담 없이 나스닥 담아줘", {"나스닥": (IN, None)}),
        # 앞의 말을 뒤집으면 뒤의 말이 부탁이다
        ("나스닥은 좋긴 한데 빼줘", {"나스닥": (OUT, None)}),
        ("지난번에 금을 넣었는데 빼줘", {"금": (OUT, None)}),
        ("코스닥은 싫지만 10% 넣어줘", {"코스닥": (IN, 10)}),
        ("나스닥을 담고 싶은데 괜찮죠", {"나스닥": (IN, None)}),
        # 비중을 앞에 말하기, 나눠 말하기
        ("30%는 나스닥으로, 20%는 금으로", {"나스닥": (IN, 30), "금": (IN, 20)}),
        ("금, 달러 10%씩 담아줘", {"금": (IN, 10), "달러": (IN, 10)}),
        # 밴드의 숫자는 비중이 아니다
        ("나스닥 담고 10%p 넘게 틀어지면 맞춰줘", {"나스닥": (IN, None)}),
    ],
)
def test_넣기와_빼기와_비중을_읽는다(
    text: str, expected: dict[str, tuple[Action | None, int | None]]
) -> None:
    assert actions(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "지금 금액이 적어요",
        "금리가 오를까요?",
        "코스피 인버스 담아줘",
        "은은한 조명",
        "현대자동차 사줘",
        "신한은행 담아줘",
        "은행에 넣어둔 500만원으로 시작할게요",
    ],
)
def test_이름이_아닌_말은_ETF로_보지_않는다(text: str) -> None:
    assert not read(text)


def test_묻는_말은_넣어_달라는_말이_아니다() -> None:
    assert actions("금 넣는 게 좋을까요?") == {"금": (None, None)}


def test_다른_나라의_업종은_국내_ETF가_아니다() -> None:
    assert [m.kind for m in read("일본 반도체 넣어줘")] == [Kind.OTHER]
    assert [m.word for m in read("미국 반도체 넣어줘")] == ["미국 반도체"]
    assert [m.word for m in read("인도 ETF 넣어줘")] == ["인도"]
    assert [m.kind for m in read("미국 나스닥 넣어줘")] == [Kind.ETF]
    assert [m.kind for m in read("국내 은행주 넣어줘")] == [Kind.ETF]


def test_바꿀_폭과_새_값을_구분한다() -> None:
    (more,) = read("나스닥 10%p 더 올려줘")
    (less,) = read("금 5% 줄여줘")
    (vague,) = read("나스닥 비중 좀 올려줘")
    assert (more.percent, more.relative) == (10, True)
    assert (less.percent, less.relative) == (-5, True)
    assert vague.vague and vague.percent is None


def test_대신하는_ETF는_한_쌍일_때만_잇는다() -> None:
    assert [m.replaces for m in read("금 대신 은으로 바꿔줘")] == [None, "금"]
    assert [m.replaces for m in read("금 빼고 은이랑 달러 넣어줘")] == [None] * 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("천이백만원 넣을게", [(12_000_000, False, 0)]),
        ("투자금을 천오백만원으로 늘릴게요", [(15_000_000, False, 0)]),
        ("투자금 200만원 늘려줘", [(2_000_000, False, 1)]),
        ("투자금 백만원만 더 늘려주세요", [(1_000_000, False, 1)]),
        ("매달 10만원 줄여줘", [(100_000, True, -1)]),
        ("500만원에서 700만원으로 늘려줘", [(7_000_000, False, 0)]),
        ("월급 300만원인데 매달 50만원 넣을게", [(500_000, True, 0)]),
        ("빚 2천만원 있어요", []),
        # 처음 넣는 돈에 더해 매달 넣겠다는 말이다
        ("매달 30만원 더 넣을게요", [(300_000, True, 0)]),
        (
            "처음에 삼백만원, 다달이 이십만원씩이요",
            [(3_000_000, False, 0), (200_000, True, 0)],
        ),
    ],
)
def test_금액의_쓰임을_읽는다(text: str, expected: list[tuple[int, bool, int]]) -> None:
    assert [(m.won, m.monthly, m.change) for m in read_money(text)] == expected


@pytest.mark.parametrize(
    ("text", "only"),
    [
        ("반도체랑 은행만 담아줘", True),
        ("주식만 담아줘", True),
        ("S&P500으로만 해줘", True),
        ("S&P500만 넣고 나머지는 알아서 해줘", False),
        ("나스닥만 30%로 올려줘", False),
        ("국채만 빼줘", False),
        ("금은 담아줘", False),
    ],
)
def test_말한_것만_담으라는_뜻을_구분한다(text: str, only: bool) -> None:
    assert says_only(text, read(text)) is only
