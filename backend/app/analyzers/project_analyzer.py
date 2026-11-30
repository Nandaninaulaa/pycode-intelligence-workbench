"""Bounded, non-executing static analysis for a collection of Python modules."""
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
    pass


def _normalize_path(raw: str) -> str:
    if not raw or "\\" in raw or raw.startswith("/"):
        raise ProjectInputError("File paths must be normalized relative POSIX paths.")
    path = PurePosixPath(raw)
    if any(part in ("", ".", "..") for part in raw.split("/")) or path.suffix != ".py":
        raise ProjectInputError(f"Invalid Python project path: {raw}")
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
    prefix = package[: len(package) - level + 1]
    return ".".join(prefix + (imported.split(".") if imported else []))


class ProjectAnalyzer:
    """Analyze each file with the existing analyzer and resolve proven local references."""

    def __init__(self):
        self.parser = SafeASTParser()
        self.analyzer = ComplexityAnalyzer()

    def analyze(self, files: list[dict[str, str]], project_id: str) -> dict[str, Any]:
        if not files or len(files) > MAX_PROJECT_FILES:
            raise ProjectInputError(f"Project must contain between 1 and {MAX_PROJECT_FILES} files.")
        normalized: dict[str, str] = {}
        total_bytes = total_lines = 0
        for item in files:
            path = _normalize_path(item["path"])
            if path in normalized:
                raise ProjectInputError(f"Duplicate project path: {path}")
            code = item["code"]
            if not code.strip():
                raise ProjectInputError(f"Source file is empty: {path}")
            normalized[path] = code
            total_bytes += len(code.encode("utf-8"))
            total_lines += len(code.splitlines())
        if total_bytes > MAX_PROJECT_BYTES:
            raise ProjectInputError(f"Project exceeds {MAX_PROJECT_BYTES} aggregate source bytes.")
        if total_lines > MAX_PROJECT_LINES:
            raise ProjectInputError(f"Project exceeds {MAX_PROJECT_LINES} aggregate lines.")

        trees: dict[str, ast.AST] = {}
        file_results = []
        total_nodes = 0
        for path, code in sorted(normalized.items()):
            tree, error = self.parser.parse_code(code)
            if error:
                raise ProjectInputError(f"{path}:{error.line}:{error.column}: {error.message}")
            count = sum(1 for _ in ast.walk(tree))
            total_nodes += count
            if total_nodes > MAX_PROJECT_AST_NODES:
                raise ProjectInputError(f"Project exceeds {MAX_PROJECT_AST_NODES} aggregate AST nodes.")
            trees[path] = tree
            result = self.analyzer.analyze(tree)
            file_results.append({
                "path": path,
                "module": _module_name(path),
                "analysis": result.model_dump(mode="json"),
            })

        modules = {_module_name(path): path for path in trees}
        functions: dict[tuple[str, str], str] = {}
        exports: dict[str, dict[str, list[str]]] = {}
        for path, tree in trees.items():
            module = _module_name(path)
            exports[module] = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    exports[module].setdefault(node.name, []).append(f"{module}.{node.name}")
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        functions[(module, node.name)] = f"{module}.{node.name}"

        imports: list[dict[str, Any]] = []
        edges: list[dict[str, str | int]] = []
        unresolved: list[dict[str, Any]] = []
        for path, tree in trees.items():
            module = _module_name(path)
            aliases: dict[str, tuple[str, str | None]] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        target = alias.name
                        local = target if target in modules else None
                        local_path = modules.get(local) if local else None
                        imports.append({"source": module, "target": target, "kind": "import",
                                        "resolution": "internal" if local_path else "external_or_missing",
                                        "path": local_path})
                        if local_path:
                            aliases[alias.asname or target.split(".")[0]] = (local, None)
                elif isinstance(node, ast.ImportFrom):
                    target = _relative_module(module, node.level, node.module) if node.level else (node.module or "")
                    local_path = modules.get(target) if target else None
                    if local_path:
                        for alias in node.names:
                            aliases[alias.asname or alias.name] = (target, alias.name)
                    imports.append({"source": module, "target": target or node.module or "",
                                    "kind": "from", "resolution": "internal" if local_path else "external_or_missing",
                                    "path": local_path})
                elif isinstance(node, (ast.Call,)):
                    if isinstance(node.func, ast.Name) and node.func.id in ("__import__",):
                        unresolved.append({"module": module, "line": node.lineno, "reason": "dynamic_import"})
                    elif (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                          and node.func.value.id == "importlib" and node.func.attr == "import_module"):
                        unresolved.append({"module": module, "line": node.lineno, "reason": "dynamic_import"})

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                target_module = target_name = None
                if isinstance(node.func, ast.Name) and node.func.id in aliases:
                    target_module, target_name = aliases[node.func.id]
                elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    alias_info = aliases.get(node.func.value.id)
                    if alias_info:
                        target_module, _ = alias_info
                        target_name = node.func.attr
                if target_module and target_name:
                    candidates = exports.get(target_module, {}).get(target_name, [])
                    if len(candidates) == 1 and (target_module, target_name) in functions:
                        edges.append({"source": module, "target": candidates[0], "line": node.lineno})
                    else:
                        unresolved.append({"module": module, "line": node.lineno,
                                           "symbol": f"{target_module}.{target_name}",
                                           "reason": "ambiguous_or_non_function_export" if candidates else "unresolved_symbol"})

        has_unresolved_imports = any(item["resolution"] != "internal" for item in imports)
        complete = not unresolved and not has_unresolved_imports
        return {
            "success": True,
            "project_id": project_id,
            "file_count": len(normalized),
            "resource_usage": {"source_bytes": total_bytes, "lines": total_lines, "ast_nodes": total_nodes},\n            "project_statistics": aggregate_statistics,
            "files": file_results,
            "imports": imports,
            "inter_module_calls": edges,
            "unresolved": unresolved + [
                {"module": item["source"], "target": item["target"], "reason": "external_or_missing_import"}
                for item in imports if item["resolution"] != "internal"
            ],
            "analysis_complete": complete,
            "analysis_status": "COMPLETE" if complete else "PARTIAL",
            "limitations": [
                "Each module's complexity is analyzed independently; cross-module costs are not composed.",
                "Namespace packages and dynamic import targets are not resolved.",
                "Only unambiguous top-level function exports imported directly or through a module alias are linked.",
            ],
        }
