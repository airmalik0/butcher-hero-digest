PY := .venv/bin/python
PORT ?= 8000

.PHONY: install run record demo demo-build serve render summarize test lint docker

$(PY):              # virtualenv on Python 3.12+ (no 3.12 on the machine -> use `docker compose up`)
	python3.12 -m venv .venv 2>/dev/null || python3 -m venv .venv
	@$(PY) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "Python 3.12+ is required: install it or run docker compose up")' || { rm -rf .venv; exit 1; }
	$(PY) -m pip install -q -e '.[dev]'

install: $(PY)      ## create .venv and install dependencies

run: $(PY)          ## live run: collect today's publications, summarize, rebuild data/ and site/
	$(PY) -m digest run

record: $(PY)       ## live run that also saves every source and AI answer to fixtures/ (refreshes the demo data)
	$(PY) -m digest record

summarize: $(PY)    ## only the AI step for cards left pending (quota ran out, provider was down)
	$(PY) -m digest summarize

demo: $(PY)         ## no keys, no network: replay saved answers into ./demo and serve http://localhost:$(PORT)
	$(PY) -m digest demo --port $(PORT)

demo-build: $(PY)   ## build the demo site without serving it
	$(PY) -m digest demo --no-serve

render: $(PY)       ## rebuild site/ from data/issues
	$(PY) -m digest render

serve: $(PY)        ## serve site/
	$(PY) -m digest serve --port $(PORT)

test: $(PY)
	$(PY) -m pytest -q

lint: $(PY)
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

docker:
	docker compose up --build
