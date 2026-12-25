import argparse
import ast
import json
import re
import sys
import tomllib
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _integration_paths import project_path
from code_graph._outputs import output_directory
from code_graph.build_aiask_graphify_corpus import package_sources
from code_graph.run_graphify_ast import _main_guard, _module_name


NOISE_LABELS = {
    "Any",
    "str",
    "int",
    "bool",
    "float",
    "bytes",
    "object",
    "type",
    "list",
    "dict",
    "set",
    "tuple",
    "None",
    "Path",
    "datetime",
    "date",
    "DataFrame",
    "Series",
    "ndarray",
    "Connection",
    "Callable",
    "Awaitable",
    "Optional",
    "AST",
    "BaseHTTPRequestHandler",
    "BaseModel",
    "Counter",
    "Enum",
    "FastAPI",
    "HTTPException",
    "JSONResponse",
    "Request",
    "RuntimeError",
    "StreamingResponse",
    "ThreadingHTTPServer",
    "ZoneInfo",
    "enum",
    "timedelta",
}

NOISE_LABEL_PREFIXES = (
    ".",
)


def _load_graph(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_graph(path: Path, nodes: list[dict[str, Any]], links: list[dict[str, Any]], *, meta: dict[str, Any]) -> None:
    path = project_path(path, name="curated graph")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "directed": True,
        "multigraph": False,
        "graph": meta,
        "nodes": nodes,
        "links": links,
        "hyperedges": [],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _source_file(node: dict[str, Any]) -> str:
    return str(node.get("source_file") or "").replace("\\", "/")


def _label(node: dict[str, Any]) -> str:
    return str(node.get("label") or "")


def _is_test_source(source_file: str) -> bool:
    return (
        "/tests/" in source_file
        or source_file.endswith(".test.ts")
        or source_file.endswith(".test.tsx")
        or source_file.endswith("_test.py")
        or "/test_" in source_file
        or source_file.split("/")[-1].startswith("test_")
    )


def _is_doc_source(source_file: str) -> bool:
    return source_file == "AGENT.md" or source_file.startswith("docs/")


def _classify(nodes: list[dict[str, Any]], sources: dict[str, str]) -> None:
    for node in nodes:
        source = _source_file(node).removeprefix("./")
        if ".." in Path(source).parts or Path(source).is_absolute():
            node["package"] = None
            continue
        node["source_file"] = source
        node["package"] = next((key for key, prefix in sources.items() if source.startswith(prefix)), None)


def _is_noise_node(node: dict[str, Any]) -> bool:
    label = _label(node)
    source_file = _source_file(node)
    if not source_file:
        return True
    if label in NOISE_LABELS:
        return True
    if any(label.startswith(prefix) for prefix in NOISE_LABEL_PREFIXES):
        return True
    if node.get("file_type") == "rationale":
        return True
    return False


def _subgraph(
    nodes: list[dict[str, Any]],
    links: list[dict[str, Any]],
    keep_node,
    *,
    name: str,
    original_counts: dict[str, int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    kept_nodes = [dict(node) for node in nodes if keep_node(node)]
    kept_ids = {node["id"] for node in kept_nodes}
    kept_links = [
        dict(link)
        for link in links
        if link.get("source") in kept_ids and link.get("target") in kept_ids
    ]
    _assign_components(kept_nodes, kept_links)
    meta = {
        "name": name,
        "mode": "aiask_curated_graph",
        "node_count": len(kept_nodes),
        "edge_count": len(kept_links),
        "original_counts": original_counts,
    }
    return kept_nodes, kept_links, meta


def _assign_components(nodes: list[dict[str, Any]], links: list[dict[str, Any]]) -> None:
    adjacency: dict[str, set[str]] = defaultdict(set)
    for link in links:
        source = str(link.get("source") or "")
        target = str(link.get("target") or "")
        if source and target:
            adjacency[source].add(target)
            adjacency[target].add(source)

    node_ids = [str(node.get("id")) for node in nodes]
    visited: set[str] = set()
    component_by_node: dict[str, int] = {}
    component_id = 0
    for node_id in node_ids:
        if node_id in visited:
            continue
        queue = deque([node_id])
        visited.add(node_id)
        while queue:
            current = queue.popleft()
            component_by_node[current] = component_id
            for nxt in adjacency.get(current, set()):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        component_id += 1

    for node in nodes:
        node["community"] = component_by_node.get(str(node.get("id")), -1)


def _degree_report(nodes: list[dict[str, Any]], links: list[dict[str, Any]], limit: int = 25) -> list[dict[str, Any]]:
    degree = Counter()
    for link in links:
        degree[str(link.get("source"))] += 1
        degree[str(link.get("target"))] += 1
    by_id = {str(node.get("id")): node for node in nodes}
    rows = []
    for node_id, count in degree.most_common(limit):
        node = by_id.get(node_id)
        if not node:
            continue
        rows.append(
            {
                "id": node_id,
                "label": node.get("label"),
                "source_file": node.get("source_file"),
                "source_location": node.get("source_location"),
                "degree": count,
            }
        )
    return rows


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower() or "root"


def _endpoint_path(value: str) -> str:
    return value.split("?", 1)[0].strip()


def _index_nodes(nodes: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], list[str]]]:
    by_id = {str(node.get("id")): node for node in nodes}
    by_source_label: dict[tuple[str, str], list[str]] = defaultdict(list)
    for node in nodes:
        by_source_label[(_source_file(node), _label(node))].append(str(node.get("id")))
    return by_id, by_source_label


def _cli_inventory(
    workspace: Path,
    sources: dict[str, str],
    nodes: list[dict[str, Any]],
    links: list[dict[str, Any]],
    *,
    strict: bool,
) -> dict[str, dict[str, Any]]:
    """Classify declared commands and runnable CLI modules, not arbitrary script names."""
    files = {_source_file(n): n for n in nodes if n["package"] and _label(n) == Path(_source_file(n)).name}
    callables = {n["callable"]: n["id"] for n in nodes if n.get("package") and n.get("callable")}
    reexports = {key: value for n in files.values() for key, value in n.get("reexports", {}).items()}
    console: dict[str, Any] = {}
    modules: dict[str, Any] = {}

    def add_command(name: str, kind: str, source: str, target: str) -> None:
        file = files[source]
        command = name if kind == "console_script" else f"python -m {name}"
        destination = file["id"]
        if kind == "console_script":
            symbol = target.replace(":", ".", 1)
            seen = set()
            while symbol in reexports and symbol not in seen:
                seen.add(symbol)
                symbol = reexports[symbol]
            if strict and symbol not in callables:
                raise ValueError(f"Unresolved console callable: {command} -> {target}")
            destination = callables.get(symbol, destination)
        row = {"target": target, "package": file["package"], "source_file": source}
        bucket = console if kind == "console_script" else modules
        if name in bucket:
            raise ValueError(f"Duplicate CLI: {command}")
        bucket[name] = row
        cli_id = f"cli:{command}"
        nodes.append({**row, "id": cli_id, "label": command, "file_type": "cli", "cli_kind": kind})
        links.append({"source": cli_id, "target": destination, "relation": "calls",
                      "confidence": "EXTRACTED", "source_file": source})

    for package, prefix in sources.items():
        manifest = workspace / "packages" / package / "pyproject.toml"
        if not manifest.is_file() and not strict:
            continue
        config = tomllib.loads(manifest.read_text(encoding="utf-8"))
        for name, target in config.get("project", {}).get("scripts", {}).items():
            stem = prefix + target.split(":", 1)[0].strip().replace(".", "/")
            source = next((stem + s for s in (".py", "/__init__.py") if stem + s in files), None)
            if source:
                add_command(name, "console_script", source, target)
            elif strict:
                raise ValueError(f"Unresolved console script: {package}:{name} -> {target}")

    for source, node in files.items():
        relative = Path(source)
        if not source.endswith(".py") or relative.name == "__init__.py" or ".." in relative.parts:
            continue
        runnable = node.get("runnable")
        if runnable is None:  # Imported Graphify nodes lack Python AST flags.
            path = workspace / relative
            if not path.is_file() or path.resolve() != path:
                continue
            runnable = relative.name == "__main__.py" or _main_guard(ast.parse(path.read_bytes(), filename=source))
        if runnable:
            module = _module_name(relative).removesuffix(".__main__")
            add_command(module, "module", source, module)
    return {"console_scripts": console, "modules": modules}


def _ensure_endpoint_node(nodes_by_id: dict[str, dict[str, Any]], nodes: list[dict[str, Any]], path: str) -> str:
    endpoint_id = f"endpoint_{_slug(path)}"
    if endpoint_id in nodes_by_id and nodes_by_id[endpoint_id].get("label") != path:
        endpoint_id = f"endpoint:{path}"
    if endpoint_id not in nodes_by_id:
        node = {
            "id": endpoint_id,
            "label": path,
            "norm_label": path.lower(),
            "file_type": "endpoint",
            "source_file": "aiask:endpoints",
            "source_location": None,
            "community": -1,
        }
        nodes.append(node)
        nodes_by_id[endpoint_id] = node
    return endpoint_id


def _http_routes(path: Path):
    tree = ast.parse(path.read_bytes(), filename=str(path))
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for route in function.decorator_list:
            if not isinstance(route, ast.Call) or not isinstance(route.func, ast.Attribute):
                continue
            verb = route.func.attr
            if verb not in {"get", "post", "patch", "put", "delete", "options", "head", "api_route"}:
                continue
            kwargs = {kw.arg: kw.value for kw in route.keywords}
            value = route.args[0] if route.args else kwargs.get("path")
            endpoint = _endpoint_path(ast.literal_eval(value))
            methods = [verb] if verb != "api_route" else ast.literal_eval(kwargs["methods"])
            for method in methods:
                yield method.upper(), endpoint, function.name, route.lineno


def _augment_endpoint_edges(
    nodes: list[dict[str, Any]], links: list[dict[str, Any]], *, workspace: Path,
) -> dict[str, Any]:
    """Attach HTTP methods (including multiline api_route sets) without running the app."""
    nodes_by_id, by_source_label = _index_nodes(nodes)
    endpoint_rows: dict[str, dict[str, Any]] = {}
    sources = {_source_file(node) for node in nodes if node.get("package")}
    for source in sorted(sources):
        if not (source.endswith("/aiask_agent/server.py") or "/aiask_agent/routes/" in source):
            continue
        path = workspace / source
        if path.suffix != ".py" or path.resolve() != path or not path.is_file():
            continue
        for method, endpoint, handler, line in _http_routes(path):
            candidates = by_source_label.get((source, f"{handler}()")) or by_source_label.get((source, path.name))
            if not candidates:
                continue
            endpoint_id = _ensure_endpoint_node(nodes_by_id, nodes, endpoint)
            links.append({
                "source": candidates[0], "target": endpoint_id, "relation": "calls", "method": method,
                "endpoint_relation": "serves_endpoint", "confidence": "EXTRACTED", "confidence_score": 1.0,
                "weight": 1.0, "source_file": source, "source_location": f"L{line}",
            })
            row = endpoint_rows.setdefault(endpoint, {"path": endpoint, "server": []})
            row["server"].append({"method": method, "handler": handler, "line": line, "source_file": source})

    _assign_components(nodes, links)
    endpoint_map = sorted(endpoint_rows.values(), key=lambda item: item["path"])
    # This tree is backend-only: there is no HTTP client in-repo to match server
    # routes against, so the map is a server-route inventory rather than a
    # client/server drift report. The matched / *_only counters are kept at 0 for
    # schema compatibility with consumers that still read them.
    return {
        "endpoint_count": len(endpoint_map),
        "method_count": sum(len(item["server"]) for item in endpoint_map),
        "matched_count": 0,
        "server_only_count": sum(1 for item in endpoint_map if item["server"]),
        "desktop_only_count": 0,
        "endpoints": endpoint_map,
    }


def _cross_package_edges(nodes: list[dict[str, Any]], links: list[dict[str, Any]], limit: int = 300) -> list[dict[str, Any]]:
    by_id = {str(node.get("id")): node for node in nodes}
    rows: list[dict[str, Any]] = []
    for link in links:
        source = by_id.get(str(link.get("source")))
        target = by_id.get(str(link.get("target")))
        if not source or not target:
            continue
        source_pkg = source.get("package")
        target_pkg = target.get("package")
        if not source_pkg or not target_pkg or source_pkg == target_pkg:
            continue
        if _is_noise_node(source) or _is_noise_node(target):
            continue
        rows.append(
            {
                "source_package": source_pkg,
                "target_package": target_pkg,
                "source": source.get("label"),
                "target": target.get("label"),
                "relation": link.get("relation"),
                "confidence": link.get("confidence"),
                "source_file": link.get("source_file"),
                "source_location": link.get("source_location"),
            }
        )
    return rows[:limit]


def _write_markdown_report(path: Path, report: dict[str, Any]) -> None:
    lines = [
        "# AIASK code graph",
        "",
        f"Source `{report['provenance'].get('revision', 'imported')}`",
        f"State `{report['provenance']['source_state']}`",
        f"Generated `{report['provenance'].get('generated_at', 'unknown')}`",
        "",
        "## Outputs",
    ]
    for key, value in report["outputs"].items():
        lines.append(f"- `{key}`: `{value}`")

    lines += [
        "",
        "## Counts",
        f"- Original: {report['original']['nodes']} nodes, {report['original']['edges']} edges",
        f"- Core curated: {report['core']['nodes']} nodes, {report['core']['edges']} edges",
        f"- Tests-only: {report['tests']['nodes']} nodes, {report['tests']['edges']} edges",
        f"- Docs-only: {report['docs']['nodes']} nodes, {report['docs']['edges']} edges",
        f"- Endpoint map: {report['endpoint_map']['endpoint_count']} endpoints, "
        f"{report['endpoint_map']['method_count']} HTTP methods",
        "",
        "## Package Subgraphs",
    ]
    for name, item in report["packages"].items():
        lines.append(f"- `{name}`: {item['nodes']} nodes, {item['edges']} edges")

    lines += ["", "## Core Hub Nodes"]
    for row in report["core_top_nodes"]:
        lines.append(
            f"- `{row['label']}` ({row['degree']}): `{row['source_file']}:{row['source_location']}`"
        )

    lines += ["", "## Cross-Package Edge Samples"]
    for row in report["cross_package_edges"][:40]:
        lines.append(
            f"- `{row['source_package']}` -> `{row['target_package']}`: "
            f"`{row['source']}` --{row['relation']}--> `{row['target']}` "
            f"({row['confidence']}, `{row['source_file']}:{row['source_location']}`)"
        )

    lines += ["", "## Endpoint Samples"]
    for row in report["endpoint_map"]["endpoints"][:30]:
        server = ", ".join(f"{item['method']}:{item['handler']}" for item in row["server"][:3]) or "-"
        lines.append(f"- `{row['path']}`: server `{server}`")

    lines += [
        "",
        "## Notes",
        "- Core graph excludes tests, docs, rationale nodes, and obvious Python/TypeScript builtin type hubs.",
        "- Subgraph `community` values are weak connected component ids after filtering, not Leiden communities.",
        "- Keep using the original full graph for forensic detail; use curated outputs for Agent/tool integration experiments.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Curate the AIASK Graphify output into usable subgraphs.")
    parser.add_argument("--graph", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--published-dir")
    parser.add_argument("--provenance", type=json.loads, default={"source_state": "imported"})
    args = parser.parse_args()

    graph_path = project_path(args.graph, name="--graph")
    out_dir = output_directory(args.out)
    workspace = project_path(Path(args.workspace).resolve(), name="--workspace")
    published = project_path(args.published_dir or out_dir, name="--published-dir")
    provenance = args.provenance
    out_dir.mkdir(parents=True, exist_ok=True)

    report = curate(graph_path, workspace, out_dir, published, provenance)
    print(json.dumps({k: report[k] for k in ("original", "core")} if args.quiet else report, ensure_ascii=False))


def curate(graph_path: Path, workspace: Path, out_dir: Path, published: Path, provenance: dict) -> dict:
    graph = _load_graph(graph_path)
    nodes = list(graph.get("nodes") or [])
    links = list(graph.get("links") or graph.get("edges") or [])
    original_counts = {"nodes": len(nodes), "edges": len(links)}

    sources = package_sources(workspace)
    _classify(nodes, sources)
    strict = provenance.get("source_state") == "clean"
    if strict and graph.get("graph", {}).get("provenance") != provenance:
        raise ValueError("Source graph does not match this revision")
    cli = _cli_inventory(workspace, sources, nodes, links, strict=strict)

    def core_keep(node: dict[str, Any]) -> bool:
        source_file = _source_file(node)
        return bool(node.get("package")) and not _is_test_source(source_file) and not _is_noise_node(node)

    core_nodes, core_links, core_meta = _subgraph(
        nodes,
        links,
        core_keep,
        name="aiask-core-curated",
        original_counts=original_counts,
    )
    endpoint_report = _augment_endpoint_edges(core_nodes, core_links, workspace=workspace)
    core_meta.update(node_count=len(core_nodes), edge_count=len(core_links))
    endpoint_report["provenance"] = provenance
    core_meta["endpoint_count"] = endpoint_report["endpoint_count"]
    core_meta["endpoint_matched_count"] = endpoint_report["matched_count"]
    _write_graph(out_dir / "core.graph.json", core_nodes, core_links, meta={**core_meta, "provenance": provenance})

    packages: dict[str, dict[str, int]] = {}
    for package in sources:
        pkg_nodes, pkg_links, pkg_meta = _subgraph(
            nodes,
            links,
            lambda node, package=package: node.get("package") == package and not _is_noise_node(node),
            name=f"aiask-{package}",
            original_counts=original_counts,
        )
        if strict and not pkg_nodes:
            raise ValueError(f"Missing package graph: {package}")
        _write_graph(out_dir / f"{package}.graph.json", pkg_nodes, pkg_links, meta={**pkg_meta, "provenance": provenance})
        packages[package] = {"nodes": len(pkg_nodes), "edges": len(pkg_links)}

    tests_nodes, tests_links, tests_meta = _subgraph(
        nodes,
        links,
        lambda node: _is_test_source(_source_file(node)) and not _is_noise_node(node),
        name="aiask-tests",
        original_counts=original_counts,
    )
    _write_graph(out_dir / "tests.graph.json", tests_nodes, tests_links, meta={**tests_meta, "provenance": provenance})

    docs_nodes, docs_links, docs_meta = _subgraph(
        nodes,
        links,
        lambda node: _is_doc_source(_source_file(node)) and not _is_noise_node(node),
        name="aiask-docs",
        original_counts=original_counts,
    )
    _write_graph(out_dir / "docs.graph.json", docs_nodes, docs_links, meta={**docs_meta, "provenance": provenance})

    cross_edges = _cross_package_edges(core_nodes, core_links)
    project_path(out_dir / "cross-package-edges.json").write_text(
        json.dumps(cross_edges, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    project_path(out_dir / "endpoint-map.json").write_text(
        json.dumps(endpoint_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    report = {
        "provenance": provenance,
        "cli": cli,
        "original": original_counts,
        "core": {"nodes": len(core_nodes), "edges": len(core_links)},
        "tests": {"nodes": len(tests_nodes), "edges": len(tests_links)},
        "docs": {"nodes": len(docs_nodes), "edges": len(docs_links)},
        "packages": packages,
        "core_top_nodes": _degree_report(core_nodes, core_links),
        "cross_package_edges": cross_edges,
        "endpoint_map": {
            **{k: v for k, v in endpoint_report.items() if k != "endpoints"},
            "endpoints": endpoint_report["endpoints"][:100],
        },
        "outputs": {
            "core": str(published / "core.graph.json"),
            **{package: str(published / f"{package}.graph.json") for package in sources},
            "tests": str(published / "tests.graph.json"),
            "docs": str(published / "docs.graph.json"),
            "cross_package_edges": str(published / "cross-package-edges.json"),
            "endpoint_map": str(published / "endpoint-map.json"),
        },
    }
    project_path(out_dir / "CURATED_SUMMARY.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _write_markdown_report(project_path(out_dir / "CURATED_REPORT.md"), report)
    return report


if __name__ == "__main__":
    main()
