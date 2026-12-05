# One image, run as the web view, the tool interface, or the worker (STACK 10).

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 UV_NO_CACHE=1
WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY aletheia ./aletheia
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
# /app is the working directory; the agent runners keep state under .aletheia/ there.
RUN useradd --system --uid 10001 --home-dir /app --create-home aletheia
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
USER aletheia
EXPOSE 8080 8000
ENTRYPOINT ["aletheia"]
CMD ["web", "--host", "0.0.0.0", "--port", "8080"]
