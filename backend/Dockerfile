# 백엔드 이미지. API 서버, 예약 작업 워커, 백테스트 워커, 마이그레이션이 이 이미지 하나를 함께 쓴다.
# 어떤 프로세스로 띄울지는 deploy/compose.yaml의 command로 정한다.
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.13-slim AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /srv/backend
# 의존성이 그대로면 이 층을 다시 만들지 않는다
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM python:3.13-slim
ENV PATH="/srv/backend/.venv/bin:$PATH" PYTHONUNBUFFERED=1
RUN useradd --create-home app
WORKDIR /srv/backend
COPY --from=build /srv/backend/.venv .venv
COPY alembic.ini ./
COPY alembic alembic
COPY config config
COPY app app
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
