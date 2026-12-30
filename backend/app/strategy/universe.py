"""투자 대상 선정과 슬롯 분류. 설계는 docs/universe.md.

조건과 규칙은 backend/config/의 universe_criteria.yaml, etf_classification.yaml에서만 고친다.
"""

import re
from dataclasses import dataclass, field
from functools import cache, cached_property, lru_cache
from pathlib import Path
from typing import Any, Self

import numpy as np
from pydantic import Field, field_validator, model_validator

from app.core.codes import check_code
from app.market_data.panel import PricePanel
from app.strategy.config import CONFIG_DIR, normalize, read_yaml
from app.strategy.schema import (
    AssetClass,
    Group,
    Model,
    Region,
    Sector,
    TaxType,
)


class KeywordMatcher:
    """종목명·기초지수명에서 키워드를 찾는다. 공백과 대소문자를 무시한다.

    네 글자 이하 영문이나 숫자 키워드는 앞뒤에 같은 종류의 글자가 붙으면 맞지 않는 것으로 본다.
    그러지 않으면 DAISHIN에서 AI가, REIT에서 IT가, 러셀2000에서 200이 걸린다.
    """

    def __init__(self, name: str, index_name: str | None) -> None:
        self._spaced = f"{name} | {index_name or ''}".upper()
        self._joined = normalize(name) + "|" + normalize(index_name or "")

    def __contains__(self, keyword: str) -> bool:
        pattern = _short_pattern(keyword)
        if pattern:
            return pattern.search(self._spaced) is not None
        return normalize(keyword) in self._joined


@cache
def _short_pattern(keyword: str) -> re.Pattern[str] | None:
    word = keyword.upper()
    if word.isdigit():
        return re.compile(rf"(?<![0-9]){word}(?![0-9])")
    if len(word) <= 4 and word.isascii() and word.isalpha():
        return re.compile(rf"(?<![A-Z]){word}(?![A-Z])")
    return None


class UniverseCriteria(Model):
    """선정 조건. 상장 후 경과 기간은 선정 기간을 따르므로 여기 두지 않는다."""

    min_net_assets: int = Field(ge=0)
    min_avg_trade_value: int = Field(ge=0)
    avg_trade_value_days: int = Field(gt=0)
    exclude_keywords: dict[str, list[str]]  # 제외 유형 → 키워드


class _Slot(Model):
    asset_class: AssetClass
    region: Region | None = None
    sector: Sector | None = None
    tax_type: TaxType

    @cached_property
    def group(self) -> Group:
        return Group(
            asset_class=self.asset_class, region=self.region, sector=self.sector
        )

    @model_validator(mode="after")
    def _check_group(self) -> Self:
        _ = self.group  # 자산군에 없는 지역·섹터면 여기서 걸린다
        return self


class ClassificationRule(_Slot):
    """match의 줄마다 키워드가 하나 이상 있고, exclude 키워드는 하나도 없어야 맞는다."""

    match: list[list[str]] = Field(min_length=1)
    exclude: list[str] = Field(default_factory=list)

    def matches(self, text: KeywordMatcher) -> bool:
        return all(any(k in text for k in line) for line in self.match) and not any(
            k in text for k in self.exclude
        )


class ClassificationOverride(Model):
    """규칙보다 우선하는 종목별 값. excluded: true면 투자 대상에서 뺀다."""

    code: str
    slot: _Slot | None = None
    excluded: bool = False
    source: str = Field(min_length=1)

    @field_validator("code", mode="before")
    @classmethod
    def _check_code(cls, value: Any) -> str:
        return check_code(value)

    @model_validator(mode="after")
    def _slot_xor_excluded(self) -> Self:
        if self.excluded == (self.slot is not None):
            raise ValueError(f"{self.code}: slot과 excluded: true 중 하나만 적는다")
        return self


class Classification(Model):
    # 규칙에서 함께 쓰는 키워드 목록. YAML 앵커를 두는 자리이고 코드에서는 쓰지 않는다.
    keywords: dict[str, list[str]] = Field(default_factory=dict)
    rules: list[ClassificationRule]
    overrides: list[ClassificationOverride] = Field(default_factory=list)

    @model_validator(mode="after")
    def _no_duplicates(self) -> Self:
        codes = [o.code for o in self.overrides]
        if len(set(codes)) != len(codes):
            raise ValueError("보정표에 같은 종목코드가 두 번 있다")
        return self

    @cached_property
    def by_code(self) -> dict[str, ClassificationOverride]:
        return {o.code: o for o in self.overrides}


@dataclass(frozen=True)
class EtfClass:
    """ETF 하나의 분류 결과."""

    group: Group | None = None
    tax_type: TaxType | None = None
    excluded_as: str | None = None  # 제외 유형

    @property
    def unclassified(self) -> bool:
        return self.group is None and self.excluded_as is None


@dataclass
class UniverseRules:
    """설정 파일 두 개를 합친 것."""

    criteria: UniverseCriteria
    classification: Classification
    _cache: dict[tuple[str, str, str | None], EtfClass] = field(
        default_factory=dict, repr=False
    )

    def classify(self, code: str, name: str, index_name: str | None) -> EtfClass:
        key = (code, name, index_name)
        if key not in self._cache:
            self._cache[key] = self._classify(code, name, index_name)
        return self._cache[key]

    def _classify(self, code: str, name: str, index_name: str | None) -> EtfClass:
        override = self.classification.by_code.get(code)
        if override:
            if override.slot is None:
                return EtfClass(excluded_as="보정표")
            return EtfClass(override.slot.group, override.slot.tax_type)
        text = KeywordMatcher(name, index_name)
        for kind, words in self.criteria.exclude_keywords.items():
            if any(w in text for w in words):
                return EtfClass(excluded_as=kind)
        for rule in self.classification.rules:
            if rule.matches(text):
                return EtfClass(rule.group, rule.tax_type)
        return EtfClass()


@lru_cache
def load_universe_rules(config_dir: Path = CONFIG_DIR) -> UniverseRules:
    return UniverseRules(
        UniverseCriteria.model_validate(
            read_yaml(config_dir / "universe_criteria.yaml")
        ),
        Classification.model_validate(
            read_yaml(config_dir / "etf_classification.yaml")
        ),
    )


@dataclass(frozen=True)
class Universe:
    """기준일(t)에 고를 수 있는 ETF."""

    t: int
    candidates: dict[Group, list[str]]
    group_of: dict[str, Group]
    unclassified: list[str]  # 조건은 통과했지만 슬롯을 정하지 못한 ETF

    def __contains__(self, code: str) -> bool:
        return code in self.group_of


def select_universe(
    panel: PricePanel, t: int, rules: UniverseRules, selection_weeks: int
) -> Universe:
    """t일까지의 데이터로 선정 조건을 적용하고 슬롯에 나눈다."""
    criteria = rules.criteria
    points = panel.week_points(t, selection_weeks)
    if points is None:
        return Universe(t, {}, {}, [])

    with np.errstate(invalid="ignore"):
        big_enough = panel.net_assets_on(t) >= criteria.min_net_assets
    window = panel.trade_value[max(0, t - criteria.avg_trade_value_days + 1) : t + 1]
    # 거래가 없던 날도 하루로 세어 평균을 낸다
    average = np.nan_to_num(window).sum(axis=0) / criteria.avg_trade_value_days
    traded = ~np.isnan(panel.close[t])

    candidates: dict[Group, list[str]] = {}
    group_of: dict[str, Group] = {}
    unclassified: list[str] = []
    for j in np.flatnonzero(
        big_enough & traded & (average >= criteria.min_avg_trade_value)
    ):
        code = panel.codes[j]
        if panel.first_index(code) > points[0]:
            continue
        found = rules.classify(code, *panel.label(code, t))
        if found.group is not None:
            candidates.setdefault(found.group, []).append(code)
            group_of[code] = found.group
        elif found.unclassified:
            unclassified.append(code)
    return Universe(t, candidates, group_of, unclassified)


def tax_free_codes(panel: PricePanel, t: int, rules: UniverseRules) -> frozenset[str]:
    """매매차익이 비과세인 국내주식형 ETF."""
    return frozenset(
        code
        for code in panel.codes
        if rules.classify(code, *panel.label(code, t)).tax_type
        is TaxType.DOMESTIC_STOCK
    )
