"""포트폴리오 생성 테스트. 규칙은 docs/strategy-schema.md 포트폴리오 생성."""

import itertools
from datetime import date

import numpy as np
import pytest

from app.market_data.panel import PricePanel
from app.portfolio.construction import (
    ConstructionRequest,
    EtfChoice,
    GroupChoice,
    MaxWeightError,
    MinWeightError,
    NoCandidateError,
    construct,
    dedupe_same_index,
)
from app.portfolio.hrp import correlation, hrp_weights
from app.portfolio.minimax import select_representatives
from app.portfolio.weights import MaxInfeasibleError, MinInfeasibleError, fit_weights
from app.strategy.config import load_policy
from app.strategy.schema import (
    AssetClass,
    Group,
    HoldingSource,
    Region,
    Sector,
    SlotSource,
)
from app.strategy.universe import Universe, load_universe_rules, select_universe
from tests.synthetic import BASIC_ETFS, FakeEtf, make_panel

START, END = date(2022, 1, 3), date(2024, 12, 31)
KR = Group(asset_class=AssetClass.STOCK, region=Region.KOREA, sector=Sector.MARKET)
US = Group(asset_class=AssetClass.STOCK, region=Region.US, sector=Sector.MARKET)
IT = Group(asset_class=AssetClass.STOCK, region=Region.KOREA, sector=Sector.IT)
BOND = Group(asset_class=AssetClass.BOND, region=Region.KOREA, sector=Sector.TREASURY)
CD = Group(
    asset_class=AssetClass.CASH_LIKE, region=Region.KOREA, sector=Sector.MONEY_MARKET
)
GOLD = Group(asset_class=AssetClass.COMMODITY, sector=Sector.GOLD)
DEFAULTS = [GroupChoice(g) for g in load_policy().construction.default_groups]


@pytest.fixture(scope="module")
def panel() -> PricePanel:
    return make_panel(BASIC_ETFS, START, END)


@pytest.fixture(scope="module")
def universe(panel: PricePanel) -> Universe:
    return select_universe(panel, len(panel.days) - 1, load_universe_rules(), 104)


# --- 비중 맞추기 ---


def test_문서_예시_최대_50퍼센트를_넘는_몫을_나머지에_비례로_나눈다() -> None:
    raw = {"360750": 0.17, "069500": 0.13, "395270": 0.08, "114260": 0.62}
    assert fit_weights(raw, 100, min_pct=5, max_pct=50) == {
        "360750": 22,
        "069500": 17,
        "395270": 11,
        "114260": 50,
    }


def test_최소보다_작으면_올리고_나머지를_줄인다() -> None:
    assert fit_weights(
        {"A": 0.49, "B": 0.49, "C": 0.02}, 100, min_pct=5, max_pct=50
    ) == {
        "A": 48,
        "B": 47,
        "C": 5,
    }


def test_무작위_비중도_합계와_최소_최대를_지킨다() -> None:
    rng = np.random.default_rng(3)
    for _ in range(300):
        n = int(rng.integers(2, 11))
        raw = {
            f"E{i}": float(v)
            for i, v in enumerate(rng.dirichlet(np.full(n, 0.3)) + 1e-9)
        }
        budget = int(rng.integers(n * 5, min(n * 50, 100) + 1))
        fitted = fit_weights(raw, budget, min_pct=5, max_pct=50)
        assert sum(fitted.values()) == budget
        assert all(5 <= v <= 50 for v in fitted.values())


def test_나눌_수_없으면_이유를_구분해_알린다() -> None:
    with pytest.raises(MaxInfeasibleError):
        fit_weights({"A": 1}, 100, min_pct=5, max_pct=50)
    with pytest.raises(MinInfeasibleError):
        fit_weights({"A": 1, "B": 1, "C": 1}, 10, min_pct=5, max_pct=50)


# --- HRP ---


def test_HRP는_상관이_없는_두_ETF를_분산의_역수로_나눈다() -> None:
    rng = np.random.default_rng(0)
    a = rng.normal(size=400)
    b = rng.normal(size=400)
    b -= a * (a @ b) / (a @ a)
    returns = np.column_stack([a / a.std() * 0.01, b / b.std() * 0.02])
    # 분산이 1:4라 비중은 4:1에 가깝다
    assert hrp_weights(returns) == pytest.approx([0.8, 0.2], abs=0.01)


def test_HRP_비중은_합이_1이고_모두_양수다() -> None:
    returns = np.random.default_rng(1).normal(size=(104, 10)) * 0.02
    weights = hrp_weights(returns)
    assert weights.sum() == pytest.approx(1)
    assert (weights > 0).all()


def test_움직이지_않는_ETF가_있어도_계산된다() -> None:
    returns = np.random.default_rng(1).normal(size=(104, 3)) * 0.02
    returns[:, 1] = 0
    assert np.isfinite(hrp_weights(returns)).all()


# --- minimax ---


def test_minimax는_모든_조합을_다_본_결과와_같다() -> None:
    for seed in range(40):
        rng = np.random.default_rng(seed)
        factor = rng.normal(size=(104, 2))
        returns = factor @ rng.normal(size=(2, 14)) + rng.normal(size=(104, 14))
        corr = correlation(returns)
        codes = [f"{i:06d}" for i in range(14)]
        assets = [float(rng.integers(1, 5)) for _ in range(14)]
        fixed, groups = [0, 1], [[2, 3, 4], [5, 6, 7, 8], [9, 10], [11, 12, 13]]

        def key(combo: tuple[int, ...], corr: np.ndarray = corr) -> tuple[float, float]:
            chosen = [0, 1, *combo]
            values = [corr[a, b] for a, b in itertools.combinations(chosen, 2)]
            return round(max(values), 10), round(sum(values), 10)

        best = min(itertools.product(*groups), key=key)

        assert tuple(select_representatives(corr, fixed, groups, assets, codes)) == best


def test_완전히_같으면_순자산이_큰_것_그다음_종목코드_순이다() -> None:
    corr = np.full((4, 4), 0.5)
    np.fill_diagonal(corr, 1)
    codes = ["000001", "000002", "000003", "000004"]

    assert select_representatives(corr, [0], [[1, 2, 3]], [1, 1, 5, 1], codes) == [2]
    assert select_representatives(corr, [0], [[3, 1, 2]], [1, 1, 1, 1], codes) == [1]


# --- 전체 ---


def test_아무것도_말하지_않으면_기본_묶음에서_하나씩_고른다(
    panel: PricePanel, universe: Universe
) -> None:
    result = construct(panel, universe, ConstructionRequest(groups=DEFAULTS))

    assert {h.group for h in result.holdings} == {KR, US, BOND}
    assert sum(h.percent for h in result.holdings) == 100
    assert all(h.source is HoldingSource.GENERATED for h in result.holdings)
    # 덜 출렁이는 국고채가 가장 크고, 최대 50%에 걸린다
    bond = next(h for h in result.holdings if h.group == BOND)
    assert bond.percent == 50 and result.hrp[bond.code] > 0.5


def test_지정한_ETF는_그_묶음에_고정된다(panel: PricePanel, universe: Universe) -> None:
    result = construct(
        panel,
        universe,
        ConstructionRequest(
            groups=DEFAULTS, etfs=[EtfChoice("360750", US), EtfChoice("395270", IT)]
        ),
    )
    codes = {h.code: h.source for h in result.holdings}
    assert codes["360750"] is HoldingSource.USER_ETF
    assert codes["395270"] is HoldingSource.USER_ETF
    assert "133690" not in codes
    assert len(codes) == 4


def test_자산군_비중을_말하면_그_안에서만_나눈다(
    panel: PricePanel, universe: Universe
) -> None:
    result = construct(
        panel,
        universe,
        ConstructionRequest(
            groups=DEFAULTS,
            asset_classes={AssetClass.STOCK: 70, AssetClass.BOND: 20},
            cash_pct=10,
        ),
    )
    stock = sum(h.percent for h in result.holdings if h.group in (KR, US))
    assert (stock, result.cash_pct) == (70, 10)


def test_비중까지_정한_ETF는_그대로_두고_나머지를_나눈다(
    panel: PricePanel, universe: Universe
) -> None:
    result = construct(
        panel,
        universe,
        ConstructionRequest(
            groups=DEFAULTS,
            etfs=[EtfChoice("360750", US, 30, HoldingSource.USER_WEIGHT)],
        ),
    )
    percents = {h.code: h.percent for h in result.holdings}
    assert percents.pop("360750") == 30
    assert sum(percents.values()) == 70


def test_묶음의_비중만_정하면_종목은_고르고_비중은_지킨다(
    panel: PricePanel, universe: Universe
) -> None:
    groups = [GroupChoice(US, percent=20) if g.group == US else g for g in DEFAULTS]
    result = construct(panel, universe, ConstructionRequest(groups=groups))
    (us,) = [h for h in result.holdings if h.group == US]
    assert (us.percent, us.source) == (20, HoldingSource.GROUP_WEIGHT)
    assert sum(h.percent for h in result.holdings) == 100


def test_채권_70인데_채권_묶음이_하나면_더할_묶음이_필요하다(
    panel: PricePanel, universe: Universe
) -> None:
    with pytest.raises(MaxWeightError) as e:
        construct(
            panel,
            universe,
            ConstructionRequest(
                groups=DEFAULTS,
                asset_classes={AssetClass.BOND: 70, AssetClass.STOCK: 30},
            ),
        )
    assert (e.value.scope, e.value.excess) == (AssetClass.BOND, 20)


def test_최소_비중이_모자라면_기본_묶음부터_뺀다(
    panel: PricePanel, universe: Universe
) -> None:
    result = construct(
        panel,
        universe,
        ConstructionRequest(
            groups=[*DEFAULTS, GroupChoice(GOLD, SlotSource.USER)], cash_pct=85
        ),
    )
    assert len(result.dropped_groups) == 1 and GOLD not in result.dropped_groups
    assert sum(h.percent for h in result.holdings) == 15


def test_사용자가_말한_묶음만으로도_모자라면_묻는다(
    panel: PricePanel, universe: Universe
) -> None:
    with pytest.raises(MinWeightError):
        construct(
            panel,
            universe,
            ConstructionRequest(
                groups=[GroupChoice(g, SlotSource.USER) for g in (KR, US, GOLD)],
                cash_pct=90,
            ),
        )


def test_후보가_없는_묶음을_알린다(panel: PricePanel, universe: Universe) -> None:
    empty = Group(asset_class=AssetClass.CURRENCY)
    with pytest.raises(NoCandidateError, match="통화"):
        construct(panel, universe, ConstructionRequest(groups=[GroupChoice(empty)]))


def test_같은_기초지수는_분배금을_더한_NAV_수익률이_높은_하나만_남긴다() -> None:
    etfs = [
        FakeEtf("000001", "가상 200 A", "코스피 200", 0.0),
        FakeEtf("000002", "가상 200 B", "코스피 200", 0.0),
        FakeEtf("000003", "가상 코스닥", "코스닥 150", 0.0),
    ]
    panel = make_panel(
        etfs, START, END, distributions={"000002": {date(2024, 1, 31): 100.0}}
    )
    kept = dedupe_same_index(panel, [e.code for e in etfs], len(panel.days) - 1, 104)
    assert kept == ["000002", "000003"]


def test_기준일_뒤의_시세가_달라져도_결과가_같다() -> None:
    """미래 정보 누설 방지: 기준일까지만 있는 시세와 그 뒤까지 있는 시세의 결과가 같다."""
    full = make_panel(BASIC_ETFS, START, END)
    t = full.day_index(date(2024, 6, 28))
    cut = make_panel(BASIC_ETFS, START, END)
    for matrix in (cut.close, cut.nav, cut.net_assets, cut.trade_value):
        matrix[t + 1 :] *= 7  # 미래를 엉뚱한 값으로 바꾼다
    rules = load_universe_rules()

    results = [
        construct(
            p, select_universe(p, t, rules, 104), ConstructionRequest(groups=DEFAULTS)
        )
        for p in (full, cut)
    ]

    assert results[0] == results[1]
