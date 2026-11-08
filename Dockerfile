# The experiment environment. Holds dependencies only: secret_filter/ is bind-mounted at
# run time, so editing the harness never rebuilds the image. Debian rather than Alpine
# because the pinned wheels are manylinux, and musl would compile pydantic-core from source.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /usr/local/bin/uv

# Outside /harness so a bind mount over the code can never shadow the interpreter.
ENV UV_PROJECT_ENVIRONMENT=/venv
ENV PATH="/venv/bin:$PATH"
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /harness
COPY pyproject.toml uv.lock ./
# --no-install-project: the project itself arrives as a mount, not a wheel.
RUN uv sync --frozen --no-install-project --no-dev

CMD ["python", "-m", "secret_filter.cli", "--help"]
