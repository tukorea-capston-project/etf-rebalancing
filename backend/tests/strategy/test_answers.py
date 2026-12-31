"""단순질문 답변 테스트. 규칙은 docs/strategy-schema.md 단순질문 답변."""

from datetime import date

import pytest

from app.macro.regimes import Regimes
from app.strategy.answers import UNKNOWN, Entry, answer_from, load_glossary, look_up
from app.strategy.config import load_catalog, normalize
from app.strategy.edit import EtfDirectory
from app.strategy.universe import load_universe_rules, select_universe
from tests.api import FakeLlm
from tests.synthetic import BASIC_ETFS, make_panel

PANEL = make_panel(BASIC_ETFS, date(2021, 1, 1), date(2024, 12, 31))
T = len(PANEL.days) - 1
UNIVERSE = select_universe(PANEL, T, load_universe_rules(), 104)
DIRECTORY = EtfDirectory.from_panel(PANEL, T, load_catalog())
ENTRY = Entry("밴드", "비중이 목표에서 5%p 벗어나면 되돌려요.")


def names(question: str) -> list[str]:
    found = look_up(question, PANEL, UNIVERSE, DIRECTORY, Regimes().names())
    return [e.name for e in found]


def test_사전의_말은_한_항목에만_있다() -> None:
    words = [normalize(w) for t in load_glossary() for w in t.words]
    assert len(words) == len(set(words))


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("리밸런싱이 뭐예요?", ["리밸런싱"]),
        ("기준금리가 뭐예요?", ["기준금리"]),  # "금리"를 따로 세지 않는다
        ("밴드랑 듀레이션 차이가 뭐죠", ["밴드", "듀레이션"]),
        ("국면이 뭔가요?", ["국면"]),
        ("지금 국면이 어때요?", ["지금 국면", "국면"]),
        ("점심 뭐 먹지?", []),
    ],
)
def test_질문에_나온_용어를_찾는다(question: str, expected: list[str]) -> None:
    assert names(question) == expected


def test_ETF는_시세와_분류에서_만든다() -> None:
    found = look_up("360750은 어떤 ETF예요?", PANEL, UNIVERSE, DIRECTORY, None)
    etf = found[-1]
    assert "360750" in etf.text and "주식·미국·시장대표" in etf.text


def test_문장_속의_종목명으로도_찾고_긴_이름을_먼저_본다() -> None:
    directory = EtfDirectory(
        {"360750": "KODEX 200", "411060": "KODEX 200TR"}, DIRECTORY.aliases
    )
    for question, code in (
        ("KODEX 200은 어떤 상품이야?", "360750"),
        ("kodex 200tr이 뭐야", "411060"),
    ):
        found = look_up(question, PANEL, UNIVERSE, directory, None)
        assert code in found[-1].text
    assert names("리츠가 뭐야?") == ["리츠"]  # 용어를 물으면 ETF는 붙이지 않는다


def test_국면을_판단한_적이_없으면_없다고_한다() -> None:
    [now, _] = look_up("지금 국면은?", PANEL, UNIVERSE, DIRECTORY, None)
    assert "판단한 적이 없" in now.text


def test_사전에_없으면_LLM을_부르지_않는다() -> None:
    assert answer_from(FakeLlm(), "점심 뭐 먹지?", []).text == UNKNOWN


def test_사전에_없는_숫자를_쓰면_다시_묻고_그래도_쓰면_사전_글을_준다() -> None:
    good = {"answer": "5%p 벗어나면 되돌려요."}
    bad = {"answer": "7%p 벗어나면 되돌려요."}
    assert answer_from(FakeLlm(bad, good), "밴드?", [ENTRY]).text == good["answer"]
    reply = answer_from(FakeLlm(bad, bad), "밴드?", [ENTRY])
    assert (reply.text, reply.sources) == (ENTRY.text, ["밴드"])
