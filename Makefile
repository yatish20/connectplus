# Shortcuts for macOS/Linux. Every target calls scripts/dev.py, which also runs on
# Windows:  python scripts/dev.py <target>
PY ?= python3
DEV = $(PY) scripts/dev.py

.PHONY: help setup install up up-full infra down nuke logs ps test test-pg lint fmt ci web smoke

help:    ; @$(DEV) -h
setup:   ; $(DEV) setup
install: ; $(DEV) install
up:      ; $(DEV) up
up-full: ; $(DEV) up --full
infra:   ; $(DEV) infra
down:    ; $(DEV) down
nuke:    ; $(DEV) nuke
logs:    ; $(DEV) logs $(s)
ps:      ; $(DEV) ps
test:    ; $(DEV) test
test-pg: ; $(DEV) test --pg
lint:    ; $(DEV) lint
fmt:     ; $(DEV) fmt
ci:      ; $(DEV) ci
web:     ; $(DEV) web
smoke:   ; $(DEV) smoke
