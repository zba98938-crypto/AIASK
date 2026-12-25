# AKShare MCP Makefile

PY ?= /opt/miniconda3/envs/aiask/bin/python

.PHONY: help install lint format tool-registry tool-description-audit incubation-factory incubation-factory-daemon incubation-factory-status incubation-factory-dry-run clean

help:
	@echo "Available commands:"
	@echo "  make install     - Install dependencies"
	@echo "  make lint        - Run linting"
	@echo "  make format      - Format code"
	@echo "  make tool-registry - Export runtime tool registry"
	@echo "  make tool-description-audit - Generate tool description audit report"
	@echo "  make incubation-factory        - Run incubation factory once"
	@echo "  make incubation-factory-daemon - Run incubation factory as daemon"
	@echo "  make incubation-factory-status - Show incubation factory status"
	@echo "  make clean       - Clean cache files"

install:
	"$(PY)" -m pip install -r requirements.txt

lint:
	flake8 src/ --max-line-length=120 --ignore=E501,W503

format:
	black src/ --line-length=120

tool-registry:
	@"$(PY)" -B scripts/export_tool_registry.py

tool-description-audit:
	"$(PY)" scripts/generate_tool_description_audit.py

incubation-factory:
	"$(PY)" -m strategy_factory.cli.run_incubation_factory

incubation-factory-daemon:
	"$(PY)" -m strategy_factory.cli.run_incubation_factory --daemon

incubation-factory-status:
	"$(PY)" -m strategy_factory.cli.run_incubation_factory --status

incubation-factory-dry-run:
	"$(PY)" -m strategy_factory.cli.run_incubation_factory --dry-run --json

clean:
	find . -type d -name "__pycache__" -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete
	find . -type d -name ".pytest_cache" -exec rm -rf {} +
	find . -type d -name ".benchmark" -exec rm -rf {} +
