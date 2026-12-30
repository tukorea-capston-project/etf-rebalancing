"""국면 전환 알림 문장. 고정 문장 틀에 전환 기록을 채운다(docs/macro.md 알림 문장). LLM을 쓰지 않는다."""

from collections.abc import Callable

from app.core.messages import josa
from app.macro.indicators import INDICATOR_NAMES
from app.macro.regimes import Axis
from app.macro.switch import Crossed, RegimeSwitch
from app.portfolio.rebalance import CASH

_AXIS_LABELS = {
    Axis.RATE: "금리",
    Axis.US_RATE: "미국 금리",
    Axis.HEDGE: "환헤지",
    Axis.RISK: "위험선호",
}
_MAX_REASONS = 3


def switch_text(record: RegimeSwitch, name: Callable[[str], str]) -> str:
    """무엇이 왜 바뀌는지. `name`은 종목코드를 "종목명(코드)"으로 바꾼다."""
    lines = [
        *(
            f"{_AXIS_LABELS[c.axis]} 축이 {c.state} 국면으로 바뀌었습니다({record.kind} 판단)."
            for c in record.crossed
        ),
        *(_reason(c) for c in record.crossed),
    ]
    changed = [s for s in record.selections if s.before != s.after]
    lines += [
        f"바뀌는 ETF: {s.group.label} {name(s.before)} → {name(s.after)}"
        + (" (선정 조건에서 떨어져 교체)" if s.dropped else "")
        for s in changed
    ] or ["바뀌는 ETF 없음"]
    same = [name(s.after) for s in record.selections if s.before == s.after]
    kept = [f"{name(c)}(사용자 지정)" for c in record.kept]
    if same or kept:
        lines.append("바꾸지 않는 ETF: " + ", ".join([*same, *kept]))
    moved = _moved(record, name)
    if moved:
        lines.append("목표 비중: " + ", ".join(moved))
    return "\n".join(lines)


def switch_notice(
    record: RegimeSwitch, name: Callable[[str], str], *, halted: bool = False
) -> str:
    """운용 중인 사용자에게 보내는 알림. 바뀐 내용에 주문 안내를 붙인다."""
    order = (
        "자동 주문이 정지되어 있어 주문하지 않습니다. 재개하면 이 목표 비중으로 맞춥니다."
        if halted
        else "오늘 14:30부터 이 목표 비중으로 주문합니다. "
        "주문을 멈추려면 긴급 중지를 누르세요."
    )
    more = "자세한 내용은 국면·전환 이력 화면에서 볼 수 있습니다."
    return "\n".join([switch_text(record, name), order, more])


def _reason(crossed: Crossed) -> str:
    axis = _AXIS_LABELS[crossed.axis]
    names = [INDICATOR_NAMES[c.indicator] for c in crossed.contributions]
    if names:
        listed = josa(", ".join(names[:_MAX_REASONS]), "이가")
        return f"이유({axis}): {listed} 이 방향을 가리켰습니다."
    if crossed.axis in (Axis.RATE, Axis.US_RATE):
        return (
            f"이유({axis}): 주식과 채권이 함께 움직이는 정도가 기준을 넘나들었습니다."
        )
    return f"이유({axis}): 축 점수가 기준에 닿았습니다."


def _moved(record: RegimeSwitch, name: Callable[[str], str]) -> list[str]:
    before, after = record.weights_from, record.weights_to
    return [
        f"{code if code == CASH else name(code)} "
        f"{before.get(code, 0):.0%} → {after.get(code, 0):.0%}"
        for code in dict.fromkeys([*before, *after])
        if before.get(code, 0) != after.get(code, 0)
    ]
