"""금통위 결정문 수집 테스트. 규칙은 docs/market-data.md 결정문. 한국은행을 부르지 않는다."""

import struct
from datetime import UTC, date, datetime, time

import httpx
import pytest
from sqlmodel import Session, select

from app.core.clock import KST
from app.market_data import bok
from app.market_data.bok import (
    BokStatementSource,
    Meeting,
    Statement,
    UnreadableError,
    read_hwp,
    read_pdf,
)
from app.market_data.models import PolicyStatement
from app.market_data.sources import CollectionReport, FetchError, SourceUnavailableError
from app.market_data.statements import collect_statements

TODAY = date(2008, 12, 31)


def row(day: str, *files: tuple[int, str]) -> str:
    links = "".join(
        f'<li><a href="/portal/cmmn/file/fileDown.do?menuNo=200755&amp;atchFileId=a'
        f'&amp;fileSn={n}" title="{title}" class="i-download">{title}</a></li>'
        for n, title in files
    )
    minutes = '<a href="/portal/cmmn/file/fileDown.do?atchFileId=b" title="의사록.pdf">'
    return f'<tr> <th scope="row">{day}</th> <td>{links}</td> <td>{minutes}</td> </tr>'


PAGE = (
    '<table id="tableId">'
    + row("10월 27일(월)", (1, "기준금리 인하(2008. 10. 27).hwp"), (2, "인하.pdf"))
    + row("10월 09일(목)", (1, "통화정책방향.hwp"), (2, "통화정책방향.pdf"))
    + row("12월 31일(수)")
    + "</table>"
)


def source(respond) -> BokStatementSource:
    client = httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True)
    return BokStatementSource(
        interval_seconds=0,
        timeout_seconds=1,
        max_retries=1,
        client=client,
        sleep=lambda _: None,
    )


def test_회의마다_결정문_파일만_고르고_파일이_없는_회의는_뺀다() -> None:
    found = source(lambda _: httpx.Response(200, text=PAGE)).meetings(2008)
    assert [m.day for m in found] == [date(2008, 10, 9), date(2008, 10, 27)]
    assert found[0].files["pdf"].endswith("menuNo=200755&atchFileId=a&fileSn=2")
    assert found[1].title == "기준금리 인하(2008. 10. 27)"


def test_HWP를_읽지_못하면_PDF에서_읽는다(monkeypatch: pytest.MonkeyPatch) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.bok.or.kr":  # 임시 주소로 넘긴다
            return httpx.Response(302, headers={"location": "https://cdn.test/f"})
        return httpx.Response(200, content=b"file")

    meeting = Meeting(TODAY, {"pdf": "/a", "hwp": "/b"}, "통화정책방향")
    monkeypatch.setattr(bok, "read_hwp", lambda _: None)
    monkeypatch.setattr(bok, "read_pdf", lambda _: "콜금리 유지\n본문 콜\n금리 유지")
    assert source(respond).fetch_statement(meeting).file_type == "pdf"
    monkeypatch.setattr(bok, "read_pdf", lambda _: "표지에만 기준금리")
    with pytest.raises(UnreadableError):
        source(respond).fetch_statement(meeting)


def test_형식이_바뀌거나_오류_응답이면_멈춘다() -> None:
    for response in (httpx.Response(200, text="점검 중"), httpx.Response(503)):
        with pytest.raises(SourceUnavailableError):
            source(lambda _, r=response: r).meetings(2008)


def test_망가진_파일은_None이다() -> None:
    assert read_pdf(b"not a pdf") is None
    assert read_hwp(b"not a hwp") is None


def test_HWP_제어_문자를_걸러_낸다() -> None:
    codes = [2, *([0x4141] * 7), *map(ord, "기준"), 13, 9, *([0x4242] * 7), ord("금")]
    data = struct.pack(f"<{len(codes)}H", *codes)
    record = struct.pack("<I", 67 | (len(data) << 20)) + data
    other = struct.pack("<I", 66 | (4 << 20)) + b"\0" * 4
    [text] = bok._hwp_paragraphs(other + record)
    assert text.split() == ["기준", "금"]


class FakeBok:
    def __init__(self, days: list[date], broken: date | None = None) -> None:
        self.days = days
        self.broken = broken
        self.years: list[int] = []

    def meetings(self, year: int) -> list[Meeting]:
        self.years.append(year)
        return [Meeting(d, {}, "통화정책방향") for d in self.days if d.year == year]

    def fetch_statement(self, meeting: Meeting) -> Statement:
        if meeting.day == self.broken:
            raise FetchError("끊김")
        return Statement(meeting.day, meeting.title, "기준금리 유지", "pdf")


def stored(db: Session) -> list[PolicyStatement]:
    return list(db.exec(select(PolicyStatement).order_by("meeting_date")))


def test_끊기면_멈추고_다음에_이어서_받는다(db: Session) -> None:
    days = [date(2006, 1, 12), date(2007, 1, 11), date(2008, 1, 10)]
    report = CollectionReport()
    collect_statements(db, FakeBok(days, broken=days[1]), TODAY, report)
    assert [s.meeting_date for s in stored(db)] == days[:1]
    assert report.statements == 1 and "끊김" in report.warnings[0]
    again = FakeBok(days)
    collect_statements(db, again, TODAY, CollectionReport())
    assert again.years == [2006, 2007, 2008]
    assert [s.meeting_date for s in stored(db)] == days


def test_금리_결정을_뽑지_못하면_저장하고_경고한다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeBok([date(2008, 3, 7)])
    odd = Statement(date(2008, 3, 7), "통화정책방향", "정책금리를 바꾸는 글", "pdf")
    monkeypatch.setattr(fake, "fetch_statement", lambda _: odd)
    report = CollectionReport()
    collect_statements(db, fake, TODAY, report)
    assert report.statements == 1 and "뽑지 못해" in report.warnings[0]


def test_과거는_회의일_18시_새_결정문은_받은_때부터_안다(db: Session) -> None:
    today = datetime.now(KST).date()
    collect_statements(db, FakeBok([date(2008, 1, 10)]), TODAY, CollectionReport())
    first = stored(db)[0]
    assert first.released_at == datetime.combine(first.meeting_date, time(18), KST)
    first.fetched_at = datetime(2008, 1, 10, 12, tzinfo=UTC)
    db.add(first)
    db.commit()
    collect_statements(db, FakeBok([date(2024, 1, 11)]), today, CollectionReport())
    new = stored(db)[-1]
    assert new.released_at == new.fetched_at
