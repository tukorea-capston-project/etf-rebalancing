"""투자 대상 선정과 슬롯 분류 테스트. 규칙은 docs/universe.md."""

from datetime import date

import numpy as np
import pytest
from pydantic import ValidationError

from app.strategy.schema import TaxType
from app.strategy.universe import Classification, load_universe_rules, select_universe
from tests.synthetic import FakeEtf, make_panel

RULES = load_universe_rules()


def slot(name: str, index_name: str | None = None) -> str | None:
    found = RULES.classify("999999", name, index_name)
    return found.group.label if found.group else None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("KODEX 200", "국내 주식 시장대표"),
        ("KODEX 200TR", "국내 주식 시장대표"),
        ("TIGER 코리아배당다우존스", "국내 주식 시장대표"),
        ("TIGER 은행고배당플러스TOP10", "국내 주식 금융"),
        ("KODEX 2차전지산업", "국내 주식 소재"),
        ("PLUS K방산", "국내 주식 산업재"),
        ("KODEX 삼성그룹", "국내 주식 정보기술"),
        ("TIGER 200커뮤니케이션서비스", "국내 주식 커뮤니케이션서비스"),
        ("KODEX 필수소비재", "국내 주식 필수소비재"),
        ("DAISHIN 금융&지주고배당", "국내 주식 금융"),
        ("TIGER 미국S&P500", "미국 주식 시장대표"),
        ("KODEX 미국나스닥100(H)", "미국 주식 시장대표"),
        ("KIWOOM 미국러셀2000(H)", "미국 주식 시장대표"),
        ("TIGER 미국필라델피아반도체나스닥", "미국 주식 정보기술"),
        ("ACE 일본Nikkei225(H)", "선진국 주식 시장대표"),
        ("TIGER 차이나항셍테크", "신흥국 주식 정보기술"),
        ("KODEX 대만테크고배당다우존스", "신흥국 주식 정보기술"),
        ("KODEX 국고채3년", "국내 채권 국채"),
        ("ACE 미국30년국채액티브(H)", "미국 채권 국채"),
        ("KODEX 종합채권(AA-이상)액티브", "국내 채권 종합채권"),
        ("TIGER 우량회사채액티브", "국내 채권 우량 회사채"),
        ("ACE 미국하이일드액티브(H)", "미국 채권 하이일드"),
        ("TIGER CD금리투자KIS(합성)", "국내 현금성 CD·KOFR·머니마켓"),
        ("TIGER 단기통안채", "국내 현금성 단기채"),
        ("KODEX 미국달러선물", "통화"),
        ("ACE KRX금현물", "원자재 금"),
        ("KODEX 은선물(H)", "원자재 은"),
        ("KODEX WTI원유선물(H)", "원자재 원유"),
        ("TIGER 리츠부동산인프라", "국내 리츠"),
        ("KODEX 미국부동산리츠(H)", "해외 리츠"),
        # 맞는 슬롯이 없으면 분류하지 않는다
        ("KODEX 3대농산물선물(H)", None),
        ("KODEX 아시아달러채권ESG플러스액티브", None),
        ("TIGER 한중반도체(합성)", None),
    ],
)
def test_실제_종목명을_슬롯에_나눈다(name: str, expected: str | None) -> None:
    assert slot(name) == expected


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("KODEX 레버리지", "레버리지·인버스"),
        ("KODEX 200선물인버스2X", "레버리지·인버스"),
        ("KODEX 200타겟위클리커버드콜", "옵션전략형"),
        ("TIGER TDF2045", "혼합형"),
        ("KODEX 200미국채혼합50", "혼합형"),
    ],
)
def test_제외_유형을_가려낸다(name: str, kind: str) -> None:
    assert RULES.classify("999999", name, None).excluded_as == kind


def test_종목명에_없어도_기초지수명으로_분류한다() -> None:
    assert slot("가상 액티브", "코스피 200") == "국내 주식 시장대표"
    assert RULES.classify("999999", "가상 액티브", "코스피 200 레버리지").excluded_as


@pytest.mark.parametrize(
    ("name", "index_name", "expected"),
    [
        ("TIGER합성-MSCI US리츠(H)", "MSCI US REIT Index", "해외 리츠"),
        ("TIGER 정보통신", "코스피 200 정보기술", "국내 주식 정보기술"),
        ("TIGER 유동자금", "KIS MSB 6M(총수익)", "국내 현금성 단기채"),
        ("TIGER TOP10", "FnGuide TOP10 지수", "국내 주식 시장대표"),
        (
            "TIGER 1년은행양도성예금증서액티브(합성)",
            "KIS CD 1Y 총수익지수",
            "국내 현금성 CD·KOFR·머니마켓",
        ),
        ("KODEX 코스닥글로벌", "코스닥 글로벌 지수", "국내 주식 시장대표"),
        ("KODEX Brazil", "DJ Brazil 20", "신흥국 주식 시장대표"),
        ("KStar 5대그룹주", "MKF 5대그룹주", "국내 주식 시장대표"),
        ("KBSTAR 유로존국채25년플러스(합성 H)", None, None),
        # 주식과 채권을 함께 담아 슬롯 하나에 넣을 수 없다
        ("KStar 5대그룹주장기채+", "FnGuide-KIS 5대 그룹주장기채플러스지수", None),
    ],
)
def test_과거에_쓰던_이름도_분류한다(
    name: str, index_name: str, expected: str | None
) -> None:
    """백테스트는 선정 시점의 이름으로 분류한다. KRX에서 받은 실제 이름이다."""
    assert slot(name, index_name) == expected


def test_과세_유형은_국내_주식만_국내주식형이다() -> None:
    assert RULES.classify("1", "KODEX 200", None).tax_type is TaxType.DOMESTIC_STOCK
    for name in ("TIGER 미국S&P500", "KODEX 국고채3년", "ACE KRX금현물"):
        assert RULES.classify("1", name, None).tax_type is TaxType.OTHER


def test_선정_조건을_하나라도_어기면_뺀다() -> None:
    etfs = [
        FakeEtf("000001", "가상 200", "코스피 200"),
        FakeEtf("000002", "가상 코스피", "코스피", net_assets=9.9e9),
        FakeEtf("000003", "가상 코스닥", "코스닥", trade_value=9e7),
        FakeEtf("000004", "가상 KRX300", "KRX 300", listed=date(2023, 6, 1)),
        FakeEtf("000005", "가상 레버리지", "코스피 200"),
        FakeEtf("000006", "가상 콩선물", "S&P GSCI Soybeans"),
        FakeEtf("000007", "가상 코스피100", "코스피 100", delisted=date(2024, 6, 3)),
    ]
    panel = make_panel(etfs, date(2022, 1, 3), date(2024, 12, 31))

    universe = select_universe(panel, len(panel.days) - 1, RULES, 104)

    assert list(universe.group_of) == ["000001"]
    assert universe.unclassified == ["000006"]  # 조건은 통과했지만 슬롯이 없다
    # 상장폐지 전 시점으로 보면 그 ETF도 후보다(생존 편향 방지)
    past = select_universe(panel, panel.day_index(date(2024, 3, 4)), RULES, 104)
    assert "000007" in past


def test_순자산총액이_아직_없는_날은_직전에_공개된_값으로_고른다() -> None:
    etfs = [
        FakeEtf("000001", "가상 200", "코스피 200"),
        FakeEtf("000002", "가상 코스피", "코스피", net_assets=9.9e9),
    ]
    panel = make_panel(etfs, date(2022, 1, 3), date(2024, 12, 31))
    t = len(panel.days) - 1
    panel.net_assets[t] = np.nan

    assert list(select_universe(panel, t, RULES, 104).group_of) == ["000001"]


def test_선정_기간만큼_시세가_쌓이기_전에는_후보가_없다() -> None:
    panel = make_panel(
        [FakeEtf("000001", "가상 200")], date(2022, 1, 3), date(2023, 6, 30)
    )
    assert not select_universe(panel, len(panel.days) - 1, RULES, 104).group_of


SLOT = {
    "asset_class": "주식",
    "region": "국내",
    "sector": "시장대표",
    "tax_type": "국내주식형",
}


@pytest.mark.parametrize(
    "override",
    [
        {"code": "069500", "slot": SLOT},  # 근거 없음
        {"code": 69500, "slot": SLOT, "source": "x"},  # 따옴표 없는 종목코드
        {"code": "069500", "slot": SLOT, "excluded": True, "source": "x"},
        {"code": "069500", "source": "x"},
        {"code": "069500", "slot": SLOT | {"region": "해외"}, "source": "x"},
    ],
)
def test_잘못_적은_보정표는_거부한다(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Classification.model_validate({"rules": [], "overrides": [override]})
