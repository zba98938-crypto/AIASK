"""Check source boundaries, size limits and live references without importing application code."""

from __future__ import annotations

import ast
import graphlib
from importlib.util import resolve_name
import json
from pathlib import Path
import posixpath
import re
import tomllib
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[2]
LIMITS = Path("docs/architecture/source-size-reviews.json")
MODULE_LINES = 800
FUNCTION_LINES = 120
SERVICES = "akshare_mcp.services."
OWNERS = {
    "StrategyLLMConfig": SERVICES + "strategy_llm.config",
    "StrategyLLMRequestError": SERVICES + "strategy_llm.errors",
    "StrategyLLMProviderCompatibilityError": SERVICES + "strategy_llm.errors",
    "StrategyLLMResponseParseError": SERVICES + "strategy_llm.errors",
    "LLMProtocol": SERVICES + "llm_protocol",
    **{
        name: SERVICES + "llm_protocol"
        for name in (
            "_parse_sse_events",
            "_append_text_fragments",
            "_extract_stream_event_text",
            "_openai_compatible_api_base",
            "_should_retry_with_stream",
        )
    },
}
STATIC_POSITION = re.compile(r"[\w.-]+\.py:\d+:")
PATH_MUTATIONS = {"append", "extend", "insert", "remove", "clear", "pop", "reverse", "sort", "__setitem__"}
PYTHON_FILE = re.compile(
    r"(?<![\w./-])(?:\./)?(?:packages|tools|scripts|deploy|desktop)/[\w./-]+?\.(?:py|toml|sh|ps1|ts|mjs|js|bat|cmd|sql|ya?ml|plist|json)\b"
)
LINK = re.compile(r"\]\(([^\s)]+)\)")
MODULE_ARG = re.compile(r"(?:^|\s|>|`)-m(?:\s+|</string>\s*<string>)([\w.]+)")


def packages(root: Path, errors: list[str]):
    boundary = root / "docs/architecture/runtime-boundary.json"
    dag = json.loads(boundary.read_text(encoding="utf-8"))["package_dag"]
    allowed = dag["allowed_edges"]
    order = dag["order"]
    if len(set(order)) != len(order) or set(order) != set(allowed):
        errors.append(f"{boundary}: package order differs from dependency map")
    for owner, deps in allowed.items():
        if any(
            dep not in order or owner not in order or order.index(dep) >= order.index(owner) for dep in deps
        ):
            errors.append(f"{boundary}: invalid dependency order for {owner}")
    discovered = {}
    for path in sorted(root.glob("packages/*/pyproject.toml")):
        project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        name = project["name"]
        deps = {
            re.match(r"[\w.-]+", req).group().lower().replace("_", "-")
            for req in project.get("dependencies", [])
        }
        if name not in allowed or set(allowed[name]) != (deps & set(allowed)):
            errors.append(
                f"{path}: manifest edges {sorted(deps & set(allowed))} differ from {allowed.get(name)}"
            )
        dirs = [p.parent.name for p in (path.parent / "src").glob("*/__init__.py")]
        if len(dirs) != 1 or dirs[0] in discovered or name in discovered.values():
            errors.append(f"{path}: expected one unique source package for {name}")
            continue
        discovered[dirs[0]] = name
    if set(discovered.values()) != set(allowed):
        errors.append(f"{boundary}: source distributions do not match declared packages")
    return {
        module: {m for m, dist in discovered.items() if dist in allowed.get(name, [])}
        for module, name in discovered.items()
    }


def module_name(path: Path) -> str:
    parts = path.with_suffix("").parts[3:]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def binding(node: ast.expr, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return f"{binding(node.value, aliases)}.{node.attr}"
    return ""


def prefix(node):
    """Resolve constant import names and the known part of a formatted name."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return prefix(node.left) + prefix(node.right)
    if isinstance(node, ast.JoinedStr) and node.values:
        return prefix(node.values[0])
    return ""


def structure_key(node):
    """Filter candidates by statement kinds, independent of whitespace and source locations."""
    return tuple(type(item) for item in node.body)


def protocol_bodies(production):
    """Ignore method names and type hints when comparing exact protocol copies."""
    bodies = {}
    for path, module in production.items():
        if module == SERVICES + "llm_protocol" and path.resolve() == path:
            for item in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(item, ast.FunctionDef) and item.name in OWNERS:
                    key = ast.dump(ast.Module(body=item.body, type_ignores=[]))
                    bodies.setdefault(structure_key(item), {})[key] = item.name
    return bodies


def argument(call, offset, key):
    if len(call.args) > offset:
        return call.args[offset]
    return next((k.value for k in call.keywords if k.arg == key), None)


def sets_pythonpath(node):
    return isinstance(node, ast.Dict) and any(prefix(key) == "PYTHONPATH" for key in node.keys)


def changes_environment(name, node):
    if name in {"os.putenv", "os.environ.setdefault", "os.environ.__setitem__"}:
        return prefix(argument(node, 0, "key")) == "PYTHONPATH"
    if name == "os.environ.update":
        return any(sets_pythonpath(arg) for arg in node.args) or any(
            key.arg == "PYTHONPATH" or (key.arg is None and sets_pythonpath(key.value))
            for key in node.keywords
        )
    return False


class SourceAudit(ast.NodeVisitor):
    """All imports affect package boundaries. Only eager imports determine initialization cycles."""

    def __init__(self, filename, module, allowed, graph, errors, sizes, protocol):
        self.filename = filename
        self.module = module
        self.owner = module.partition(".")[0]
        self.package = module if filename.endswith("/__init__.py") else module.rpartition(".")[0]
        self.allowed, self.graph = allowed, graph
        self.sizes, self.errors = sizes, errors
        self.aliases = {}
        self.scope = []
        self.lazy = False
        self.type_only = False
        self.protocol = protocol
        self.definitions = set()

    def report(self, node, message):
        self.errors.append(f"{self.filename}:{node.lineno}: {message}")

    def dependency(self, node, target):
        other = target.partition(".")[0]
        if not self.module or other not in self.allowed:
            return
        if other != self.owner:
            if other not in self.allowed.get(self.owner, set()):
                self.report(node, f"undeclared import {target}")
            if other == "strategy_factory" and target.split(".")[1:2] not in (["api"], ["runtime"]):
                self.report(node, f"outside factory API: {target}")
        elif not self.lazy and not self.type_only and target in self.graph and self.module != target:
            self.graph[self.module].add(target)

    def visit_Import(self, node):
        for alias in node.names:
            top = alias.name.partition(".")[0]
            self.aliases[alias.asname or top] = alias.name if alias.asname else top
            self.dependency(node, alias.name)

    def visit_ImportFrom(self, node):
        if not self.module:
            return
        try:
            base = resolve_name("." * node.level + (node.module or ""), self.package)
        except ImportError as exc:
            self.report(node, f"invalid relative import: {exc}")
            return
        for alias in node.names:
            member = base + "." + alias.name
            self.aliases[alias.asname or alias.name] = member
            self.dependency(node, member if member in self.graph or base == "strategy_factory" else base)

    def visit_If(self, node):
        if binding(node.test, self.aliases) not in {"typing.TYPE_CHECKING", "TYPE_CHECKING"}:
            return self.generic_visit(node)
        previous = self.type_only
        self.type_only = True
        for stmt in node.body:
            self.visit(stmt)
        self.type_only = previous
        for stmt in node.orelse:
            self.visit(stmt)

    def definition(self, node, *, function):
        if self.owner == "akshare_mcp" and node.name in OWNERS:
            if self.module != OWNERS[node.name] or node.name in self.definitions:
                self.report(node, f"single owner for {node.name} is {OWNERS[node.name]}")
            self.definitions.add(node.name)
        self.scope.append(node.name)
        if function:
            count = node.end_lineno - node.lineno + 1
            if self.owner == "akshare_mcp" and self.module != SERVICES + "llm_protocol":
                options = self.protocol.get(structure_key(node))
                if options:
                    matching = options.get(ast.dump(ast.Module(body=node.body, type_ignores=[])))
                    if matching:
                        self.report(node, f"duplicated protocol implementation of {matching}")
            if count > FUNCTION_LINES:
                key = self.filename + "::" + ".".join(self.scope)
                self.sizes[key] = max(count, self.sizes.get(key, 0))
        outer, old = self.aliases, self.lazy
        self.aliases = outer.copy()
        for child in ast.iter_child_nodes(node):
            self.lazy = old or (function and isinstance(child, ast.stmt))
            self.visit(child)
        self.lazy, self.aliases = old, outer
        self.scope.pop()

    def visit_FunctionDef(self, node):
        self.definition(node, function=True)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self.definition(node, function=False)

    def visit_Assign(self, node):
        self.generic_visit(node)
        if self.module and node.value is not None:
            alias = binding(node.value, self.aliases)
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if alias in {
                        "sys.path",
                        "sys",
                        "os.environ",
                        "importlib.import_module",
                        "__import__",
                        "os.putenv",
                        "builtins.__import__",
                    } or alias.startswith(("sys.path.", "os.environ.")):
                        self.aliases[target.id] = alias
                    else:
                        self.aliases.pop(target.id, None)

    visit_AnnAssign = visit_Assign

    def visit_AugAssign(self, node):
        name = binding(node.target, self.aliases)
        if isinstance(node.target, ast.Name) and name == "sys.path":
            self.report(node, "source path mutation")
        if self.module and name == "os.environ" and sets_pythonpath(node.value):
            self.report(node, "source path mutation via PYTHONPATH")
        self.generic_visit(node)

    def visit_Attribute(self, node):
        if self.module and isinstance(node.ctx, (ast.Store, ast.Del)):
            name = binding(node.value if isinstance(node, ast.Subscript) else node, self.aliases)
            if name == "sys.path":
                self.report(node, "source path mutation")
            if (
                isinstance(node, ast.Subscript)
                and name == "os.environ"
                and prefix(node.slice) == "PYTHONPATH"
                and self.module != "aiask_quant_core.testing.hermetic"
            ):
                self.report(node, "source path mutation via PYTHONPATH")
        self.generic_visit(node)

    visit_Subscript = visit_Attribute

    def dynamic_dependency(self, name, node):
        target = prefix(argument(node, 0, "name"))
        if not target:
            return
        if target.startswith(".") and name == "importlib.import_module":
            package = argument(node, 1, "package")
            anchor = {"__package__": self.package, "__name__": self.module}.get(
                binding(package, self.aliases), prefix(package)
            )
            if not anchor:
                return
            try:
                target = resolve_name(target, anchor)
            except ImportError as exc:
                self.report(node, f"invalid relative import: {exc}")
                return
        self.dependency(node, target)

    def visit_Call(self, node):
        name = binding(node.func, self.aliases)
        if (
            self.module
            and name.rpartition(".")[0] == "sys.path"
            and name.rpartition(".")[-1] in PATH_MUTATIONS
        ):
            self.report(node, "source path mutation")
        if self.module and changes_environment(name, node):
            self.report(node, "source path mutation via PYTHONPATH")
        if name in {"__import__", "builtins.__import__", "importlib.import_module"}:
            self.dynamic_dependency(name, node)
        if name.rpartition(".")[-1] in {
            "warning",
            "debug",
            "info",
            "exception",
            "critical",
            "error",
            "log",
            "warn",
        }:
            for value in [*node.args[:2], *(k.value for k in node.keywords if k.arg == "msg")]:
                if any(
                    isinstance(n, ast.Constant)
                    and isinstance(n.value, str)
                    and STATIC_POSITION.search(n.value)
                    for n in ast.walk(value)
                ):
                    self.report(node, "static log location, use logging record metadata")
                    break
        self.generic_visit(node)


def audit_sources(root):
    errors, sizes = [], {}
    allowed = packages(root, errors)
    production = {path: module_name(path.relative_to(root)) for path in root.glob("packages/*/src/**/*.py")}
    graph = {name: set() for name in production.values()}
    for pattern in (
        "*.py",
        "packages/*/*.py",
        "scripts/**/*.py",
        "packages/*/scripts/**/*.py",
        "tools/**/*.py",
        "deploy/**/*.py",
    ):
        production.update((path, "") for path in root.glob(pattern))
    protocol = protocol_bodies(production)
    for path, name in sorted(production.items()):
        rel = path.relative_to(root).as_posix()
        if path.resolve() != path:
            errors.append(f"{rel}: linked source path")
            continue
        raw = path.read_bytes()
        count = len(raw.splitlines())
        if count > MODULE_LINES:
            sizes[rel] = count
        try:
            tree = ast.parse(raw, filename=rel)
        except SyntaxError as exc:
            errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
            continue
        SourceAudit(rel, name, allowed, graph, errors, sizes, protocol).visit(tree)
    try:
        tuple(graphlib.TopologicalSorter(graph).static_order())
    except graphlib.CycleError as exc:
        errors.append("module cycle: " + " -> ".join(exc.args[1]))
    return errors, sizes


def review_sizes(sizes, limits):
    errors = []
    for name, count in sizes.items():
        rule = limits.get(name, {})
        limit = rule.get("lines", FUNCTION_LINES if "::" in name else MODULE_LINES)
        if count > limit or not str(rule.get("reason") or "").strip():
            errors.append(f"{name}: {count} lines, limit {limit}. Split it or document an explicit review.")
        elif count > (200 if "::" in name else 1000) and not str(rule.get("review") or "").strip():
            errors.append(f"{name}: missing responsibility and review for {count} lines")
        elif count < limit:
            errors.append(f"{name}: lower reviewed size from {limit} to {count}")
    for key in sorted(limits.keys() - sizes.keys()):
        errors.append(f"{key}: remove obsolete size review")
    return errors


def live_files(root):
    for name in ("README.md", "CLAUDE.md", "Makefile"):
        if (root / name).is_file():
            yield root / name
    for pattern in (
        "docs/README.md",
        "scripts/testing/README.md",
        "scripts/diagnostics/README.md",
        "deploy/**/*.md",
        "skills/finance/**/*.md",
        "docs/architecture/runtime.md",
        "docs/development/*.md",
        "docs/ops/**/*.md",
        "docs/research/*.md",
        "deploy/**/*.plist*",
        "deploy/**/*.sh",
    ):
        yield from root.glob(pattern)


def runnable(path):
    if path.name == "__main__.py":
        return True
    if path.name == "__init__.py":
        return path.with_name("__main__.py").is_file()
    tree = ast.parse(path.read_bytes())
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            names = [node.test.left, *node.test.comparators]
            if (
                any(isinstance(n, ast.Name) and n.id == "__name__" for n in names)
                and any(prefix(n) == "__main__" for n in names)
                and isinstance(node.test.ops[0], ast.Eq)
            ):
                return True
    return False


def retired_paths(root):
    table = root / "docs/ops/entrypoint-migration.md"
    if not table.is_file():
        return set()
    text = table.read_text(encoding="utf-8")
    return set(re.findall(r"^\| `([^`]+)` \|", text, re.MULTILINE))


def retired_references(line, retired):
    # Match a complete command argument so a retained basename in a new directory is valid.
    clean = line.replace("REPLACE_WITH_AIASK_ROOT/", "")
    for anchor in ("PWD", "AIASK_PROJECT_ROOT", "ROOT"):
        clean = clean.replace("$" + anchor + "/", "").replace("$" + "{" + anchor + "}/", "")
    for item in re.findall(r"(?<![\w./-])[\w./-]+", clean):
        if "/" not in item and "." not in item:
            continue
        target = posixpath.normpath(item)
        if (
            target in retired
            or any(f"{p}/" in retired for p in Path(target).parents)
            or f"{target}/" in retired
        ):
            yield target


def check_references(root):
    errors = []
    roots = {p.parent.name for p in root.glob("packages/*/src/*/__init__.py")}
    modules = {module_name(p.relative_to(root)): p for p in root.glob("packages/*/src/**/*.py")}
    retired = retired_paths(root)
    commands = set()
    for p in live_files(root):
        rel = p.relative_to(root).as_posix()
        text = p.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            if p.name == "entrypoint-migration.md" and line.startswith("| `"):
                # The inventory checker verifies both columns of the retirement table.
                continue
            prefix = f"{rel}:{number}"
            if rel.startswith("skills/") and re.search(
                r"\b(?:uv run|npm (run|test)|desktop/)|\.codex/skills/", line
            ):
                errors.append(f"{prefix}: retired development instructions")
            if rel.startswith("skills/"):
                for token in re.findall(r"`([\w./-]+(?:\.py|\.sh|\.ps1|/))`", line):
                    if not token.startswith(
                        ("packages/", "scripts/", "deploy/", "skills/", "reports/code-graph/", "docs/")
                    ):
                        errors.append(f"{prefix}: use the full path for a code reference: {token}")
                if re.search(r"(?:^|`)python(?:3)?\s+(?:scripts/|-m\s+)", line):
                    errors.append(f"{prefix}: use the selected project interpreter")
            for obsolete in retired_references(line, retired):
                errors.append(f"{prefix}: retired command or path {obsolete}")
            for literal in PYTHON_FILE.findall(line.replace("REPLACE_WITH_AIASK_ROOT/", "")):
                if not (root / literal).is_file():
                    errors.append(f"{prefix}: missing file {literal}")
            if p.suffix == ".md":
                for literal in re.findall(
                    r"`((?:docs|packages|scripts|deploy|skills|reports/code-graph)/[\w./-]+)`", line
                ):
                    target = (root / literal).resolve()
                    if not target.is_relative_to(root) or not target.exists():
                        errors.append(f"{prefix}: missing local target {literal}")
                for literal in LINK.findall(line):
                    link = urlsplit(literal)
                    if link.scheme or link.netloc or not link.path:
                        continue
                    target = (p.parent / unquote(link.path)).resolve()
                    if not target.is_relative_to(root) or not target.exists():
                        errors.append(f"{prefix}: broken link {literal}")
        for name in MODULE_ARG.findall(text):
            if name.partition(".")[0] in roots or name.startswith(
                ("aiask_", "akshare_mcp.", "strategy_factory.")
            ):
                if name in commands:
                    continue
                if name not in modules or not runnable(modules[name]):
                    errors.append(f"{rel}: missing runnable module {name}")
                commands.add(name)
    return errors


def check_register(sizes, register):
    errors = []
    expanded = {}
    reviews = register.get("reviews")
    if not isinstance(reviews, dict) or not isinstance(register.get("limits"), dict):
        return ["Invalid size register"]
    for key, row in register["limits"].items():
        if not isinstance(row, dict) or set(row) != {"group", "lines"} or type(row["lines"]) is not int:
            errors.append(f"{key}: expected a group and a line count")
            continue
        group = row["group"]
        review = reviews.get(group) if isinstance(group, str) else None
        if (
            not isinstance(review, dict)
            or set(review) != {"reason", "review"}
            or not isinstance(review.get("reason"), str)
            or not isinstance(review.get("review"), str)
        ):
            errors.append(f"{key}: missing review group {group}")
            continue
        expanded[key] = {"lines": row["lines"], **review}
    return errors + review_sizes(sizes, expanded)


def check(root):
    errors, sizes = audit_sources(root)
    limits = json.loads((root / LIMITS).read_text(encoding="utf-8"))
    return errors + check_register(sizes, limits) + check_references(root)


if __name__ == "__main__":
    problems = check(ROOT)
    if problems:
        print(*problems, sep="\n")
        raise SystemExit(1)
    print("Source dependency, logging, size and active reference checks passed.")
