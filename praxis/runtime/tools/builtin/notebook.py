"""Notebook tools on nbformat: notebooks are read, edited and written through
nbformat, so every write is schema-validated and new cells get proper ids."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import nbformat

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool
from praxis.runtime.tools.builtin.files import _read_set


def _load(path: Path) -> Any:
    """The notebook as an nbformat v4 node; raises ValueError if it is not valid."""
    try:
        notebook = nbformat.read(path, as_version=4)
        nbformat.validate(notebook)
    except (nbformat.ValidationError, OSError, ValueError, KeyError) as exc:
        raise ValueError(f"invalid notebook: {str(exc).splitlines()[0]}") from exc
    return notebook


def _save(path: Path, notebook: Any) -> None:
    nbformat.validate(notebook)  # never write a notebook Jupyter would refuse to open
    nbformat.write(notebook, path)


@register_tool
class NotebookEdit(Tool):
    name = "notebook_edit"
    category = Category.EDIT
    description = (
        "Edit a Jupyter notebook (.ipynb) cell: replace its source, insert a new cell "
        "after a position, or delete a cell. Cells are addressed by 0-based index."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "edit_mode": {"type": "string", "description": "replace | insert | delete"},
            "cell_index": {
                "type": "integer",
                "description": (
                    "cell to replace/delete; for insert, the new cell goes "
                    "AFTER this index (-1 = at the start)"
                ),
            },
            "new_source": {"type": "string"},
            "cell_type": {"type": "string", "description": "code | markdown (default code)"},
        },
        "required": ["path", "edit_mode", "cell_index"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(args["path"])
        if not path.is_file() or path.suffix != ".ipynb":
            return ToolOutput(f"not a notebook file: {path}", is_error=True)
        if ctx.settings.tools.require_read_before_edit and str(path) not in _read_set(ctx):
            return ToolOutput(
                f"{path} has not been read in this session; read it first", is_error=True
            )
        try:
            notebook = _load(path)
        except ValueError as exc:
            return ToolOutput(str(exc), is_error=True)
        cells = notebook.cells

        mode, index = args["edit_mode"], int(args["cell_index"])
        kind = args.get("cell_type") or "code"
        if kind not in ("code", "markdown", "raw"):
            return ToolOutput("cell_type must be code, markdown or raw", is_error=True)
        source = args.get("new_source", "")
        if mode == "insert":
            if not -1 <= index < len(cells):
                return ToolOutput(
                    f"cell_index {index} out of range (-1..{len(cells) - 1})", is_error=True
                )
            cells.insert(index + 1, _new_cell(kind, source))
            summary = f"inserted a {kind} cell at position {index + 1}"
        elif mode in ("replace", "delete"):
            if not 0 <= index < len(cells):
                return ToolOutput(
                    f"cell_index {index} out of range (0..{len(cells) - 1})", is_error=True
                )
            if mode == "delete":
                cells.pop(index)
                summary = f"deleted cell {index}"
            else:
                old = cells[index]
                if args.get("cell_type") and kind != old.cell_type:
                    # A new cell of the new type: code-only fields (outputs,
                    # execution_count) must not survive on a markdown cell.
                    replacement = _new_cell(kind, source)
                    if "id" in old:
                        replacement.id = old.id
                    cells[index] = replacement
                else:
                    old.source = source
                    if old.cell_type == "code":
                        old.outputs, old.execution_count = [], None  # stale outputs would lie
                summary = f"replaced cell {index}"
        else:
            return ToolOutput("edit_mode must be replace, insert or delete", is_error=True)

        if ctx.checkpointer:
            ctx.checkpointer.snapshot(path)
        try:
            _save(path, notebook)
        except nbformat.ValidationError as exc:
            return ToolOutput(f"edit refused, the result would be invalid: {exc}", is_error=True)
        if ctx.checkpointer and hasattr(ctx.checkpointer, "mark_written"):
            ctx.checkpointer.mark_written(path)
        return ToolOutput(f"{summary} in {path.name} ({len(cells)} cells)")


def _new_cell(kind: str, source: str) -> Any:
    maker = {
        "code": nbformat.v4.new_code_cell,
        "markdown": nbformat.v4.new_markdown_cell,
        "raw": nbformat.v4.new_raw_cell,
    }[kind]
    return maker(source)


def _text(lines) -> str:
    return "".join(lines) if isinstance(lines, list) else str(lines or "")


@register_tool
class NotebookRead(Tool):
    name = "notebook_read"
    category = Category.READ
    description = "Show a notebook's cells (index, type, source) and their saved outputs."
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(args["path"])
        if not path.is_file() or path.suffix != ".ipynb":
            return ToolOutput(f"not a notebook file: {path}", is_error=True)
        try:
            notebook = _load(path)
        except ValueError as exc:
            return ToolOutput(str(exc), is_error=True)
        _read_set(ctx).add(str(path))
        rows = []
        for i, cell in enumerate(notebook.get("cells", [])):
            rows.append(
                f"[{i}] {cell.get('cell_type')} (exec {cell.get('execution_count')})\n"
                f"{_text(cell.get('source'))}"
            )
            for out in cell.get("outputs", []):
                kind = out.get("output_type")
                if kind == "error":
                    body = f"{out.get('ename', 'Error')}: {out.get('evalue', '')}"
                else:
                    data = out.get("data", {})
                    body = _text(out.get("text") or data.get("text/plain") or "")
                    extra = [m for m in data if m != "text/plain"]
                    if extra:
                        body += f" [{', '.join(extra)}]"
                rows.append(f"    -> {kind}: {body[:500]}")
        meta = notebook.get("metadata", {}).get("kernelspec", {}).get("name", "?")
        return ToolOutput(
            f"{path.name}: {len(notebook.get('cells', []))} cells, kernel {meta}\n\n"
            + "\n".join(rows)
        )


@register_tool
class NotebookRun(Tool):
    name = "notebook_run"
    category = Category.EXEC  # executes code: command permissions apply
    description = (
        "Execute notebook code cells in a persistent Python kernel (state carries across "
        "calls) and save their outputs into the notebook. cells = list of indices; omit to run "
        "all code cells. restart=true starts a fresh kernel first."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "cells": {"type": "array"},
            "restart": {"type": "boolean"},
        },
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        from praxis.runtime.tools.builtin.kernel import Kernel

        cfg = ctx.settings.tools.notebook
        path = ctx.resolve(args["path"])
        if not path.is_file() or path.suffix != ".ipynb":
            return ToolOutput(f"not a notebook file: {path}", is_error=True)
        try:
            notebook = _load(path)
        except ValueError as exc:
            return ToolOutput(str(exc), is_error=True)
        cells = notebook.cells
        wanted = args.get("cells")
        indices = (
            [i for i, c in enumerate(cells) if c.get("cell_type") == "code"]
            if wanted is None
            else wanted
        )
        if any(
            not isinstance(i, int) or not 0 <= i < len(cells) or cells[i].get("cell_type") != "code"
            for i in indices
        ):
            return ToolOutput(
                f"cells must be indices of code cells (0..{len(cells) - 1})", is_error=True
            )
        kernels = ctx.services.setdefault("kernels", {})
        kernel = kernels.get(str(path))
        if kernel is None or args.get("restart"):
            if kernel:
                await kernel.shutdown()
            kernel = kernels[str(path)] = Kernel(cfg.python)
        if ctx.checkpointer:
            ctx.checkpointer.snapshot(path)
        report, failed = [], False
        for i in indices:
            result = await kernel.run(
                _text(cells[i].get("source")), cfg.cell_timeout_seconds, cfg.max_output_chars
            )
            cells[i].outputs = result.outputs
            cells[i].execution_count = result.execution_count
            status = "error" if result.error else "ok"
            report.append(f"[{i}] {status}: {result.summary()}")
            if result.error:
                failed = True
                break  # like "run all": stop at the first failing cell
        _save(path, notebook)
        if ctx.checkpointer and hasattr(ctx.checkpointer, "mark_written"):
            ctx.checkpointer.mark_written(path)
        return ToolOutput("\n".join(report) + f"\n(outputs saved to {path.name})", is_error=failed)
