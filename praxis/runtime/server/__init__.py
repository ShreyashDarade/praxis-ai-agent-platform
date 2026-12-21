"""Layer 4: HTTP (REST + SSE) and stdio (JSON-RPC) servers over the same session manager."""

from praxis.runtime.server.http import serve_http
from praxis.runtime.server.manager import SessionManager
from praxis.runtime.server.stdio import serve_stdio

__all__ = ["SessionManager", "serve_http", "serve_stdio"]

