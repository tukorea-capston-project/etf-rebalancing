"""시세·분배금·국면 지표 수집 명령. `backend/`에서 `uv run python -m app.market_data`로 실행한다.

서비스 DB에는 한 곳(담당 팀원)에서만 실행한다. 여러 곳에서 동시에 실행하지 않는다.
"""

import argparse
import logging
import sys

from sqlmodel import Session

from app.core.config import Settings, get_settings
from app.core.db import get_engine
from app.market_data.service import Sources, run_collection
from app.market_data.sources import CollectionReport


def _print_report(report: CollectionReport) -> None:
    statuses = ", ".join(f"{s.value} {n}" for s, n in sorted(report.statuses.items()))
    print(f"KRX 호출: {report.krx_calls}회 ({statuses or '수집할 날짜 없음'})")
    print(f"저장한 시세 행: {report.saved_rows}")
    if report.refilled_days:
        print(f"ETF 전체를 다시 받아 채운 영업일: {report.refilled_days}")
    if report.stopped_reason:
        print(f"시세 수집 중단: {report.stopped_reason}")
    print(f"분배금 갱신 ETF: {report.distribution_codes_updated}")
    print(f"저장한 지표 값: {report.indicator_rows}")
    print(f"저장한 금통위 결정문: {report.statements}")
    for warning in report.warnings:
        print(f"경고: {warning}")


def main(settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.market_data",
        description=(
            "KRX 시세·VKOSPI, yfinance 미국 지표·분배금, ECOS 금리·환율, "
            "금융투자협회 통계, 금통위 결정문을 수집해 DB에 저장한다. 빠진 날짜만 이어서 받는다."
        ),
    )
    parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    # 요청마다 찍히는 httpx 로그는 끈다. 진행 상황은 100일마다 따로 남긴다.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    settings = settings or get_settings()
    sources = Sources.from_settings(settings)
    print(
        f"DB: {settings.postgres_host}:{settings.postgres_port}/{settings.postgres_db}"
    )
    with Session(get_engine()) as session:
        report = run_collection(session, sources, settings)
    _print_report(report)
    # 실패·경고가 있으면 1로 끝내 스크립트나 워커가 알 수 있게 한다.
    return 1 if report.has_problems else 0


if __name__ == "__main__":
    sys.exit(main())
