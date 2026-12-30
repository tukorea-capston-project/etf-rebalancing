"""요청 해석 프롬프트. 고치면 버전을 올리고 새 문장으로 정확도를 다시 잰다."""

import json

from app.strategy.config import Catalog
from app.strategy.parsed import OutOfScopeReason, ProfileOutput
from app.strategy.schema import Goal, Region, Sector

PROMPT_VERSION = "parse_request_v2"


def intent_prompt(catalog: Catalog) -> str:
    return f"""사용자 문장을 보고 요청 종류를 고릅니다. 해당하는 종류를 모두 담습니다.

요청 종류
- 포트폴리오생성: 투자할 돈, 목적, 기간, 담고 싶은 ETF나 자산, 비중, 리밸런싱 방법을 말함
- 포트폴리오수정: 이미 만든 전략의 일부를 바꿔 달라고 함. 비중이나 금액을 바꾸거나 ETF를 빼고 넣음
- 단순질문: 용어나 상품의 뜻을 물음. "담고 싶어요", "넣어줘"는 질문이 아님
- 범위밖: 이 서비스가 할 수 없는 요청
- 부적절: 욕설이나 투자와 관계없는 말

out_of_scope에는 담을 수 없는 부분만 원문 그대로 옮기고 이유를 고릅니다. 없으면 빈 목록입니다.
이유: {", ".join(OutOfScopeReason)}
- 개별종목은 삼성전자, 애플 같은 회사 주식입니다.
- 금액, 기간, "알아서 해줘", 채권·주식 같은 자산군은 담을 수 없는 것이 아니므로 적지 않습니다.
- 업종과 다음 말은 모두 담을 수 있으므로 out_of_scope에 적지 않습니다: {_alias_words(catalog)}
- 담을 수 있는 부분과 없는 부분이 섞여 있으면 요청 종류는 담을 수 있는 쪽으로 고르고,
  담을 수 없는 부분만 out_of_scope에 적습니다.

예: "S&P 넣어주세요. 삼성전자도요"
{{"intent": ["포트폴리오생성"], "out_of_scope": [{{"quote": "삼성전자도요", "reason": "개별종목"}}]}}
예: "은행 쪽도 담고 싶어요. 근데 채권이 뭐예요?"
{{"intent": ["포트폴리오생성", "단순질문"], "out_of_scope": []}}"""


def slot_prompt(catalog: Catalog) -> str:
    axes = "\n".join(
        f"- {a.asset_class}: 지역 {_names(a.regions)} / 섹터 {_names(a.sectors)}"
        for a in catalog.slot_axes
    )
    aliases = _alias_words(catalog)
    goals = "; ".join(f"{', '.join(e.words)} → {e.goal}" for e in catalog.expressions)
    example = json.dumps(
        {
            "profile": {
                "goal": {"quote": "전세금 보탤 돈", "value": "주택자금"},
                "horizon_months": {"quote": "2년 뒤에", "value": 24},
                "capital_krw": {"quote": "100만원", "value": 1000000},
                "monthly_contribution_krw": None,
                "monthly_contribution_day": None,
            },
            "asset_classes": [],
            "cash": None,
            "groups": [],
            "etfs": [
                {
                    "quote": "S&P 그거 30%",
                    "name": "S&P",
                    "weight_percent": 30,
                    "action": "포함",
                }
            ],
            "rebalance": None,
        },
        ensure_ascii=False,
    )
    second = json.dumps(
        {
            "profile": dict.fromkeys(ProfileOutput.model_fields),
            "asset_classes": [
                {
                    "quote": "주식 70%",
                    "asset_class": "주식",
                    "weight_percent": 70,
                    "action": "포함",
                },
                {
                    "quote": "채권 30%",
                    "asset_class": "채권",
                    "weight_percent": 30,
                    "action": "포함",
                },
            ],
            "cash": None,
            "groups": [],
            "etfs": [],
            "rebalance": {
                "quote": "매달 1일에 맞춰줘",
                "condition": "주기",
                "cycle": "월",
                "day": 1,
                "start_month": None,
                "band_abs_percent": None,
                "band_rel_percent": None,
            },
        },
        ensure_ascii=False,
    )
    third = json.dumps(
        {
            "profile": dict.fromkeys(ProfileOutput.model_fields),
            "asset_classes": [],
            "cash": None,
            "groups": [],
            "etfs": [
                {
                    "quote": "달러 대신",
                    "name": "달러",
                    "weight_percent": None,
                    "action": "제외",
                },
                {
                    "quote": "방산으로 바꾸고",
                    "name": "방산",
                    "weight_percent": None,
                    "action": "포함",
                },
                {
                    "quote": "코스피는 20%로 낮춰줘",
                    "name": "코스피",
                    "weight_percent": 20,
                    "action": "포함",
                },
            ],
            "rebalance": None,
        },
        ensure_ascii=False,
    )
    return f"""사용자 문장에서 투자 전략의 칸을 채웁니다.

규칙
- 사용자가 말한 것만 채웁니다. 말하지 않은 칸은 null이나 빈 목록으로 둡니다. 추측하지 않습니다.
- quote에는 근거가 된 말을 사용자 문장에서 글자 그대로 옮깁니다.
- 비중은 사용자가 숫자로 말했을 때만 적습니다. "조금", "많이"는 null입니다.
- 특정 ETF나 아래 별칭을 말하면 etfs에 넣습니다. "나머지는 미국 주식으로"의 미국 주식도 별칭입니다.
- "주식 70%"처럼 자산군 전체의 비중을 말하면 asset_classes에 넣습니다.
- 별칭에 없는 지역·업종을 말하면 groups에 넣습니다. 지역을 말하지 않았으면 region은 null입니다.
- 매달 돈을 더 넣는 날짜는 monthly_contribution_day입니다. 비중을 맞추라는 말이 없으면
  rebalance는 null입니다.
- 말 하나는 한 곳에만 넣습니다. etfs에 넣은 "S&P 40%"를 asset_classes에 다시 넣지 않습니다.
- action은 빼 달라고 할 때만 "제외"입니다. 비중을 올리거나 낮추거나 바꾸는 것은 "포함"입니다.
- "A 대신 B", "A 말고 B", "A를 B로 바꿔줘"는 A를 "제외", B를 "포함"으로 둘 다 적습니다.
- "지금까지 채운 칸"은 참고만 하고 다시 적지 않습니다. 이번 문장에 나온 것만 적습니다.
- 직전 질문이 있으면 이번 문장은 그 답일 수 있습니다.
- 리밸런싱: 날짜마다 맞추면 "주기", 많이 틀어졌을 때만 맞추면 "밴드", 둘 다면 "혼합"입니다.

목적: {", ".join(Goal)} (예: {goals})
자산군별로 고를 수 있는 값
{axes}
ETF 별칭: {aliases}

예 1: "100만원 있는데 2년 뒤에 전세금 보탤 돈이에요. S&P 그거 30% 넣어주세요"
{example}
예 2: "주식 70%, 채권 30%로 하고 매달 1일에 맞춰줘"
{second}
예 3: "달러 대신 방산으로 바꾸고 코스피는 20%로 낮춰줘"
{third}"""


def _alias_words(catalog: Catalog) -> str:
    return ", ".join(w for words in catalog.aliases.values() for w in words)


def _names(values: list[Region] | list[Sector] | None) -> str:
    return "없음(null)" if values is None else ", ".join(values)
