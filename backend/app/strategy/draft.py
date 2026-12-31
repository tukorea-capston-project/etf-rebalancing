"""초안(draft)의 저장 형식. 칸은 edit.py가 채우고, build.py가 규칙을 확인해 포트폴리오를 만들고,
confirm.py가 확인 문장과 확정본을 만든다.

설계는 docs/strategy-schema.md 자연어 → 전략 변환, 필드의 뜻은 docs/json-files.md draft.json.
`slots`에는 사용자가 말한 값만 그대로 둔다. 서버의 조정은 `DraftBuilder.advance`가 매번 다시 계산하므로,
사용자가 값을 바꾸면 예전 조정이 남지 않는다.
"""

from datetime import date
from enum import StrEnum

from pydantic import Field

from app.strategy.config import Choice
from app.strategy.reader import Action
from app.strategy.schema import (
    Area,
    AssetClass,
    Goal,
    Group,
    HoldingSource,
    Model,
    Ranking,
    RebalanceRule,
    Size,
    SlotSource,
)

# --- 저장 형식 ----------------------------------------------------------------


class Slot[T](Model):
    value: T
    source: SlotSource
    quote: str | None = None
    ref: str | None = None  # 메시지 ID(t1), 질문 ID(q1)


class AssetClassSlot(Model):
    asset_class: AssetClass
    percent: int | None  # size가 있으면 None
    size: Size | None = None  # "채권 위주로"
    source: SlotSource
    quote: str | None = None
    ref: str | None = None


class GroupSlot(Model):
    group: Group
    action: Action = Action.INCLUDE
    size: Size | None = None
    source: SlotSource = SlotSource.DEFAULT
    quote: str | None = None
    ref: str | None = None


class EtfSlot(Model):
    etf_code: str
    name: str
    percent: int | None = None  # 사용자가 직접 말한 비중
    size: Size | None = None  # 숫자 없이 말한 비중("조금"). percent가 있으면 None
    action: Action = Action.INCLUDE
    source: SlotSource = SlotSource.USER
    quote: str | None = None
    ref: str | None = None


class Slots(Model):
    goal: Slot[Goal] | None = None
    horizon_months: Slot[int] | None = None
    capital_krw: Slot[int] | None = None
    monthly_contribution_krw: Slot[int] | None = None
    monthly_contribution_day: Slot[int] | None = None
    cash_percent: Slot[int]
    rebalance: Slot[RebalanceRule] | None = None
    asset_classes: list[AssetClassSlot] = Field(default_factory=list)
    groups: list[GroupSlot] = Field(default_factory=list)
    etfs: list[EtfSlot] = Field(default_factory=list)
    ranking: Slot[Ranking] | None = None
    risk: Slot[str] | None = None  # 성향을 말한 원문. 비중은 질문의 답으로 정한다
    excluded_areas: list[Area] = Field(default_factory=list)  # 빼 달라고 한 범위
    main_areas: list[Area] = Field(default_factory=list)  # "미국 주식 위주로"


class IssueLevel(StrEnum):
    BLOCK = "차단"
    ADJUST = "조정"
    ASK = "확인"
    WARN = "경고"


class Issue(Model):
    check_id: str
    level: IssueLevel
    message: str
    quote: str | None = None
    ref: str | None = None


class AskedQuestion(Model):
    question_id: str
    question_key: str
    scope: str = ""  # 같은 질문을 구분한다. 예: weight_infeasible의 자산군
    text: str
    choices: list[Choice]
    answer: str | None = None


class DraftStatus(StrEnum):
    ASKING = "질문중"
    READY = "확인대기"
    CONFIRMED = "확정"


class Turn(Model):
    turn_id: str
    text: str


class RankedView(Model):
    etf_code: str
    value: str  # 순위를 매긴 값. 예: "812억 원"


class ConstructionView(Model):
    """화면에 보여 줄 생성 과정."""

    as_of: date
    candidates: dict[str, list[str]]  # 묶음 이름 → 후보
    max_correlation: float | None
    max_pair: tuple[str, str] | None
    hrp: dict[str, float]
    volatility: dict[str, float]
    correlations: list[tuple[str, str, float]]
    ranking_text: str | None = None
    ranked: list[RankedView] = Field(default_factory=list)  # 앞선 순서


class SizedView(Model):
    """숫자 없이 말한 비중을 몇 %로 정했는지."""

    size: Size
    name: str
    percent: int


class DraftHolding(Model):
    etf_code: str
    name: str
    group: Group
    percent: int
    source: HoldingSource


class Draft(Model):
    draft_id: str
    catalog_version: int
    policy_version: int
    status: DraftStatus = DraftStatus.ASKING
    turns: list[Turn] = Field(default_factory=list)
    slots: Slots
    questions: list[AskedQuestion] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)  # 마지막 문장에서 반영하지 못한 말
    asked: str | None = (
        None  # 마지막 문장에 질문이 있었으면 그 문장. 답은 저장하지 않는다
    )
    holdings: list[DraftHolding] = Field(default_factory=list)
    cash_percent: int = 0
    asset_classes: dict[AssetClass, int] = Field(default_factory=dict)  # 조정한 뒤의 값
    sized: list[SizedView] = Field(default_factory=list)
    construction: ConstructionView | None = None
    confirm_text: str | None = None

    @property
    def open_question(self) -> AskedQuestion | None:
        if self.questions and self.questions[-1].answer is None:
            return self.questions[-1]
        return None


class DraftError(Exception):
    """사용자에게 보여 줄 수 있는 오류."""
