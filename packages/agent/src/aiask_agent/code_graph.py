from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
import tomllib
import os
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from aiask_quant_core.checkout import clean_revision, graph_storage

from .tools.policy import ToolPolicy


TOOL_NAME = "agent_code_graph_query"
MAX_LIMIT = 100
MAX_DEPTH = 5


def build_code_graph_query_handler(policy: ToolPolicy):
    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        return query_code_graph(arguments, policy=policy)

    return handler


def query_code_graph(arguments: dict[str, Any], *, policy: ToolPolicy) -> dict[str, Any]:
    action = str(arguments.get("action") or "summary").strip().lower()
    limit = _bounded_int(arguments.get("limit"), default=20, minimum=1, maximum=MAX_LIMIT)
    try:
        graph_dir, graph, endpoint_map, summary = _read_graph(arguments.get("graph_dir"), policy)
        nodes = list(graph.get("nodes") or [])
        links = list(graph.get("links") or graph.get("edges") or [])
        by_id = {str(node["id"]): node for node in nodes}
        if len(by_id) != len(nodes) or not all(isinstance(link, dict) for link in links):
            raise ValueError("Malformed code graph")
    except Exception as exc:
        return _envelope(False, data=None, error=str(exc), error_code="CODE_GRAPH_UNAVAILABLE")

    if action == "summary":
        return _envelope(True, data=_summary_payload(graph_dir, nodes, links, endpoint_map, summary), error=None)
    if action == "search":
        query = str(arguments.get("query") or "").strip()
        if not query:
            return _envelope(False, data=None, error="query is required for action=search", error_code="QUERY_REQUIRED")
        return _envelope(True, data={"query": query, "matches": _search_nodes(nodes, query, limit=limit)}, error=None)
    if action == "endpoint":
        query = str(arguments.get("endpoint") or arguments.get("query") or "").strip()
        return _envelope(True, data=_endpoint_payload(endpoint_map, query=query, limit=limit), error=None)
    if action == "explain":
        query = str(arguments.get("node") or arguments.get("query") or "").strip()
        if not query:
            return _envelope(False, data=None, error="node or query is required for action=explain", error_code="NODE_REQUIRED")
        node = _best_node(nodes, query)
        if not node:
            return _envelope(False, data={"query": query}, error=f"node not found: {query}", error_code="NODE_NOT_FOUND")
        return _envelope(True, data=_explain_node(node, by_id, links, limit=limit), error=None)
    if action == "affected":
        query = str(arguments.get("node") or arguments.get("query") or "").strip()
        if not query:
            return _envelope(False, data=None, error="node or query is required for action=affected", error_code="NODE_REQUIRED")
        node = _best_node(nodes, query)
        if not node:
            return _envelope(False, data={"query": query}, error=f"node not found: {query}", error_code="NODE_NOT_FOUND")
        depth = _bounded_int(arguments.get("depth"), default=2, minimum=1, maximum=MAX_DEPTH)
        relation = str(arguments.get("relation") or "calls").strip()
        return _envelope(
            True,
            data=_affected_nodes(node, by_id, links, relation=relation, depth=depth, limit=limit),
            error=None,
        )
    return _envelope(
        False,
        data={"allowed_actions": ["summary", "search", "endpoint", "explain", "affected"]},
        error=f"unsupported code graph action: {action}",
        error_code="UNSUPPORTED_ACTION",
    )


def _selected_checkout(roots: list[Path]) -> Path:
    # Project policy owns the lookup. An installed wheel's Python prefix
    # must never become an implicit workspace.
    for root in roots:
        if (root / ".git").exists() and (root / "pyproject.toml").is_file():
            return root
    raise FileNotFoundError("No Git project in the allowed workspaces. Set a project root or specify graph_dir.")


def _explicit_graph(raw: str, roots: list[Path]) -> Path:
    path = Path(raw).expanduser()
    candidates = [path] if path.is_absolute() else [root / path for root in roots]
    for candidate in candidates:
        for directory in (candidate, candidate / "curated"):
            if directory.resolve() != directory or not any(directory.is_relative_to(root) for root in roots):
                continue
            if (directory / "core.graph.json").is_file():
                return directory
    raise FileNotFoundError("No curated graph found in the allowed workspaces")


def _load_json(path: Path, *, optional: bool = False, checksums: dict | None = None) -> dict[str, Any]:
    if path.resolve() != path:
        raise ValueError("Code graph artifacts must not be symlinks")
    if optional and not path.exists():
        return {}
    if not path.is_file():
        raise FileNotFoundError("Code graph unavailable. Build the current revision with make code-graph.")
    raw = path.read_bytes()
    if checksums is not None and checksums.get(path.name) != sha256(raw).hexdigest():
        raise ValueError(f"Modified code graph artifact: {path.name}")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Invalid code graph artifact")
    return result


def _validate_current(
    checkout: Path, identity: dict[str, str], run: dict, graph: dict, summary: dict, endpoints: dict,
) -> None:
    provenance = run["provenance"]
    if (provenance.get("format_version") != 1 or provenance.get("engine") != "python"
            or any(provenance.get(key) != value for key, value in identity.items())
            or datetime.fromisoformat(provenance["generated_at"]).utcoffset() != timedelta(0)
            or any(item.get("provenance") != provenance for item in (graph["graph"], summary, endpoints))):
        raise ValueError("Code graph provenance does not match this clean checkout")
    counts = {"nodes": len(graph["nodes"]), "edges": len(graph["links"])}
    if (summary["core"] != counts or run["counts"]["core"] != counts
            or endpoints["endpoint_count"] != len(endpoints["endpoints"])):
        raise ValueError("Incomplete code graph")
    manifest = checkout / "pyproject.toml"
    if manifest.resolve() != manifest:
        raise ValueError("Linked package manifest")
    order = tomllib.loads(manifest.read_text(encoding="utf-8"))["tool"]["hermes-aiask"]["package_order"]
    packages = summary["packages"]
    if (not packages or set(packages) != {Path(item).name for item in order}
            or any(row["nodes"] <= 0 for row in packages.values())):
        raise ValueError("Code graph has incomplete package coverage")
    directory = graph_storage(checkout) / identity["revision"] / "curated"
    for filename in summary["outputs"].values():
        target = Path(filename)
        if target.parent != directory or target.resolve() != target or not target.is_file():
            raise ValueError("Code graph output missing or linked")
    if clean_revision(checkout) != identity:
        raise ValueError("The checkout changed while reading the code graph")


def _read_graph(value: Any, policy: ToolPolicy) -> tuple[Path, dict, dict, dict]:
    roots = [Path(item).expanduser().resolve() for item in policy.workspace_roots if item]
    raw = str(value or os.getenv("AIASK_CODE_GRAPH_DIR") or "").strip()
    checksums = None
    if raw:
        directory = _explicit_graph(raw, roots)
    else:
        checkout = _selected_checkout(roots)
        identity = clean_revision(checkout)
        directory = graph_storage(checkout) / identity["revision"] / "curated"
        run = _load_json(directory.parent / "RUN_SUMMARY.json")
        checksums = run["sha256"]
        if not isinstance(checksums, dict):
            raise ValueError("Missing code graph checksums")
    graph = _load_json(directory / "core.graph.json", checksums=checksums)
    endpoints = _load_json(directory / "endpoint-map.json", optional=bool(raw), checksums=checksums)
    summary = _load_json(directory / "CURATED_SUMMARY.json", optional=bool(raw), checksums=checksums)
    if not raw:
        _validate_current(checkout, identity, run, graph, summary, endpoints)
    return directory, graph, endpoints, summary


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _node_payload(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": node.get("id"),
        "label": node.get("label"),
        "file_type": node.get("file_type"),
        "source_file": node.get("source_file"),
        "source_location": node.get("source_location"),
        "community": node.get("community"),
    }


def _node_score(node: dict[str, Any], query: str) -> int:
    q = query.lower()
    node_id = str(node.get("id") or "")
    label = str(node.get("label") or "")
    source_file = str(node.get("source_file") or "")
    fields = [node_id.lower(), label.lower(), source_file.lower()]
    if node_id == query:
        return 1000
    if label == query:
        return 950
    if node_id.lower() == q:
        return 900
    if label.lower() == q:
        return 850
    if q in fields[0]:
        return 700
    if q in fields[1]:
        return 650
    if q in fields[2]:
        return 500
    return 0


def _search_nodes(nodes: list[dict[str, Any]], query: str, *, limit: int) -> list[dict[str, Any]]:
    ranked = sorted(
        ((score, index, node) for index, node in enumerate(nodes) if (score := _node_score(node, query)) > 0),
        key=lambda item: (-item[0], item[1]),
    )
    return [{**_node_payload(node), "score": score} for score, _, node in ranked[:limit]]


def _best_node(nodes: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    matches = _search_nodes(nodes, query, limit=1)
    if not matches:
        return None
    node_id = str(matches[0].get("id"))
    return next((node for node in nodes if str(node.get("id")) == node_id), None)


def _explain_node(
    node: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    links: list[dict[str, Any]],
    *,
    limit: int,
) -> dict[str, Any]:
    node_id = str(node.get("id"))
    neighbors: list[dict[str, Any]] = []
    degree = 0
    for link in links:
        source = str(link.get("source") or "")
        target = str(link.get("target") or "")
        if source != node_id and target != node_id:
            continue
        degree += 1
        if len(neighbors) >= limit:
            continue
        direction = "out" if source == node_id else "in"
        neighbor_id = target if source == node_id else source
        neighbors.append(
            {
                "direction": direction,
                "relation": link.get("relation"),
                "endpoint_relation": link.get("endpoint_relation"),
                "confidence": link.get("confidence"),
                "source_file": link.get("source_file"),
                "source_location": link.get("source_location"),
                "node": _node_payload(by_id.get(neighbor_id, {"id": neighbor_id})),
            }
        )
    return {"node": _node_payload(node), "degree": degree, "neighbors": neighbors}


def _affected_nodes(
    node: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    links: list[dict[str, Any]],
    *,
    relation: str,
    depth: int,
    limit: int,
) -> dict[str, Any]:
    start = str(node.get("id"))
    frontier = {start}
    seen = {start}
    affected: list[dict[str, Any]] = []
    for level in range(1, depth + 1):
        next_frontier: set[str] = set()
        for link in links:
            if relation and relation != "*" and str(link.get("relation") or "") != relation:
                continue
            source = str(link.get("source") or "")
            target = str(link.get("target") or "")
            if target not in frontier or source in seen:
                continue
            seen.add(source)
            next_frontier.add(source)
            affected.append(
                {
                    "depth": level,
                    "via": {
                        "relation": link.get("relation"),
                        "endpoint_relation": link.get("endpoint_relation"),
                        "source_file": link.get("source_file"),
                        "source_location": link.get("source_location"),
                    },
                    "node": _node_payload(by_id.get(source, {"id": source})),
                }
            )
            if len(affected) >= limit:
                return {"start": _node_payload(node), "relation": relation, "depth": depth, "nodes": affected}
        frontier = next_frontier
        if not frontier:
            break
    return {"start": _node_payload(node), "relation": relation, "depth": depth, "nodes": affected}


def _endpoint_payload(endpoint_map: dict[str, Any], *, query: str, limit: int) -> dict[str, Any]:
    endpoints = list(endpoint_map.get("endpoints") or [])
    if not query:
        return {
            "endpoint_count": endpoint_map.get("endpoint_count", len(endpoints)),
            "matched_count": endpoint_map.get("matched_count"),
            "server_only_count": endpoint_map.get("server_only_count"),
            "desktop_only_count": endpoint_map.get("desktop_only_count"),
            "endpoints": endpoints[:limit],
        }
    q = query.lower().split("?", 1)[0]
    matches = []
    for item in endpoints:
        path = str(item.get("path") or "")
        desktop_literals = " ".join(str(row.get("literal") or "") for row in item.get("desktop") or [])
        if q in path.lower() or q in desktop_literals.lower():
            matches.append(item)
        if len(matches) >= limit:
            break
    return {"query": query, "matches": matches}


def _summary_payload(
    graph_dir: Path,
    nodes: list[dict[str, Any]],
    links: list[dict[str, Any]],
    endpoint_map: dict[str, Any],
    summary: dict[str, Any],
) -> dict[str, Any]:
    return {
        "graph_dir": str(graph_dir),
        "provenance": summary.get("provenance"),
        "cli": summary.get("cli"),
        "core": summary.get("core") or {"nodes": len(nodes), "edges": len(links)},
        "original": summary.get("original"),
        "packages": summary.get("packages"),
        "endpoint_map": {
            "endpoint_count": endpoint_map.get("endpoint_count"),
            "matched_count": endpoint_map.get("matched_count"),
            "server_only_count": endpoint_map.get("server_only_count"),
            "desktop_only_count": endpoint_map.get("desktop_only_count"),
        },
        "outputs": summary.get("outputs") or {},
    }


def _envelope(success: bool, *, data: Any, error: str | None, error_code: str | None = None) -> dict[str, Any]:
    payload = {
        "success": success,
        "data": data,
        "error": error,
        "meta": {
            "trace_id": f"aiask-agent:{TOOL_NAME}:{int(time.time() * 1000)}:{uuid4().hex[:8]}",
            "source_chain": ["aiask_agent.code_graph"],
            "side_effect": {
                "level": "read_only",
                "target": TOOL_NAME,
                "confirmation_required": False,
                "idempotent": True,
            },
        },
    }
    if error_code:
        payload["error_code"] = error_code
    return payload
