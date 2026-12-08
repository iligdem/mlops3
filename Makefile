SHELL := /bin/bash
COMPOSE := docker compose -f compose.yaml
PY := python3
VENV := .venv
PYBIN := $(VENV)/bin/python

.PHONY: help up health seed test gate metrics eval load down clean dev-install migrate index

help:
	@echo "make up | health | seed | test | gate | metrics | eval CONFIG=baseline | load CONFIG=baseline CONCURRENCY=4 | down | clean"

up:
	$(COMPOSE) up -d --build
	$(COMPOSE) ps

health:
	$(PYBIN) -c "import sys; sys.path.insert(0,'scripts'); import health; health.main('$(CONFIG)')" CONFIG=$(CONFIG)

seed:
	$(PYBIN) -c "import sys; sys.path.insert(0,'scripts'); import seed; seed.main()"

test:
	$(PYBIN) -m pytest -q tests

gate:
	$(PYBIN) -c "import sys; sys.path.insert(0,'scripts'); import gate; gate.main()"

metrics:
	$(PYBIN) -c "import sys; sys.path.insert(0,'scripts'); import metrics; metrics.main()"

eval:
	$(PYBIN) -c "import sys; sys.path.insert(0,'scripts'); import run_eval; run_eval.main('$(CONFIG)')"

load:
	$(PYBIN) -c "import sys; sys.path.insert(0,'scripts'); import load; load.main('$(CONFIG)', int('$(CONCURRENCY)'))"

down:
	$(COMPOSE) stop

clean:
	@echo "Removing this project's volumes only (pgdata). Dialogs and tickets will be lost."
	$(COMPOSE) down -v

dev-install:
	$(PY) -m venv $(VENV)
	$(PYBIN) -m pip install -U pip
	$(PYBIN) -m pip install -r requirements.txt
	$(PYBIN) -m pip install pytest
