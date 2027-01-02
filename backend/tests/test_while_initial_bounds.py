"""Issue #82: fixed-step progress alone cannot establish a single-size bound."""

import ast
import textwrap

import pytest

from app.analyzers.loop_analyzer import LoopAnalyzer


@pytest.mark.parametrize("source, expected, symbol", [
    ("def run(i, n):\n    while i < n:\n        i += 1", "Unknown", "unknown"),
    ("def run(i, n):\n    while n > i:\n        n -= 1", "Unknown", "unknown"),
    ("def run(n):\n    i = 0\n    while i < n:\n        i += 1", "O(n)", "n"),
    ("def run(n):\n    i = n\n    while i > 0:\n        i -= 1", "O(n)", "n"),
    ("def run(n):\n    while 0 < n:\n        n -= 1", "O(n)", "n"),
    ("def run(n):\n    i = 0\n    while n >= i:\n        i = i + 2", "O(n)", "n"),
    ("def run():\n    i = -3\n    while i < 8:\n        i += 2", "O(1)", "constant"),
    ("def run(n):\n    i = 0\n    limit = n\n    while i < limit:\n        i += 1", "O(n)", "n"),
    ("def run(items):\n    limit = len(items)\n    i = 0\n    while i < limit:\n        i += 1", "O(n)", "items"),
    ("def run(n, m):\n    i = m\n    while i < n:\n        i += 1", "Unknown", "unknown"),
    ("def run(n, flag):\n    if flag:\n        i = 0\n    while i < n:\n        i += 1", "Unknown", "unknown"),
    ("def run(n, flag, m):\n    i = 0\n    if flag:\n        i = m\n    while i < n:\n        i += 1", "Unknown", "unknown"),
    ("def run(n, m):\n    i = 0\n    def reset():\n        nonlocal i\n        i = m\n    reset()\n    while i < n:\n        i += 1", "Unknown", "unknown"),
    ("def run(n):\n    i = 0\n    n = n ** 2\n    while i < n:\n        i += 1", "Unknown", "unknown"),
    ("def run(n):\n    i = 0\n    while i < n:\n        i += 1\n        n += 1", "Unknown", "unknown"),
    ("def run(n):\n    i = 0\n    while i < n:\n        i += 1\n        import math as i", "Unknown", "unknown"),
    ("def run(items):\n    alias = items\n    i = 0\n    while i < len(items):\n        alias.append(1)\n        i += 1", "Unknown", "unknown"),
    ("def run(ready):\n    while ready:\n        check_status()", "Unknown", "unknown"),
    ("def run():\n    while True:\n        pass", "Unknown", "unknown"),
    ("def run(low, high):\n    while True:\n        mid = (low + high) // 2\n        low = mid + 1", "Unknown", "unknown"),
    ("def run(n):\n    while False:\n        n //= 2", "O(1)", "constant"),
    ("def run(constant):\n    i = 0\n    while i < constant:\n        i += 1", "O(n)", "n"),
])
def test_bound_requires_initial_distance(source, expected, symbol):
    tree = ast.parse(source)
    before = ast.dump(tree, include_attributes=True)
    loop = LoopAnalyzer().analyze(tree)[0]
    assert (loop.complexity_class, loop.bound_symbol) == (expected, symbol)
    assert ast.dump(tree, include_attributes=True) == before


def test_helper_progress_does_not_prove_independent_initial_values():
    source = textwrap.dedent("""
        def run(i, n):
            def increment():
                nonlocal i
                i += 1
            while i < n:
                increment()
    """)
    loop = LoopAnalyzer().analyze(ast.parse(source))[0]
    assert loop.complexity_class == "Unknown"
    assert loop.bound_symbol == "unknown"
    assert not loop.helper_updates


@pytest.mark.parametrize("source, expected", [
    ("def poll(ready):\n    while ready:\n        check_status()", "Unknown"),
    ("def wait_forever():\n    while True:\n        pass", "Unknown"),
    ("def run(i, n):\n    while i < n:\n        i += 1", "Unknown"),
    ("def run(n):\n    i = 0\n    while i < n:\n        i += 1", "O(n)"),
    ("def run(n):\n    while n > 0:\n        n -= 1", "O(n)"),
])
def test_initial_bound_api(client, source, expected):
    response = client.post("/api/analyze", json={"title": "Issue 82", "code": source})
    assert response.status_code == 200
    data = response.json()
    assert data["success"]
    loop = data["loops"][0]
    assert loop["complexity_class"] == expected
    if expected == "Unknown":
        assert loop["bound_symbol"] == "unknown"
        assert data["analysis_status"] == "PARTIAL"
        assert "Unknown" in data["time_complexity"]
        assert any("no proven finite iteration bound" in item for item in data["limitations"])
    else:
        assert data["time_complexity"] == expected
