FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --compile-bytecode

FROM python:3.13-slim
RUN useradd --uid 10001 --no-create-home orderbot \
  && install --directory --owner=orderbot /data
WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY config ./config
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 ORDERBOT_DB=/data/orderbot.db
USER orderbot
VOLUME /data
ENTRYPOINT ["orderbot"]
CMD ["run"]
