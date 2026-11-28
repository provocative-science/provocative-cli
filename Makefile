PY ?= .venv/bin/python

.PHONY: test lint zipapp clean

test:
	$(PY) -m pytest

lint:
	$(PY) -m ruff check src tests

# Single-file build: runs anywhere with python3 >= 3.8, no install needed.
zipapp:
	$(PY) tools/build_zipapp.py dist/provocative.pyz

clean:
	rm -rf build dist .pytest_cache .ruff_cache src/*.egg-info
