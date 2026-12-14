# praxis/skills/__init__.py
"""Hand-written skills, self-registered (spec section 7: "adding a new capability =
new file"). Each module calls `register_skill(...)` at import time; this package
imports them all once. It lives here, not in the capability framework, because the
framework must not depend on the skills built on top of it.
"""

from __future__ import annotations

import importlib
import pkgutil

_DISCOVERED = False


def discover_skills() -> None:
    """Import every flat module in this package once.

    Idempotent and safe to call repeatedly (e.g. once per test): Python's import
    cache plus the `_DISCOVERED` flag mean a second call is a no-op, so no skill is
    ever registered twice.
    """
    global _DISCOVERED
    if _DISCOVERED:
        return
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.ispkg:
            continue
        importlib.import_module(f"{__name__}.{module_info.name}")
    _DISCOVERED = True
