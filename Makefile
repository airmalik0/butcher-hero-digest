PY ?= $(shell [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3)
PORT ?= 8000

.PHONY: install run record demo demo-build serve render test lint docker

install:            ## create .venv and install dependencies
	python3.12 -m venv .venv || python3 -m venv .venv
	.venv/bin/pip install -q -e '.[dev]'

run:                ## live run: collect today's publications, summarize, rebuild data/ and site/
	$(PY) -m digest run

record:             ## live run that also saves every source and AI answer to fixtures/ (refreshes the demo data)
	$(PY) -m digest record

demo:               ## no keys, no network: replay saved answers into ./demo and serve http://localhost:$(PORT)
	@[ -x .venv/bin/python ] || $(MAKE) install
	$(PY) -m digest demo --port $(PORT)

demo-build:         ## build the demo site without serving it
	$(PY) -m digest demo --no-serve

render:             ## rebuild site/ from data/issues
	$(PY) -m digest render

serve:              ## serve site/
	$(PY) -m digest serve --port $(PORT)

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

docker:
	docker compose up --build
