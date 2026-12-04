# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/chethankailash/tubekiroku" \
      org.opencontainers.image.description="Self-hosted MCP server for YouTube transcripts" \
      org.opencontainers.image.licenses="MIT" \
      io.modelcontextprotocol.server.name="io.github.chethankailash/tubekiroku"
RUN useradd --create-home --uid 10001 tubekiroku && mkdir /data && chown tubekiroku:tubekiroku /data
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TUBEKIROKU_DATA_DIR=/data \
    TUBEKIROKU_TRANSPORT=http \
    TUBEKIROKU_HOST=0.0.0.0 \
    TUBEKIROKU_IN_CONTAINER=1
USER tubekiroku
VOLUME /data
EXPOSE 8000 8001
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import sys,urllib.request; sys.exit(urllib.request.urlopen('http://localhost:8000/healthz', timeout=4).status != 200)" || exit 1
ENTRYPOINT ["tubekiroku"]
