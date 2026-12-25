"""Extract a directed, offline graph without importing any workspace modules."""

import argparse
import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _integration_paths import project_path
from code_graph._outputs import output_directory


def _module_name(relative: Path) -> str:
    parts = relative.with_suffix("").parts
    if len(parts) > 3 and parts[0] == "packages" and parts[2] == "src":
        parts = parts[3:]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _main_guard(tree: ast.Module) -> bool:
    for stmt in tree.body:
        if not isinstance(stmt, ast.If) or not isinstance(stmt.test, ast.Compare):
            continue
        test = stmt.test
        if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
            continue
        operands = (test.left, test.comparators[0])
        if (any(isinstance(v, ast.Name) and v.id == "__name__" for v in operands)
                and any(isinstance(v, ast.Constant) and v.value == "__main__" for v in operands)):
            return True
    return False


class _PythonGraph(ast.NodeVisitor):
    """Index definitions first. Resolve only named in-corpus imports and calls."""

    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.symbols: dict[str, str] = {}
        self.modules: dict[str, str] = {}
        self.edges: list[tuple[str, list[str], str, str, int]] = []

    def add_file(self, corpus: Path, path: Path) -> None:
        relative = path.relative_to(corpus)
        self.source = relative.as_posix()
        self.module = _module_name(relative)
        self.package = self.module if path.name == "__init__.py" else self.module.rpartition(".")[0]
        tree = ast.parse(path.read_bytes(), filename=self.source)
        file_id = f"file:{self.source}"
        if self.module in self.modules:
            raise ValueError(f"Duplicate Python module: {self.module} ({self.source})")
        self.modules[self.module] = file_id
        self.reexports = {}
        self.nodes.append({
            "id": file_id, "reexports": self.reexports, "label": path.name, "source_file": self.source, "source_location": "L1",
            "file_type": "code", "module": self.module, "runnable": _main_guard(tree) or path.name == "__main__.py",
        })
        self.scopes = [(self.module, file_id)]
        self.aliases: list[dict[str, str]] = [{}]
        self.classes: list[str] = []
        self.visit(tree)

    def _edge(self, targets: list[str], relation: str, line: int) -> None:
        self.edges.append((self.scopes[-1][1], targets, relation, self.source, line))

    def _definition(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        is_class = isinstance(node, ast.ClassDef)
        name = f"{self.scopes[-1][0]}.{node.name}"
        node_id = f"{name}:{node.lineno}"
        self.symbols[name] = node_id
        self.nodes.append({
            "id": node_id, "label": node.name if is_class else f"{node.name}()", "file_type": "code",
            "source_file": self.source, "source_location": f"L{node.lineno}",
        })
        self.aliases[-1].pop(node.name, None)
        if len(self.scopes) == 1:
            self.reexports.pop(name, None)
            if not is_class:
                self.nodes[-1]["callable"] = name
        # Each definition gets its own edge even for overloads and property setters.
        self.symbols[node_id] = node_id
        self._edge([node_id], "defines", node.lineno)
        self.scopes.append((name, node_id))
        self.aliases.append({})
        if is_class:
            self.classes.append(name)
        self.generic_visit(node)
        if is_class:
            self.classes.pop()
        self.aliases.pop()
        self.scopes.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _definition

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            key = alias.asname or alias.name.split(".", 1)[0]
            self.aliases[-1][key] = alias.name if alias.asname else key
            self._edge([alias.name], "imports", node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level:
            if node.level > len(self.package.split(".")) or not self.package:
                return
            module = importlib.util.resolve_name("." * node.level + module, self.package)
        for alias in node.names:
            member = f"{module}.{alias.name}"
            self.aliases[-1][alias.asname or alias.name] = member
            if len(self.scopes) == 1:
                self.reexports[f"{self.module}.{alias.asname or alias.name}"] = member
            self._edge([member, module], "imports", node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        part = node.func
        suffix = ""
        while isinstance(part, ast.Attribute):
            suffix = f".{part.attr}{suffix}"
            part = part.value
        if isinstance(part, ast.Name):
            name = part.id
            alias = next((a[name] for a in reversed(self.aliases) if name in a), None)
            if alias:
                self._edge([alias + suffix], "calls", node.lineno)
            elif name in {"self", "cls"} and self.classes:
                self._edge([self.classes[-1] + suffix], "calls", node.lineno)
            elif not suffix:
                self._edge([f"{scope}.{name}" for scope, _ in reversed(self.scopes)], "calls", node.lineno)
        self.generic_visit(node)

    def links(self) -> list[dict[str, Any]]:
        links = []
        symbols = self.symbols | self.modules
        seen = set()
        for source, candidates, relation, path, line in self.edges:
            target = next((symbols[t] for t in candidates if t in symbols), None)
            key = source, target, relation, line
            if not target or key in seen:
                continue
            seen.add(key)
            links.append({
                "source": source, "target": target, "relation": relation, "source_file": path,
                "source_location": f"L{line}", "confidence": "INFERRED" if relation == "calls" else "EXTRACTED",
            })
        return links


def _python_ast(corpus: Path, graph_out: Path, provenance: dict[str, Any]) -> None:
    index = _PythonGraph()
    files = sorted(path for path in corpus.rglob("*.py") if path.is_file() and not path.is_symlink())
    for path in files:
        index.add_file(corpus, path)
    links = index.links()
    metadata = {"provenance": provenance, "mode": "python_ast", "code_files": len(files)}
    payload = {"directed": True, "graph": metadata, "nodes": index.nodes, "links": links}
    with (graph_out / "graph.json").open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False)
    summary = {**metadata, "graph_nodes": len(index.nodes), "graph_edges": len(links)}
    (graph_out / "EVAL_SUMMARY.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary))


def _community_labels(communities: dict[int, list[str]], graph) -> dict[int, str]:
    labels: dict[int, str] = {}
    for cid, nodes in communities.items():
        best = ""
        for node_id in nodes:
            label = str(graph.nodes[node_id].get("label") or node_id)
            if not best or len(label) < len(best):
                best = label
        labels[cid] = best or f"Community {cid}"
    return labels


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a graphify AST-only evaluation on a bounded AIASK corpus."
    )
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--engine", choices=("python", "graphify"), default="python")
    parser.add_argument("--provenance", type=json.loads, default={})
    args = parser.parse_args()

    corpus = project_path(args.corpus, name="--corpus")
    graph_out = output_directory(args.out)
    for filename in ("graph.raw.json", "graph.json", "graph.html", "graph_html_error.txt",
                     "GRAPH_REPORT.md", "report_error.txt", "EVAL_SUMMARY.json"):
        project_path(graph_out / filename, name="graph output")
    graph_out.mkdir(parents=True, exist_ok=True)
    if args.engine == "python":
        _python_ast(corpus, graph_out, args.provenance)
    else:
        _graphify(corpus, graph_out)


def _graphify(corpus: Path, graph_out: Path) -> None:
    # Explicit opt-in only; use the selected interpreter and never download tools.
    from graphify.analyze import god_nodes, surprising_connections, suggest_questions
    from graphify.build import build_from_json
    from graphify.cluster import cluster, score_all
    from graphify.detect import detect
    from graphify.export import to_html, to_json
    from graphify.extract import _get_extractor, extract
    from graphify.report import generate

    detection = detect(corpus)
    code_files = [Path(p) for p in detection.get("files", {}).get("code", [])]
    for doc_file in detection.get("files", {}).get("document", []):
        p = Path(doc_file)
        if _get_extractor(p) is not None:
            code_files.append(p)

    result = extract(code_files, cache_root=graph_out, parallel=False)
    raw_graph = {
        "nodes": result.get("nodes", []),
        "edges": result.get("edges", []),
        "links": result.get("edges", []),
        "hyperedges": result.get("hyperedges", []),
        "input_tokens": result.get("input_tokens", 0),
        "output_tokens": result.get("output_tokens", 0),
        "directed": True,
        "meta": {
            "mode": "ast_only_internal_eval",
            "corpus": str(corpus),
            "code_files": len(code_files),
            "detected": {k: len(v) for k, v in detection.get("files", {}).items()},
        },
    }
    raw_path = graph_out / "graph.raw.json"
    raw_path.write_text(json.dumps(raw_graph, ensure_ascii=False, indent=2), encoding="utf-8")

    graph = build_from_json(result, directed=True, root=corpus)
    communities = cluster(graph)
    cohesion = score_all(graph, communities)
    labels = _community_labels(communities, graph)
    try:
        gods = god_nodes(graph)
    except Exception:
        gods = []
    try:
        surprises = surprising_connections(graph, communities)
    except Exception:
        surprises = []
    try:
        questions = suggest_questions(graph, communities, labels)
    except Exception:
        questions = []

    to_json(graph, communities, str(graph_out / "graph.json"), force=True)
    try:
        to_html(graph, communities, str(graph_out / "graph.html"))
    except Exception as exc:
        (graph_out / "graph_html_error.txt").write_text(str(exc), encoding="utf-8")
    try:
        report = generate(
            graph,
            communities,
            cohesion,
            labels,
            gods,
            surprises,
            detection,
            {"input": 0, "output": 0, "cost": 0.0},
            str(corpus),
            suggested_questions=questions,
        )
        (graph_out / "GRAPH_REPORT.md").write_text(report, encoding="utf-8")
    except Exception as exc:
        (graph_out / "report_error.txt").write_text(str(exc), encoding="utf-8")

    summary = {
        "corpus": str(corpus),
        "graph_out": str(graph_out),
        "detected": raw_graph["meta"]["detected"],
        "code_files_extracted": len(code_files),
        "raw_nodes": len(result.get("nodes", [])),
        "raw_edges": len(result.get("edges", [])),
        "graph_nodes": graph.number_of_nodes(),
        "graph_edges": graph.number_of_edges(),
        "communities": len(communities),
        "top_god_nodes": gods[:10] if isinstance(gods, list) else [],
        "top_surprises": surprises[:10] if isinstance(surprises, list) else [],
        "suggested_questions": questions[:10] if isinstance(questions, list) else [],
        "outputs": {
            "graph_json": str(graph_out / "graph.json"),
            "raw_graph_json": str(raw_path),
            "graph_html": str(graph_out / "graph.html"),
            "report": str(graph_out / "GRAPH_REPORT.md"),
        },
    }
    (graph_out / "EVAL_SUMMARY.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
