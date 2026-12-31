"""화면 개발용 예시 데이터를 만든다. 가상 시세에 실제 백엔드 로직을 돌린 API 응답이다.

`backend/`에서: uv run python -m tests.demo_data
결과는 frontend/src/mocks/demo.json에 쓰고 프론트엔드 테스트가 읽는다. LLM은 부르지 않고
정해 둔 해석 결과를 쓴다. 화면을 직접 써 보려면 tests/demo.py를 실행한다.
"""

import json
from datetime import date, datetime
from typing import Any

from app.backtest.models import JobStatus
from app.backtest.report import make_report
from app.backtest.robustness import VariantScores, check_robustness
from app.backtest.router import JobSummary, JobView, RunSummary, StrategySummary
from app.backtest.service import MacroInputs, load_backtest_config, run_backtest
from app.core.config import ROOT_DIR
from app.core.llm import LlmUnavailableError, Message
from app.strategy.build import DraftBuilder
from app.strategy.config import load_catalog, load_policy
from app.strategy.confirm import confirm, rebalance_text
from app.strategy.draft import Draft
from app.strategy.edit import EtfDirectory, answer_question, apply_message, new_draft
from app.strategy.interpret import interpret
from app.strategy.parsed import (
    Intent,
    OutOfScopeItem,
    OutOfScopeReason,
    ParsedSlots,
    ParseResult,
    Said,
    SaidEtf,
)
from app.strategy.reader import Action
from app.strategy.router import DraftView
from app.strategy.schema import Goal
from app.strategy.universe import load_universe_rules, select_universe
from tests.macro.fakes import make_data
from tests.synthetic import FakeEtf, make_panel

OUTPUT = ROOT_DIR / "frontend" / "src" / "mocks" / "demo.json"
TEXT = (
    "100만원 있는데 2년 뒤에 전세금 보탤 돈이에요. "
    "S&P 그거 넣어주시고 반도체도 넣어주세요. 삼성전자도요"
)
ETFS = [
    FakeEtf("069500", "예시 코스피200", "코스피 200", 0.004, 1.0, drift=0.0002),
    FakeEtf("229200", "예시 코스닥150", "코스닥 150", 0.012, 0.8, drift=0.0001),
    FakeEtf("360750", "예시 미국S&P500", "S&P 500", 0.007, 0.4, drift=0.0004),
    FakeEtf("133690", "예시 미국나스닥100", "NASDAQ 100", 0.010, 0.5, drift=0.0005),
    FakeEtf("395270", "예시 반도체", "FnGuide K-반도체", 0.012, 1.2, drift=0.0004),
    FakeEtf("114260", "예시 국고채3년", "KTB 3년", 0.0006, 0.0, drift=0.0001),
    FakeEtf("148070", "예시 국고채10년", "KTB 10년", 0.003, -0.05, drift=0.0001),
    FakeEtf("357870", "예시 CD금리투자", "CD금리투자", 0.00001, 0.0, drift=0.0001),
    FakeEtf("411060", "예시 금현물", "KRX 금현물지수", 0.008, 0.0, drift=0.0003),
    FakeEtf("305080", "예시 미국채10년선물", None, 0.004, 0.0, drift=0.0001),
]


# 2025년 가을에 시장이 불안해지는 가상 지표. 위험회피 국면으로 바뀌는 모습을 볼 수 있다
DEMO_SHIFT = {
    "vkospi": (date(2025, 9, 1), 30.0),
    "kospi": (date(2025, 9, 1), -300.0),
}
DEMO_INDICATORS = make_data(date(2008, 1, 1), date(2026, 12, 24), shift=DEMO_SHIFT)


def _more(
    code: str,
    name: str,
    index_name: str | None,
    volatility: float,
    beta: float,
    drift: float,
    trade_value: float,
) -> FakeEtf:
    return FakeEtf(
        code,
        f"예시 {name}",
        index_name,
        volatility,
        beta,
        drift=drift,
        net_assets=max(trade_value * 20, 3e10),
        trade_value=trade_value,
        trade_swing=0.7,
    )


# 화면을 직접 써 볼 때(tests/demo.py)의 시세. 카탈로그의 별칭을 모두 담아, 말한 ETF가 데모에
# 없어서 못 담는 일이 없게 한다. 이름과 코드만 실제 ETF를 따르고 숫자는 모두 지어낸 것이다.
DEMO_ETFS = [
    # 국내 시장대표
    _more("069500", "코스피200", "코스피 200", 0.004, 1.0, 0.0002, 3e11),
    _more("226490", "코스피", "코스피", 0.004, 0.95, 0.0002, 3e10),
    _more("292150", "코리아TOP10", "FnGuide 코리아TOP10", 0.005, 1.0, 0.00025, 2e10),
    _more("229200", "코스닥150", "코스닥 150", 0.012, 0.8, 0.0001, 1.5e11),
    _more("315960", "대형고배당", "FnGuide 대형고배당10TR", 0.004, 0.7, 0.0002, 8e9),
    # 국내 섹터
    _more("395270", "반도체", "FnGuide K-반도체", 0.012, 1.2, 0.0004, 8e10),
    _more("266370", "IT", "코스피 200 정보기술", 0.009, 1.1, 0.0003, 1e10),
    _more("244580", "바이오", "FnGuide 바이오", 0.014, 0.7, 0.0002, 3e10),
    _more("266420", "헬스케어", "KRX 헬스케어", 0.012, 0.7, 0.0002, 1.2e10),
    _more("091170", "은행", "KRX 은행", 0.007, 0.8, 0.0002, 2.5e10),
    _more("102970", "증권", "KRX 증권", 0.011, 1.1, 0.0002, 1.5e10),
    _more("305720", "2차전지산업", "FnGuide 2차전지 산업", 0.016, 1.0, 0.0003, 6e10),
    _more("466930", "자동차TOP3", "FnGuide 자동차TOP3", 0.010, 0.9, 0.0002, 1.2e10),
    _more("466920", "조선TOP3", "FnGuide 조선TOP3", 0.014, 0.8, 0.0003, 4e10),
    _more("449450", "K방산", "FnGuide K-방위산업", 0.013, 0.6, 0.0004, 5e10),
    _more("117700", "건설", "KRX 건설", 0.011, 0.9, 0.0, 8e9),
    _more("228790", "화장품", "WISE 화장품", 0.013, 0.6, 0.0002, 2e10),
    _more("266410", "필수소비재", "코스피 200 필수소비재", 0.007, 0.5, 0.0001, 3e9),
    _more("300950", "게임산업", "FnGuide 게임산업", 0.014, 0.8, 0.0, 9e9),
    _more("266360", "미디어컨텐츠", "KRX 미디어&엔터", 0.012, 0.7, 0.0001, 6e9),
    # 해외 주식
    _more("360750", "미국S&P500", "S&P 500", 0.007, 0.4, 0.0004, 1.2e11),
    _more("133690", "미국나스닥100", "NASDAQ 100", 0.010, 0.5, 0.0005, 1e11),
    _more(
        "381180", "미국필라델피아반도체", "PHLX Semiconductor", 0.015, 0.6, 0.0006, 7e10
    ),
    _more(
        "453640", "미국S&P500헬스케어", "S&P 500 Health Care", 0.008, 0.2, 0.0003, 3e9
    ),
    _more("453650", "미국S&P500금융", "S&P 500 Financials", 0.010, 0.4, 0.0003, 3e9),
    _more("218420", "미국S&P500에너지", "S&P Energy Select", 0.013, 0.3, 0.0002, 4e9),
    _more("241180", "일본니케이225", "Nikkei 225", 0.009, 0.4, 0.0002, 1e10),
    _more("195930", "유로스탁스50", "EURO STOXX 50", 0.009, 0.4, 0.0002, 5e9),
    _more("283580", "차이나CSI300", "CSI 300", 0.012, 0.3, 0.0001, 1.5e10),
    _more("453810", "인도Nifty50", "Nifty 50", 0.009, 0.3, 0.0004, 1.8e10),
    _more("245710", "베트남VN30", "VN30", 0.013, 0.2, 0.0002, 8e9),
    # 채권·현금성
    _more("114260", "국고채3년", "KTB 3년", 0.0006, 0.0, 0.0001, 1e10),
    _more("148070", "국고채10년", "KTB 10년", 0.003, -0.05, 0.0001, 1.5e10),
    _more("439870", "국고채30년", "KTB 30년", 0.007, -0.08, 0.0001, 3e10),
    _more("438330", "투자등급회사채", "KIS 회사채 AA-", 0.0010, 0.0, 0.00012, 8e9),
    _more("305080", "미국채10년선물", None, 0.004, 0.0, 0.0001, 1e10),
    _more("453850", "미국30년국채", "미국 30년 국채", 0.009, -0.05, 0.0001, 4e10),
    _more("468380", "미국하이일드", "미국 하이일드 회사채", 0.004, 0.15, 0.0002, 4e9),
    _more("357870", "CD금리투자", "CD금리투자", 0.00001, 0.0, 0.0001, 2e11),
    _more("214980", "단기채권", "KRW Cash 단기채권", 0.0001, 0.0, 0.0001, 2e10),
    # 통화·원자재·리츠
    _more("261240", "미국달러선물", "미국달러선물", 0.004, -0.15, 0.00005, 1e10),
    _more("411060", "금현물", "KRX 금현물지수", 0.008, 0.0, 0.0003, 5e10),
    _more("144600", "은선물", "S&P GSCI 은선물", 0.014, 0.1, 0.0002, 1e10),
    _more("138910", "구리선물", "S&P GSCI 구리선물", 0.011, 0.3, 0.0001, 3e9),
    _more("261220", "WTI원유선물", "S&P GSCI WTI 원유선물", 0.018, 0.2, 0.0, 1.5e10),
    _more(
        "329200",
        "리츠부동산인프라",
        "FnGuide 리츠부동산인프라",
        0.006,
        0.4,
        0.0001,
        9e9,
    ),
    _more("182480", "미국MSCI리츠", "MSCI US REIT", 0.010, 0.3, 0.0002, 2e9),
]


def parsed_request() -> ParseResult:
    return ParseResult(
        intents=[Intent.CREATE],
        out_of_scope=[
            OutOfScopeItem(quote="삼성전자도요", reason=OutOfScopeReason.STOCK)
        ],
        slots=ParsedSlots(
            goal=Said(Goal.HOUSING, "전세금 보탤 돈"),
            horizon_months=Said(24, "2년 뒤에"),
            capital_krw=Said(1_000_000, "100만원"),
            etfs=[
                SaidEtf("S&P", None, Action.INCLUDE, "S&P 그거 넣어주시고"),
                SaidEtf("반도체", None, Action.INCLUDE, "반도체도 넣어주세요"),
            ],
        ),
        rejected=[],
        calls=[],
    )


RANKED_TEXT = "요즘 거래대금 높은 섹터에 1000만원 투자할게요. 수수료 싼 걸로요"


def ranked_draft() -> DraftView:
    """순위로 고른 전략. LLM 없이 읽는 문장이라 해석도 실제 코드가 한다."""
    catalog, policy = load_catalog(), load_policy()
    weeks = policy.construction.selection_weeks
    panel = make_panel(DEMO_ETFS, date(2024, 9, 2), date(2026, 12, 24), seed=11)
    t = len(panel.days) - 1
    universe = select_universe(panel, t, load_universe_rules(), weeks)
    parsed = interpret(NoLlm(), RANKED_TEXT, catalog=catalog, policy=policy)
    draft = new_draft("dr_ranked", catalog, policy)
    directory = EtfDirectory.from_panel(panel, t, catalog)
    apply_message(draft, RANKED_TEXT, parsed, directory, universe)
    draft.notices = parsed.notices
    builder = DraftBuilder(panel, universe, catalog, policy)
    builder.advance(draft)
    answer_question(draft, "밴드", policy)
    builder.advance(draft)
    return view(draft)


class NoLlm:
    model = "없음"

    def chat(self, messages: list[Message], schema: dict[str, Any]) -> str:
        raise LlmUnavailableError("예시 데이터는 LLM 없이 만듭니다.")


def view(draft: Draft) -> DraftView:
    rule = draft.slots.rebalance
    return DraftView(
        draft=draft.model_copy(deep=True),
        rebalance_text=rebalance_text(rule.value) if rule else None,
        base_revision=None,
        notices=draft.notices,
    )


def main() -> None:
    catalog, policy, rules = load_catalog(), load_policy(), load_universe_rules()
    panel = make_panel(ETFS, date(2019, 1, 2), date(2026, 12, 24), seed=11)
    weeks = policy.construction.selection_weeks
    t = len(panel.days) - 1
    universe = select_universe(panel, t, rules, weeks)
    builder = DraftBuilder(panel, universe, catalog, policy)

    draft = new_draft("dr_demo", catalog, policy)
    directory = EtfDirectory.from_panel(panel, t, catalog)
    apply_message(draft, TEXT, parsed_request(), directory, universe)
    builder.advance(draft)
    asking = view(draft)
    answer_question(draft, "밴드", policy)
    builder.advance(draft)
    ready = view(draft)

    now = datetime(2026, 12, 25)
    strategy = confirm(draft, portfolio_id="pf_demo", name="전세금 2년", now=now)
    result = run_backtest(
        panel,
        strategy,
        rules,
        config=load_backtest_config(),
        selection_weeks=weeks,
        start=date(2021, 1, 4),
    )
    macro = run_backtest(
        panel,
        strategy,
        rules,
        config=load_backtest_config(),
        selection_weeks=weeks,
        start=date(2021, 1, 4),
        macro=MacroInputs.build(DEMO_INDICATORS, panel.days, policy.macro),
    )
    robustness = check_robustness(
        panel,
        strategy,
        rules,
        VariantScores(DEMO_INDICATORS, panel.days),
        policy.macro,
        config=load_backtest_config(),
        selection_weeks=weeks,
        start=date(2021, 1, 4),
        end=None,
        risk_free=lambda *_: 0.025,
    )
    missing = ["news_mood", "bok_statement"]  # 시연 자료에는 뉴스와 결정문이 없다
    summary = JobSummary(id=1, status=JobStatus.DONE, approved_at=None)
    job = JobView(
        **summary.model_dump(),
        portfolio_id=strategy.portfolio_id,
        revision=strategy.revision,
        error=None,
        strategy=strategy,
        rebalance_text=rebalance_text(strategy.rules.rebalance),
        report=make_report(result, panel, rules, strategy, macro, missing, robustness),
        requested_start=date(2021, 1, 4),
        requested_end=None,
        runs=[
            RunSummary(
                **summary.model_dump(),
                start=result.start,
                end=result.end,
                total_return=result.metrics.total_return,
                cagr=result.metrics.cagr,
                mdd=result.metrics.mdd,
            )
        ],
    )
    data = {
        "asking": asking.model_dump(mode="json"),
        "ready": ready.model_dump(mode="json"),
        "ranked": ranked_draft().model_dump(mode="json"),
        "job": job.model_dump(mode="json"),
        "strategies": [
            StrategySummary(strategy=strategy, backtest=summary).model_dump(mode="json")
        ],
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"{OUTPUT} ({OUTPUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
