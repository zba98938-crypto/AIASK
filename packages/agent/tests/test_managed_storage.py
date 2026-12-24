"""Managed Agent storage must stay inside the selected project, even from another cwd."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import closing
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from aiask_agent import env_config, settings_payloads, stock_data_sources
from aiask_agent.capabilities import media, workspace
from aiask_agent.capabilities.skill_store import SkillStore
from aiask_agent.evidence import _record_python_snippet_artifact
from aiask_agent.gateway import BasePlatformAdapter, GatewayConfigStore, GatewayRuntime
from aiask_agent.mcp_client import MCPAggregator, MCPTokenStore
from aiask_agent.plugin_runtime import NativePluginManager
from aiask_agent.process_registry import ProcessRegistry
from aiask_agent.quant_research import QuantResearchStore
from aiask_agent.rl_atropos import RLAtroposManager
from aiask_agent.sessions.store import AgentSessionStore


@pytest.fixture
def project(tmp_path, monkeypatch):
    root, other = tmp_path / "selected", tmp_path / "outside"
    home = root / "home"
    home.mkdir(parents=True)
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("AIASK_AGENT_HOME", str(home))
    monkeypatch.setenv("AIASK_RUNTIME_HOME", str(root / "runtime"))
    for key in (
        "AIASK_AGENT_STATE_DB", "AIASK_AGENT_INTENT_DB", "AIASK_AGENT_QUANT_RESEARCH_DB",
        "AIASK_AGENT_MCP_TOKEN_DIR", "AIASK_AGENT_MCP_CONFIG", "AIASK_STOCK_DATA_SOURCES_FILE",
    ):
        monkeypatch.delenv(key, raising=False)
    return SimpleNamespace(root=root, home=home, outside=other)


def test_relative_source_and_research_overrides_use_project_even_with_session_store(project, monkeypatch):
    monkeypatch.setenv("AIASK_STOCK_DATA_SOURCES_FILE", "settings/feeds.json")
    monkeypatch.setenv("AIASK_AGENT_QUANT_RESEARCH_DB", "db/research.sqlite3")
    stock_data_sources.save_stock_data_source({"provider": "duckduckgo"})
    store = QuantResearchStore(project.home / "state.sqlite3")
    with closing(store._connect()) as db:
        assert db.execute("SELECT 1").fetchone()[0] == 1
    assert store.path == project.root / "db/research.sqlite3"
    assert store.path.is_file()
    assert json.loads((project.root / "settings/feeds.json").read_text())["sources"][0]["provider"] == "duckduckgo"
    assert not list(project.outside.iterdir())


def test_source_override_rejected_before_creating_directories(project, monkeypatch):
    monkeypatch.setenv("AIASK_STOCK_DATA_SOURCES_FILE", str(project.outside / "data/feeds.json"))
    with pytest.raises(ValueError, match="AIASK_STOCK_DATA_SOURCES_FILE"):
        stock_data_sources.save_stock_data_source({"provider": "duckduckgo"})
    assert not list(project.outside.iterdir())


def test_env_write_rejects_unrelated_file_without_changing_named_read_paths(project, monkeypatch):
    path = project.outside / "test.env"
    path.write_text("AIASK_AGENT_MODEL=initial\n")
    monkeypatch.setenv("AIASK_AGENT_MODEL", "original")
    assert env_config.project_env_candidates(str(path))[0][0] == path
    with pytest.raises(ValueError, match="project"):
        env_config.update_project_env_values({"AIASK_AGENT_MODEL": "new"}, explicit_path=str(path))
    assert path.read_text() == "AIASK_AGENT_MODEL=initial\n"


@pytest.mark.parametrize("location", [
    "sessions.store.AgentSessionStore", "sessions.memory.FinancialMemoryStore",
    "sessions.todo.FinancialTodoStore", "webhooks.WebhookStore", "intents.ActionIntentStore",
    "approvals.ApprovalStore", "learning_loop.LearningLoopStore", "scheduler.AgentJobStore",
    "models.providers.ProviderUsageStore", "capabilities.message_outbox.MessageOutbox",
    "gateway.stores.GatewayChannelDirectoryStore", "gateway.stores.GatewayMessageStore",
    "process_registry.ProcessRegistry", "rl_atropos.RLAtroposStore", "quant_research.QuantResearchStore",
])
def test_each_writable_store_checks_the_database_at_open(project, location):
    module, name = location.rsplit(".", 1)
    cls = getattr(import_module(f"aiask_agent.{module}"), name)
    store = cls(project.home / "db/state.sqlite3")
    (project.home / "db").symlink_to(project.outside, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        with closing(store._connect()):
            pass
    assert not list(project.outside.iterdir())


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_sqlite_auxiliary_targets_are_checked_before_opening_database(project, suffix):
    store = AgentSessionStore()
    store.path.with_name(store.path.name + suffix).symlink_to(project.outside / "sidecar")
    with pytest.raises(ValueError, match="project"):
        with closing(store._connect()):
            pass
    assert not store.path.exists()


@pytest.mark.parametrize(("link", "write"), [
    ("stock_data_sources.json", lambda: stock_data_sources.save_stock_data_source({"provider": "duckduckgo"})),
    ("local_profile.json", lambda: settings_payloads.save_local_profile({"user_id": "test"})),
    ("gateway_config.json", lambda: GatewayConfigStore().save_platform("local", {"enabled": True})),
    ("gateway-runtime.lock", lambda: GatewayRuntime().write_runtime_status(state="starting")),
    ("gateway-runtime.json", lambda: GatewayRuntime().write_runtime_status(state="stopped")),
    ("plugins/demo/plugin.json", lambda: NativePluginManager().set_enabled("demo", True)),
    ("skills/demo/SKILL.md", lambda: SkillStore().save("demo", "test")),
    ("skills/.usage.json", lambda: SkillStore().save("demo", "test")),
    ("mcp-tokens/demo.json", lambda: MCPTokenStore("demo")._save({"version": 1})),
])
def test_managed_file_checks_include_leaf_symlinks(project, link, write):
    target = project.home / link
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(project.outside / "other")
    with pytest.raises(ValueError, match="project"):
        write()
    assert not list(project.outside.iterdir())


def test_cached_config_paths_are_rechecked_before_save(project):
    manager = MCPAggregator()
    manager.config_path.symlink_to(project.outside / "settings.json")
    with pytest.raises(ValueError, match="project"):
        manager._save_config()
    assert not list(project.outside.iterdir())


@pytest.mark.parametrize("subdir", ["process-spool", "file_checkpoints", "artifacts", "skills/.curator_backups"])
def test_managed_directories_are_checked_before_creation(project, subdir):
    path = project.home / subdir
    path.parent.mkdir(exist_ok=True, parents=True)
    path.symlink_to(project.outside, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        if subdir == "process-spool":
            ProcessRegistry().spool_paths("task")
        elif subdir == "file_checkpoints":
            workspace._create_file_checkpoint(
                project.root / "pending", SimpleNamespace(_is_allowed=lambda _: True),
                workspace._checkpoint_root(project.home / "state.sqlite3"), reason="test",
            )
        elif subdir == "artifacts":
            _record_python_snippet_artifact(
                SimpleNamespace(record_artifact=lambda payload: payload),
                context={"session_id": "abc", "run_id": "run", "tool_call_id": "call"},
                tool_name="agent_execute_python", arguments={"code": "pass"},
            )
        else:
            SkillStore().backup()
    assert not list(project.outside.iterdir())


def test_skill_archive_rejects_external_destination_before_moving_skill(project):
    store = SkillStore()
    store.save("demo", "test")
    store.archive_root.symlink_to(project.outside, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        store.archive("demo")
    assert (store.root / "demo/SKILL.md").read_text() == "test"
    assert not list(project.outside.iterdir())


def test_rl_training_rejects_external_log_directory_before_starting_process(project, monkeypatch):
    (project.home / "logs").symlink_to(project.outside, target_is_directory=True)
    manager = RLAtroposManager()
    monkeypatch.setattr(manager, "readiness", lambda _: {"configured": True})
    monkeypatch.setattr(manager, "_training_command", lambda **kwargs: pytest.fail("training must not start"))
    with pytest.raises(ValueError, match="project"):
        manager.start_training(environment="test")
    assert not list(project.outside.iterdir())


def test_gateway_download_checks_media_destination(project):
    (project.home / "gateway-media").symlink_to(project.outside, target_is_directory=True)
    adapter = BasePlatformAdapter(GatewayConfigStore().platform_status("local"))
    with pytest.raises(ValueError, match="project"):
        asyncio.run(adapter.download_media(url="data:text/plain,example"))
    assert not list(project.outside.iterdir())


@pytest.mark.parametrize("modality", ["audio", "audio-input", "images"])
def test_media_cannot_follow_nested_output_links(project, monkeypatch, modality):
    (project.home / "generated").mkdir()
    (project.home / "generated" / modality).symlink_to(project.outside, target_is_directory=True)

    async def image_response(**kwargs):
        return SimpleNamespace(data=[SimpleNamespace(b64_json="dGVzdA==")])

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(
        AsyncOpenAI=lambda **kwargs: SimpleNamespace(images=SimpleNamespace(generate=image_response)),
    ))
    monkeypatch.setattr(media, "_fetch_binary_url", lambda *a, **kw: (b"test", "audio/mpeg", {}))
    with pytest.raises(ValueError, match="project"):
        if modality == "audio":
            asyncio.run(media._text_to_speech({"text": "test"}))
        elif modality == "audio-input":
            asyncio.run(media._transcribe_audio({"audio_url": "https://example.invalid/input.mp3"}))
        else:
            asyncio.run(media._generate_image({"prompt": "test"}))
    assert not list(project.outside.iterdir())


def test_runtime_rpc_handles_long_unix_paths_without_a_network_listener(project, monkeypatch):
    from aiask_agent.control_context import internal_control_context
    from aiask_agent.model_client import MockModelClient
    from aiask_agent.runtime import AgentRuntime
    from aiask_agent.tool_registry import build_default_tool_registry
    from aiask_agent.tools.policy import ToolPolicy, ToolPolicyEngine

    if os.name == "posix":
        async def no_listener(*args, **kwargs):
            pytest.fail("the local worker does not need a network listener")

        monkeypatch.setattr(asyncio, "start_server", no_listener)
    if hasattr(asyncio, "start_unix_server"):
        start = asyncio.start_unix_server

        async def local_only(handler, *, path):
            assert Path(path).is_relative_to(project.root)
            return await start(handler, path=path)

        monkeypatch.setattr(asyncio, "start_unix_server", local_only)
    (project.root / "sample.txt").write_text("rpc")
    store = AgentSessionStore()
    runtime = AgentRuntime(
        model_client=MockModelClient(),
        tool_registry=build_default_tool_registry(
            session_store=store,
            policy_engine=ToolPolicyEngine(ToolPolicy("general_full", True, (str(project.root),))),
        ),
        session_store=store, max_iterations=1,
    )
    with internal_control_context("test.rpc"):
        result = asyncio.run(runtime.tool_registry.call_tool("agent_execute_python", {
            "code": "from aiask_tools import agent_file_read\nprint(agent_file_read(path='sample.txt').get('success'))",
            "cwd": ".",
        }))
    assert result["success"], result.get("error")
    assert result["data"]["tool_calls"][0]["tool"] == "agent_file_read"
    assert result["data"]["stdout"].strip() == "True"


def test_speech_output_cannot_write_outside_project(project, monkeypatch):
    from aiask_agent import voice

    class OfflineClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=200, content=b"audio")

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setenv("AIASK_VOICE_TTS_PROVIDER", "openai")
    monkeypatch.setitem(sys.modules, "httpx", SimpleNamespace(AsyncClient=lambda **kwargs: OfflineClient()))
    result = asyncio.run(voice.synthesize("test", output_path=str(project.outside / "speech.mp3")))
    assert not result["success"] and "project" in result["error"]
    assert not list(project.outside.iterdir())


@pytest.mark.parametrize("command", ["run", "text", "base64"])
def test_cli_exports_resolve_relative_to_project_and_reject_outside(project, monkeypatch, command):
    from aiask_agent import cli

    payload = {"content": "b2s=" if command == "base64" else "ok", "encoding": command, "data": []}
    monkeypatch.setattr(cli, "_request", lambda *args, **kwargs: payload)
    export = cli._cmd_export_run if command == "run" else cli._cmd_artifacts
    options = SimpleNamespace(run_id="run", export_id="abc", max_bytes=100, limit=1, to="export.txt")
    export(options)
    saved = (project.root / "export.txt").read_text()
    if command == "run":
        assert json.loads(saved)["run_id"] == "run"
    else:
        assert saved == "ok"
    options.to = str(project.outside / "second.txt")
    with pytest.raises(ValueError, match="project"):
        export(options)
    assert not list(project.outside.iterdir())


@pytest.mark.parametrize("kind", ["skills", "plugins", "gateway", "mcp", "mcp-cache"])
def test_relative_store_read_after_write_uses_same_project_path(project, kind):
    if kind == "skills":
        store = SkillStore(root=Path("skills"))
        store.save("demo", "first")
        snapshot = store.backup()
        store.save("demo", "second")
        store.rollback(snapshot["backup_id"])
        assert store.view("demo")["content"] == "first"
    elif kind == "plugins":
        store = NativePluginManager(root=Path("plugins"))
        store.set_enabled("demo", True)
        assert store.get("demo")["enabled"]
    elif kind == "gateway":
        store = GatewayConfigStore(path=Path("settings.json"))
        store.save_platform("local", {"home_channel": "one"})
        assert store.load()["platforms"]["local"]["home_channel"] == "one"
    elif kind == "mcp":
        store = MCPAggregator(config_path=Path("mcp.json"))
        store.config = {"servers": [{"name": "test"}]}
        store._save_config()
        assert MCPAggregator(config_path=Path("mcp.json")).config["servers"][0]["name"] == "test"
    else:
        store = MCPTokenStore("demo", root=Path("mcp-cache"))
        store._save({"version": 1})
        assert store._load() == {"version": 1}
    assert not list(project.outside.iterdir())


def test_explicit_memory_store_remains_in_memory(project):
    with closing(AgentSessionStore(Path(":memory:"))._connect()) as connection:
        assert connection.execute("PRAGMA database_list").fetchone()[2] == ""
    assert not (project.root / ":memory:").exists()


def test_env_fallback_writes_only_to_selected_project(project, monkeypatch):
    monkeypatch.delenv("AIASK_LOAD_PROJECT_ENV", raising=False)
    monkeypatch.delitem(sys.modules, "aiask_hermetic_test_session", raising=False)
    monkeypatch.setenv("AIASK_AGENT_LOAD_PROJECT_ENV", "1")
    monkeypatch.setenv("AIASK_AGENT_MODEL", "initial")
    monkeypatch.setattr(env_config, "discover_project_root", lambda: None)
    monkeypatch.setattr(env_config, "_LOADED_ENV_PATH", None)
    monkeypatch.setattr(env_config, "_LOADED_ENV_SOURCE", "none")
    (project.outside / ".env").write_text("AIASK_AGENT_MODEL=unrelated\n")
    env_config.update_project_env_values({"AIASK_AGENT_MODEL": "demo"})
    assert "demo" in (project.root / ".env").read_text()
    assert (project.outside / ".env").read_text() == "AIASK_AGENT_MODEL=unrelated\n"


def test_named_external_config_is_still_readable_but_cannot_be_saved(project):
    path = project.outside / "mcp.json"
    existing = {"servers": [{"name": "demo"}]}
    path.write_text(json.dumps(existing))
    manager = MCPAggregator(path)
    assert manager.config == existing
    manager.config = {"servers": []}
    with pytest.raises(ValueError, match="project"):
        manager._save_config()
    assert json.loads(path.read_text()) == existing


def test_relative_environment_file_can_be_reloaded_from_unrelated_cwd(project, monkeypatch):
    name = "settings.env"
    monkeypatch.setenv("AIASK_AGENT_MODEL", "start")
    monkeypatch.setattr(env_config, "_LOADED_ENV_PATH", None)
    monkeypatch.setattr(env_config, "_LOADED_ENV_SOURCE", "none")
    env_config.update_project_env_values({"AIASK_AGENT_MODEL": "demo"}, explicit_path=name)
    loaded = env_config.load_project_env(explicit_path=name, force=True)
    assert loaded == project.root / name
    assert not list(project.outside.iterdir())
