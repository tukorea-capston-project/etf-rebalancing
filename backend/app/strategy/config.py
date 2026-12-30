"""전략 설정 YAML(catalog.yaml, policy.yaml)을 읽는다."""

from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import Field, field_validator, model_validator

from app.core.codes import check_code
from app.macro.regimes import MacroPolicy
from app.strategy.schema import (
    SLOT_AXES,
    AssetClass,
    Band,
    Goal,
    Group,
    Model,
    Region,
    Sector,
    Weight,
)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


class Expression(Model):
    words: list[str]
    goal: Goal


class SlotAxis(Model):
    asset_class: AssetClass
    regions: list[Region] | None
    sectors: list[Sector] | None


class Choice(Model):
    label: str
    value: str


class Question(Model):
    text: str
    choices: list[Choice]


class Catalog(Model):
    version: int
    expressions: list[Expression]
    slot_axes: list[SlotAxis]
    aliases: dict[str, list[str]]
    questions: dict[str, Question]

    @field_validator("aliases", mode="before")
    @classmethod
    def _check_codes(cls, value: Any) -> Any:
        for code in value:
            check_code(code)
        return value

    @model_validator(mode="after")
    def _check(self) -> Self:
        seen: dict[str, str] = {}
        for code, words in self.aliases.items():
            for word in words:
                key = normalize(word)
                if key in seen and seen[key] != code:
                    raise ValueError(f"별칭이 두 ETF로 이어진다: {word}")
                seen[key] = code
        axes = {
            a.asset_class: (
                None if a.regions is None else frozenset(a.regions),
                None if a.sectors is None else frozenset(a.sectors),
            )
            for a in self.slot_axes
        }
        if axes != SLOT_AXES:
            raise ValueError("slot_axes가 app/strategy/schema.py의 SLOT_AXES와 다르다")
        return self


class DialogPolicy(Model):
    max_question_rounds: int
    max_llm_retries: int


class DefaultsPolicy(Model):
    cash: Weight
    band: Band


class LimitsPolicy(Model):
    max_weight_per_etf: Weight
    min_weight_per_etf: Weight
    max_etfs: int
    max_groups: int


class ConstructionPolicy(Model):
    selection_weeks: int = Field(gt=0)
    default_groups: list[Group]
    cash_like_group: Group
    limits: LimitsPolicy


class HorizonRisk(Model):
    horizon_months_under: int
    risk_asset_over: float


class ChecksPolicy(Model):
    horizon_risk: HorizonRisk


class RankingPolicy(Model):
    default_count: int = Field(gt=0)
    trade_value_days: int = Field(gt=0)
    return_months: int = Field(gt=0)
    volatility_months: int = Field(gt=0)


class SizePolicy(Model):
    """숫자 없이 말한 비중(%)."""

    main: int = Field(gt=0, le=100)
    small: int = Field(gt=0, le=100)
    step: int = Field(gt=0, le=100)


class TradingPolicy(Model):
    """주문 시각(KST)과 주문 전 점검."""

    sell_from: time
    sell_cancel: time
    buy_cancel: time
    max_premium: float = Field(gt=0)


class Policy(Model):
    version: int
    dialog: DialogPolicy
    defaults: DefaultsPolicy
    construction: ConstructionPolicy
    ranking: RankingPolicy
    sizes: SizePolicy
    risk_levels: dict[str, dict[AssetClass, int]]
    checks: ChecksPolicy
    macro: MacroPolicy
    trading: TradingPolicy


def normalize(text: str) -> str:
    """이름·별칭 비교용. 공백과 대소문자 차이를 없앤다."""
    return "".join(text.split()).upper()


def read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache
def load_catalog(path: Path = CONFIG_DIR / "catalog.yaml") -> Catalog:
    return Catalog.model_validate(read_yaml(path))


@lru_cache
def load_policy(path: Path = CONFIG_DIR / "policy.yaml") -> Policy:
    return Policy.model_validate(read_yaml(path))
