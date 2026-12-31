"""단순질문 답변. 경제 사전에 있는 내용으로만 답한다. 설계는 docs/strategy-schema.md 단순질문 답변."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pydantic import Field, TypeAdapter

from app.core.llm import LlmClient, LlmError, Message, ask
from app.macro.regimes import Axis
from app.market_data.panel import PricePanel
from app.strategy.config import CONFIG_DIR, normalize, read_yaml
from app.strategy.edit import EtfDirectory
from app.strategy.schema import Model
from app.strategy.universe import Universe

MAX_ENTRIES = 4
MAX_RETRIES = 1
UNKNOWN = (
    "사전에 없는 내용이라 답하지 못했어요. "
    "리밸런싱, 듀레이션 같은 용어나 담을 수 있는 ETF가 무엇인지 물어보실 수 있어요."
)
_NOW = re.compile(r"지금|현재|요즘|오늘|최근")
_CODE = re.compile(r"(?<![0-9A-Za-z])[0-9][0-9A-Za-z]{5}(?![0-9A-Za-z])")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")

PROMPT = """사용자의 질문에 아래 [사전]에 있는 내용만으로 답합니다.
- 사전에 없는 내용, 앞으로의 전망, 살지 팔지에 대한 의견은 쓰지 않습니다.
- 사전에 없는 숫자를 쓰지 않습니다.
- 2~4문장으로, "~예요/~해요" 말투로 씁니다.
- 질문의 일부만 사전에 있으면 있는 것만 답하고, 나머지는 사전에 없다고 말합니다."""


class Term(Model):
    name: str
    words: list[str] = Field(min_length=1)
    text: str


class AnswerOutput(Model):
    answer: str = Field(min_length=1, max_length=600)


@dataclass(frozen=True)
class Entry:
    name: str
    text: str


@dataclass(frozen=True)
class Reply:
    text: str
    sources: list[str]  # 근거로 쓴 사전 항목


@lru_cache
def load_glossary(path: Path = CONFIG_DIR / "glossary.yaml") -> list[Term]:
    return TypeAdapter(list[Term]).validate_python(read_yaml(path))


def look_up(
    question: str,
    panel: PricePanel,
    universe: Universe,
    directory: EtfDirectory,
    regimes: Mapping[Axis, str] | None,
) -> list[Entry]:
    """질문에 나온 용어와 ETF. 긴 말부터 찾아, 그 안에 든 짧은 말("기준금리"의 "금리")은 따로 세지 않는다."""
    words = sorted(
        ((normalize(w), t) for t in load_glossary() for w in t.words),
        key=lambda p: -len(p[0]),
    )
    left = normalize(question)
    found: list[tuple[int, Term]] = []
    for word, term in words:
        at = left.find(word)
        if at < 0:
            continue
        left = left.replace(word, " " * len(word))
        if all(term is not t for _, t in found):
            found.append((at, term))
    entries = [Entry(t.name, t.text) for _, t in sorted(found, key=lambda f: f[0])]
    if any(e.name == "국면" for e in entries) and _NOW.search(question):
        entries.insert(0, _regime_entry(regimes))
    # 용어로 이미 찾은 말("리츠")로는 그 별칭의 ETF를 붙이지 않는다
    codes = [c for c in _CODE.findall(question.upper()) if c in directory.names]
    if not codes and (code := _named(question, directory) or directory.find(left)):
        codes = [code]
    etfs = [_etf_entry(c, panel, universe) for c in codes[:2]]
    return [*entries[: MAX_ENTRIES - len(etfs)], *etfs]


def _named(question: str, directory: EtfDirectory) -> str | None:
    """질문 속에 종목명이 그대로 있으면 그중 가장 긴 것("KODEX 200TR은?"은 KODEX 200이 아니다)."""
    said = normalize(question)
    inside = [
        (len(n), c)
        for c, name in directory.names.items()
        if (n := normalize(name)) in said
    ]
    return max(inside)[1] if inside else None


def _regime_entry(regimes: Mapping[Axis, str] | None) -> Entry:
    if regimes is None:
        return Entry("지금 국면", "아직 국면을 판단한 적이 없어요.")
    states = ", ".join(f"{axis.value} {name}" for axis, name in regimes.items())
    return Entry("지금 국면", f"가장 최근에 판단한 국면: {states}.")


def _etf_entry(code: str, panel: PricePanel, universe: Universe) -> Entry:
    name, index = panel.label(code, len(panel.days) - 1)
    group = universe.group_of.get(code)
    parts = [f"{name}(종목코드 {code})는 국내에 상장된 ETF예요."]
    if index:
        parts.append(f"따라가는 지수는 {index}예요.")
    if group:
        labels = (group.asset_class, group.region, group.sector)
        parts.append(f"이 서비스는 {'·'.join(x for x in labels if x)} 묶음으로 봐요.")
    else:
        parts.append("지금은 이 서비스가 고르는 조건에 들지 않아요.")
    return Entry(name, " ".join(parts))


def answer_from(client: LlmClient, question: str, entries: list[Entry]) -> Reply:
    """사전 항목을 근거로 LLM이 답을 쓴다. LLM을 쓸 수 없거나 사전에 없는 숫자를 쓰면 사전 글을 그대로 준다."""
    if not entries:
        return Reply(UNKNOWN, [])
    names = [e.name for e in entries]
    source = "\n".join(f"- {e.name}: {e.text}" for e in entries)
    known = set(_NUMBER.findall(f"{question} {source}"))

    def check(output: AnswerOutput) -> str | None:
        new = [n for n in _NUMBER.findall(output.answer) if n not in known]
        return f"answer: 사전에 없는 숫자입니다: {new[0]}" if new else None

    try:
        found = ask(
            client,
            AnswerOutput,
            [
                Message("system", PROMPT),
                Message("user", f"[사전]\n{source}\n\n[질문]\n{question}"),
            ],
            MAX_RETRIES,
            check,
        )
    except LlmError:
        return Reply("\n".join(e.text for e in entries), names)
    return Reply(found.output.answer, names)
