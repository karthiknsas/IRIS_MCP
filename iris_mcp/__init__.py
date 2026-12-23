"""
IRIS Atelier MCP Server Package.

Organizes InterSystems IRIS tools into focused category modules under
`iris_mcp.tools`, sharing a single configuration (`iris_mcp.config`) and
HTTP/WebSocket transport layer (`iris_mcp.client`).
"""

from iris_mcp.tools import register_all_tools

__all__ = ["register_all_tools"]
