FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /uvx /bin/

WORKDIR /app
COPY pyproject.toml ./pyproject.toml
COPY uv.lock ./uv.lock
COPY README.md ./README.md
COPY src ./src
COPY examples ./examples
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"
RUN useradd --create-home --uid 10001 appuser
RUN mkdir /data && chown appuser /data
USER appuser

EXPOSE 8000

# No network and no key at run time: the scoring reads only the invented cases and prints its report.
CMD ["python3", "-m", "denial_appeals.eval.score", "--answers", "examples/synthetic/answers.jsonl", "--labels", "examples/synthetic/labels.jsonl", "--history", "examples/synthetic/history.jsonl", "--out", "/tmp/score"]
