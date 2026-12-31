"""한국은행 금통위 통화정책방향 결정문. 받는 곳과 본문을 뽑는 규칙은 docs/market-data.md 결정문."""

import html
import io
import logging
import re
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import httpx
import olefile
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.market_data.sources import FetchError, SourceUnavailableError

logger = logging.getLogger(__name__)

BOK_URL = "https://www.bok.or.kr"
LIST_PATH = "/portal/singl/crncyPolicyDrcMtg/listYear.do"
FIRST_YEAR = 2006  # PDF가 회의마다 있는 첫 해
# 2008년 2월까지는 콜금리 목표가 정책금리였다. 표지와 본문에 한 번씩은 나온다
_POLICY_RATE = re.compile(r"기준금리|콜금리")

_ROW = re.compile(r'<th scope="row">\s*(\d+)월\s*(\d+)일.*?</td>', re.DOTALL)
_FILE = re.compile(
    r'<a href="(/portal/cmmn/file/fileDown\.do\?[^"]+)"\s+title="([^"]+)"'
)


@dataclass(frozen=True)
class Meeting:
    day: date
    files: dict[str, str]  # 확장자(pdf, hwp) → 주소
    title: str


@dataclass(frozen=True)
class Statement:
    day: date
    title: str
    text: str
    file_type: str  # 본문을 뽑은 파일(pdf, hwp)


class UnreadableError(Exception):
    """받은 파일에서 본문을 읽지 못했다. 그 회의만 건너뛴다."""


class BokStatementSource:
    name = "bok"

    def __init__(
        self,
        *,
        interval_seconds: float,
        timeout_seconds: float,
        max_retries: int,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        # 파일 링크는 만료 시간이 있는 임시 주소로 넘어간다
        self._client = client or httpx.Client(
            timeout=timeout_seconds, follow_redirects=True
        )
        self._interval = interval_seconds
        self._max_retries = max_retries
        self._sleep = sleep
        self._called = False

    def meetings(self, year: int) -> list[Meeting]:
        """그해에 결정문이 올라온 회의(날짜순). 앞으로 열릴 회의는 파일이 없어 빠진다."""
        page = self._get(
            LIST_PATH, {"mtgSe": "A", "menuNo": "200755", "pYear": str(year)}
        ).text
        if 'id="tableId"' not in page:
            raise SourceUnavailableError("한국은행 회의 목록의 형식이 예상과 다르다")
        found: list[Meeting] = []
        for row in _ROW.finditer(page):
            files = {
                title.rsplit(".", 1)[-1].lower(): (html.unescape(path), title)
                for path, title in _FILE.findall(row.group())
            }
            readable = {k: v for k, v in files.items() if k in ("pdf", "hwp")}
            if readable:
                title = html.unescape(next(iter(readable.values()))[1])
                found.append(
                    Meeting(
                        date(year, int(row.group(1)), int(row.group(2))),
                        {k: path for k, (path, _) in readable.items()},
                        title.rsplit(".", 1)[0],
                    )
                )
        return sorted(found, key=lambda m: m.day)

    def fetch_statement(self, meeting: Meeting) -> Statement:
        """HWP에서 본문을 뽑고, 읽지 못하면 PDF에서 뽑는다."""
        for kind, read in (("hwp", read_hwp), ("pdf", read_pdf)):
            if kind not in meeting.files:
                continue
            text = read(self._get(meeting.files[kind]).content)
            if text and _has_body(text):
                return Statement(meeting.day, meeting.title, text, kind)
        raise UnreadableError(f"{meeting.day} 결정문의 본문을 읽지 못했다")

    def _get(self, path: str, params: dict[str, str] | None = None) -> httpx.Response:
        if self._called:
            self._sleep(self._interval)
        self._called = True
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(BOK_URL + path, params=params)
            except httpx.TransportError as e:
                if attempt == self._max_retries:
                    raise FetchError(f"네트워크 오류: {type(e).__name__}") from None
                self._sleep(2**attempt)
                continue
            if response.status_code != 200:
                raise SourceUnavailableError(f"한국은행 HTTP {response.status_code}")
            return response
        raise AssertionError("unreachable")


def _has_body(text: str) -> bool:
    """정책금리를 두 번 넘게 말하는지. 글자가 깨졌거나 표지만 읽혔으면 거짓이다."""
    return len(_POLICY_RATE.findall(re.sub(r"\s+", "", text))) >= 2


def _clean(text: str) -> str:
    text = re.sub(r"[^\S\n]+", " ", text.replace("\r", "\n"))
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def read_pdf(content: bytes) -> str | None:
    try:
        pages = PdfReader(io.BytesIO(content)).pages
        return _clean("\n".join(p.extract_text() for p in pages))
    except (PyPdfError, ValueError, KeyError, TypeError) as e:
        logger.info("PDF를 읽지 못했다: %s", type(e).__name__)
        return None


_PARAGRAPH_TEXT = 67  # HWPTAG_PARA_TEXT
# 글자가 아닌 제어 문자 중 뒤에 7글자(14바이트)의 정보가 붙지 않는 것
_SHORT_CONTROLS = {0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31}


def read_hwp(content: bytes) -> str | None:
    """HWP 5 본문의 문단 글자."""
    try:
        with olefile.OleFileIO(io.BytesIO(content)) as ole:
            compressed = ole.openstream("FileHeader").read()[36] & 1
            sections = sorted(
                (e for e in ole.listdir() if e[0] == "BodyText"),
                key=lambda e: int(e[1].removeprefix("Section")),
            )
            paragraphs = [
                paragraph
                for entry in sections
                for paragraph in _hwp_paragraphs(
                    zlib.decompress(ole.openstream(entry).read(), -15)
                    if compressed
                    else ole.openstream(entry).read()
                )
            ]
    except (OSError, ValueError, IndexError, struct.error, zlib.error) as e:
        logger.info("HWP를 읽지 못했다: %s", type(e).__name__)
        return None
    return _clean("\n".join(paragraphs))


def _hwp_paragraphs(data: bytes) -> list[str]:
    found: list[str] = []
    at = 0
    while at + 4 <= len(data):
        (header,) = struct.unpack_from("<I", data, at)
        at += 4
        tag, size = header & 0x3FF, header >> 20
        if size == 0xFFF:
            (size,) = struct.unpack_from("<I", data, at)
            at += 4
        if tag == _PARAGRAPH_TEXT:
            found.append(_hwp_text(data[at : at + size]))
        at += size
    return found


def _hwp_text(data: bytes) -> str:
    codes = struct.unpack(f"<{len(data) // 2}H", data[: len(data) // 2 * 2])
    text: list[int] = []
    i = 0
    while i < len(codes):
        code = codes[i]
        if code >= 32:
            text.append(code)
        elif code in (9, 10, 13):
            text.append(32)
        i += 1 if code >= 32 or code in _SHORT_CONTROLS else 8
    return struct.pack(f"<{len(text)}H", *text).decode("utf-16-le", errors="ignore")
