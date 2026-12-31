"""문장 → 되묻기 → 확인 → 백테스트 → 승인을 API로 끝까지 따라간다."""

from collections.abc import Iterator
from copy import deepcopy
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.backtest.jobs import requeue_interrupted, run_next
from app.backtest.models import BacktestJob, JobStatus
from app.core.db import get_engine
from app.main import app
from app.market_data.cache import clear_cache
from app.strategy.models import LlmCallRecord
from tests.api import EMPTY_SLOTS, intent, signed_up, use_llm
from tests.conftest import empty_tables
from tests.demo_data import ETFS
from tests.synthetic import save_prices


@pytest.fixture(scope="module")
def _prices(tables: None) -> None:
    """시세는 오래 걸려 한 번만 넣고, 테스트마다 사용자 데이터만 비운다."""
    clear_cache()
    with Session(get_engine()) as session:
        empty_tables(session)
        save_prices(session, ETFS, date(2022, 1, 3), date(2025, 12, 30), seed=11)


@pytest.fixture
def db(_prices: None) -> Iterator[Session]:
    with Session(get_engine()) as session:
        empty_tables(session, keep=("etf_daily_price", "price_collection_log"))
        yield session


@pytest.fixture
def client(db: Session) -> Iterator[TestClient]:
    use_llm()
    yield signed_up("a@example.com")
    app.dependency_overrides.clear()


def slots(**changed: Any) -> dict[str, Any]:
    return deepcopy(EMPTY_SLOTS) | changed


def said_etf(quote: str, name: str, percent: float | None = None) -> dict[str, Any]:
    return {"quote": quote, "name": name, "weight_percent": percent, "action": "포함"}


def answer(client: TestClient, view: dict[str, Any], value: str) -> dict[str, Any]:
    draft = view["draft"]
    body = {"question_id": draft["questions"][-1]["question_id"], "value": value}
    response = client.post(f"/api/drafts/{draft['draft_id']}/answers", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def ready_draft(client: TestClient) -> dict[str, Any]:
    """LLM 없이 기본 묶음으로 만든 초안."""
    view = client.post("/api/drafts", json={}).json()
    return answer(client, answer(client, view, "100만원"), "밴드")


def confirmed(client: TestClient) -> str:
    draft_id = ready_draft(client)["draft"]["draft_id"]
    key = client.post(f"/api/drafts/{draft_id}/confirm", json={}).json()
    return f"/api/strategies/{key['portfolio_id']}/{key['revision']}"


def test_문장부터_승인까지_이어진다(client: TestClient, db: Session) -> None:
    use_llm(
        intent("포트폴리오생성"),
        slots(etfs=[said_etf("S&P 넣어주세요", "S&P")]),
    )
    text = "친구가 추천하던데 S&P 넣어주세요"
    view = client.post("/api/drafts", json={"text": text}).json()
    assert view["draft"]["questions"][-1]["question_key"] == "capital"
    assert len(db.exec(select(LlmCallRecord)).all()) == 2

    view = answer(client, answer(client, view, "100만원"), "밴드")
    draft = view["draft"]
    assert draft["status"] == "확인대기"
    assert "360750" in [h["etf_code"] for h in draft["holdings"]]
    # 새로 고쳐도 대화가 남아 있다
    assert client.get(f"/api/drafts/{draft['draft_id']}").json() == view

    path = f"/api/drafts/{draft['draft_id']}/confirm"
    key = client.post(path, json={"name": "내 전략"}).json()
    assert key["revision"] == 1
    assert client.post(path, json={}).status_code == 422  # 두 번 확정할 수 없다

    base = f"/api/strategies/{key['portfolio_id']}/1"
    job = client.post(f"{base}/backtests", json={}).json()
    assert job["status"] == "대기"
    again = client.post(f"{base}/backtests", json={}).json()
    assert again["id"] == job["id"]  # 같은 요청을 겹쳐 넣지 않는다
    approve = f"/api/backtests/{job['id']}/approve"
    assert client.post(approve).status_code == 409  # 끝나기 전에는 승인할 수 없다

    assert run_next(db) and not run_next(db)
    done = client.get(f"/api/backtests/{job['id']}").json()
    assert done["status"] == "완료", done["error"]
    report = done["report"]
    assert report["points"][-1]["day"] == report["end"] == "2025-12-30"
    last_return = report["points"][-1]["total_return"]
    assert last_return == pytest.approx(report["metrics"]["total_return"], abs=1e-4)
    assert set(report["start_weights"]) <= set(report["names"])

    assert client.post(approve).json()["approved_at"]
    [summary] = client.get("/api/strategies").json()
    assert summary["strategy"]["name"] == "내 전략"
    assert summary["backtest"]["approved_at"]


def test_LLM이_꺼져_있으면_이유를_알리고_나머지는_동작한다(client: TestClient) -> None:
    response = client.post("/api/drafts", json={"text": "화려하게 짜 주세요"})
    assert response.status_code == 503
    assert "LLM 서버" in response.json()["detail"]
    assert ready_draft(client)["draft"]["status"] == "확인대기"


def test_만들_내용이_없는_문장이면_초안을_만들지_않는다(client: TestClient) -> None:
    use_llm(intent("단순질문"))
    response = client.post("/api/drafts", json={"text": "S&P가 뭐예요?"})
    assert response.status_code == 422
    assert response.json()["question"] is True


def test_질문은_사전에서_찾아_답하고_전략은_그대로_둔다(client: TestClient) -> None:
    use_llm({"answer": "리밸런싱은 비중을 목표로 되돌리는 일이에요."})
    reply = client.post("/api/questions", json={"text": "리밸런싱이 뭐예요?"}).json()
    assert reply == {
        "text": "리밸런싱은 비중을 목표로 되돌리는 일이에요.",
        "sources": ["리밸런싱"],
    }
    view = ready_draft(client)
    use_llm(intent("단순질문"))
    path = f"/api/drafts/{view['draft']['draft_id']}"
    asked = client.post(f"{path}/messages", json={"text": "밴드가 뭐예요?"}).json()
    assert asked["draft"]["asked"] == "밴드가 뭐예요?"
    assert asked["draft"]["holdings"] == view["draft"]["holdings"]
    # LLM이 꺼져 있어도 사전 글은 보여 준다
    reply = client.post("/api/questions", json={"text": "밴드가 뭐예요?"}).json()
    assert "허용 폭" in reply["text"]


def test_되묻는_중에_질문해도_되묻기가_이어진다(client: TestClient) -> None:
    view = client.post("/api/drafts", json={}).json()
    pending = view["draft"]["questions"][-1]
    use_llm(intent("단순질문"), slots())  # 답일 수도 있어 칸도 읽는다
    path = f"/api/drafts/{view['draft']['draft_id']}/messages"
    after = client.post(path, json={"text": "밴드가 뭐예요?"}).json()
    assert after["draft"]["asked"] == "밴드가 뭐예요?"
    again = after["draft"]["questions"][-1]
    assert (again["text"], again["answer"]) == (pending["text"], None)


def test_문장으로_고치면_다시_계산한다(client: TestClient) -> None:
    draft_id = ready_draft(client)["draft"]["draft_id"]
    use_llm(
        intent("포트폴리오수정"),
        slots(etfs=[said_etf("S&P 30%", "S&P", 30)]),
    )
    view = client.post(
        f"/api/drafts/{draft_id}/messages", json={"text": "S&P 30%로 해주세요"}
    ).json()
    percents = {h["etf_code"]: h["percent"] for h in view["draft"]["holdings"]}
    assert percents["360750"] == 30 and sum(percents.values()) == 100


def test_모델이_반대로_읽어도_말한_대로_바꾼다(client: TestClient) -> None:
    draft_id = ready_draft(client)["draft"]["draft_id"]
    path = f"/api/drafts/{draft_id}/messages"

    def say(text: str, *etfs: dict[str, Any]) -> dict[str, Any]:
        use_llm(intent("포트폴리오수정"), slots(etfs=list(etfs)))
        response = client.post(path, json={"text": text})
        assert response.status_code == 200, response.text
        return response.json()

    def percents(view: dict[str, Any]) -> dict[str, int]:
        return {h["etf_code"]: h["percent"] for h in view["draft"]["holdings"]}

    # 모델은 두 번 모두 "제외"라고 답한다
    said = "나스닥 비중 35%로 올려줘"
    view = say(said, said_etf(said, "나스닥", 35) | {"action": "제외"})
    assert percents(view)["133690"] == 35

    said = "나스닥 대신 금으로 바꿔줘"
    view = say(said, said_etf(said, "금") | {"action": "제외"})
    assert percents(view)["411060"] == 35 and "133690" not in percents(view)

    # 숫자가 없으면 바꾸지 않고 물어본다
    view = say("금 비중 좀 줄여줘")
    assert percents(view)["411060"] == 35 and "숫자로" in view["notices"][0]


def test_개별종목만_말하면_초안을_만들지_않고_이유를_알린다(
    client: TestClient,
) -> None:
    quote = "테슬라랑 엔비디아"
    first = intent("포트폴리오생성") | {
        "out_of_scope": [{"quote": quote, "reason": "개별종목"}]
    }
    use_llm(first, slots())
    response = client.post("/api/drafts", json={"text": f"{quote} 담아줘"})
    assert response.status_code == 422
    assert quote in response.json()["detail"]


def test_되묻는_중에_문장으로_답해도_된다(client: TestClient) -> None:
    view = client.post("/api/drafts", json={}).json()
    said = slots()
    said["profile"]["capital_krw"] = {"quote": "300만원", "value": 3_000_000}
    use_llm(intent("포트폴리오생성"), said)
    path = f"/api/drafts/{view['draft']['draft_id']}/messages"
    draft = client.post(path, json={"text": "300만원이요"}).json()["draft"]
    assert draft["slots"]["capital_krw"]["value"] == 3_000_000
    assert [q["question_key"] for q in draft["questions"]] == ["rebalance"]


def test_조건과_금액을_직접_바꾼다(client: TestClient) -> None:
    draft_id = ready_draft(client)["draft"]["draft_id"]
    body = {
        "amounts": {
            "capital_krw": 1_000_000,
            "monthly_contribution_krw": 100_000,
            "monthly_contribution_day": 25,
        },
        "rebalance": {"condition": "주기", "cycle": "월", "day": 1},
    }
    path = f"/api/drafts/{draft_id}/conditions"
    view = client.put(path, json=body).json()
    slots_ = view["draft"]["slots"]
    assert slots_["monthly_contribution_krw"]["value"] == 100_000
    assert slots_["capital_krw"]["quote"] == "100만원"  # 안 바꾼 칸의 근거는 남는다
    assert view["rebalance_text"].startswith("매월 1일")

    body["rebalance"] = {"condition": "주기", "cycle": "분기", "day": 1}
    assert client.put(path, json=body).status_code == 422  # 시작 월이 없다


def test_확정한_전략을_고치면_새_버전이_된다(client: TestClient) -> None:
    base = confirmed(client)
    draft = client.post(f"{base}/edit").json()
    assert draft["base_revision"] == 1 and draft["draft"]["status"] == "확인대기"
    path = f"/api/drafts/{draft['draft']['draft_id']}/confirm"
    assert client.post(path, json={}).json()["revision"] == 2

    second, first = [s["strategy"] for s in client.get("/api/strategies").json()]
    assert (first["revision"], second["revision"]) == (1, 2)
    assert first["portfolio_id"] == second["portfolio_id"]
    assert first["name"] == second["name"] == "전략 1"
    assert second["prev_revision"] == 1 and second["origin"]["type"] == "직접수정"


def test_다른_사용자의_데이터에는_접근할_수_없다(
    client: TestClient, db: Session
) -> None:
    base = confirmed(client)
    draft_id = ready_draft(client)["draft"]["draft_id"]
    job_id = client.post(f"{base}/backtests", json={}).json()["id"]
    run_next(db)

    other = signed_up("b@example.com")
    assert other.get("/api/strategies").json() == []
    question = {"question_id": "q1", "value": "밴드"}
    blocked = [
        other.get(f"/api/drafts/{draft_id}"),
        other.post(f"/api/drafts/{draft_id}/answers", json=question),
        other.post(f"/api/drafts/{draft_id}/confirm", json={}),
        other.post(f"{base}/edit"),
        other.post(f"{base}/backtests", json={}),
        other.get(f"/api/backtests/{job_id}"),
        other.post(f"/api/backtests/{job_id}/approve"),
    ]
    assert [r.status_code for r in blocked] == [404] * len(blocked)


def test_실행할_수_없는_기간이면_이유를_남긴다(client: TestClient, db: Session) -> None:
    base = confirmed(client)
    body = {"start": "2022-02-01", "end": "2022-06-01"}  # 선정 기간(2년)이 모자란다
    job = client.post(f"{base}/backtests", json=body).json()
    run_next(db)
    failed = client.get(f"/api/backtests/{job['id']}").json()
    assert failed["status"] == "실패"
    # 언제부터 되는지와 그 이유를 함께 알린다
    assert "2024.01.01부터" in failed["error"] and "2년의 시세" in failed["error"]


def test_기간을_바꿔_돌린_결과를_나란히_볼_수_있다(
    client: TestClient, db: Session
) -> None:
    base = confirmed(client)
    periods = [("2024-03-04", "2024-12-30"), ("2025-01-02", "2025-12-30")]
    ids: list[int] = []
    for start, end in periods:
        body = {"start": start, "end": end}
        ids.append(client.post(f"{base}/backtests", json=body).json()["id"])
        run_next(db)
    view = client.get(f"/api/backtests/{ids[-1]}").json()
    assert (view["requested_start"], view["requested_end"]) == periods[1]
    assert [(r["start"], r["end"]) for r in view["runs"]] == periods[::-1]
    assert all(r["total_return"] is not None for r in view["runs"])
    assert view["runs"][0]["mdd"] == view["report"]["metrics"]["mdd"]


def test_앞뒤가_바뀐_기간은_이유를_알리고_받지_않는다(client: TestClient) -> None:
    body = {"start": "2025-05-01", "end": "2024-05-01"}
    response = client.post(f"{confirmed(client)}/backtests", json=body)
    assert response.status_code == 422
    assert "종료일보다 앞으로" in response.json()["detail"]


def test_반영하지_못한_말은_새로_고쳐도_남아_있다(client: TestClient) -> None:
    text = "수수료 싼 ETF로 100만원 투자할게요"
    view = client.post("/api/drafts", json={"text": text}).json()
    path = f"/api/drafts/{view['draft']['draft_id']}"
    assert "보수 자료가 없어" in client.get(path).json()["notices"][0]
    view = answer(client, view, "밴드")
    assert view["notices"]  # 되묻기에 답해도 남는다
    view = client.post(f"{path}/messages", json={"text": "금 10% 넣어줘"}).json()
    assert view["notices"] == []


def test_고를_수_있는_기간을_알려_준다(client: TestClient) -> None:
    market = client.get("/api/market").json()
    # 첫 시세에서 선정 기간 2년이 지난 날부터다
    assert market["backtest_from"] == "2024-01-01" and market["as_of"] == "2025-12-30"


def test_순위로_고른_근거가_응답에_담긴다(client: TestClient) -> None:
    text = "거래대금 높은 섹터 1개 넣고 100만원으로 해줘"
    view = client.post("/api/drafts", json={"text": text}).json()
    draft = answer(client, view, "밴드")["draft"]
    [ranked] = [h for h in draft["holdings"] if h["source"] == "순위선정"]
    shown = draft["construction"]
    assert [r["etf_code"] for r in shown["ranked"]] == [ranked["etf_code"]]
    assert "평균 거래대금이 큰" in shown["ranking_text"]
    assert draft["slots"]["ranking"]["quote"]


def test_워커가_다시_뜨면_실행_중이던_작업을_다시_한다(
    client: TestClient, db: Session
) -> None:
    client.post(f"{confirmed(client)}/backtests", json={})
    job = db.exec(select(BacktestJob)).one()
    job.status = JobStatus.RUNNING
    db.add(job)
    db.commit()
    assert not run_next(db)

    requeue_interrupted(db)
    assert run_next(db)
    db.refresh(job)
    assert job.status == JobStatus.DONE


def test_시세_상태를_알려_준다(client: TestClient) -> None:
    status = client.get("/api/market").json()
    assert status == {
        "as_of": "2025-12-30",
        "backtest_from": "2024-01-01",
        "etf_count": len(ETFS),
        "sample": True,
    }
