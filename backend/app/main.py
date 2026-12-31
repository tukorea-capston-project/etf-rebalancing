from collections.abc import Awaitable, Callable

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.auth.router import DbSession
from app.auth.router import router as auth_router
from app.backtest.jobs import ApprovalError
from app.backtest.router import router as backtest_router
from app.core.config import get_settings
from app.core.crypto import CryptoError
from app.core.llm import LlmError
from app.core.messages import InputError
from app.macro.router import router as macro_router
from app.market_data.cache import NoPriceDataError
from app.market_data.calendar import CalendarError
from app.market_data.router import router as market_router
from app.strategy.draft import DraftError
from app.strategy.router import router as strategy_router
from app.strategy.service import NotFoundError, QuestionOnlyError
from app.trading.broker import BrokerError
from app.trading.credentials import CredentialError
from app.trading.router import router as trading_router
from app.trading.service import ConfirmationError, OperationError

# 시작 시 설정을 읽어, 실전 스위치와 암호화 마스터키 설정이 맞지 않으면 여기서 바로 실패한다.
get_settings()

app = FastAPI(title="ETF 리밸런싱 시스템")

api = APIRouter(prefix="/api")
for router in (
    auth_router,
    market_router,
    strategy_router,
    backtest_router,
    macro_router,
    trading_router,
):
    api.include_router(router)
app.include_router(api)

# 메시지를 그대로 사용자에게 보여 줄 수 있는 오류
_STATUS: dict[type[Exception], int] = {
    DraftError: 422,
    ApprovalError: 409,
    LlmError: 503,
    NoPriceDataError: 503,
    OperationError: 409,
    CredentialError: 409,
    BrokerError: 502,
    CryptoError: 503,
    CalendarError: 503,
}


def _show_message(_: Request, e: Exception) -> JSONResponse:
    status = next(code for kind, code in _STATUS.items() if isinstance(e, kind))
    # 확인을 받으면 되는 요청인지 화면이 구분할 수 있게 한다
    needs = {"needs_confirmation": True} if isinstance(e, ConfirmationError) else {}
    # 만들 내용 없이 질문만 있으면 화면이 질문으로 다시 보낸다
    question = {"question": True} if isinstance(e, QuestionOnlyError) else {}
    return JSONResponse({"detail": str(e), **needs, **question}, status)


for error in _STATUS:
    app.add_exception_handler(error, _show_message)


@app.exception_handler(NotFoundError)
def _not_found(_: Request, e: NotFoundError) -> JSONResponse:
    return JSONResponse({"detail": "찾을 수 없습니다."}, 404)


@app.exception_handler(RequestValidationError)
def _invalid(_: Request, e: RequestValidationError) -> JSONResponse:
    # 기본 응답은 입력값(비밀번호 포함)을 그대로 돌려주므로 어느 칸인지와 이유만 남긴다
    fields = [
        {"field": ".".join(str(x) for x in err["loc"][1:]), "message": err["msg"]}
        for err in e.errors()
    ]
    ours = [
        str(cause)
        for err in e.errors()
        if isinstance(cause := err.get("ctx", {}).get("error"), InputError)
    ]
    detail = " ".join(ours) or "입력한 값을 확인해 주세요."
    return JSONResponse({"detail": detail, "fields": fields}, 422)


@app.middleware("http")
async def _block_cross_site(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """다른 사이트가 사용자의 쿠키로 보내는 요청을 막는다(CSRF). 쿠키의 SameSite와 함께 쓴다."""
    site = request.headers.get("sec-fetch-site")
    if request.method not in ("GET", "HEAD", "OPTIONS") and site not in (
        None,
        "same-origin",
        "none",
    ):
        return JSONResponse({"detail": "허용하지 않는 요청입니다."}, 403)
    return await call_next(request)


@app.get("/health")
def health(session: DbSession) -> dict[str, str]:
    """배포할 때 새 컨테이너가 DB까지 쓸 수 있는지 본다. 밖에서는 보이지 않는다."""
    session.execute(text("SELECT 1"))
    return {"status": "ok"}
