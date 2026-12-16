# Build the venv with uv, then copy just the venv into a clean runtime image.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, without the project, so this layer survives every change
# to src/ - the langchain/deepagents tree is slow to resolve and install.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

COPY README.md ./
COPY src/ ./src/
# --no-editable matters: an editable install leaves the venv pointing at /app/src,
# which does not exist in the runtime stage, and the app fails on import there
# rather than here.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable


FROM python:3.12-slim-bookworm

RUN useradd --create-home --uid 10001 app
WORKDIR /app

COPY --from=build --chown=app:app /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER app
EXPOSE 8080

# --workers 1 is not a tuning choice: the job registry is an in-process dict, so
# a second worker would answer status polls for jobs it has never heard of.
#
# --forwarded-allow-ips "*": Fly's proxy is the only thing that can reach this
# port, so its X-Forwarded-For is trustworthy. Without it uvicorn trusts only
# 127.0.0.1 and the access log shows the proxy's 172.16.x.x for every request.
CMD ["uvicorn", "contract_review.web.app:app", \
     "--host", "0.0.0.0", "--port", "8080", "--workers", "1", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
