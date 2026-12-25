FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    LOG_TO_FILE=false \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY prompt.txt README.md LICENSE ./
RUN uv sync --frozen --no-dev

CMD ["uv", "run", "--frozen", "--no-sync", "-m", "kokuchi.bot"]
