from __future__ import annotations

import ast
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path


CONFIG_FILES = {
    "pyproject.toml",
    "setup.cfg",
    "setup.py",
    "requirements.txt",
    "package.json",
    "docker-compose.yml",
    "docker-compose.yaml",
    "Makefile",
}
STARTUP_FILES = {"main.py", "__main__.py", "app.py", "server.py"}


@dataclass(frozen=True)
class Edge:
    source: str
    relation: str
    target: str


class HydraDBCodeGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.edges: list[Edge] = []
        self._adj_out: dict[str, list[Edge]] = defaultdict(list)
        self._adj_in: dict[str, list[Edge]] = defaultdict(list)

    def add_node(self, node_id: str, **attrs: object) -> None:
        existing = self.nodes.get(node_id, {})
        existing.update(attrs)
        self.nodes[node_id] = existing

    def add_edge(self, source: str, relation: str, target: str) -> None:
        edge = Edge(source=source, relation=relation, target=target)
        if edge in self.edges:
            return
        self.edges.append(edge)
        self._adj_out[source].append(edge)
        self._adj_in[target].append(edge)

    def context_for_query(self, query: str, hop_limit: int = 3, limit: int = 20) -> list[dict]:
        query_lower = query.lower()
        seeds = [
            node_id
            for node_id, data in self.nodes.items()
            if query_lower in node_id.lower()
            or query_lower in str(data.get("name", "")).lower()
            or query_lower in str(data.get("path", "")).lower()
        ]
        if not seeds:
            return []

        best: dict[str, int] = {}
        queue = deque((seed, 0) for seed in seeds)
        for seed in seeds:
            best[seed] = max(best.get(seed, 0), 10)

        while queue:
            node_id, hops = queue.popleft()
            if hops >= hop_limit:
                continue

            current_score = max(1, 10 - hops)
            for edge in self._adj_out.get(node_id, []):
                score = current_score + self._kind_bonus(edge.target)
                if score > best.get(edge.target, 0):
                    best[edge.target] = score
                    queue.append((edge.target, hops + 1))
            for edge in self._adj_in.get(node_id, []):
                score = current_score + self._kind_bonus(edge.source)
                if score > best.get(edge.source, 0):
                    best[edge.source] = score
                    queue.append((edge.source, hops + 1))

        ranked = sorted(best.items(), key=lambda item: (-item[1], item[0]))
        context = []
        for node_id, score in ranked[:limit]:
            node = dict(self.nodes.get(node_id, {}))
            node["id"] = node_id
            node["score"] = score
            context.append(node)
        return context

    def _kind_bonus(self, node_id: str) -> int:
        kind = str(self.nodes.get(node_id, {}).get("kind", ""))
        return 2 if kind in {"test", "config", "startup"} else 0


class CodeGraphBuilder:
    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.graph = HydraDBCodeGraph()
        self._source_asts: dict[str, ast.AST] = {}
        self._symbols_by_name: dict[str, list[str]] = defaultdict(list)
        self._file_nodes: set[str] = set()
        self._all_files: dict[str, Path] = {}

    def build(self) -> HydraDBCodeGraph:
        self._index_files()
        self._add_file_nodes()
        self._parse_python_symbols()
        self._connect_imports_and_calls()
        self._connect_tests_and_configs()
        return self.graph

    def _index_files(self) -> None:
        for path in self.repo_root.rglob("*"):
            if not path.is_file():
                continue
            if ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.suffix in {".pyc", ".pyo"}:
                continue
            rel = path.relative_to(self.repo_root).as_posix()
            self._all_files[rel] = path

    def _add_file_nodes(self) -> None:
        for rel in sorted(self._all_files):
            kind = self._file_kind(rel)
            node_id = f"file:{rel}"
            self.graph.add_node(node_id, type="file", kind=kind, path=rel)
            self._file_nodes.add(node_id)

    def _file_kind(self, rel_path: str) -> str:
        name = Path(rel_path).name
        lower = rel_path.lower()
        if name in CONFIG_FILES:
            return "config"
        if name in STARTUP_FILES:
            return "startup"
        if "test" in lower or name.startswith("test_") or name.endswith("_test.py"):
            return "test"
        return "source"

    def _parse_python_symbols(self) -> None:
        for rel, full_path in self._all_files.items():
            if not rel.endswith(".py"):
                continue
            try:
                module = ast.parse(full_path.read_text(encoding="utf-8"), filename=rel)
            except SyntaxError:
                continue
            self._source_asts[rel] = module
            file_node = f"file:{rel}"
            for node in ast.walk(module):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbol_id = f"symbol:{rel}::{node.name}"
                    self.graph.add_node(
                        symbol_id,
                        type="symbol",
                        kind="function",
                        name=node.name,
                        file=rel,
                        return_type=self._annotation_text(node.returns),
                    )
                    self.graph.add_edge(file_node, "CONTAINS", symbol_id)
                    self._symbols_by_name[node.name].append(symbol_id)
                elif isinstance(node, ast.ClassDef):
                    symbol_id = f"symbol:{rel}::{node.name}"
                    self.graph.add_node(
                        symbol_id,
                        type="symbol",
                        kind="type_definition",
                        name=node.name,
                        file=rel,
                    )
                    self.graph.add_edge(file_node, "CONTAINS", symbol_id)
                    self._symbols_by_name[node.name].append(symbol_id)

    def _connect_imports_and_calls(self) -> None:
        for rel, module in self._source_asts.items():
            file_node = f"file:{rel}"
            for node in ast.walk(module):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        target = self._module_to_file(alias.name)
                        if target:
                            self.graph.add_edge(file_node, "IMPORTS", target)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    target = self._module_to_file(node.module)
                    if target:
                        self.graph.add_edge(file_node, "IMPORTS", target)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    caller_symbol = f"symbol:{rel}::{node.name}"
                    for call in [n for n in ast.walk(node) if isinstance(n, ast.Call)]:
                        callee_name = self._call_name(call.func)
                        if not callee_name:
                            continue
                        for callee_symbol in self._symbols_by_name.get(callee_name, []):
                            self.graph.add_edge(caller_symbol, "CALLS", callee_symbol)

    def _connect_tests_and_configs(self) -> None:
        config_files = [node_id for node_id in self._file_nodes if self.graph.nodes[node_id].get("kind") == "config"]
        startup_files = [node_id for node_id in self._file_nodes if self.graph.nodes[node_id].get("kind") == "startup"]
        test_files = [node_id for node_id in self._file_nodes if self.graph.nodes[node_id].get("kind") == "test"]
        source_files = [node_id for node_id in self._file_nodes if self.graph.nodes[node_id].get("kind") in {"source", "startup"}]

        for startup in startup_files:
            for config in config_files:
                self.graph.add_edge(startup, "USES_CONFIG", config)

        for source in source_files:
            source_name = Path(str(self.graph.nodes[source].get("path", ""))).stem.lower()
            if not source_name:
                continue
            for test in test_files:
                test_path = str(self.graph.nodes[test].get("path", "")).lower()
                if source_name in test_path:
                    self.graph.add_edge(source, "COVERED_BY", test)

    def _module_to_file(self, module: str) -> str | None:
        direct = module.replace(".", "/") + ".py"
        package_init = module.replace(".", "/") + "/__init__.py"
        if direct in self._all_files:
            return f"file:{direct}"
        if package_init in self._all_files:
            return f"file:{package_init}"
        return None

    @staticmethod
    def _annotation_text(node: ast.AST | None) -> str | None:
        if node is None:
            return None
        return ast.unparse(node) if hasattr(ast, "unparse") else None

    @staticmethod
    def _call_name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        return None
