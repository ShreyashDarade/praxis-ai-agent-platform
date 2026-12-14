"""The platform's package structure is enforced, not just documented (see MIGRATION_PLAN.md).

Deferred (in-function) imports are counted too: they are how the old
`api.main <-> routes` cycle was hidden.
"""

import ast
import collections
from pathlib import Path

PRAXIS = Path(__file__).resolve().parents[2] / "praxis"


def _package_graph() -> dict[str, dict[str, list[str]]]:
    edges: dict[str, dict[str, list[str]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for path in PRAXIS.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(PRAXIS)
        src = rel.parts[0] if len(rel.parts) > 1 else rel.stem
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("praxis.")
            ):
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names if a.name.startswith("praxis.")]
            for name in names:
                dst = name.split(".")[1]
                if dst != src:
                    edges[src][dst].append(f"{rel.as_posix()}:{node.lineno}")
    return edges


def test_no_package_level_import_cycles():
    edges = _package_graph()
    index, low, stack, on_stack, cycles, counter = {}, {}, [], set(), [], [0]

    def visit(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in edges.get(v, {}):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                cycles.append(sorted(comp))

    for node in sorted(set(edges) | {d for v in edges.values() for d in v}):
        if node not in index:
            visit(node)
    detail = [
        f"{a} -> {b}: {edges[a][b][:3]}"
        for c in cycles
        for a in c
        for b in c
        if b in edges.get(a, {})
    ]
    assert not cycles, f"package cycles {cycles}:\n" + "\n".join(detail)


def test_core_contracts_depend_on_nothing_in_praxis():
    assert not _package_graph().get("core"), (
        "praxis.core must stay dependency-free (contracts only)"
    )


def test_routes_do_not_import_the_app_module():
    offenders = [
        f"{p.name}:{n.lineno}"
        for p in (PRAXIS / "api" / "routes").glob("*.py")
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
        if isinstance(n, ast.ImportFrom)
        and n.module == "praxis.api"
        and any(a.name == "main" for a in n.names)
    ]
    assert not offenders, f"routes must use praxis.api.container, not praxis.api.main: {offenders}"


def test_no_module_imports_a_name_that_was_moved_away():
    """`from praxis.agents import skill_registry` style imports are invisible to linters."""
    problems = []
    for path in PRAXIS.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("praxis")
            ):
                package_dir = PRAXIS.parent.joinpath(*node.module.split("."))
                if not package_dir.is_dir():
                    continue
                for alias in node.names:
                    target = package_dir / alias.name
                    init = (
                        (package_dir / "__init__.py").read_text(encoding="utf-8")
                        if (package_dir / "__init__.py").exists()
                        else ""
                    )
                    defined_in_init = alias.name in init
                    if not (
                        target.with_suffix(".py").exists()
                        or target.is_dir()
                        or defined_in_init
                        or alias.name == "*"
                    ):
                        problems.append(
                            f"{path.relative_to(PRAXIS)}:{node.lineno} from {node.module} import {alias.name}"
                        )
    assert not problems, "\n".join(problems)
