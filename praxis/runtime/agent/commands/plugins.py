"""/plugin: install and manage plugins from marketplaces."""

from __future__ import annotations

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.plugins import Marketplace
from praxis.runtime.plugins.manager import version_key


async def _catalogs(agent):
    cache = agent.session.home / "marketplace-cache"
    found, errors = [], []
    for location in agent.session.settings.plugins.marketplaces:
        try:
            found.append(await Marketplace.load(location, cache))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{location}: {exc}")
    return found, errors


@command(
    "plugin", "plugins: list | search [q] | install <name> | remove <name> | enable|disable <name>"
)
async def plugin(agent, args):
    pm = agent.session.plugins
    verb, _, rest = args.partition(" ")
    rest = rest.strip()
    if verb in ("list", ""):
        rows = [
            f"{p.name}@{p.version}\t{'on' if p.enabled else 'off'}\t"
            f"permissions={','.join(m.permissions if (m := p.manifest()) else []) or 'none'}\t"
            f"{p.description}"
            for p in pm.installed()
        ]
        return CommandResult("\n".join(rows) or "no plugins installed")
    if verb == "search":
        catalogs, errors = await _catalogs(agent)
        rows = [
            f"{e.name}@{e.version}\t{e.description}\t[{m.name}]"
            for m in catalogs
            for e in m.search(rest)
        ]
        return CommandResult("\n".join(rows + errors) or "no matches")
    if verb == "install" and rest:
        catalogs, _ = await _catalogs(agent)
        for m in catalogs:
            entry = m.find(rest)
            if entry:
                try:
                    done = await pm.install(entry)
                except Exception as exc:  # noqa: BLE001
                    return CommandResult(f"install failed: {exc}")
                return CommandResult(
                    f"installed {done.name}@{done.version}; restart the session to load it"
                )
        return CommandResult(f"no plugin named '{rest}' in the configured marketplaces")
    if verb == "update" and rest:
        installed = next((p for p in pm.installed() if p.name == rest), None)
        if installed is None:
            return CommandResult(f"'{rest}' is not installed")
        catalogs, _ = await _catalogs(agent)
        entry = next((e for m in catalogs if (e := m.find(rest))), None)
        if entry is None:
            return CommandResult(f"'{rest}' is not in any configured marketplace")
        if version_key(entry.version) <= version_key(installed.version):
            return CommandResult(f"{rest} is up to date ({installed.version})")
        try:
            done = await pm.install(entry)
        except Exception as exc:  # noqa: BLE001
            return CommandResult(
                f"update failed (the installed {installed.version} is unchanged): {exc}"
            )
        return CommandResult(
            f"updated {rest}: {installed.version} -> {done.version}; restart the session"
        )
    if verb == "remove" and rest:
        return CommandResult("removed" if pm.remove(rest) else "not installed")
    if verb in ("enable", "disable") and rest:
        ok = pm.set_enabled(rest, verb == "enable")
        return CommandResult(f"{verb}d {rest}; restart the session" if ok else "not installed")
    return CommandResult(
        "usage: /plugin list | search [q] | install <name> | remove <name> | enable|disable <name>"
    )

