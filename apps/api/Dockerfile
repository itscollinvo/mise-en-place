FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# ffmpeg converts downloaded audio for Tier 2 transcription.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" WHISPER_MODEL_DIR=/var/cache/whisper

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --extra whisper

COPY src ./src
RUN uv sync --frozen --no-dev --extra whisper

EXPOSE 8000
CMD ["uvicorn", "mise.main:app", "--host", "0.0.0.0", "--port", "8000"]
