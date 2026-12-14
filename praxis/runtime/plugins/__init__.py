"""Layer 2: plugins and marketplaces."""

from praxis.runtime.plugins.manager import InstalledPlugin, PluginManager
from praxis.runtime.plugins.marketplace import Marketplace, MarketplaceEntry

__all__ = ["InstalledPlugin", "Marketplace", "MarketplaceEntry", "PluginManager"]
