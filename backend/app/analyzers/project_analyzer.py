"""Bounded, non-executing analysis of a supplied Python source set."""
import ast
from pathlib import PurePosixPath
from typing import Any
from app.analyzers.ast_parser import SafeASTParser
from app.analyzers.complexity_analyzer import ComplexityAnalyzer

MAX_PROJECT_FILES = 50
MAX_PROJECT_BYTES = 1_000_000
MAX_PROJECT_LINES = 15_000
MAX_PROJECT_AST_NODES = 100_000


class ProjectInputError(ValueError):
    """Raised when project input violates a safety or resource boundary."""


def _normalize_path(raw: str) -> str:
    if not raw or "\\" in raw or raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise ProjectInputError("File paths must be normalized relative POSIX paths.")
    if any(part in ("", ".", "..") for part in raw.split("/")):
        raise ProjectInputError(f"Invalid project path: {raw}")
    path = PurePosixPath(raw)
    if path.suffix != ".py":
        raise ProjectInputError(f"Only Python source files are accepted: {raw}")
    return path.as_posix()


def _module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _relative_module(current: str, level: int, imported: str | None) -> str | None:
    package = current.split(".")[:-1]
    if not package or level < 1 or level > len(package) + 1:
        return None
    prefix = package[:len(package) - level + 1]
    return ".".join(prefix + (imported.split(".") if imported else []))


class ProjectAnalyzer:
    """Build a conservative module index; never imports submitted source."""

    def __init__(self):
        self.parser = SafeASTParser()
        self.analyzer = ComplexityAnalyzer()

    def analyze(self, files: list[dict[str, str]], project_id: str) -> dict[str, Any]:
        if not files or len(files) > MAX_PROJECT_FILES:
            raise ProjectInputError(f"Project must contain between 1 and {MAX_PROJECT_FILES} files.")
        sources: dict[str, str] = {}
        total_bytes = total_lines = 0
        for item in files:
            path = _normalize_path(item["path"])
            if path in sources:
                raise ProjectInputError(f"Duplicate project path: {path}")
            code = item["code"]
            sources[path] = code
            total_bytes += len(code.encode("utf-8"))
            total_lines += len(code.splitlines())
        if total_bytes > MAX_PROJECT_BYTES:
            raise ProjectInputError(f"Project exceeds {MAX_PROJECT_BYTES} aggregate source bytes.")
        if total_lines > MAX_PROJECT_LINES:
            raise ProjectInputError(f"Project exceeds {MAX_PROJECT_LINES} aggregate lines.")

        trees: dict[str, ast.AST] = {}
        results = []
        total_nodes = 0
        for path, code in sorted(sources.items()):
            tree, error = self.parser.parse_code(code)
            if error is not None:
                raise ProjectInputError(f"{path}:{error.line}:{error.column}: {error.message}")
            total_nodes += sum(1 for _ in ast.walk(tree))
            if total_nodes > MAX_PROJECT_AST_NODES:
                raise ProjectInputError(f"Project exceeds {MAX_PROJECT_AST_NODES} aggregate AST nodes.")
            trees[path] = tree
            analysis = self.analyzer.analyze(tree)
            results.append({"path": path, "module": _module_name(path),
                            "analysis": analysis.model_dump(mode="json")})

        modules = {_module_name(path): path for path in trees}
        exports: dict[str, dict[str, list[str]]] = {}
        function_symbols: set[tuple[str, str]] = set()
        for path, tree in trees.items():
            module = _module_name(path)
            module_exports: dict[str, list[str]] = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    module_exports.setdefault(node.name, []).append(f"{module}.{node.name}")
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        function_symbols.add((module, node.name))
            exports[module] = module_exports

        imports: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        for path, tree in trees.items():
            module = _module_name(path)
            aliases: dict[str, tuple[str, str | None]] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        target = alias.name
                        local_path = modules.get(target)
                        imports.append({"source": module, "target": target, "kind": "import",
                                        "resolution": "internal" if local_path else "external_or_missing",
                                        "path": local_path})
                        if local_path and alias.asname:
                            aliases[alias.asname] = (target, None)
                        elif local_path and target.split(".")[0] == target:
                            aliases[target] = (target, None)
                elif isinstance(node, ast.ImportFrom):
                    target = (_relative_module(module, node.level, node.module)
                              if node.level else (node.module or ""))
                    local_path = modules.get(target) if target else None
                    imports.append({"source": module, "target": target or node.module or "",
                                    "kind": "from",
                                    "resolution": "internal" if local_path else "external_or_missing",
                                    "path": local_path})
                    if local_path:
                        for alias in node.names:
                            if alias.name != "*":
                                aliases[alias.asname or alias.name] = (target, alias.name)
                elif isinstance(node, ast.Call):
                    dynamic = (
                        isinstance(node.func, ast.Name) and node.func.id == "__import__"
                    ) or (
                        isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "importlib"
                        and node.func.attr == "import_module"
                    )
                    if dynamic:
                        unresolved.append({"module": module, "line": node.lineno,
                                           "reason": "dynamic_import"})

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                target_module = target_name = None
                if isinstance(node.func, ast.Name):
                    target_module, target_name = aliases.get(node.func.id, (None, None))
                elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    target_module, _ = aliases.get(node.func.value.id, (None, None))
                    target_name = node.func.attr
                if not target_module or not target_name:
                    continue
                candidates = exports.get(target_module, {}).get(target_name, [])
                if len(candidates) == 1 and (target_module, target_name) in function_symbols:
                    calls.append({"source": module, "target": candidates[0], "line": node.lineno})
                else:
                    unresolved.append({"module": module, "line": node.lineno,
                                       "symbol": f"{target_module}.{target_name}",
                                       "reason": "ambiguous_or_non_function_export" if candidates
                                       else "unresolved_symbol"})

        aggregate = {"function_count": 0, "loop_count": 0, "for_loop_count": 0,
                     "while_loop_count": 0, "conditional_count": 0,
                     "operation_count": 0, "comprehension_count": 0}
        for item in results:
            stats = item["analysis"].get("statistics", {})
            for key in aggregate:
                aggregate[key] += int(stats.get(key, 0) or 0)
        aggregate.update({
            "file_count": len(sources), "module_count": len(modules),
            "internal_import_count": sum(i["resolution"] == "internal" for i in imports),
            "unresolved_import_count": sum(i["resolution"] != "internal" for i in imports),
            "inter_module_call_count": len(calls),
        })
        unresolved.extend({"module": item["source"], "target": item["target"],
                           "reason": "external_or_missing_import"}
                          for item in imports if item["resolution"] != "internal")
        complete = not unresolved
        return {
            "success": True, "project_id": project_id, "file_count": len(sources),
            "resource_usage": {"source_bytes": total_bytes, "lines": total_lines,
                               "ast_nodes": total_nodes},
            "project_statistics": aggregate, "files": results, "imports": imports,
            "inter_module_calls": calls, "unresolved": unresolved,
            "analysis_complete": complete,
            "analysis_status": "COMPLETE" if complete else "PARTIAL",
            "limitations": [
                "Each module is analyzed independently; cross-module complexity costs are not composed.",
                "Namespace packages and dynamic import targets remain unresolved.",
                "Only unambiguous top-level function exports imported directly or through an explicit module alias are linked.",
            ],
        }
