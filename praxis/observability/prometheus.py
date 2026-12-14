"""Renders `MetricsRegistry.snapshot()` in the Prometheus text format.

`MetricsRegistry` already records everything Prompt §9 asks for, but only
in-process: nothing served it, so a Prometheus server had nothing to
scrape. This module is the missing last inch - a pure function from the
snapshot to exposition text, kept separate from the route so it can be
tested without an app.

Histograms are exposed as Prometheus *summaries* (quantile series plus
`_sum`/`_count`) because the registry keeps a bounded sample reservoir,
not fixed buckets; a summary is the honest representation of that.
"""

from __future__ import annotations

import re
from typing import Any

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

_INVALID = re.compile(r"[^a-zA-Z0-9_:]")


def _metric_name(raw: str) -> str:
    name = _INVALID.sub("_", raw)
    return name if re.match(r"[a-zA-Z_:]", name) else f"_{name}"


def _split_key(key: str) -> tuple[str, dict[str, str]]:
    """Inverse of `MetricsRegistry._key`: `name{a=1,b=2}` -> (name, labels)."""
    if "{" not in key or not key.endswith("}"):
        return key, {}
    name, _, rest = key.partition("{")
    labels: dict[str, str] = {}
    for pair in rest[:-1].split(","):
        label, sep, value = pair.partition("=")
        if sep:
            labels[label] = value
    return name, labels


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(labels: dict[str, str], extra: dict[str, str] | None = None) -> str:
    merged = {**labels, **(extra or {})}
    if not merged:
        return ""
    body = ",".join(f'{_metric_name(k)}="{_escape(str(v))}"' for k, v in sorted(merged.items()))
    return "{" + body + "}"


def render(snapshot: dict[str, Any]) -> str:
    lines: list[str] = []
    typed: set[str] = set()

    for key, value in sorted(snapshot.get("counters", {}).items()):
        raw, labels = _split_key(key)
        name = _metric_name(raw)
        if name not in typed:
            lines.append(f"# TYPE {name} counter")
            typed.add(name)
        lines.append(f"{name}{_labels(labels)} {value}")

    for key, hist in sorted(snapshot.get("histograms", {}).items()):
        raw, labels = _split_key(key)
        name = _metric_name(raw)
        if name not in typed:
            lines.append(f"# TYPE {name} summary")
            typed.add(name)
        for quantile, field in (("0.5", "p50"), ("0.95", "p95"), ("0.99", "p99")):
            if hist.get(field) is not None:
                lines.append(f"{name}{_labels(labels, {'quantile': quantile})} {hist[field]}")
        lines.append(f"{name}_sum{_labels(labels)} {hist.get('sum', 0)}")
        lines.append(f"{name}_count{_labels(labels)} {hist.get('count', 0)}")

    return "\n".join(lines) + "\n"
