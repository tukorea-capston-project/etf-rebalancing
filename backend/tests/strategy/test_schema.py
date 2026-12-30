"""전략 스키마 검증 규칙 테스트. 규칙은 docs/strategy-schema.md 비중 제약·리밸런싱 조건."""

import json
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from app.core.config import ROOT_DIR
from app.strategy.config import load_catalog, load_policy
from app.strategy.schema import Amounts, Band, Group, RebalanceRule, Strategy

STOCK_KR = {"asset_class": "주식", "region": "국내", "sector": "시장대표"}
STOCK_US = {"asset_class": "주식", "region": "미국", "sector": "시장대표"}
BOND_KR = {"asset_class": "채권", "region": "국내", "sector": "국채"}


def without_notes(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: without_notes(v) for k, v in data.items() if not k.endswith("_note")}
    if isinstance(data, list):
        return [without_notes(v) for v in data]
    return data


def holding(code: str, base: float, group: dict[str, str] = STOCK_KR) -> dict[str, Any]:
    return {"etf_code": code, "group": group, "source": "생성", "base": base}


def strategy(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "portfolio_id": "pf_1",
        "name": "테스트",
        "revision": 1,
        "origin": {"type": "생성", "draft_id": "dr_1"},
        "catalog_version": 1,
        "policy_version": 1,
        "created_at": "2026-12-25T10:00:00+09:00",
        "amounts": {"capital_krw": 1_000_000},
        "holdings": [
            holding("069500", 0.3),
            holding("360750", 0.2, STOCK_US),
            holding("114260", 0.5, BOND_KR),
        ],
        "rules": {
            "rebalance": {"condition": "밴드", "band": {"abs": 0.05, "rel": 0.25}}
        },
    }
    return data | changes


def test_설계_예시_portfolio_json이_스키마에_맞는다() -> None:
    path = ROOT_DIR / "llm_json" / "state" / "portfolio.json"
    data = without_notes(json.loads(path.read_text(encoding="utf-8")))
    data["rules"]["limits"].pop("max_groups", None)

    parsed = Strategy.model_validate(data)

    assert parsed.target_weights()["360750"] == 0.22
    assert Strategy.model_validate_json(parsed.model_dump_json()) == parsed


def test_정책과_카탈로그의_값이_설계_예시와_같다() -> None:
    state = ROOT_DIR / "llm_json" / "state"
    catalog = json.loads((state / "catalog.json").read_text(encoding="utf-8"))
    policy = json.loads((state / "policy.json").read_text(encoding="utf-8"))

    assert load_catalog().aliases == catalog["aliases"]
    ours = load_policy().construction
    assert ours.selection_weeks == policy["construction"]["selection_weeks"]
    assert ours.limits.model_dump() == {
        k: v for k, v in policy["construction"]["limits"].items() if k != "weight_step"
    }
    assert load_policy().ranking.model_dump() == policy["ranking"]
    sizes = load_policy().sizes.model_dump()
    assert {k: v / 100 for k, v in sizes.items()} == policy["sizes"]
    assert {
        level: {ac: percent / 100 for ac, percent in weights.items()}
        for level, weights in load_policy().risk_levels.items()
    } == policy["risk_levels"]


def test_확정한_전략은_고칠_수_없다() -> None:
    parsed = Strategy.model_validate(strategy())
    with pytest.raises(ValidationError):
        parsed.name = "바꿈"  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"holdings": [holding("069500", 0.5), holding("360750", 0.4)]}, "100%"),
        ({"holdings": [holding("069500", 0.6), holding("360750", 0.4)]}, "밖이다"),
        (
            {
                "holdings": [
                    holding("069500", 0.04),
                    holding("360750", 0.46),
                    holding("114260", 0.5),
                ]
            },
            "밖이다",
        ),
        ({"holdings": [holding("069500", 0.5), holding("069500", 0.5)]}, "두 번"),
        ({"holdings": [holding("069500", 0.255), holding("360750", 0.5)]}, "1%p"),
        ({"holdings": [holding("69500", 0.5), holding("360750", 0.5)]}, "종목코드"),
        ({"asset_classes": [{"asset_class": "주식", "weight": 0.6}]}, "사용자가 정한"),
        ({"unknown": 1}, "unknown"),
    ],
)
def test_제약을_어기면_거부한다(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Strategy.model_validate(strategy(**changes))


def test_최대_종목_수를_넘으면_거부한다() -> None:
    holdings = [holding(f"{i:06d}", 0.09) for i in range(11)]
    with pytest.raises(ValidationError, match="최대 10개"):
        Strategy.model_validate(strategy(holdings=holdings, cash={"base": 0.01}))


def test_현금은_최소_최대_비중의_예외다() -> None:
    parsed = Strategy.model_validate(
        strategy(
            cash={"base": 0.7, "source": "사용자발화"},
            holdings=[holding("069500", 0.3)],
        )
    )
    assert parsed.cash.base == 0.7


@pytest.mark.parametrize(
    "rule",
    [
        {"condition": "주기", "cycle": "월", "day": 31},
        {"condition": "주기", "cycle": "분기", "day": 1, "start_month": 1},
        {"condition": "밴드", "band": {"abs": 0.05, "rel": 0.25}},
        {
            "condition": "혼합",
            "cycle": "연",
            "day": 1,
            "start_month": 3,
            "band": {"abs": 0.05, "rel": 0.25},
        },
    ],
)
def test_리밸런싱_조건_세_종류를_받는다(rule: dict[str, Any]) -> None:
    parsed = TypeAdapter[Any](RebalanceRule).validate_python(rule)
    assert parsed.condition == rule["condition"]


@pytest.mark.parametrize(
    "rule",
    [
        {"condition": "주기", "cycle": "분기", "day": 1},  # 시작 월 없음
        {"condition": "주기", "cycle": "월", "day": 1, "start_month": 1},
        {"condition": "주기", "cycle": "월", "day": 32},
        {"condition": "밴드"},  # 폭 없음
        {"condition": "혼합", "cycle": "월", "day": 1},
        {"condition": "이평선"},
    ],
)
def test_필요한_값이_빠진_조건은_거부한다(rule: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter[Any](RebalanceRule).validate_python(rule)


@pytest.mark.parametrize(
    ("target", "low", "high"),
    [(0.6, 0.55, 0.65), (0.15, 0.1125, 0.1875), (0.1, 0.075, 0.125)],
)
def test_밴드는_문서의_표와_같다(target: float, low: float, high: float) -> None:
    half = Band(abs=0.05, rel=0.25).half_width(target)
    assert (target - half, target + half) == pytest.approx((low, high))


@pytest.mark.parametrize(
    "group",
    [
        {"asset_class": "채권", "region": "신흥국", "sector": "국채"},
        {"asset_class": "통화", "region": "국내"},
        {"asset_class": "원자재"},
        {"asset_class": "리츠", "region": "미국"},
    ],
)
def test_자산군에_없는_지역이나_섹터는_거부한다(group: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Group.model_validate(group)


def test_정기_적립은_금액과_일자가_함께_있어야_한다() -> None:
    with pytest.raises(ValidationError, match="함께"):
        Amounts(capital_krw=1, monthly_contribution_krw=100_000)
