import builtins
import pytest
from app.analyzers.project_analyzer import ProjectAnalyzer, ProjectInputError


def analyze(files):
    return ProjectAnalyzer().analyze(files, project_id="demo")


def test_resolves_relative_from_import_and_cross_module_call():
    result = analyze([
        {"path": "pkg/__init__.py", "code": ""},
        {"path": "pkg/main.py", "code": "from .helpers import work as run\ndef entry(x):\n    return run(x)\n"},
        {"path": "pkg/helpers.py", "code": "def work(x):\n    return x + 1\n"},
    ])
    assert {"source": "pkg.main", "target": "pkg.work", "line": 3} in result["inter_module_calls"]
    assert any(item["resolution"] == "internal" for item in result["imports"])


def test_resolves_package_module_import():
    result = analyze([
        {"path": "app/main.py", "code": "import app.helpers as helpers\ndef run(x):\n    return helpers.work(x)\n"},
        {"path": "app/helpers.py", "code": "def work(x):\n    return x\n"},
    ])
    assert any(edge["target"] == "app.helpers.work" for edge in result["inter_module_calls"])


def test_cycles_are_reported_as_static_edges_without_execution():
    result = analyze([
        {"path": "a.py", "code": "from b import second\ndef first():\n    return second()\n"},
        {"path": "b.py", "code": "from a import first\ndef second():\n    return first()\n"},
    ])
    assert {(edge["source"], edge["target"]) for edge in result["inter_module_calls"]} == {
        ("a", "b.second"), ("b", "a.first")
    }


def test_ambiguous_export_is_not_resolved():
    result = analyze([
        {"path": "pkg/__init__.py", "code": ""},
        {"path": "pkg/client.py", "code": "def send():\n    return 1\n"},
        {"path": "pkg/server.py", "code": "def send():\n    return 2\n"},
        {"path": "main.py", "code": "from pkg import send\ndef run():\n    return send()\n"},
    ])
    assert result["inter_module_calls"] == []
    assert any(item["reason"] == "unresolved_symbol" for item in result["unresolved"])


def test_missing_and_external_imports_remain_unresolved():
    result = analyze([{"path": "main.py", "code": "import missing_package\nimport requests\n"}])
    assert result["analysis_complete"] is False
    assert all(item["resolution"] == "external_or_missing" for item in result["imports"])


@pytest.mark.parametrize("path", ["../escape.py", "/absolute.py", "folder\\escape.py",
                                 "folder/a.txt", "C:/escape.py"])
def test_rejects_unsafe_or_non_python_paths(path):
    with pytest.raises(ProjectInputError):
        analyze([{"path": path, "code": "x = 1"}])


def test_rejects_duplicate_paths():
    with pytest.raises(ProjectInputError, match="Duplicate"):
        analyze([{"path": "main.py", "code": "x = 1"},
                 {"path": "main.py", "code": "y = 2"}])


def test_rejects_aggregate_file_count_and_source_limits():
    with pytest.raises(ProjectInputError, match="between 1"):
        analyze([{"path": f"f{i}.py", "code": "x=1"} for i in range(51)])
    with pytest.raises(ProjectInputError, match="aggregate source bytes"):
        analyze([{"path": "large.py", "code": "x = '" + ("a" * 1_000_001) + "'"}])


def test_submitted_modules_are_never_imported_or_executed(monkeypatch, tmp_path):
    marker = tmp_path / "executed"
    source = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "submitted_project":
            raise AssertionError("submitted module must never be imported")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    result = analyze([{"path": "submitted_project/__init__.py", "code": source}])
    assert result["success"] is True
    assert not marker.exists()
