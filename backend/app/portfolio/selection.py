"""운용을 시작하는 날의 비중(시작 비중)과 ETF 교체. 설계는 docs/strategy-schema.md, docs/backtest.md.

백테스트와 모의·실전투자가 같은 함수를 쓴다. 사용자가 정한 종목·비중은 두고, 생성한 부분만
기준일(`universe.t`)까지의 데이터로 다시 계산한다.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.core.messages import josa
from app.market_data.panel import PricePanel
from app.portfolio.construction import (
    ConstructionRequest,
    EtfChoice,
    GroupChoice,
    WeightLimits,
    construct,
    pick_representatives,
)
from app.strategy.config import RankingPolicy
from app.strategy.ranking import RankedEtf, rank_etfs
from app.strategy.schema import (
    Group,
    HoldingSource,
    SlotSource,
    Strategy,
    to_percent,
)
from app.strategy.universe import Universe, UniverseRules, select_universe


class SelectionError(Exception):
    """시작 비중을 만들 수 없다. 메시지를 사용자에게 보여 준다."""


@dataclass(frozen=True)
class Slot:
    """목표 비중 한 칸. 담는 ETF(code)는 교체될 수 있다."""

    group: Group
    source: HoldingSource
    start_pct: int  # 시작 비중(%p)
    pct: int  # 현재 목표 비중(%p). 위험자산 비중을 기울이면 시작 비중과 달라진다
    code: str | None  # None이면 후보가 없어 현금으로 둔 상태
    wanted: str | None = None  # 아직 쓸 수 없어 기다리는 지정 ETF

    @property
    def fixed_etf(self) -> bool:
        """사용자가 지정한 ETF(대용 ETF 포함). 국면이 바뀌어도 바꾸지 않는다."""
        return self.source in (HoldingSource.USER_ETF, HoldingSource.USER_WEIGHT)


def target_weights(slots: Sequence[Slot]) -> dict[str, float]:
    return {s.code: s.pct / 100 for s in slots if s.code is not None}


@dataclass(frozen=True)
class Selector:
    """그날 고를 수 있는 ETF. 사용자가 빼 달라고 한 ETF는 후보에서 뺀다."""

    panel: PricePanel
    strategy: Strategy
    rules: UniverseRules
    selection_weeks: int
    ranking: RankingPolicy

    def universe(self, t: int) -> Universe:
        universe = select_universe(self.panel, t, self.rules, self.selection_weeks)
        excluded = self.strategy.excluded
        if not excluded:
            return universe
        return replace(
            universe,
            candidates={
                g: [c for c in codes if c not in excluded]
                for g, codes in universe.candidates.items()
            },
        )

    def ranked(self, universe: Universe) -> list[RankedEtf]:
        """순위로 고른 ETF를 그날 데이터로 다시 고른다. 오늘의 순위를 쓰면 미래 정보가 된다."""
        ranking = self.strategy.ranking
        if ranking is None:
            return []
        count = sum(h.source is HoldingSource.RANKED for h in self.strategy.holdings)
        skip = {
            h.group
            for h in self.strategy.holdings
            if h.source not in (HoldingSource.GENERATED, HoldingSource.RANKED)
        }
        for code in self.strategy.excluded:
            if code in self.panel.index:
                label = self.panel.label(code, universe.t)
                group = self.rules.classify(code, *label).group
                skip |= {group} if group else set()
        areas = self.strategy.excluded_areas
        skip |= {g for g in universe.candidates if any(a.covers(g) for a in areas)}
        return rank_etfs(
            self.panel,
            universe,
            ranking.model_copy(update={"count": count}),
            self.ranking,
            skip=skip,
        )

    def pick(self, universe: Universe, group: Group, used: Sequence[str]) -> str | None:
        """그 묶음의 후보 중 minimax로 하나를 고른다. 이미 담은 ETF는 후보에서 뺀다."""
        candidates = [c for c in universe.candidates.get(group, []) if c not in used]
        # 오늘 상장폐지되는 ETF는 다시 고르지 않는다
        candidates = [
            c for c in candidates if not self.panel.is_last_day(c, universe.t)
        ]
        if not candidates:
            return None
        # 상관계수를 잴 수 있는(선정 기간 내내 시세가 있는) 것만 기준으로 쓴다
        points = self.panel.week_points(universe.t, self.selection_weeks)
        assert points is not None
        fixed = [c for c in used if self.panel.first_index(c) <= points[0]]
        return pick_representatives(
            self.panel, universe.t, self.selection_weeks, fixed, [candidates]
        )[0]

    def start_slots(self, universe: Universe) -> list[Slot]:
        """시작 비중. 지정 ETF를 아직 쓸 수 없으면 같은 묶음의 대용 ETF를 담는다."""
        strategy = self.strategy
        etfs: list[EtfChoice] = []
        wanted: dict[str, str] = {}  # 대용 ETF → 지정 ETF
        for h in strategy.holdings:
            if h.source not in (HoldingSource.USER_ETF, HoldingSource.USER_WEIGHT):
                continue
            code = h.etf_code
            if code not in universe:
                code = self.pick(universe, h.group, [e.code for e in etfs])
                if code is None:
                    raise SelectionError(
                        f"{josa(h.etf_code, '을를')} 대신할 ETF가 "
                        f"{h.group.label} 묶음에 없어요."
                    )
                wanted[code] = h.etf_code
            percent = (
                to_percent(h.base) if h.source is HoldingSource.USER_WEIGHT else None
            )
            etfs.append(EtfChoice(code, h.group, percent, h.source))
        etfs += [
            EtfChoice(e.code, e.group, None, HoldingSource.RANKED)
            for e in self.ranked(universe)
        ]
        limits = strategy.rules.limits
        result = construct(
            self.panel,
            universe,
            ConstructionRequest(
                groups=[
                    # 확정된 묶음이라 최소 비중을 맞추려고 빼지 않는다
                    GroupChoice(
                        h.group,
                        SlotSource.USER,
                        to_percent(h.base)
                        if h.source is HoldingSource.GROUP_WEIGHT
                        else None,
                    )
                    for h in strategy.holdings
                    if h.source in (HoldingSource.GENERATED, HoldingSource.GROUP_WEIGHT)
                ],
                etfs=etfs,
                cash_pct=to_percent(strategy.cash.base),
                asset_classes={
                    a.asset_class: to_percent(a.weight) for a in strategy.asset_classes
                },
                limits=WeightLimits(
                    to_percent(limits.min_weight_per_etf),
                    to_percent(limits.max_weight_per_etf),
                    limits.max_etfs,
                ),
                selection_weeks=self.selection_weeks,
            ),
        )
        return [
            Slot(h.group, h.source, h.percent, h.percent, h.code, wanted.get(h.code))
            for h in result.holdings
        ]
