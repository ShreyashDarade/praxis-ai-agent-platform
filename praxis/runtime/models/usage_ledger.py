"""Usage across every session on this machine: one JSON line per model call (usage.jsonl)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from praxis.runtime.models.budget import BudgetExceeded


class UsageLedger:
    def __init__(self, home: Path, settings) -> None:
        self.path = Path(home) / "usage.jsonl"
        self.settings = settings

    def _price(self, tokens_in: int, tokens_out: int) -> float | None:
        m = self.settings.model
        if m.price_input_per_mtok is None or m.price_output_per_mtok is None:
            return None
        return (tokens_in * m.price_input_per_mtok + tokens_out * m.price_output_per_mtok) / 1e6

    def record(self, session_id: str, model: str, tokens_in: int, tokens_out: int) -> None:
        if not self.settings.usage.ledger:
            return
        row = {
            "ts": time.time(),
            "day": time.strftime("%Y-%m-%d"),
            "session": session_id,
            "model": model,
            "in": tokens_in,
            "out": tokens_out,
            "usd": self._price(tokens_in, tokens_out),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    def rows(self, since_seconds: float) -> list[dict[str, Any]]:
        cutoff = time.time() - since_seconds
        out = []
        try:
            with self.path.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("ts", 0) >= cutoff:
                        out.append(row)
        except OSError:
            pass
        return out

    def totals(self, since_seconds: float) -> dict[str, float]:
        rows = self.rows(since_seconds)
        usd = [r["usd"] for r in rows if r.get("usd") is not None]
        return {
            "calls": len(rows),
            "tokens": sum(r["in"] + r["out"] for r in rows),
            "input": sum(r["in"] for r in rows),
            "output": sum(r["out"] for r in rows),
            "usd": round(sum(usd), 4) if usd else None,
        }

    def check(self) -> None:
        cfg = self.settings.usage
        day, week = 86_400, 7 * 86_400
        checks = [
            (cfg.daily_token_limit, day, "tokens", "daily token"),
            (cfg.weekly_token_limit, week, "tokens", "weekly token"),
            (cfg.daily_usd_limit, day, "usd", "daily dollar"),
            (cfg.weekly_usd_limit, week, "usd", "weekly dollar"),
        ]
        for limit, span, key, label in checks:
            if limit is None:
                continue
            spent = self.totals(span)[key] or 0
            if spent >= limit:
                raise BudgetExceeded(
                    f"{label} limit reached ({spent} of {limit}); it resets "
                    "as older usage leaves the window"
                )
