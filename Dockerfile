# One image, run as the web view, the tool interface, the worker, or the
# agents loop (STACK 10).

# Claude Code, for `run-jobs --backend claude-code`. Build with
# --build-arg CLAUDE_CODE=0 to leave it out. npm only fetches its native
# binary, so the image gets that binary and not Node.
ARG CLAUDE_CODE=1

FROM node:22-slim AS claude-1
RUN npm install -g @anthropic-ai/claude-code@2 \
    && mkdir /out && cp -L "$(npm root -g)/@anthropic-ai/claude-code/bin/claude.exe" /out/claude

FROM python:3.13-slim AS claude-0
RUN mkdir /out

FROM claude-${CLAUDE_CODE} AS claude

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
COPY --from=claude /out/ /usr/local/bin/
# The image is rebuilt to update it; Claude Code does not update itself.
ENV DISABLE_AUTOUPDATER=1
# /app is the working directory and the home directory; the agent runners keep
# state under .aletheia/ there and Claude Code under .claude/.
RUN useradd --system --uid 10001 --home-dir /app --create-home aletheia
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
USER aletheia
# A volume mounted here starts with this owner (compose's `agents`).
RUN mkdir .aletheia
EXPOSE 8080 8000
ENTRYPOINT ["aletheia"]
CMD ["web", "--host", "0.0.0.0", "--port", "8080"]
