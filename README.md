# AIASK

AIASK is an A-share research backend. Clients use the Agent HTTP API or MCP
over stdio. This checkout ships eight Python packages and a finance skills
bundle. It does not include a desktop application.

Start with the [documentation index](docs/README.md). The
[package and runtime guide](docs/architecture/runtime.md) maps all eight
packages, their direct dependencies, eleven console commands, factory roles
and storage ownership.

## Check a source checkout

Run from the checkout root. The development interpreter below is read-only.
The structure checks use local files. The supervisor preview prints child
commands without launching services or running a factory cycle. Sourcing the
helper prepares project-local temporary storage.

```bash
export AIASK_PROJECT_ROOT="$PWD"
export AIASK_FACTORY_PYTHON=/opt/miniconda3/envs/aiask/bin/python
export AIASK_LOAD_PROJECT_ENV=0 AIASK_AGENT_LOAD_PROJECT_ENV=0
. ./scripts/project_runtime.sh
PY="$AIASK_FACTORY_PYTHON"
make check PY="$PY"
"$PY" -B -m strategy_factory.cli.supervisor --dry-run
```

`make check` verifies dependencies, script inventory, retired commands and
[source structure](docs/development/structure-checks.md). From a clean checkout,
`make code-graph PY="$PY"` builds the [offline graph](docs/development/code-graph.md)
for the current commit. For test work, use the root or package
test configuration with the project's isolation hooks. See the
[release checks and rollback guide](docs/development/refactor-acceptance.md)
for isolated verification. A focused example is
`"$PY" -B -m pytest -p no:cacheprovider -q packages/strategy-factory/tests/test_factory_runner_topology.py`.
The root suite is selected by [pytest.ini](pytest.ini). Run `make test-root` for
root collection, both import orders and full regression. Use `make test` for the
eight package suites separately. See the [test index](scripts/testing/README.md)
for offline scenarios and non-editable install checks. The
[CI definition](.github/workflows/tests.yml) describes the jobs scheduled on
Linux. A local run only establishes results for the commands and environment
that were actually used.

## Installation and state

- Follow the [pinned installation guide](docs/ops/dependencies.md). The published
  profiles cover macOS 14+ on Apple Silicon with Python 3.13 and Linux x86_64
  with glibc 2.35+ and Python 3.12 or 3.13. Each package declares its direct
  dependencies. The root manifest records installation order.
- Use a dedicated Conda prefix inside `.aiask-local/envs/` for installations.
  For an existing private prefix with pip and packaging,
  `make bootstrap PY=/absolute/path/to/private/prefix/bin/python` installs the build,
  runtime, local and test profiles and checks versions. This can access the
  package index. No installation is needed for the checks above when the
  development interpreter already contains the required dependencies.
- The market database defaults to
  `.aiask-local/runtime/data/db/akshare_mcp.sqlite3`. The task board lives
  beside it. Agent state lives under `.aiask-local/agent/`. Linked checkouts
  under `.worktrees/` share their enclosing project's private state.
  See [project-local storage](docs/ops/project-local-state.md) before
  setting overrides or copying a database. To create the market and factory
  schema and task board, follow [empty startup](docs/ops/schema-audit.md).
- To verify installed wheels, clear `PYTHONPATH` and avoid pointing
  `AIASK_PROJECT_ROOT` at a source checkout. A private prefix inside
  `.aiask-local/` can resolve its project directory. For an external
  installation, set an explicit project path. Use [env.example](env.example)
  as a configuration reference and keep credentials out of version control.

## Operations and access

The supervisor manages strategy research, factor mining, incubation and
market event ingestion. SignalTracker is a separate process. The
[sidecar supervisor](scripts/ops/run_sidecars.py) also manages the factor
scheduler, daily market sync and Agent HTTP. The `aiask-factories` command
serves the factory MCP interface. Running a quality session may create
evidence and change factory state.

Before invoking a script, review its [DB, file, network and process
effects](docs/ops/scripts.md). The [launchd](deploy/launchd/README.md) and
[monitoring](deploy/monitoring/README.md) files are deployment templates.
Review the rendered paths, existing processes and credentials separately
before activating any services.

The [stdio example](.claude/mcp-servers-recommended.json) uses
`scripts/run_mcp_stdio.py`. It checks `AIASK_VENV_PYTHON`, the runtime's
isolated environment and then the Conda name in `AIASK_CONDA_ENV`. Set the
interpreter explicitly for reproducibility. Factory children instead use
`--python`, `AIASK_FACTORY_PYTHON` or `AIASK_VENV_PYTHON` in that order.
The supervisor requires an explicit selection.

- Expose Agent tools through `agent_*` facades. Keep raw manager actions
  inside the provider boundary. External packages use `strategy_factory.api`
  and `strategy_factory.runtime` to reach the factory.
- Keep live trading off by default. Order paths, external delivery, plugin
  mutation and file, terminal or browser writes need the applicable controls.
  Enforce the formula whitelist and reject candidates marked `valid=False`.
- Treat unmeasurable metrics as missing, with a reason. Distinguish research,
  observation, incubation and trading eligibility. Check [data-source
  definitions](docs/DATA_SOURCES.md) and current freshness before using a
  quote or interpreting performance. See [development rules](CLAUDE.md) for
  single-user scope and test isolation.

## Historical observations

The following records describe earlier measurements. Treat their paths,
operating status, provider results and sample sizes as dated evidence. The
[November review](docs/reviews/项目能力与四工厂审查-当前结论-2026-11-04.md) and
[December structural assessment](docs/reviews/项目结构深度解析与重构评估-2026-12-22.md)
provide additional context.

- **Runtime state (measured 2026-10-29):** no supervisor or sidecar process was
  alive during this check. Historical status files and old architecture notes
  are not evidence that a service is currently running. Use the pid and fresh
  heartbeat, not the last reported `running` label.
- **Daily bars are behind (read-only measurement 2026-10-29):**
  `kline_1d` has 1,739,152 rows and its latest date is 2026-10-23. Coverage is
  53 codes on each of 10-21..10-23, 57 on 10-19..10-20, versus 5,570 on
  10-16. This is not full-market coverage and the table is not yet registered
  as a complete `kline_1d` sync. Reproduce with
  `sqlite3.connect('file:<AIASK_RUNTIME_HOME>/data/db/akshare_mcp.sqlite3?mode=ro', uri=True)`
  and `SELECT substr(time,1,10), COUNT(*) FROM kline_1d GROUP BY 1 ORDER BY 1 DESC LIMIT 10`.
- **Quotes are not execution-grade:** read-only measurement found `stock_quotes`
  latest at 2026-10-18 (171 rows). A DB snapshot older than the execution
  session is not a valid fill, stop-loss, or risk-reduction price. This machine
  has no verified real-time quote source; stale-quote refusal is expected, not
  a service failure.
- **Paper evidence needs repair before it is a current performance baseline.**
  The database contains paper fills dated 10-19..10-21 outside their session
  bar ranges, plus weekend-dated evidence. P7/P8 repair and sync have not been
  authorized/applied, so historical aggregate scores should not be interpreted
  as clean evidence.
- **Admission is observation, not rejection:** after commit `4534777`, gate-A
  failures route candidates to the zero-capital observation lane. The previous
  statement that the gate was rejecting them was stale.
- **Promotion review table:** the authoritative table is
  `strategy_promotion_reviews` (76 rows at the 2026-10-20 measurement: 24
  `rejected`, 52 `watch`), not `promotion_reviews`. Reproduce with
  `SELECT status, COUNT(*) FROM strategy_promotion_reviews GROUP BY status`.
- **Industry comes from East money's F10 report, not Sina's board list.** Sina
  classified 48% of the market and counted `次新股` — a listing-age bucket — as
  an industry. `stocks.industry` is East money `EM2016` level 1 (28 values) and
  `stocks.sector` is level 2 (104 values), both at 100% coverage, so the two
  columns are one taxonomy at two depths rather than two taxonomies that cannot
  be compared. `scripts/data/sync/sync_market_universe.py --with-industry` refreshes them.
- **`stocks` still holds 5 index rows** (`sh000001`, `sh000300`, `sz399001`,
  `sz399006`, `sz399300`) alongside the companies. They are benchmarks, not
  companies, and their industry/sector are left NULL so a `GROUP BY industry`
  over this table returns companies only.
- **Historical task-run repair (measured 2026-10-20):** 15 `signal_tracker`
  task runs had been reclaimed. This describes a past repair, not a claim that
  the sidecar is alive now. Their processes
  died before the finaliser ran, and the finaliser had been calling the INSERT
  helper with an `id`, so it could never close its own row. The finaliser now
  updates, cycles reclaim stale rows as `timed_out`, and the historical 15 have
  been reclaimed by `scripts/ops/maintenance/reclaim_stale_task_runs.py`; this historical count
  was not re-measured on 2026-10-29. Paper-position counts and holding-period
  closure configuration in older reports likewise are historical and are not
  treated as a valid post-audit performance baseline.
