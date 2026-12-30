"""전략 스키마(Pydantic). 설계는 docs/strategy-schema.md, 필드의 뜻은 docs/json-files.md.

비중은 JSON에서 0~1 비율(0.22)로 쓰고, 계산은 1%p 단위 정수(22)로 한다.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.core.codes import check_code


class AssetClass(StrEnum):
    STOCK = "주식"
    BOND = "채권"
    CASH_LIKE = "현금성"
    CURRENCY = "통화"
    COMMODITY = "원자재"
    REIT = "리츠"


# 위험자산. 통화(달러)는 넣지 않는다.
RISK_ASSET_CLASSES = frozenset(
    {AssetClass.STOCK, AssetClass.COMMODITY, AssetClass.REIT}
)


class Region(StrEnum):
    KOREA = "국내"
    US = "미국"
    DEVELOPED = "선진국"
    EMERGING = "신흥국"
    OVERSEAS = "해외"  # 리츠에만 쓴다


class Sector(StrEnum):
    MARKET = "시장대표"
    IT = "정보기술"
    COMMUNICATION = "커뮤니케이션서비스"
    CONSUMER_DISCRETIONARY = "경기소비재"
    CONSUMER_STAPLES = "필수소비재"
    HEALTH_CARE = "헬스케어"
    FINANCIALS = "금융"
    INDUSTRIALS = "산업재"
    MATERIALS = "소재"
    ENERGY = "에너지"
    UTILITIES = "유틸리티"
    REAL_ESTATE = "부동산"
    TREASURY = "국채"
    CORPORATE = "우량 회사채"
    HIGH_YIELD = "하이일드"
    AGGREGATE = "종합채권"
    MONEY_MARKET = "CD·KOFR·머니마켓"
    SHORT_TERM = "단기채"
    GOLD = "금"
    SILVER = "은"
    COPPER = "구리"
    OIL = "원유"


class Goal(StrEnum):
    RETIREMENT = "노후"
    HOUSING = "주택자금"
    LUMP_SUM = "목돈마련"
    EDUCATION = "교육비"
    OTHER = "기타"


class SlotSource(StrEnum):
    """칸 값의 출처."""

    USER = "사용자발화"
    ANSWER = "질문답변"
    GENERATED = "생성"
    DEFAULT = "기본값"


class HoldingSource(StrEnum):
    """전략 버전에서 종목·비중을 누가 정했는지."""

    USER_WEIGHT = "사용자비중"  # 비중까지 지정
    USER_ETF = "사용자종목"  # 종목만 지정
    GROUP_WEIGHT = "묶음비중"  # 묶음의 비중만 지정하고 종목은 생성
    RANKED = "순위선정"  # 사용자가 말한 순위(거래대금 등)로 고름
    GENERATED = "생성"


class Size(StrEnum):
    """숫자 없이 말한 비중. 몇 %로 볼지는 config/policy.yaml의 sizes."""

    MAIN = "위주"
    SMALL = "조금"


class RankMetric(StrEnum):
    """ETF를 줄 세우는 기준. 계산은 docs/strategy-schema.md 순위로 고르기."""

    TRADE_VALUE = "거래대금"
    NET_ASSETS = "순자산"
    RISE = "상승률"
    FALL = "하락률"
    CALM = "저변동성"


class RankScope(StrEnum):
    SECTOR = "섹터"  # 주식 업종 묶음(시장대표 제외)
    ALL = "전체"


class TaxType(StrEnum):
    """ETF 과세 유형. 세율과 계산은 docs/backtest.md 세금."""

    DOMESTIC_STOCK = "국내주식형"
    OTHER = "기타"


_GICS = frozenset(
    {
        Sector.MARKET,
        Sector.IT,
        Sector.COMMUNICATION,
        Sector.CONSUMER_DISCRETIONARY,
        Sector.CONSUMER_STAPLES,
        Sector.HEALTH_CARE,
        Sector.FINANCIALS,
        Sector.INDUSTRIALS,
        Sector.MATERIALS,
        Sector.ENERGY,
        Sector.UTILITIES,
        Sector.REAL_ESTATE,
    }
)

# 자산군마다 고를 수 있는 (지역, 섹터). None은 그 계층을 나누지 않는다는 뜻이다.
SLOT_AXES: dict[
    AssetClass, tuple[frozenset[Region] | None, frozenset[Sector] | None]
] = {
    AssetClass.STOCK: (
        frozenset({Region.KOREA, Region.US, Region.DEVELOPED, Region.EMERGING}),
        _GICS,
    ),
    AssetClass.BOND: (
        frozenset({Region.KOREA, Region.US}),
        frozenset(
            {
                Sector.TREASURY,
                Sector.CORPORATE,
                Sector.HIGH_YIELD,
                Sector.AGGREGATE,
            }
        ),
    ),
    AssetClass.CASH_LIKE: (
        frozenset({Region.KOREA}),
        frozenset({Sector.MONEY_MARKET, Sector.SHORT_TERM}),
    ),
    AssetClass.CURRENCY: (None, None),
    AssetClass.COMMODITY: (
        None,
        frozenset({Sector.GOLD, Sector.SILVER, Sector.COPPER, Sector.OIL}),
    ),
    AssetClass.REIT: (frozenset({Region.KOREA, Region.OVERSEAS}), None),
}


def to_percent(weight: float) -> int:
    """비율(0.22)을 1%p 단위 정수(22)로 바꾼다."""
    percent = round(weight * 100)
    if abs(weight * 100 - percent) > 1e-6:
        raise ValueError(f"비중은 1%p 단위여야 한다: {weight}")
    return percent


def _check_weight(value: float) -> float:
    to_percent(value)
    return value


EtfCode = Annotated[str, BeforeValidator(check_code)]
Weight = Annotated[float, Field(ge=0, le=1), AfterValidator(_check_weight)]


class Model(BaseModel):
    # 오타를 조용히 무시하지 않도록 정의하지 않은 키는 거부한다.
    model_config = ConfigDict(extra="forbid")


class Group(BaseModel, frozen=True, extra="forbid"):
    """묶음(슬롯): 자산군 안의 지역 + 섹터. 딕셔너리 키로 쓰려고 고정(frozen)한다."""

    asset_class: AssetClass
    region: Region | None = None
    sector: Sector | None = None

    @model_validator(mode="after")
    def _check_axes(self) -> Self:
        regions, sectors = SLOT_AXES[self.asset_class]
        for label, value, allowed in (
            ("지역", self.region, regions),
            ("섹터", self.sector, sectors),
        ):
            if allowed is None and value is not None:
                raise ValueError(f"{self.asset_class}은(는) {label}을 나누지 않는다")
            if allowed is not None and value not in allowed:
                raise ValueError(
                    f"{self.asset_class}에 쓸 수 없는 {label}이다: {value}"
                )
        return self

    @property
    def label(self) -> str:
        parts = [self.region, self.asset_class, self.sector]
        return " ".join(p.value for p in parts if p is not None)

    @property
    def sort_key(self) -> tuple[str, str, str]:
        return (self.asset_class, self.region or "", self.sector or "")


class Area(BaseModel, frozen=True, extra="forbid"):
    """빼 달라고 한 범위. "채권", "미국 주식", "해외"처럼 묶음보다 넓게 말한 것이다."""

    asset_class: AssetClass | None = None  # None이면 모든 자산군
    region: Region | None = None  # None이면 모든 지역. 해외는 국내가 아닌 모든 지역이다

    def covers(self, group: Group) -> bool:
        if self.asset_class not in (None, group.asset_class):
            return False
        if self.region is Region.OVERSEAS:
            return group.region not in (Region.KOREA, None)
        return self.region in (None, group.region)

    @property
    def label(self) -> str:
        return " ".join(p.value for p in (self.region, self.asset_class) if p)


# --- 리밸런싱 조건 ------------------------------------------------------------


class Band(BaseModel, frozen=True, extra="forbid"):
    """비중 이탈 밴드(5/25형). 자산마다 둘 중 좁은 쪽을 쓴다."""

    abs: float = Field(gt=0, le=1)  # 절대 폭. 0.05 = 5%p
    rel: float = Field(gt=0, le=1)  # 상대 폭. 0.25 = 목표 비중의 25%

    def half_width(self, target: float) -> float:
        return min(self.abs, self.rel * target)


class Cycle(StrEnum):
    MONTH = "월"
    QUARTER = "분기"
    HALF = "반기"
    YEAR = "연"

    @property
    def months(self) -> int:
        return {"월": 1, "분기": 3, "반기": 6, "연": 12}[self.value]


class _CycleFields(Model):
    cycle: Cycle
    day: int = Field(ge=1, le=31)
    start_month: int | None = Field(default=None, ge=1, le=12)

    @model_validator(mode="after")
    def _check_start_month(self) -> Self:
        if self.cycle is Cycle.MONTH and self.start_month is not None:
            raise ValueError("매월 주기에는 시작 월을 두지 않는다")
        if self.cycle is not Cycle.MONTH and self.start_month is None:
            raise ValueError(f"{self.cycle} 주기에는 시작 월이 필요하다")
        return self


class CycleRebalance(_CycleFields):
    condition: Literal["주기"] = "주기"
    band: None = None


class BandRebalance(Model):
    condition: Literal["밴드"] = "밴드"
    band: Band
    cycle: None = None
    day: None = None
    start_month: None = None


class MixedRebalance(_CycleFields):
    condition: Literal["혼합"] = "혼합"
    band: Band


# condition 값으로 세 종류를 구분한다. 종류마다 필요한 값이 빠지면 검증에서 걸린다.
RebalanceRule = Annotated[
    CycleRebalance | BandRebalance | MixedRebalance, Field(discriminator="condition")
]


# --- 전략 버전(portfolio.json) -------------------------------------------------


class Ranking(Model):
    """순위로 고르는 ETF. 묶음마다 1등 하나씩, 앞에서부터 count개."""

    metric: RankMetric
    scope: RankScope = RankScope.SECTOR
    region: Region | None = None  # None이면 지역을 가리지 않는다. 해외는 국내가 아닌 곳
    count: int = Field(ge=1, le=10)
    months: int | None = Field(default=None, ge=1, le=24)  # 재는 기간


class Limits(Model):
    max_weight_per_etf: Weight = 0.5
    min_weight_per_etf: Weight = 0.05
    max_etfs: int = 10
    weight_step: float = Field(default=0.01, ge=0.01, le=0.01)  # 1%p 고정


class Holding(Model):
    etf_code: EtfCode
    group: Group
    source: HoldingSource
    base: Weight  # 전략 비중


class AssetClassWeight(Model):
    asset_class: AssetClass
    weight: Weight


class CashWeight(Model):
    base: Weight = 0.0
    source: SlotSource = SlotSource.DEFAULT


class Amounts(Model):
    capital_krw: int = Field(gt=0)
    monthly_contribution_krw: int | None = Field(default=None, gt=0)
    monthly_contribution_day: int | None = Field(default=None, ge=1, le=31)

    @model_validator(mode="after")
    def _contribution_pair(self) -> Self:
        if (self.monthly_contribution_krw is None) != (
            self.monthly_contribution_day is None
        ):
            raise ValueError("정기 적립은 금액과 일자를 함께 정해야 한다")
        return self


class Profile(Model):
    goal: Goal | None = None
    horizon_months: int | None = Field(default=None, gt=0)


class Origin(Model):
    type: Literal["생성", "직접수정"]
    draft_id: str


class Rules(Model):
    rebalance: RebalanceRule
    limits: Limits = Limits()
    keep_user: list[Literal["etfs", "asset_classes", "cash"]] = [
        "etfs",
        "asset_classes",
        "cash",
    ]


class Strategy(Model):
    """전략의 한 버전. 확정하면 바꾸지 않는다."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[5] = 5
    portfolio_id: str
    name: str
    revision: int = Field(ge=1)
    prev_revision: int | None = None
    origin: Origin
    catalog_version: int
    policy_version: int
    created_at: datetime
    profile: Profile = Profile()
    amounts: Amounts
    cash: CashWeight = CashWeight()
    # 사용자가 말한 자산군 비중. 시작 비중을 다시 계산할 때도 이 비중을 지켜야 하므로 남긴다.
    asset_classes: list[AssetClassWeight] = []
    holdings: list[Holding] = Field(min_length=1)
    # 백테스트와 운용은 시작하는 날 데이터로 순위를 다시 매긴다
    ranking: Ranking | None = None
    # 사용자가 빼 달라고 한 ETF와 범위. 다시 고를 때도 뺀다
    excluded: list[EtfCode] = []
    excluded_areas: list[Area] = []
    rules: Rules

    @model_validator(mode="after")
    def _check_weights(self) -> Self:
        limits = self.rules.limits
        codes = [h.etf_code for h in self.holdings]
        if len(set(codes)) != len(codes):
            raise ValueError("같은 ETF가 두 번 들어 있다")
        if len(codes) > limits.max_etfs:
            raise ValueError(f"ETF는 최대 {limits.max_etfs}개다: {len(codes)}개")
        for h in self.holdings:
            if not limits.min_weight_per_etf <= h.base <= limits.max_weight_per_etf:
                raise ValueError(
                    f"{h.etf_code} 비중 {h.base:.0%}이 "
                    f"{limits.min_weight_per_etf:.0%}~{limits.max_weight_per_etf:.0%} 밖이다"
                )
        total = to_percent(self.cash.base) + sum(
            to_percent(h.base) for h in self.holdings
        )
        if total != 100:
            raise ValueError(f"비중 합계가 현금을 포함해 100%가 아니다: {total}%")

        by_class: dict[AssetClass, int] = {}
        for h in self.holdings:
            ac = h.group.asset_class
            by_class[ac] = by_class.get(ac, 0) + to_percent(h.base)
        for item in self.asset_classes:
            if by_class.get(item.asset_class, 0) != to_percent(item.weight):
                raise ValueError(
                    f"{item.asset_class} 비중이 사용자가 정한 {item.weight:.0%}와 다르다"
                )
        return self

    def target_weights(self) -> dict[str, float]:
        return {h.etf_code: h.base for h in self.holdings}
