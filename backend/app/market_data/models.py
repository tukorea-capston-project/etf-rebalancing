"""시세·분배금·지표 DB 모델. 설계는 docs/market-data.md."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import BigInteger, DateTime, Numeric, String, Text, false
from sqlmodel import Field, SQLModel


class EtfDailyPrice(SQLModel, table=True):
    """ETF 일별 시세 (KRX ETF 일별매매정보). 종가가 있는 행만 저장한다."""

    __tablename__ = "etf_daily_price"  # pyright: ignore[reportAssignmentType]

    trade_date: date = Field(primary_key=True)  # BAS_DD
    code: str = Field(primary_key=True, max_length=6)  # ISU_CD
    name: str  # ISU_NM. 그날의 종목명
    close: int = Field(sa_type=BigInteger)  # TDD_CLSPRC
    change: int | None = Field(default=None, sa_type=BigInteger)  # CMPPREVDD_PRC
    change_rate: Decimal | None = Field(default=None, sa_type=Numeric)  # FLUC_RT
    nav: Decimal | None = Field(default=None, sa_type=Numeric)  # NAV
    open: int | None = Field(default=None, sa_type=BigInteger)  # TDD_OPNPRC
    high: int | None = Field(default=None, sa_type=BigInteger)  # TDD_HGPRC
    low: int | None = Field(default=None, sa_type=BigInteger)  # TDD_LWPRC
    volume: int | None = Field(default=None, sa_type=BigInteger)  # ACC_TRDVOL
    trade_value: int | None = Field(default=None, sa_type=BigInteger)  # ACC_TRDVAL
    market_cap: int | None = Field(default=None, sa_type=BigInteger)  # MKTCAP
    # INVSTASST_NETASST_TOTAMT. 하루 늦게 나와 가장 최근 영업일은 비어 있을 수 있다
    net_assets: int | None = Field(default=None, sa_type=BigInteger)
    listed_shares: int | None = Field(default=None, sa_type=BigInteger)  # LIST_SHRS
    index_name: str | None = None  # IDX_IND_NM
    index_close: Decimal | None = Field(default=None, sa_type=Numeric)  # OBJ_STKPRC_IDX
    index_change: Decimal | None = Field(default=None, sa_type=Numeric)  # CMPPREVDD_IDX
    # FLUC_RT_IDX
    index_change_rate: Decimal | None = Field(default=None, sa_type=Numeric)


class CollectionStatus(StrEnum):
    BUSINESS_DAY = "business_day"  # 종가 있는 행이 왔다
    HOLIDAY = "holiday"  # 종가가 모두 빈 행이 왔거나, 유예 기간이 지난 날짜의 빈 목록
    PENDING = "pending"  # 유예 기간 안의 빈 목록. 아직 제공 전일 수 있어 다시 호출한다
    FAILED = "failed"  # 오류. 다시 호출한다


class PriceCollectionLog(SQLModel, table=True):
    """날짜별 KRX 시세 수집 이력. 영업일 행은 과거 영업일 달력으로도 쓴다."""

    __tablename__ = "price_collection_log"  # pyright: ignore[reportAssignmentType]

    trade_date: date = Field(primary_key=True)
    status: CollectionStatus = Field(sa_type=String)
    saved_rows: int | None = None  # 그날 저장된 ETF 행 수 (영업일만)
    error: str | None = None  # 실패 사유 (실패만)
    checked_at: datetime = Field(sa_type=DateTime(timezone=True))  # 마지막 호출 시각
    # 그날 응답의 ETF 전체를 순자산총액까지 저장했는지 (영업일만). 거짓인 영업일은 다시 받아
    # 빠진 행과 순자산총액을 채운다.
    all_etfs_saved: bool = Field(
        default=False, sa_column_kwargs={"server_default": false()}
    )


class KrxCallCount(SQLModel, table=True):
    """하루에 쓴 KRX 호출 수(KST 날짜). 여러 번 실행해도 하루 한도를 넘지 않게 센다."""

    __tablename__ = "krx_call_count"  # pyright: ignore[reportAssignmentType]

    day: date = Field(primary_key=True)
    calls: int


class DistributionSource(StrEnum):
    YFINANCE = "yfinance"
    KRX = "krx"  # KRX 기준가가 전일 종가보다 낮아진 금액
    OVERRIDE = "override"  # 보정 YAML


class EtfDistribution(SQLModel, table=True):
    """ETF 분배금. yfinance 값에 KRX 기준가와 보정 YAML을 적용한 최종값이다. 2010-01-01 이후만 저장한다."""

    __tablename__ = "etf_distribution"  # pyright: ignore[reportAssignmentType]

    code: str = Field(primary_key=True, max_length=6)
    ex_date: date = Field(primary_key=True)  # 분배락일
    amount: Decimal = Field(sa_type=Numeric)  # 주당 분배금(세전, 원)
    source: DistributionSource = Field(sa_type=String)


class IndicatorValue(SQLModel, table=True):
    """금리·지수 같은 날짜별 값. 이미 저장한 값과 발표 시각은 덮어쓰지 않는다."""

    __tablename__ = "indicator_value"  # pyright: ignore[reportAssignmentType]

    indicator_id: str = Field(primary_key=True, max_length=50)
    period: date = Field(primary_key=True)  # 기준일
    value: Decimal = Field(sa_type=Numeric)
    source: str
    released_at: datetime = Field(sa_type=DateTime(timezone=True))
    fetched_at: datetime = Field(sa_type=DateTime(timezone=True))


class PolicyStatement(SQLModel, table=True):
    """금통위 통화정책방향 결정문. 정책 방향은 app/macro/statements.py가 정한다."""

    __tablename__ = "policy_statement"  # pyright: ignore[reportAssignmentType]

    meeting_date: date = Field(primary_key=True)
    title: str
    text: str = Field(sa_type=Text)  # 표지를 포함해 파일에서 뽑은 글자
    file_type: str  # 본문을 뽑은 파일(pdf, hwp)
    released_at: datetime = Field(sa_type=DateTime(timezone=True))
    fetched_at: datetime = Field(sa_type=DateTime(timezone=True))
