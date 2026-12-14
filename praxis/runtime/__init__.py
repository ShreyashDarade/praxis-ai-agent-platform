"""Praxis runtime: an interactive, tool-using agent runtime.

Layering (a module may import only from layers ABOVE it in this list; this
is enforced by `tests/unit/runtime/test_layering.py`):

    0. kernel        types, errors, generic registry, event bus
    1. config        layered, validated settings (one section per subsystem)
    2. services      models, tools, permissions, hooks, memory, checkpoints,
                     context, tasks, skills, plugins
    3. agent         session, system prompt, the agent loop, slash commands
    4. surfaces      cli (terminal + headless), server (HTTP, stdio), sdk

Every subsystem is a package with (a) a small interface, (b) a registry the
built-ins register into, and (c) its own section in `config.schema`, so any
behaviour can be swapped or tuned without touching the rest.
"""
