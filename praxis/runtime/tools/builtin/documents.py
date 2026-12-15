"""Office documents: read Word, Excel and PowerPoint as Markdown; write Word and Excel.

document_read  docx / xlsx / pptx -> Markdown (headings, lists, tables, slides, sheets)
document_write Markdown -> docx (headings, paragraphs, bullets, numbered lists, tables,
               **bold** and *italic*), or rows -> xlsx (one or more sheets)
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

MAX_CHARS = 80_000
MAX_SHEET_ROWS = 500


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _table(rows: list[list[Any]]) -> str:
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [list(r) + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(_cell(c) for c in rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def docx_to_markdown(path: Path) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(str(path))
    out: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name if para.style is not None else "").lower()
            if style.startswith("heading"):
                level = int(re.sub(r"\D", "", style) or 1)
                out.append("#" * min(level, 6) + " " + text)
            elif style == "title":
                out.append("# " + text)
            elif "list number" in style:
                out.append("1. " + text)
            elif "list" in style:
                out.append("- " + text)
            else:
                out.append(text)
        elif tag == "tbl":
            table = Table(child, doc)
            out.append(_table([[c.text for c in row.cells] for row in table.rows]))
    return "\n\n".join(x for x in out if x)


def xlsx_to_markdown(path: Path) -> str:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= MAX_SHEET_ROWS:
                rows.append([f"... {ws.max_row - MAX_SHEET_ROWS} more rows"])
                break
            rows.append(list(row))
        out.append(f"## {ws.title}\n\n" + (_table(rows) or "(empty sheet)"))
    wb.close()
    return "\n\n".join(out)


def pptx_to_markdown(path: Path) -> str:
    from pptx import Presentation

    prs = Presentation(str(path))
    out = []
    for n, slide in enumerate(prs.slides, 1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""
        parts = [f"## Slide {n}" + (f": {title}" if title else "")]
        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    text = "".join(r.text for r in para.runs).strip()
                    if text:
                        parts.append("  " * para.level + "- " + text)
            elif getattr(shape, "has_table", False) and shape.has_table:
                parts.append(_table([[c.text for c in r.cells] for r in shape.table.rows]))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"> Notes: {notes}")
        out.append("\n".join(parts))
    return "\n\n".join(out)


READERS = {
    ".docx": docx_to_markdown,
    ".xlsx": xlsx_to_markdown,
    ".xlsm": xlsx_to_markdown,
    ".pptx": pptx_to_markdown,
}


def _runs(paragraph, text: str) -> None:
    for piece in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)", text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**"):
            paragraph.add_run(piece[2:-2]).bold = True
        elif piece.startswith("*") and piece.endswith("*"):
            paragraph.add_run(piece[1:-1]).italic = True
        elif piece.startswith("`") and piece.endswith("`"):
            run = paragraph.add_run(piece[1:-1])
            run.font.name = "Consolas"
        else:
            paragraph.add_run(piece)


def markdown_to_docx(markdown: str, path: Path) -> int:
    import docx

    doc = docx.Document()
    lines = markdown.splitlines()
    blocks = 0
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if (
            line.lstrip().startswith("|")
            and i + 1 < len(lines)
            and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1])
        ):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                if not re.match(r"^\s*\|?\s*:?-{3,}", lines[i]):
                    rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            width = max(len(r) for r in rows)
            table = doc.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    cell = table.cell(r, c)
                    cell.text = ""
                    _runs(cell.paragraphs[0], value)
                    if r == 0:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
            blocks += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)", line)
        bullet = re.match(r"^\s*[-*+]\s+(.*)", line)
        number = re.match(r"^\s*\d+[.)]\s+(.*)", line)
        if heading:
            doc.add_heading(heading.group(2).strip(), level=len(heading.group(1)))
        elif bullet:
            _runs(doc.add_paragraph(style="List Bullet"), bullet.group(1))
        elif number:
            _runs(doc.add_paragraph(style="List Number"), number.group(1))
        else:
            para_lines = [line.strip()]
            while (
                i + 1 < len(lines)
                and lines[i + 1].strip()
                and not re.match(r"^(#|\s*[-*+]\s|\s*\d+[.)]\s|\s*\|)", lines[i + 1])
            ):
                i += 1
                para_lines.append(lines[i].strip())
            _runs(doc.add_paragraph(), " ".join(para_lines))
        blocks += 1
        i += 1
    doc.save(str(path))
    return blocks


def rows_to_xlsx(sheets: dict[str, list[list[Any]]], path: Path) -> int:
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    total = 0
    for name, rows in sheets.items():
        ws = wb.create_sheet(str(name)[:31] or "Sheet")
        for row in rows:
            ws.append([c for c in row])
            total += 1
        for cell in ws[1] if ws.max_row else []:
            cell.font = Font(bold=True)
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            ws.column_dimensions[col[0].column_letter].width = min(60, width + 2)
    wb.save(str(path))
    return total


@register_tool
class DocumentRead(Tool):
    name = "document_read"
    category = Category.READ
    description = "Read a Word (.docx), Excel (.xlsx) or PowerPoint (.pptx) file as Markdown."
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args["path"])] if args.get("path") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(str(args["path"]))
        reader = READERS.get(path.suffix.lower())
        if reader is None:
            raise ToolError(f"{path.suffix or 'this file'} is not a Word, Excel or PowerPoint file")
        if not path.is_file():
            raise ToolError(f"{path} does not exist")
        try:
            text = await asyncio.to_thread(reader, path)
        except ImportError as exc:
            raise ToolError(
                f"missing library: {exc.name} (pip install python-docx openpyxl python-pptx)"
            ) from None
        except Exception as exc:
            raise ToolError(f"could not read {path.name}: {exc}") from None
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS] + f"\n\n[cut at {MAX_CHARS} characters]"
        return ToolOutput(text or "(no text)")


@register_tool
class DocumentWrite(Tool):
    name = "document_write"
    category = Category.EDIT
    description = (
        "Write a Word or Excel file. For .docx pass markdown (headings, paragraphs, lists, "
        'tables, **bold**, *italic*). For .xlsx pass sheets: {"Sheet name": [[header...], '
        "[row...]]}. Overwrites the file."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "markdown": {"type": "string"},
            "sheets": {
                "type": "object",
                "additionalProperties": {"type": "array", "items": {"type": "array"}},
            },
        },
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args["path"])] if args.get("path") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(str(args["path"]))
        suffix = path.suffix.lower()
        if ctx.checkpointer:
            ctx.checkpointer.snapshot(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if suffix == ".docx":
            if not args.get("markdown"):
                raise ToolError("a .docx needs markdown")
            n = await asyncio.to_thread(markdown_to_docx, str(args["markdown"]), path)
            result = f"wrote {path.name}: {n} blocks"
        elif suffix == ".xlsx":
            sheets = args.get("sheets")
            if not isinstance(sheets, dict) or not sheets:
                raise ToolError('an .xlsx needs sheets, e.g. {"Sheet1": [["a", "b"], [1, 2]]}')
            n = await asyncio.to_thread(rows_to_xlsx, sheets, path)
            result = f"wrote {path.name}: {len(sheets)} sheets, {n} rows"
        else:
            raise ToolError("document_write writes .docx or .xlsx")
        if ctx.checkpointer and hasattr(ctx.checkpointer, "mark_written"):
            ctx.checkpointer.mark_written(path)
        return ToolOutput(result)
