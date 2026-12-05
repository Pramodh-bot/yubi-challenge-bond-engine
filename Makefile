# One-command entry points. `make run` is the graded end-to-end demo.
UV ?= uv
PY := $(UV) run --frozen python

.PHONY: install test test-fast run bench docker-build docker-run clean

install:
	$(UV) sync --frozen

test: install
	$(PY) -m pytest

test-fast: install
	$(PY) -m pytest -m "not slow"

run: install
	$(PY) -m bondengine.cli demo --out data/samples

bench: install
	$(PY) bench/bench.py

docker-build:
	docker build -t bondengine:latest .

docker-run: docker-build
	docker run --rm bondengine:latest

clean:
	rm -rf .pytest_cache .hypothesis data/samples/*.csv data/samples/*.json
