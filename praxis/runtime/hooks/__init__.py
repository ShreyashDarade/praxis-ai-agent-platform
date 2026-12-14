"""Layer 2: lifecycle hooks (user commands and in-process callables)."""

from praxis.runtime.hooks.runner import EVENTS, HookOutcome, HookRunner

__all__ = ["EVENTS", "HookOutcome", "HookRunner"]
