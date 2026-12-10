FROM ghcr.io/astral-sh/uv:0.13.13-python3.13-trixie-slim

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
COPY tests ./tests
RUN uv sync --locked
CMD ["uv", "run", "--locked", "pytest", "tests", "-q"]
