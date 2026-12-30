"""요청 해석의 형식: LLM이 내는 JSON과, 서버가 확인하고 계산한 결과."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field

from app.core.llm import LlmError
from app.strategy.reader import Action
from app.strategy.schema import (
    Area,
    AssetClass,
    Cycle,
    Goal,
    Group,
    Model,
    Ranking,
    RebalanceRule,
    Region,
    Sector,
    Size,
)


class Intent(StrEnum):
    CREATE = "포트폴리오생성"
    EDIT = "포트폴리오수정"
    QUESTION = "단순질문"
    OUT_OF_SCOPE = "범위밖"
    IMPROPER = "부적절"


class OutOfScopeReason(StrEnum):
    STOCK = "개별종목"
    CRYPTO = "가상자산"
    LEVERAGE = "레버리지인버스"
    FORECAST = "시세예측"
    OUTSIDE_ETF = "유니버스밖ETF"
    OTHER = "기타"


# --- LLM 출력 형식. 이 모델에서 JSON 스키마를 뽑아 Ollama의 format에 넘긴다 -----------


class OutOfScopeItem(Model):
    quote: str
    reason: OutOfScopeReason


class IntentOutput(Model):
    """1단계: 요청 종류 분류."""

    intent: list[Intent] = Field(min_length=1)
    out_of_scope: list[OutOfScopeItem]


class GoalItem(Model):
    quote: str
    value: Goal


class NumberItem(Model):
    quote: str
    value: float


class ProfileOutput(Model):
    goal: GoalItem | None
    horizon_months: NumberItem | None
    capital_krw: NumberItem | None
    monthly_contribution_krw: NumberItem | None
    monthly_contribution_day: NumberItem | None


class AssetClassItem(Model):
    quote: str
    asset_class: AssetClass
    weight_percent: float | None
    action: Action


class CashItem(Model):
    quote: str
    weight_percent: float


class GroupItem(Model):
    quote: str
    asset_class: AssetClass
    region: Region | None
    sector: Sector | None
    action: Action


class EtfItem(Model):
    quote: str
    name: str  # 사용자가 부른 이름. 종목코드는 서버가 찾는다
    weight_percent: float | None
    action: Action


class RebalanceItem(Model):
    quote: str
    condition: Literal["주기", "밴드", "혼합"]
    cycle: Cycle | None
    day: int | None
    start_month: int | None
    band_abs_percent: float | None
    band_rel_percent: float | None


class SlotOutput(Model):
    """2단계: 칸 채우기."""

    profile: ProfileOutput
    asset_classes: list[AssetClassItem]
    cash: CashItem | None
    groups: list[GroupItem]
    etfs: list[EtfItem]
    rebalance: RebalanceItem | None


# --- 서버가 확인하고 계산한 결과 --------------------------------------------------


@dataclass(frozen=True)
class Said[T]:
    """사용자가 말한 값과 근거 원문."""

    value: T
    quote: str
    relative: bool = False  # 새 값이 아니라 지금 값에서 바꿀 폭("200만원 더")


@dataclass(frozen=True)
class SaidAssetClass:
    asset_class: AssetClass
    percent: int | None
    action: Action
    quote: str
    relative: bool = False
    size: Size | None = None  # "위주", "조금". 바꿀 폭이 함께 있으면 "조금 늘려줘"다


@dataclass(frozen=True)
class SaidGroup:
    group: Group
    action: Action
    quote: str
    size: Size | None = None


@dataclass(frozen=True)
class SaidEtf:
    name: str
    percent: int | None
    action: Action
    quote: str
    relative: bool = False
    replaces: str | None = None  # "금 대신 은"의 금. 금의 비중을 이어받는다
    size: Size | None = None


@dataclass
class ParsedSlots:
    goal: Said[Goal] | None = None
    horizon_months: Said[int] | None = None
    capital_krw: Said[int] | None = None
    monthly_contribution_krw: Said[int] | None = None
    monthly_contribution_day: Said[int] | None = None
    cash_percent: Said[int] | None = None
    rebalance: Said[RebalanceRule] | None = None
    asset_classes: list[SaidAssetClass] = field(default_factory=list)
    groups: list[SaidGroup] = field(default_factory=list)
    etfs: list[SaidEtf] = field(default_factory=list)
    only: bool = False  # 말한 것만 담는다. 기본 묶음과 앞에서 담은 것을 뺀다
    # 아래는 LLM이 아니라 서버가 원문에서 읽는다(wishes.py)
    ranking: Said[Ranking] | None = None
    drop_ranking: bool = False
    risk: str | None = None  # 성향을 말한 원문
    drop_areas: list[Said[Area]] = field(default_factory=list)  # "미국 주식 빼줘"
    only_area: Said[Area] | None = None  # "국내 주식만 담아줘"
    main_areas: list[Said[Area]] = field(default_factory=list)  # "해외 주식 위주로"
    ranking_main: bool = False  # "거래대금 높은 섹터 위주로"

    @property
    def sizes(self) -> set[Size]:
        """읽은 "위주"와 "조금"."""
        found = {x.size for x in [*self.etfs, *self.groups, *self.asset_classes]}
        if self.main_areas or self.ranking_main:
            found.add(Size.MAIN)
        return {s for s in found if s}


@dataclass(frozen=True)
class LlmCall:
    """LLM 호출 기록(_record.json)의 재료."""

    task: str
    model: str
    prompt_version: str
    attempts: int
    errors: list[str]
    output: dict[str, Any]


@dataclass
class ParseResult:
    intents: list[Intent]
    out_of_scope: list[OutOfScopeItem]
    slots: ParsedSlots
    rejected: list[str]  # 근거를 확인하지 못해 버린 값
    calls: list[LlmCall]
    notices: list[str] = field(default_factory=list)  # 반영하지 못해 사용자에게 알릴 말


class ParseFailedError(LlmError):
    """다시 요청해도 형식이 맞지 않는다."""
