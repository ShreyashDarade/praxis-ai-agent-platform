"""Layer 4: Python SDK. `query()` runs the agent in-process; `RemoteClient` talks to a server."""

from praxis.runtime.sdk.local import query
from praxis.runtime.sdk.remote import RemoteClient, RemoteError

__all__ = ["RemoteClient", "RemoteError", "query"]
