"""Generates the settings reference from the schema, so the docs cannot drift from the code."""

from __future__ import annotations

from pydantic import BaseModel

from praxis.runtime.config.schema import Settings


def _type_name(annotation) -> str:
    text = str(annotation).replace("typing.", "").replace("<class '", "").replace("'>", "")
    return text.replace("praxis.runtime.config.schema.", "")


def _walk(model: type[BaseModel], prefix: str = ""):
    for name, field in model.model_fields.items():
        annotation = field.annotation
        inner = next(
            (
                a
                for a in getattr(annotation, "__args__", ())
                if isinstance(a, type) and issubclass(a, BaseModel)
            ),
            None,
        )
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            yield from _walk(annotation, f"{prefix}{name}.")
        elif inner is not None and not isinstance(annotation, type):
            yield from _walk(inner, f"{prefix}{name}.")
        else:
            default = field.get_default(call_default_factory=True)
            yield f"{prefix}{name}", _type_name(annotation), repr(default)


def render_markdown() -> str:
    rows = list(_walk(Settings))
    lines = [
        "| setting | type | default |",
        "|---|---|---|",
        *(
            f"| `{key}` | `{kind.replace(chr(124), chr(92) + chr(124))}` | `{default}` |"
            for key, kind, default in rows
        ),
    ]
    return "\n".join(lines)

