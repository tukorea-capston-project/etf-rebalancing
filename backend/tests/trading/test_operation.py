"""운용을 시작해서 주문하고 멈추고 끝내기까지. 규칙은 docs/trading.md."""

from datetime import date, timedelta
from typing import Any

import pytest

from app.core.clock import now_utc
from app.core.config import KisMode
from app.macro.indicators import Assessment
from app.macro.judge import JudgeKind, Judgement
from app.macro.regimes import Axis, Regimes
from app.portfolio.rebalance import Position
from app.trading import service
from app.trading.broker import Side
from app.trading.kis import KisCredential
from app.trading.models import (
    BatchKind,
    BatchStatus,
    HaltReason,
    KisAccount,
    OperationStatus,
    OrderStatus,
)
from app.trading.service import ConfirmationError, OperationError
from tests.trading.conftest import CALENDAR, MONDAY, SECRET, Desk, at
from tests.trading.fakes import FakeBroker

QUARTERLY: dict[str, Any] = {
    "condition": "주기", "cycle": "분기", "day": 1, "start_month": 1
}  # fmt: skip


def values(desk: Desk) -> dict[str, float]:
    broker = desk.broker
    return {c: p.quantity * broker.prices[c] for c, p in broker.held.items()}


def judged(as_of: date, risk: int, before: int = 0) -> Judgement:
    states = dict.fromkeys(Axis, 0)
    return Judgement(
        as_of=as_of,
        judged_at=at(as_of + timedelta(days=1), 9),
        kind=JudgeKind.EVENT,
        assessment=Assessment(scores={Axis.RISK: 2.5 * risk}),
        before=Regimes(states=states | {Axis.RISK: before}),
        after=Regimes(states=states | {Axis.RISK: risk}),
    )


# --- 시작 -----------------------------------------------------------------------


def test_시작한_다음_영업일_오후에_목표_비중대로_산다(desk: Desk) -> None:
    desk.start()
    assert desk.operation.status == OperationStatus.STARTING
    # 모의 잔고 1억 원 중 투자금 1천만 원만 쓴다
    assert desk.record.reserve_krw == 90_000_000
    desk.close()
    assert desk.batches() == []  # 시작일 16:00에는 계산하지 않는다
    desk.morning()
    assert desk.operation.status == OperationStatus.RUNNING
    assert desk.operation.started_on == MONDAY
    desk.orders(14, 29)
    assert desk.broker.placed == []
    desk.trade()

    held = values(desk)
    assert sum(held.values()) == pytest.approx(10_000_000, rel=0.02)
    targets = {s["code"]: s["pct"] / 100 for s in desk.operation.slots}
    assert set(targets) == {"069500", "360750", "133690", "114260"}
    for code, target in targets.items():
        assert held[code] / 10_000_000 == pytest.approx(target, abs=0.01)
    assert desk.record.holdings == {c: p.quantity for c, p in desk.broker.held.items()}
    assert desk.broker.cash >= 90_000_000
    assert [b.status for b in desk.batches()] == [BatchStatus.DONE]
    assert any("주문 결과(전체)" in n for n in desk.notices())


def test_종목이_있는_계좌에서는_시작하지_않는다(desk: Desk) -> None:
    desk.accounts.mock.held = {"005930": Position(1, 70_000)}
    with pytest.raises(OperationError, match="현금만 있어야"):
        desk.start()


def test_시작을_기다리는_사이_종목이_생기면_정지한다(desk: Desk) -> None:
    desk.start()
    desk.broker.held = {"069500": Position(1, 10_000)}
    desk.morning()
    assert desk.operation.halt_reason == HaltReason.ANOMALY
    desk.trade()
    assert desk.broker.placed == []


def test_승인하지_않은_백테스트로는_시작할_수_없다(desk: Desk) -> None:
    from app.backtest.models import BacktestJob

    job_id = desk.approve()
    desk.db.get_one(BacktestJob, job_id).approved_at = None
    desk.db.commit()
    with pytest.raises(OperationError, match="승인"):
        desk.start(job_id)


def test_휴장일에_시작하면_다음_영업일이_계산일이다(desk: Desk) -> None:
    desk.set_prices(MONDAY)
    desk.day = MONDAY - timedelta(days=1)
    service.start(
        desk.db, desk.user_id, desk.approve(), macro_enabled=True, confirmed=True,
        now=at(desk.day, 10), calendar=CALENDAR, settings=desk.settings,
        open_broker=desk.accounts,
    )  # fmt: skip
    assert desk.operation.started_on == MONDAY


def test_투자금보다_잔고가_적으면_있는_돈으로_시작하고_알린다(desk: Desk) -> None:
    desk.accounts.mock.cash = 5_000_000
    with pytest.raises(ConfirmationError):
        desk.start(confirmed=False)
    desk.db.rollback()
    desk.run_until_started()
    assert desk.record.reserve_krw == 0
    assert sum(values(desk).values()) == pytest.approx(5_000_000, rel=0.02)
    assert any("보다 적어" in n for n in desk.notices())


# --- 계산일 ----------------------------------------------------------------------


def test_주기_리밸런싱일에_계산하고_다음_영업일에_주문한다(desk: Desk) -> None:
    desk.day = date(2025, 9, 25)
    desk.run_until_started(desk.approve(rebalance=QUARTERLY))
    before = dict(desk.broker.held)
    while desk.day < date(2025, 10, 1):
        desk.close()
        assert desk.batches(BatchStatus.WAITING) == []
        desk.morning()
    # 주식이 크게 올랐다
    desk.set_prices(desk.day)
    desk.broker.closes = {
        desk.day: {**desk.broker.prices, "360750": desk.broker.prices["360750"] * 2}
    }
    assert desk.close() == []
    [batch] = desk.batches(BatchStatus.WAITING)
    assert (batch.kind, batch.calculated_on) == (BatchKind.FULL, date(2025, 10, 1))
    assert batch.order_on == date(2025, 10, 2)
    assert batch.orders["360750"] < 0 and batch.orders["114260"] > 0
    # 다음 날 아침 KRX 종가가 다르면 그 종가로 다시 계산한다
    desk.morning()
    [again] = desk.batches(BatchStatus.WAITING, BatchStatus.DONE)[-1:]
    assert again.id != batch.id or again.status == BatchStatus.DONE
    assert desk.batches()[1].status == BatchStatus.DISCARDED
    desk.trade()
    assert desk.broker.held.keys() == before.keys()


def test_놓친_계산일은_다음에_맞는_16시에_한_번만_계산한다(desk: Desk) -> None:
    desk.day = date(2025, 9, 25)
    desk.run_until_started(desk.approve(rebalance=QUARTERLY))
    desk.broker.held["069500"] = Position(1, 10_000)  # 목표에서 크게 벗어나게 한다
    record = desk.record
    record.holdings = {**record.holdings, "069500": 1}
    desk.db.add(record)
    desk.db.commit()
    desk.day = date(2025, 10, 2)  # 10/1 계산을 놓쳤다
    desk.close()
    desk.close()
    [batch] = desk.batches(BatchStatus.WAITING)
    assert batch.calculated_on == date(2025, 10, 2)


def test_모의_적립금은_예비금에서_한_번만_옮긴다(desk: Desk) -> None:
    job = desk.approve(monthly_contribution_krw=1_000_000, monthly_contribution_day=10)
    desk.run_until_started(job)
    while desk.day < date(2025, 9, 10):
        desk.close()
        desk.morning()
    desk.close()
    assert desk.record.reserve_krw == 89_000_000
    desk.close()  # 다시 계산해도 더 옮기지 않는다
    assert desk.record.reserve_krw == 89_000_000
    [batch] = desk.batches(BatchStatus.WAITING)
    assert all(q > 0 for q in batch.orders.values())
    bought = sum(batch.prices[c] * q for c, q in batch.orders.items())
    assert bought == pytest.approx(1_000_000, rel=0.05)


# --- 국면 전환 --------------------------------------------------------------------


def test_국면이_바뀌면_ETF와_비중을_바꿔_그날_주문한다(desk: Desk) -> None:
    desk.run_until_started()
    desk.close()
    judgement = judged(desk.day, risk=-1)
    assert desk.morning(judgement) == []
    codes = {s["code"] for s in desk.operation.slots}
    assert codes == {"229200", "360750", "133690", "114260"}  # 지정 ETF는 그대로다
    assert desk.operation.regimes["위험선호"] == "회피"
    assert any("위험선호 축이 회피" in n for n in desk.notices())
    desk.trade()
    assert set(desk.broker.held) == codes
    assert desk.record.holdings == {c: p.quantity for c, p in desk.broker.held.items()}


def test_정지_중에도_목표는_바뀌고_재개한_날_전체_리밸런싱한다(desk: Desk) -> None:
    desk.run_until_started()
    service.emergency_stop(desk.db, desk.user_id, at(desk.day, 15, 30), desk.accounts)
    held = dict(desk.broker.held)
    desk.close()
    desk.morning(judged(desk.day, risk=-1))
    desk.trade()
    assert desk.broker.held == held  # 정지한 동안에는 주문하지 않는다
    assert {s["code"] for s in desk.operation.slots} >= {"229200"}
    assert any("자동 주문이 정지되어 있어" in n for n in desk.notices())

    resume(desk)
    desk.close()
    [batch] = desk.batches(BatchStatus.WAITING)
    assert batch.kind == BatchKind.FULL and "229200" in batch.orders
    desk.morning()
    desk.trade()
    assert "229200" in desk.broker.held and "069500" not in desk.broker.held


def test_거시판단을_끄면_국면을_따르지_않는다(desk: Desk) -> None:
    desk.run_until_started(macro_enabled=False)
    desk.close()
    desk.morning(judged(desk.day, risk=-1))
    assert "069500" in {s["code"] for s in desk.operation.slots}


def test_앞의_판단을_놓쳤어도_지금_국면을_따라잡는다(desk: Desk) -> None:
    desk.run_until_started()
    desk.close()
    desk.morning()  # 이날 회피로 바뀐 판단을 받지 못했다
    desk.close()
    desk.morning(judged(desk.day, risk=-1, before=-1))
    assert desk.operation.regimes["위험선호"] == "회피"


# --- 주문 실행 --------------------------------------------------------------------


def test_남은_수량은_1호가로_정정하고_마감에_취소해_다음_날로_넘긴다(
    desk: Desk,
) -> None:
    desk.start()
    desk.morning()
    broker = desk.broker
    broker.fills = False
    desk.orders(14, 30)
    first = desk.trade_orders()
    assert {o.status for o in first} == {OrderStatus.SENT} and len(first) == 4
    broker.fill(first[0].order_nos[0], 2)
    broker.prices = {c: p - 5 for c, p in broker.prices.items()}
    desk.orders(14, 31)
    amended = desk.trade_orders()[0]
    assert amended.filled == 2 and len(amended.order_nos) == 2
    assert amended.price == broker.prices[amended.code]
    assert desk.record.holdings == {amended.code: 2}

    desk.orders(15, 15)
    desk.orders(15, 16)
    done, carried = desk.batches()
    assert (done.status, carried.status) == (BatchStatus.DONE, BatchStatus.WAITING)
    assert carried.order_on == CALENDAR.next_open(desk.day)
    assert carried.orders[amended.code] == done.orders[amended.code] - 2
    assert all(o.remaining == 0 for o in broker.book)

    broker.fills = True
    desk.close()
    desk.morning()
    desk.trade()
    assert desk.batches(BatchStatus.WAITING) == []
    assert sum(values(desk).values()) == pytest.approx(10_000_000, rel=0.02)


def test_답을_못_받은_주문은_조회로_확인하고_다시_보내지_않는다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.lose_answer = True
    desk.orders(14, 30)
    assert {o.status for o in desk.trade_orders()} == {OrderStatus.PLANNED}
    sent = len(desk.broker.placed)
    desk.broker.lose_answer = False
    desk.trade()
    assert len(desk.broker.placed) == sent == 4
    assert {o.status for o in desk.trade_orders()} == {OrderStatus.CLOSED}
    assert desk.record.holdings == {c: p.quantity for c, p in desk.broker.held.items()}


def test_보내기_전에_죽었으면_조회에_없는_것을_확인하고_다시_보낸다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.lose_answer = True
    desk.orders(14, 30)
    desk.broker.lose_answer = False
    # 실제로는 나가지 않았던 것으로 되돌린다
    desk.broker.book.clear()
    desk.broker.held.clear()
    desk.broker.cash = 100_000_000
    sent = len(desk.broker.placed)
    desk.orders(14, 31)
    assert len(desk.broker.placed) == sent  # 아직 조회에 늦게 나타날 수 있다
    for order in desk.trade_orders():
        order.created_at = now_utc() - timedelta(minutes=1)
    desk.db.commit()
    desk.trade()
    assert len(desk.broker.placed) == sent + 4
    assert sum(values(desk).values()) == pytest.approx(10_000_000, rel=0.02)


def test_매도가_끝나야_매수한다(desk: Desk) -> None:
    desk.run_until_started()
    desk.close()
    desk.morning(judged(desk.day, risk=-1))
    desk.broker.fills = False
    desk.broker.placed.clear()
    desk.orders(14, 30)
    assert {side for side, *_ in desk.broker.placed} == {Side.SELL}
    desk.orders(14, 49)
    assert {side for side, *_ in desk.broker.placed} == {Side.SELL}
    desk.orders(14, 50)  # 남은 매도를 취소하고
    desk.broker.fills = True
    desk.orders(14, 51)
    # 팔지 못해 돈이 없으므로 미수 없이 살 수 있는 만큼만 산다
    bought = [q * p for side, _, q, p in desk.broker.placed if side is Side.BUY]
    assert sum(bought) <= 200_000
    assert desk.broker.cash >= 90_000_000 - 1


def test_NAV보다_비싸면_그_ETF만_보류하고_풀리면_산다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.premium = {"360750": 0.02}
    desk.orders(14, 30)
    assert {c for _, c, *_ in desk.broker.placed} == {"069500", "133690", "114260"}
    desk.broker.premium = {}
    desk.orders(14, 31)
    assert "360750" in desk.broker.held


def test_거래정지와_거부된_주문은_다음_영업일로_넘기고_정지하지_않는다(
    desk: Desk,
) -> None:
    desk.start()
    desk.morning()
    desk.broker.halted = {"360750"}
    desk.broker.reject = {"114260"}
    desk.trade()
    assert set(desk.broker.held) == {"069500", "133690"}
    assert desk.operation.halt_reason is None
    [carried] = desk.batches(BatchStatus.WAITING)
    assert set(carried.orders) == {"360750", "114260"}


def test_KIS가_끊겨도_다음_번에_이어서_한다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.down = True
    assert desk.orders(14, 30) and desk.orders(14, 31)
    assert sum("진행하지 못하고" in n for n in desk.notices()) == 1
    desk.broker.down = False
    desk.trade()
    assert len(desk.broker.held) == 4


# --- 이상 감지·정지 -----------------------------------------------------------------


def test_계좌가_기록과_다르면_하나도_보내지_않고_정지한다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.held = {"005930": Position(3, 70_000)}
    desk.orders()
    assert desk.broker.placed == []
    assert desk.operation.halt_reason == HaltReason.ANOMALY
    assert desk.operation.balance_mismatch
    assert any("정지되었습니다" in n for n in desk.notices())
    # 받아들이지 않으면 재개하지 않는다
    with pytest.raises(ConfirmationError, match="005930"):
        resume(desk)
    desk.db.rollback()
    desk.broker.prices["005930"] = 70_000
    resume(desk, accept=True)
    assert desk.record.holdings == {"005930": 3}


def test_한_회차_매도_상한을_넘으면_정지한다(desk: Desk) -> None:
    desk.run_until_started()
    service.set_sell_limit(desk.db, desk.user_id, 0.1)
    desk.close()
    desk.morning(judged(desk.day, risk=-1))
    desk.broker.placed.clear()
    desk.trade()
    assert desk.broker.placed == []
    assert "10%" in (desk.operation.halt_detail or "")


def test_긴급_중지는_나가_있는_주문을_취소하고_더_보내지_않는다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.fills = False
    desk.orders(14, 30)
    done = service.emergency_stop(
        desk.db, desk.user_id, at(desk.day, 14, 31), desk.accounts
    )
    assert done and all(o.remaining == 0 for o in desk.broker.book)
    sent = len(desk.broker.placed)
    desk.trade()
    assert len(desk.broker.placed) == sent
    assert desk.batches(BatchStatus.WAITING, BatchStatus.BUYING) == []


def test_중지할_때_KIS가_끊겨_있으면_워커가_취소를_이어서_한다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.fills = False
    desk.orders(14, 30)
    desk.broker.down = True
    done = service.emergency_stop(
        desk.db, desk.user_id, at(desk.day, 14, 31), desk.accounts
    )
    assert not done and desk.operation.halt_reason == HaltReason.EMERGENCY
    desk.broker.down = False
    desk.orders(14, 32)
    desk.orders(14, 33)
    assert all(o.remaining == 0 for o in desk.broker.book)


def test_주문을_보내는_사이에_중지하면_남은_주문은_나가지_않는다(desk: Desk) -> None:
    from sqlmodel import Session

    from app.core.db import get_engine

    desk.start()
    desk.morning()
    original = FakeBroker.place

    def stop_after_first(self: FakeBroker, *args: Any) -> Any:
        receipt = original(self, *args)
        if len(self.placed) == 1:
            desk.db.commit()  # 주문 하나를 보내고 커밋한 틈
            with Session(get_engine()) as other:
                service.emergency_stop(
                    other, desk.user_id, at(desk.day, 14, 30), desk.accounts
                )
        return receipt

    desk.broker.fills = False
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FakeBroker, "place", stop_after_first)
        desk.orders(14, 30)
    assert len(desk.broker.placed) == 1


# --- 종료·청산·변경 -----------------------------------------------------------------


def stop(desk: Desk, **changed: Any) -> None:
    service.stop(
        desk.db, desk.user_id, liquidate=changed.pop("liquidate", True),
        confirmed=changed.pop("confirmed", False), password=None,
        now=at(desk.day, 16, 30), calendar=CALENDAR, open_broker=desk.accounts,
    )  # fmt: skip


def resume(desk: Desk, *, accept: bool = False) -> None:
    service.resume(
        desk.db, desk.user_id, accept_balance=accept, now=at(desk.day, 10),
        calendar=CALENDAR, settings=desk.settings, open_broker=desk.accounts,
    )  # fmt: skip


def test_청산하면_모두_팔고_종료한다(desk: Desk) -> None:
    desk.run_until_started()
    stop(desk)
    assert desk.operation.status == OperationStatus.LIQUIDATING
    desk.morning(judged(desk.day, risk=-1))  # 국면이 바뀌어도 청산만 한다
    desk.trade()
    assert desk.broker.held == {} and desk.record.holdings == {}
    assert desk.operation.status == OperationStatus.ENDED


def test_청산하지_않고_종료하면_종목을_그대로_둔다(desk: Desk) -> None:
    desk.run_until_started()
    held = dict(desk.broker.held)
    stop(desk, liquidate=False)
    assert desk.operation.status == OperationStatus.ENDED
    desk.morning()
    desk.trade()
    assert desk.broker.held == held


def test_청산을_취소하면_미뤄_둔_주문을_되살린다(desk: Desk) -> None:
    desk.start()
    desk.morning()
    desk.broker.halted = {"360750"}
    desk.trade()
    stop(desk)
    service.cancel_liquidation(desk.db, desk.user_id, at(desk.day, 17), CALENDAR)
    assert desk.operation.status == OperationStatus.RUNNING
    [batch] = desk.batches(BatchStatus.WAITING)
    assert set(batch.orders) == {"360750"}


def test_청산_중에_정지했다_재개하면_청산을_이어서_한다(desk: Desk) -> None:
    desk.run_until_started()
    stop(desk)
    service.emergency_stop(desk.db, desk.user_id, at(desk.day, 17), desk.accounts)
    desk.morning()
    desk.trade()
    assert desk.broker.held
    resume(desk)
    desk.broker.placed.clear()
    desk.trade()
    assert {side for side, *_ in desk.broker.placed} == {Side.SELL}
    assert desk.operation.status == OperationStatus.ENDED


def test_전략을_바꾸면_다_판_뒤에_새_전략을_시작한다(desk: Desk) -> None:
    desk.run_until_started()
    other = desk.approve(capital=20_000_000)
    service.change(
        desk.db, desk.user_id, other, macro_enabled=True, confirmed=False,
        password=None, now=at(desk.day, 16, 30), calendar=CALENDAR,
        open_broker=desk.accounts,
    )  # fmt: skip
    desk.morning()
    desk.trade()
    assert desk.broker.held == {}
    now = at(desk.day, 15, 20)
    assert service.start_waiting_changes(desk.db, now, CALENDAR, desk.accounts) == []
    operation = desk.operation
    assert operation.status == OperationStatus.STARTING
    assert (operation.backtest_id, operation.started_on) == (other, desk.day)
    assert desk.record.reserve_krw == int(desk.broker.cash) - 20_000_000


def test_위험회피_국면에서_청산하려면_한_번_더_확인받는다(desk: Desk) -> None:
    desk.run_until_started()
    desk.close()
    desk.morning(judged(desk.day, risk=-1))
    with pytest.raises(ConfirmationError, match="위험회피"):
        stop(desk)
    desk.db.rollback()
    stop(desk, confirmed=True)
    assert desk.operation.status == OperationStatus.LIQUIDATING


# --- 실전 -----------------------------------------------------------------------


def switch(desk: Desk, to: KisMode, **changed: Any) -> None:
    service.switch_mode(
        desk.db, desk.user_id, to, confirmed=changed.pop("confirmed", True),
        password=changed.pop("password", SECRET), now=at(desk.day, 16, 30),
        calendar=CALENDAR, settings=desk.settings, open_broker=desk.accounts,
    )  # fmt: skip


def add_real_account(desk: Desk) -> None:
    desk.db.add(
        KisAccount(
            user_id=desk.user_id, mode=KisMode.REAL, credential="x",
            account_masked="****0000", registered_at=now_utc(),
        )
    )  # fmt: skip
    desk.db.commit()


def test_실전_전환은_조건을_모두_백엔드가_검사한다(desk: Desk) -> None:
    desk.run_until_started()

    def refused(match: str, **changed: Any) -> None:
        with pytest.raises(OperationError, match=match):
            switch(desk, KisMode.REAL, **changed)
        desk.db.rollback()

    refused("스위치")
    desk.settings.real_trading_enabled = True
    refused("등록")
    add_real_account(desk)
    refused("비밀번호", password=None)
    refused("승인 없이", confirmed=False)
    desk.accounts.real.held = {"069500": Position(1, 1)}
    refused("종목이 있어")
    desk.accounts.real.held = {}
    switch(desk, KisMode.REAL)
    assert desk.operation.mode == KisMode.REAL
    assert desk.operation.status == OperationStatus.STARTING


def test_스위치가_꺼지면_실전_주문을_보내지_않고_정지한다(desk: Desk) -> None:
    desk.settings.real_trading_enabled = True
    add_real_account(desk)
    switch(desk, KisMode.REAL)
    desk.accounts.real.cash = 10_000_000
    desk.start()
    desk.morning()
    desk.settings.real_trading_enabled = False
    desk.trade()
    assert desk.accounts.real.placed == []
    assert desk.operation.halt_reason == HaltReason.SERVER


def test_실전은_계좌_현금_전체로_운용한다(desk: Desk) -> None:
    desk.settings.real_trading_enabled = True
    add_real_account(desk)
    switch(desk, KisMode.REAL)
    desk.accounts.real.cash = 30_000_000
    with pytest.raises(ConfirmationError, match="차이"):
        desk.start(confirmed=False)
    desk.db.rollback()
    desk.run_until_started()
    assert sum(values(desk).values()) == pytest.approx(30_000_000, rel=0.02)


def test_자격_증명은_출력에_드러나지_않는다() -> None:
    from pydantic import SecretStr

    credential = KisCredential(
        SecretStr("app-key"), SecretStr("app-secret"), SecretStr("1234567801")
    )
    assert "app" not in repr(credential).replace("app_", "")
    assert "12345678" not in repr(credential)
