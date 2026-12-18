.PHONY: setup start test lint

setup:
	uv sync --locked

start:
	uv run --no-sync python -m incident_agent

test:
	uv run --no-sync python -m pytest

lint:
	uv run --no-sync ruff check .
