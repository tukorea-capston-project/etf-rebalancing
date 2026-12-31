"""보유 ETF가 담은 종목을 계좌 기준으로 합친다. 설계는 docs/frontend.md 구성종목 보기."""

from collections.abc import Sequence

from pydantic import BaseModel

from app.trading.broker import Broker, BrokerError


class HeldEtf(BaseModel):
    code: str
    name: str
    weight: float  # 평가액에서 차지하는 비중


class EtfCoverage(HeldEtf):
    count: int | None  # 전체 구성 수. 조회하지 못했으면 None
    received: int  # 그중 받은 종목 수
    known: float  # 받은 종목이 이 ETF에서 차지하는 비중


class ComponentShare(BaseModel):
    code: str
    name: str
    weight: float  # 평가액에서 차지하는 비중
    etfs: list[str]  # 이 종목을 담은 보유 ETF의 이름. 많이 담은 것부터


class LookThrough(BaseModel):
    components: list[ComponentShare]  # 비중이 큰 것부터
    etfs: list[EtfCoverage]
    cash: float
    unknown: float  # 무엇을 담았는지 받지 못한 부분


def look_through(broker: Broker, held: Sequence[HeldEtf], cash: float) -> LookThrough:
    """여러 ETF가 같은 종목을 담으면 합친다. ETF가 담은 다른 ETF는 더 풀지 않는다."""
    names: dict[str, str] = {}
    shares: dict[str, list[tuple[float, str]]] = {}
    etfs: list[EtfCoverage] = []
    for etf in held:
        try:
            found = broker.components(etf.code)
        except BrokerError:
            # 한 ETF를 조회하지 못해도 나머지는 보여 준다
            count, items = None, []
        else:
            count, items = found.count, found.items
        for item in items:
            names[item.code] = item.name
            shares.setdefault(item.code, []).append(
                (etf.weight * item.weight, etf.name)
            )
        etfs.append(
            EtfCoverage(
                **etf.model_dump(),
                count=count,
                received=len(items),
                known=sum(i.weight for i in items),
            )
        )
    components = [
        ComponentShare(
            code=code,
            name=names[code],
            weight=sum(w for w, _ in parts),
            etfs=[name for _, name in sorted(parts, reverse=True)],
        )
        for code, parts in shares.items()
    ]
    components.sort(key=lambda c: -c.weight)
    known = sum(c.weight for c in components)
    return LookThrough(
        components=components,
        etfs=etfs,
        cash=cash,
        unknown=max(1 - cash - known, 0.0) if held else 0.0,
    )
