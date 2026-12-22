.PHONY: check bootstrap verify-prefix test smoke code-graph

PY ?= /opt/miniconda3/envs/aiask/bin/python

# A plain 'make' must not install into the development interpreter.
check:
	"$(PY)" -B scripts/dependencies/profiles.py check
	"$(PY)" -B scripts/diagnostics/check_script_inventory.py

# Check the active prefix, not just the spelling of a possibly symlinked executable.
verify-prefix:
	@"$(PY)" -B -I -c 'import sys, runpy, pathlib; P = pathlib.Path; root = runpy.run_path("scripts/_integration_paths.py")["project_directory"](); envs = (root / ".aiask-local/envs").resolve(); prefix = P(sys.prefix).resolve(); sys.exit(0 if envs.is_relative_to(root) and envs in prefix.parents else "Set PY to a dedicated Python under .aiask-local/envs/. See docs/ops/dependencies.md")'

# Explicit install. The selected prefix needs pip and packaging for target detection.
bootstrap: verify-prefix
	@set -eu; \
	export AIASK_PROJECT_ROOT="$$PWD" AIASK_FACTORY_PYTHON="$(PY)"; \
	. ./scripts/project_runtime.sh; \
	unset PYTHONPATH PIP_PREFIX PIP_TARGET PIP_USER; \
	export HOME="$$TMPDIR/bootstrap-home" PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_CONFIG_FILE=/dev/null; \
	mkdir -p "$$HOME"; \
	"$(PY)" -B scripts/dependencies/profiles.py check; \
	C=$$("$(PY)" -B scripts/dependencies/profiles.py target); \
	"$(PY)" -B -m pip install -c "$$C" -r requirements/build.in; \
	"$(PY)" -B -m pip install --no-build-isolation -c "$$C" -r requirements/standard.in -r requirements/local.txt -r requirements/test.in; \
	"$(PY)" -B -m pip check; \
	"$(PY)" -B scripts/dependencies/profiles.py check --installed

test:
	@set -e; for package in agent aiask-quant-core finance-mcp-servers strategy-factory akshare-mcp aiask-skills data-mcp reference-host; do \
		(cd packages/$$package && "$(PY)" -B -m pytest -p no:cacheprovider -q tests); \
	done

smoke:
	curl -fsS http://127.0.0.1:$${AIASK_AGENT_PORT:-8765}/health

code-graph:
	@set -eu; \
	export AIASK_PROJECT_ROOT="$$PWD" AIASK_FACTORY_PYTHON="$(PY)"; \
	. ./scripts/project_runtime.sh; \
	export UV_CACHE_DIR="$$XDG_CACHE_HOME/uv"; \
	"$(PY)" -B scripts/code_graph/build_aiask_code_graph.py
