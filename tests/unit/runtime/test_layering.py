"""The runtime's layering is enforced, not just documented.

A module may import only from its own layer or one ABOVE it (lower number):
    0 kernel   1 config   2 services   3 agent   4 surfaces
"""

import ast
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[3] / "praxis" / "runtime"
LAYERS = {
    "kernel": 0,
    "config": 1,
    **dict.fromkeys(
        [
            "models",
            "tools",
            "permissions",
            "hooks",
            "memory",
            "checkpoints",
            "context",
            "tasks",
            "skills",
            "plugins", "scratchpad"
        ],
        2,
    ),
    "agent": 3,
    **dict.fromkeys(["cli", "server", "sdk"], 4),
}


def _package(path: Path) -> str | None:
    parts = path.relative_to(RUNTIME).parts
    return parts[0] if len(parts) > 1 else None  # top-level files (__init__, __main__) are exempt


def _imports(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("praxis.runtime.")
        ):
            yield node.module.split(".")[2], node.lineno
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("praxis.runtime."):
                    yield alias.name.split(".")[2], node.lineno


def test_every_package_has_a_declared_layer():
    packages = {p.name for p in RUNTIME.iterdir() if p.is_dir() and not p.name.startswith("__")}
    assert packages <= set(LAYERS), f"undeclared packages: {packages - set(LAYERS)}"


def test_no_module_imports_from_a_higher_layer():
    violations = []
    for path in RUNTIME.rglob("*.py"):
        pkg = _package(path)
        if pkg is None:
            continue
        for target, line in _imports(path):
            if target in LAYERS and LAYERS[target] > LAYERS[pkg]:
                violations.append(
                    f"{path.relative_to(RUNTIME)}:{line} ({pkg} L{LAYERS[pkg]}) -> {target} L{LAYERS[target]}"
                )
    assert not violations, "layering violations:\n" + "\n".join(violations)


def test_no_loose_modules_at_the_package_root():
    loose = sorted(
        p.name for p in RUNTIME.glob("*.py") if p.name not in {"__init__.py", "__main__.py"}
    )
    assert not loose, f"modules belong inside a layer package, not at the root: {loose}"
