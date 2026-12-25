"""Check installed AIASK packages offline, from an empty temporary working directory."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import json
import os
import runpy
import shutil
import sys
import sysconfig
import tempfile
from importlib import metadata
from pathlib import Path
from urllib.parse import unquote

# A missing wheel or console must not silently shorten the acceptance run.
PACKAGES = {
    "aiask-quant-core": "aiask_quant_core",
    "strategy-factory": "strategy_factory",
    "akshare-mcp": "akshare_mcp",
    "aiask-data-mcp": "aiask_data_mcp",
    "aiask-finance-mcp-servers": "aiask_finance_mcp",
    "aiask-skills": "aiask_skills",
    "aiask-agent-reference": "aiask_reference_host",
    "aiask-agent": "aiask_agent",
}
MCP = {
    "aiask-factories": ("aiask-factories", "factory_list"),
    "aiask-finance-tdx": ("aiask-finance-tongdaxin", "tdx_realtime_quote"),
    "aiask-finance-ths": ("aiask-finance-tonghuashun", "ths_query_balance"),
    "aiask-finance-em": ("aiask-finance-eastmoney", "em_realtime_quote"),
    "aiask-finance-qmt": ("aiask-finance-qmt", "qmt_query_account"),
    "akshare-mcp": ("AKShare Stock Data Server v2", "get_market_blocks"),
    "aiask-data-mcp": ("AKShare Stock Data Server v2", "get_market_blocks"),
}
LOCAL = {
    "aiask": ["factory", "status", "--json"],
    "aiask-agent": ["doctor", "--full-hermes-native"],
    "aiask-skills": ["--json"],
    "aiask-reference-host": [],
}
RUNNERS = {
    "strategy_factory": ("run_strategy_factory", "--once", "--json"),
    "factor_mining": ("run_factor_mining_factory", "--once", "--engines", "rule_seed"),
    "incubation": ("run_incubation_factory", "--json", "--dry-run"),
    "market_event_ingest": ("run_market_event_ingest", "--once", "--no-network"),
    "signal_tracker": ("run_signal_tracker", "--once"),
}
STANDALONE = "strategy_factory.runtime.standalone_providers:configure_standalone_runtime_services"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def environment(stage: Path, python: Path) -> dict[str, str]:
    """Build a fresh environment without copying any credentials or source roots."""
    dirs = {
        "HOME": "home", "TMPDIR": "tmp", "XDG_CACHE_HOME": "cache", "XDG_CONFIG_HOME": "config",
        "MPLCONFIGDIR": "cache/mpl", "NUMBA_CACHE_DIR": "cache/numba", "AIASK_AGENT_HOME": "agent",
        "AIASK_RUNTIME_HOME": "runtime",
    }
    for folder in (*dirs.values(), "runtime/data/db"):
        (stage / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    database = str(stage / "runtime/data/db/acceptance.sqlite3")
    return {
        **{key: str(stage / folder) for key, folder in dirs.items()},
        "PATH": os.pathsep.join((str(python.parent), os.defpath)),
        "TMP": str(stage / "tmp"), "TEMP": str(stage / "tmp"),
        "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1",
        "AIASK_SQLITE_PATH": database, "AKSHARE_MCP_SQLITE_PATH": database,
        "AIASK_LOAD_PROJECT_ENV": "0", "AIASK_AGENT_LOAD_PROJECT_ENV": "0",
        "AIASK_FACTORY_PYTHON": str(python), "AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR": STANDALONE,
        "MCP_TRANSPORT": "stdio", "AKSHARE_MCP_STARTUP_PROFILE": "tool-only",
        "STARTUP_VALIDATION_ENABLED": "0", "DATA_SYNC_SCHEDULER_ENABLED": "0",
        "LIVE_TRADING_ENABLED": "0", "BROKER_ALLOW_WRITE": "0", "LIVE_TRADING_ALLOW_WRITE": "0",
        "LIVE_TRADING_READ_ONLY": "1", "BROKER_READ_ONLY": "1",
        "LOG_LEVEL": "WARNING", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
    }


def guard_process(stage: Path) -> None:
    """Catch accidental network or state access in the short-lived Python child."""
    def local(path):
        return isinstance(path, int) or Path(os.fsdecode(path)).resolve().is_relative_to(stage)

    def guard(event, args):
        if event in {"socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto", "os.system"}:
            raise PermissionError(f"offline acceptance blocked {event}")
        if event == "subprocess.Popen":
            if Path(args[0]).name not in {"uname", "sysctl", "sw_vers"}:
                raise PermissionError(f"unexpected child process {args[0]}")
        if event == "sqlite3.connect":
            name = os.fsdecode(args[0])
            if name != ":memory:" and not local(unquote(name.removeprefix("file:").split("?")[0])):
                raise PermissionError(f"database outside acceptance directory: {name}")
        if event == "open":
            path, _, flags = args
            if flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC) and not local(path):
                if path != os.devnull:
                    raise PermissionError(f"write outside acceptance directory: {path}")
        if event in {"os.remove", "os.rmdir", "os.mkdir", "os.rename", "os.chmod", "os.truncate"}:
            if not local(args[0]) or (event == "os.rename" and not local(args[1])):
                raise PermissionError(f"external filesystem change: {event} {args[0]}")

    sys.addaudithook(guard)


def verify_bundle(bundle: Path) -> set[str]:
    manifest = json.loads((bundle / "manifest.sha256.json").read_text(encoding="utf-8"))
    digests = {}
    for path in bundle.rglob("*"):
        require(not path.is_symlink(), f"unexpected bundle symlink: {path}")
        name = path.relative_to(bundle)
        if path.is_file() and "__pycache__" not in name.parts and str(name) not in {"__init__.py", "manifest.sha256.json"}:
            digests[name.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    skills = {p.parent.name for p in bundle.glob("*/SKILL.md")}
    require(skills and manifest == digests, "skill manifest mismatch")
    return skills


def runner_summary(name, message):
    require(message.get("factory") == name and message.get("contract_version") == "aiask.factory_result.v1",
            f"{name}: missing or mismatched result envelope")
    data = message["result"]
    require(not data.get("error") and not data.get("errors") and data.get("success") is not False,
            f"{name} returned a failure: {data.get('error') or data.get('status')}")
    if name == "strategy_factory":
        require(data.get("status") == "success" and data.get("success") is True
                and data.get("data", {}).get("run_id") == "offline-scheduler-once",
                "strategy_factory did not complete the fake scheduler")
    elif name == "factor_mining":
        require(data.get("success") is True and data.get("status") in (None, "completed", "success")
                and data.get("admitted_count") == data.get("raw_candidate_count") == 0,
                "factor_mining must return an empty standalone run")
    elif name == "incubation":
        require(data.get("status") == "completed" and data.get("dry_run") is True
                and not data.get("phase_failures") and data.get("strategies_verified") == 0,
                "incubation must complete an empty dry run")
    elif name == "market_event_ingest":
        require(data.get("status") == "completed" and data.get("events_fetched") == 0,
                "market_event_ingest must complete without fetching events")
    else:
        raise ValueError(f"unrecognized runner {name}")
    fields = ("status", "success", "reason", "raw_candidate_count", "admitted_count",
              "dry_run", "strategies_verified", "events_fetched")
    result = {key: data[key] for key in fields if key in data}
    result["provider"] = "fake scheduler" if name == "strategy_factory" else "standalone"
    return result


async def stdio_session(reader, writer):
    """Use the MCP stdio framing directly, including pagination and client EOF."""
    sequence = 0

    async def send(method, params, *, notify=False):
        nonlocal sequence
        packet = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            sequence += 1
            packet["id"] = sequence
        writer.write(json.dumps(packet).encode() + b"\n")
        await writer.drain()
        if notify:
            return
        while line := await reader.readline():
            message = json.loads(line)
            require(message.get("jsonrpc") == "2.0", f"{method}: invalid JSON-RPC version")
            if "id" not in message and str(message.get("method", "")).startswith("notifications/"):
                continue
            require(message.get("id") == sequence and "error" not in message and isinstance(message.get("result"), dict),
                    f"{method}: invalid response {str(message)[:500]}")
            return message["result"]
        raise ValueError(f"unexpected EOF during {method}")

    schemas = {}

    async def listing(key, field):
        values = []
        cursors = set()
        params = {}
        while True:
            page = await send(f"{key}/list", params)
            require(isinstance(page.get(key), list), f"missing {key}")
            for item in page[key]:
                value = item.get(field)
                require(isinstance(value, str) and value and value not in values, f"invalid or duplicate {key}: {value}")
                if key == "tools":
                    require(isinstance(item.get("inputSchema"), dict), f"missing inputSchema for {value}")
                    schemas[value] = item["inputSchema"]
                values.append(value)
            cursor = page.get("nextCursor")
            if cursor is None:
                return sorted(values)
            require(isinstance(cursor, str) and cursor and cursor not in cursors, f"invalid {key} cursor")
            cursors.add(cursor)
            params = {"cursor": cursor}

    result = await send("initialize", {
        "protocolVersion": "2024-11-05", "capabilities": {},
        "clientInfo": {"name": "aiask-installed-acceptance", "version": "1.0"},
    })
    capabilities = result["capabilities"]
    require(result["protocolVersion"] == "2024-11-05" and "tools" in capabilities,
            f"invalid MCP negotiation: {result}")
    await send("notifications/initialized", {}, notify=True)
    tools = await listing("tools", "name")
    resources = await listing("resources", "uri") if "resources" in capabilities else []
    require(tools, "empty MCP tool list")
    return {"server": result["serverInfo"]["name"], "version": result["serverInfo"]["version"],
            "protocol": result["protocolVersion"], "tools": tools, "schemas": schemas, "resources": resources}


def check_tool_contract(name, schemas, contracts):
    expected = contracts["akshare-mcp" if name == "aiask-data-mcp" else name]
    changed = sorted(key for key in expected.keys() | schemas.keys()
                     if json.dumps(expected.get(key), sort_keys=True) != json.dumps(schemas.get(key), sort_keys=True))
    require(not changed, f"{name} tool contract drift: {', '.join(changed)}")


async def run_process(command, stage, env, timeout, *, stdio=False):
    """Always close stdin, wait for a clean exit and reap a timed-out child."""
    with tempfile.TemporaryFile(dir=stage) as stderr:
        proc = await asyncio.create_subprocess_exec(
            *command, cwd=stage, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=stderr, limit=16 * 1024 * 1024,
        )
        try:
            async with asyncio.timeout(timeout):
                result = await stdio_session(proc.stdout, proc.stdin) if stdio else None
                proc.stdin.close()
                output = await proc.stdout.read()
                code = await proc.wait()
                require(code == 0, f"exit status {code}")
                if stdio:
                    require(not output.strip(), "unexpected stdout after MCP shutdown")
                    return result
                return output.decode("utf-8")
        except BaseException as exc:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
            stderr.seek(0)
            exc.add_note(f"{command[-3:]}\n{stderr.read().decode('utf-8', errors='replace')[-2400:]}")
            raise


def resources_at(site, paths):
    digests, errors = {}, {}
    for relative in paths:
        path = site / relative
        try:
            require(path.resolve().is_relative_to(site), f"external resource {relative}")
            content = path.read_bytes()
            require(json.loads(content), f"empty resource {relative}")
            digests[relative] = hashlib.sha256(content).hexdigest()
        except (ValueError, OSError) as exc:
            errors[relative] = describe_error(exc)
    return digests, errors


def installed_inventory():
    """Resolve the original distribution, loaded module, launcher and resource roots."""
    prefix = Path(sys.prefix).resolve()
    site = Path(sysconfig.get_path("purelib")).resolve()
    require(site.is_relative_to(prefix), "site-packages outside selected interpreter")
    packages, consoles = {}, {}
    for name, package in PACKAGES.items():
        dist = metadata.distribution(name)
        module = importlib.import_module(package)
        origin = Path(module.__file__).resolve()
        require(origin.is_relative_to(site) and origin == Path(dist.locate_file(f"{package}/__init__.py")).resolve(),
                f"{name} did not load from the installed wheel: {origin}")
        packages[name] = {"version": dist.version, "origin": str(origin)}
        for ep in dist.entry_points:
            if ep.group != "console_scripts":
                continue
            require(ep.name not in consoles and ep.module.startswith(f"{package}.") and callable(ep.load()),
                    f"{name}: missing or ambiguous entry point {ep.name}")
            require(Path(sys.modules[ep.module].__file__).resolve().is_relative_to(site),
                    f"{ep.name} loaded from outside its prefix")
            launcher = Path(sys.executable).parent / ep.name
            require(os.access(launcher, os.X_OK) and launcher.resolve().is_relative_to(prefix),
                    f"missing installed executable {launcher}")
            shebang = launcher.read_bytes().splitlines()[0].decode()
            require(shebang.startswith("#!") and Path(shebang[2:]).resolve() == Path(sys.executable).resolve(),
                    f"{ep.name} uses the wrong interpreter: {shebang}")
            consoles[ep.name] = ep.value
    require(set(consoles) == set(MCP) | set(LOCAL), f"unexpected console inventory: {sorted(consoles)}")
    resources, errors = resources_at(site, (
        "aiask_agent/data/known_advisories.json",
        "akshare_mcp/config/tushare_proxy_whitelist.json",
        "akshare_mcp/schemas/factor_candidate.schema.json",
        "strategy_factory/infrastructure/factory.v1.json",
        *(f"aiask_quant_core/storage/sqlite/schema_manifests/{name}.v1.json"
          for name in ("app_core", "ledger", "market", "vector")),
    ))

    from importlib.resources import files
    from aiask_quant_core.storage.sqlite.schema_app_core import migration_scripts
    from aiask_quant_core.storage.sqlite.schema_audit import file_errors, load_manifest

    manifest = load_manifest("app_core")
    migrations = migration_scripts()
    require(manifest and not file_errors(migrations, manifest), "installed migration files differ from the reviewed manifest")
    legacy = files("akshare_mcp.storage.sqlite.app_core_migrations")
    for key, sql in migrations.items():
        resource = f"aiask_quant_core/storage/sqlite/app_core_migrations/{key}.sql"
        require(legacy.joinpath(f"{key}.sql").read_text(encoding="utf-8") == sql, f"legacy migration mismatch: {key}")
        resources[resource] = manifest[key]["sha256"]

    from aiask_reference_host.host import ReferenceHost
    from aiask_skills import bundle_path

    bundle = bundle_path().resolve()
    require(bundle.is_relative_to(site), "skills resolved to a checkout")
    skills = verify_bundle(bundle)
    host = ReferenceHost()
    require(host.install_skill_bundle(host.default_skill_bundle()).get("installed") == len(skills),
            "reference host could not discover installed skills")
    require(host.register_mcp(host.default_mcp_manifest())["ok"], "reference host registration failed")
    return {"prefix": str(prefix), "site": str(site), "packages": packages, "entries": consoles,
            "resource_errors": errors, "resources": resources, "skills": sorted(skills), "bundle": str(bundle)}


def fake_strategy_scheduler(*, db_provider, **kwargs):
    """Exercise a one-shot CLI using the real temporary ledger and no strategy engine."""
    require(callable(db_provider), "strategy runner missing database provider")

    class OfflineScheduler:
        async def run_once(self, *, execution_mode, target_codes):
            require(not target_codes, "unexpected strategy targets")
            await db_provider().initialize()
            return {"status": "success", "run_id": "offline-scheduler-once"}

    return OfflineScheduler()


def child(kind, name, *arguments):
    """Only the isolated interpreter runs application code."""
    require(sys.flags.isolated and sys.flags.dont_write_bytecode, "child requires -I -B")
    require(not any(os.getenv(key) for key in ("PYTHONPATH", "AIASK_PROJECT_ROOT")), "unexpected source environment")
    stage = Path.cwd().resolve()
    require(stage == Path(__file__).resolve().parent and stage.name.startswith("installed-acceptance-"),
            "run through the isolated verifier")
    guard_process(stage)
    expected = environment(stage, Path(sys.executable))
    if kind == "runner" and name in RUNNERS:
        expected["AIASK_FACTORY_RESULT_PATH"] = str(stage / f"{name}.json")
    require(all(os.getenv(key) == value for key, value in expected.items()), "unexpected child configuration")
    if kind == "inventory":
        print(json.dumps(installed_inventory(), ensure_ascii=False))
        return
    sys.argv = [name, *arguments]
    if kind == "console" and name in LOCAL.keys() | MCP.keys():
        require(list(arguments) == LOCAL.get(name, []), f"unexpected {name} arguments")
        runpy.run_path(str(Path(sys.executable).parent / name), run_name="__main__")
    elif kind == "runner" and name in RUNNERS:
        require(arguments == RUNNERS[name][1:], f"unexpected {name} arguments")
        if name == "strategy_factory":
            from strategy_factory import api

            api.get_strategy_factory_scheduler = fake_strategy_scheduler
        runpy.run_module(f"strategy_factory.cli.{RUNNERS[name][0]}", run_name="__main__", alter_sys=True)
    else:
        raise ValueError(f"unknown child check {kind} {name}")


def local_summary(name, payload, inventory):
    if name == "aiask":
        runners = payload["data"]["runners"]
        require(payload.get("status") == "success" and set(runners) == set(RUNNERS), "incorrect runner topology")
        for key, item in runners.items():
            require(item["present"] and Path(item["path"]).resolve().is_relative_to(inventory["site"]),
                    f"{key} runner is missing or outside installed prefix")
        return {"runners": sorted(runners)}
    if name == "aiask-agent":
        require(payload["object"] == "aiask.doctor" and payload["mode"] == "full-hermes-native",
                "unexpected agent diagnostics")
        return {"mode": payload["mode"], "implemented_features": payload["implemented_features_count"]}
    if name == "aiask-reference-host":
        require(payload["ready"] is True and "aiask-factories" in payload["mcp_servers"]
                and sorted(payload["skills"]) == inventory["skills"], "reference host is missing installed resources")
        return {"ready": True, "capabilities": payload["capabilities"]}
    require(payload["bundle_path"] == inventory["bundle"]
            and sorted(Path(item["path"]).parent.name for item in payload["skills"]) == inventory["skills"],
            "installed skills do not match the manifest")
    return {"discovered": len(payload["skills"])}


async def verify(python, stage, timeout):
    contracts = json.loads(Path(__file__).with_name("mcp_contract.json").read_bytes())
    require(set(contracts) == set(MCP) - {"aiask-data-mcp"}, "unexpected MCP contract inventory")
    env = environment(stage, python)
    script = stage / "verify.py"
    shutil.copyfile(__file__, script)
    startup = [str(python), "-IB", str(script), "--child"]

    async def run(kind, name, *args):
        print(f"checking {kind} {name}", file=sys.stderr, flush=True)
        child_env = dict(env)
        result_path = stage / f"{name}.json"
        if kind == "runner":
            child_env["AIASK_FACTORY_RESULT_PATH"] = str(result_path)
        output = await run_process([*startup, kind, name, *args], stage, child_env, timeout,
                                   stdio=kind == "console" and name in MCP)
        if kind == "runner":
            if name == "signal_tracker":
                status_path = stage / "runtime/run/signal_tracker.status.json"
                status = json.loads(status_path.read_bytes())
                require(status["status"] == "completed" and not json.loads(output).get("errors")
                        and status["summary"]["signals_generated"] == 0, "standalone signal tracking failed")
                return {"status": status["status"], "signals": 0, "provider": "standalone"}
            return runner_summary(name, json.loads(result_path.read_bytes()))
        return output if isinstance(output, dict) else json.loads(output)

    inventory = await run("inventory", "wheels")
    results = {"inventory": inventory, "local": {}, "mcp": {}, "runners": {}, "errors": inventory.pop("resource_errors")}
    for name, args in LOCAL.items():
        try:
            results["local"][name] = local_summary(name, await run("console", name, *args), inventory)
        except Exception as exc:
            results["errors"][name] = describe_error(exc)
    for name, (server, tool) in MCP.items():
        try:
            response = await run("console", name)
            require(response["server"] == server and tool in response["tools"], f"unexpected MCP server {name}")
            check_tool_contract(name, response["schemas"], contracts)
            if name == "aiask-factories":
                require("resource://factories/catalog" in response["resources"], "missing factories catalog")
            results["mcp"][name] = response
        except Exception as exc:
            results["errors"][name] = describe_error(exc)
    if all(name in results["mcp"] for name in ("aiask-data-mcp", "akshare-mcp")):
        if results["mcp"]["aiask-data-mcp"] != results["mcp"]["akshare-mcp"]:
            results["errors"]["data_alias"] = "the neutral and legacy data MCP surfaces differ"
    for name, (_, *args) in RUNNERS.items():
        try:
            results["runners"][name] = await run("runner", name, *args)
        except Exception as exc:
            results["errors"][name] = describe_error(exc)
    results["ok"] = not results["errors"]
    return results


def describe_error(exc):
    return "\n".join([f"{type(exc).__name__}: {exc}", *getattr(exc, "__notes__", [])])


def valid_work_root(root: Path, checkout: Path) -> bool:
    # parents[2] of the installed copy at .aiask-local/releases/<id>/tools/
    # is the releases directory. Keep the same sibling-project and symlink
    # checks when no source checkout is present.
    release_copy = checkout.name == "releases" and checkout.parent.name == ".aiask-local"
    project = checkout.parent.parent if release_copy or checkout.parent.name == ".worktrees" else checkout
    return root.is_dir() and root.resolve() == project.resolve() / ".aiask-local/tmp"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True, help="Installed prefix's bin/python")
    parser.add_argument("--work-root", type=Path, required=True, help="Project-private .aiask-local/tmp")
    parser.add_argument("--timeout", type=int, default=90, help="Maximum seconds per child")
    args = parser.parse_args(argv)
    root = args.work_root.resolve(strict=True)
    python = args.python.absolute()
    if not valid_work_root(root, Path(__file__).resolve().parents[2]):
        parser.error("--work-root must be the project's .aiask-local/tmp directory")
    if not python.is_file() or args.timeout < 1:
        parser.error("select an installed Python and a positive timeout")
    with tempfile.TemporaryDirectory(dir=root, prefix="installed-acceptance-") as folder:
        try:
            result = asyncio.run(verify(python, Path(folder), args.timeout))
        except Exception as exc:
            result = {"ok": False, "errors": {"startup": describe_error(exc)}}
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:])
    else:
        raise SystemExit(main())
