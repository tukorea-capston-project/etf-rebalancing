"""애플리케이션 설정. 저장소 루트의 .env에서 읽는다."""

from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

# backend/app/core/config.py 기준으로 저장소 루트
ROOT_DIR = Path(__file__).resolve().parents[3]


# 자기 PC의 DB(compose.yaml). 서비스 DB는 15432다
TEST_DB_PORT = 15433
LOCAL_DB_PORT = 15434


class KisMode(StrEnum):
    """KIS 주문 모드. 사용자마다 하나를 고른다."""

    MOCK = "mock"
    REAL = "real"


@dataclass(frozen=True)
class KisEndpoints:
    rest_url: str
    ws_url: str


# KIS 주소는 이 두 개만 쓴다. 설정값(.env)으로 주소를 받지 않는다.
KIS_ENDPOINTS: dict[KisMode, KisEndpoints] = {
    KisMode.MOCK: KisEndpoints(
        rest_url="https://openapivts.koreainvestment.com:29443",
        ws_url="ws://ops.koreainvestment.com:31000",
    ),
    KisMode.REAL: KisEndpoints(
        rest_url="https://openapi.koreainvestment.com:9443",
        ws_url="ws://ops.koreainvestment.com:21000",
    ),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # PostgreSQL. compose.yaml과 같은 .env 값을 쓴다. 비밀번호는 POSTGRES_PASSWORD 한 곳에만 둔다.
    postgres_user: str = "capston"
    postgres_password: SecretStr
    postgres_db: str = "capston"
    postgres_host: str = "localhost"
    # 개발 DB 포트. 테스트 실행 시에는 conftest.py가 15433(테스트 DB)으로 바꾼다.
    postgres_port: int = 15432

    # 서버 실전 스위치. false면 실전 주문을 보내지 않고 실전 전환도 막는다. AWS 서버에서만 켠다.
    real_trading_enabled: bool = False

    # 워커를 서비스 DB에 붙여 실행할 수 있는지. EC2에서만 켠다(docs/architecture.md).
    worker_enabled: bool = False

    # KIS 자격 증명 암호화 마스터키. KIS 앱키·계좌는 .env가 아니라 사용자별로 DB에 암호화해 저장한다.
    # local: 팀원 PC(개발·테스트), kms: AWS 서버
    credential_key_provider: Literal["local", "kms"] = "local"
    credential_local_key: SecretStr = SecretStr("")
    kms_key_id: str = ""

    # LLM(Ollama). 주소는 .env의 OLLAMA_BASE_URL 하나로 정한다(docs/infra.md LLM).
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3.5:9b"
    # CloudFront 오리진 응답 타임아웃(30초)보다 짧아야 한다. 값은 잠정이다.
    ollama_timeout_seconds: float = 25

    # 알림 이메일(SMTP). SMTP_HOST를 비우면 보내지 않고 화면에서만 볼 수 있다
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""

    # KRX Open API
    krx_api_key: str = ""
    # 한국은행 ECOS. 없으면 CD금리를 받지 않는다
    ecos_api_key: str = ""
    # 공공데이터포털 금융투자협회종합통계정보. 없으면 신용융자 잔고·투자자예탁금을 받지 않는다
    kofia_api_key: str = ""

    # 시세·분배금 수집 (docs/market-data.md)
    krx_request_interval_seconds: float = 0.5  # KRX 호출 간격
    # 한 번 실행할 때의 최대 KRX 호출 수 (인증키당 하루 한도 10,000)
    krx_max_calls_per_run: int = 9000
    # 하루 동안 여러 번 실행해도 넘지 않을 호출 수
    krx_max_calls_per_day: int = 9500
    # 이 기간(일) 안의 빈 목록은 휴장일로 확정하지 않고 대기로 둔다
    krx_pending_days: int = 14
    # 네트워크 오류(연결 실패·타임아웃)에만 적용한다. KRX 오류 응답은 재시도하지 않는다.
    market_data_timeout_seconds: float = 30
    bok_request_interval_seconds: float = 1  # 한국은행 홈페이지 호출 간격
    market_data_max_retries: int = 3  # 1·2·4초 간격으로 다시 시도

    @property
    def database_url(self) -> str:
        """SQLAlchemy 접속 주소. 비밀번호의 특수문자는 자동으로 인코딩된다."""
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    @model_validator(mode="after")
    def _check_together(self) -> Self:
        if self.credential_key_provider == "kms" and not self.kms_key_id:
            raise ValueError("CREDENTIAL_KEY_PROVIDER=kms이면 KMS_KEY_ID가 필요하다")
        if self.smtp_host and not self.smtp_from:
            raise ValueError("SMTP_HOST를 쓰려면 SMTP_FROM(보내는 주소)이 필요하다")
        if self.real_trading_enabled and self.credential_key_provider != "kms":
            raise ValueError(
                "REAL_TRADING_ENABLED=true는 CREDENTIAL_KEY_PROVIDER=kms일 때만 허용한다"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # 값은 .env/환경변수에서 채워진다
