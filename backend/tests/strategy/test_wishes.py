"""순위와 성향을 말한 부분 읽기 테스트. 규칙은 docs/strategy-schema.md 순위로 고르기, 성향."""

import pytest

from app.strategy.config import load_policy
from app.strategy.schema import Ranking, RankMetric, RankScope, Region, Size
from app.strategy.wishes import Wishes, read_wishes

RANKING = load_policy().ranking


def read(text: str, current: Ranking | None = None) -> Wishes:
    return read_wishes(text, RANKING, current)


@pytest.mark.parametrize(
    ("text", "metric", "scope", "region", "count", "months"),
    [
        (
            "요즘 거래대금이 높은 섹터 etf넣어서 포트폴리오 만들고 싶어",
            RankMetric.TRADE_VALUE,
            RankScope.SECTOR,
            Region.KOREA,
            RANKING.default_count,
            None,
        ),
        (
            "최근 6개월 수익률 좋은 미국 섹터 세 개 담아줘",
            RankMetric.RISE,
            RankScope.SECTOR,
            Region.US,
            3,
            6,
        ),
        (
            "거래대금 상위 5개 ETF로 구성해줘",
            RankMetric.TRADE_VALUE,
            RankScope.ALL,
            None,
            5,
            None,
        ),
        (
            "많이 떨어진 업종 2개",
            RankMetric.FALL,
            RankScope.SECTOR,
            Region.KOREA,
            2,
            None,
        ),
        (
            "변동성 낮은 ETF 4개",
            RankMetric.CALM,
            RankScope.ALL,
            None,
            4,
            None,
        ),
    ],
)
def test_순위로_고르는_말을_읽는다(
    text: str,
    metric: RankMetric,
    scope: RankScope,
    region: Region | None,
    count: int,
    months: int | None,
) -> None:
    ranking = read(text).ranking
    assert ranking == Ranking(
        metric=metric, scope=scope, region=region, count=count, months=months
    )


@pytest.mark.parametrize(
    "text",
    [
        "수익률 높게 해줘",  # 무엇을 줄 세울지 말하지 않았다
        "거래대금이 높은 섹터가 뭐예요?",
        "반도체 30% 담아줘",
        "친구가 많이 올랐다고 하더라고요",
    ],
)
def test_순위가_아닌_말은_그대로_둔다(text: str) -> None:
    assert read(text).ranking is None


def test_읽은_부분은_지우고_나머지만_남긴다() -> None:
    wishes = read("거래대금 높은 섹터 3개랑 금 10% 넣어줘")
    assert wishes.ranking_quote.startswith("거래대금 높은 섹터 3개")
    assert "섹터" not in wishes.rest and "금 10%" in wishes.rest


def test_할_수_있는_범위를_넘으면_맞추고_알린다() -> None:
    wishes = read("최근 3년간 수익률 높은 섹터 20개")
    assert wishes.ranking and wishes.ranking.count == 10
    assert wishes.ranking.months == 24
    assert len(wishes.notices) == 2


def test_순위로만과_순위_빼기를_구분한다() -> None:
    assert read("거래대금 높은 섹터로만 구성해줘").only
    before = read("거래대금 높은 섹터 담아줘").ranking
    assert read("거래대금 높은 섹터는 빼줘", before).drop_ranking
    wishes = read("거래대금 높은 섹터는 빼줘")
    assert not wishes.drop_ranking and "지원하지 않아요" in wishes.notices[0]


def test_순위로_고른_뒤에는_개수만_말해도_된다() -> None:
    before = read("수익률 높은 섹터 담아줘").ranking
    after = read("섹터 5개로 늘려줘", before).ranking
    assert before and after == before.model_copy(update={"count": 5})
    assert read("섹터 5개로 늘려줘").ranking is None


@pytest.mark.parametrize(
    "text", ["안정적으로 굴리고 싶어요", "공격적으로 해줘", "위험은 싫어요"]
)
def test_성향을_말하면_원문을_남긴다(text: str) -> None:
    assert read(text).risk_quote


def test_빼지_말라는_말은_빼라는_말이_아니다() -> None:
    assert not read("미국 주식은 빼지 말아줘").drop_areas
    assert not read("미국 주식 빼면 어떻게 돼요?").drop_areas
    assert not read("미국 반도체 빼줘").drop_areas  # 지역 전체가 아니라 한 업종이다
    areas = [a.label for a, _ in read("국내랑 미국 주식 빼줘").drop_areas]
    assert areas == ["국내 주식", "미국 주식"]


@pytest.mark.parametrize(
    ("text", "labels"),
    [
        ("미국 주식은 부담스러워서 빼고 싶고 금 넣어줘", ["미국 주식"]),
        ("해외 주식은 환율이 걱정돼서 빼줘", ["해외 주식"]),
        ("미국 주식은 너무 많이 올라서 제외해줘", ["미국 주식"]),
        # 이유 앞에 다른 대상이 끼면 그 대상을 빼라는 말이다
        ("미국 주식은 넣고 채권은 위험해서 빼줘", []),
        ("미국 주식은 좋아서 넣고 채권은 빼줘", []),
    ],
)
def test_이유를_덧붙여도_범위를_뺀다(text: str, labels: list[str]) -> None:
    assert [a.label for a, _ in read(text).drop_areas] == labels


@pytest.mark.parametrize(
    ("text", "labels"),
    [
        ("해외 주식 위주면 좋겠어요", ["해외 주식"]),
        ("미국 채권 중심으로 해줘", ["미국 채권"]),
        ("국내랑 미국 주식 위주로 담아줘", ["국내 주식", "미국 주식"]),
        ("미국 대형주 위주로 하고 금도 조금씩 섞어줘", ["미국"]),
        ("해외 주식 위주가 좋을까요?", []),
    ],
)
def test_위주로_담을_지역을_읽는다(text: str, labels: list[str]) -> None:
    wishes = read(text)
    assert [a.label for a, _ in wishes.main_areas] == labels
    assert not wishes.notices


@pytest.mark.parametrize(
    ("text", "sizes"),
    [
        ("반도체 위주로 담아줘", [Size.MAIN]),
        ("나스닥이랑 금 조금씩 섞어줘", [Size.SMALL]),
        ("금 많이 담아줘", [None]),
        ("금 10% 정도 조금 넣어줘", []),  # 숫자를 말했다
        ("매달 조금씩 모으고 싶어요", []),
        ("반도체를 많이 넣는 게 좋을까요?", []),
    ],
)
def test_숫자_없이_말한_비중을_찾는다(text: str, sizes: list[Size | None]) -> None:
    assert [size for size, _ in read(text).vague] == sizes


def test_순위로_고른_섹터를_위주로_말한다() -> None:
    assert read("거래대금 높은 섹터 위주로 담아줘").ranking_main
    assert not read("거래대금 높은 섹터 담아줘").ranking_main


def test_안전한_채권은_성향이_아니라_채권의_종류다() -> None:
    assert read("나머지는 안전한 채권으로 채워줘").risk_quote is None
    assert read("안전한 쪽으로 채권 담아줘").risk_quote


def test_위주로_말한_지역에서_순위를_매긴다() -> None:
    ranking = read("해외 주식 위주로 요즘 잘나가는 섹터 3개 담아줘").ranking
    assert ranking and ranking.region is Region.OVERSEAS


@pytest.mark.parametrize("text", ["수수료 싼 ETF로 해줘", "월배당 주는 걸로 담아줘"])
def test_자료가_없는_기준은_조용히_넘기지_않는다(text: str) -> None:
    wishes = read(text)
    assert not wishes.found and "자료가 없어" in wishes.notices[0]
