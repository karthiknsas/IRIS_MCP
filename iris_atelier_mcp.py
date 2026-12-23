"""
Base entrypoint and tool router for the InterSystems IRIS Atelier FastMCP server.

Routes all 19 MCP tools from their category modules under `iris_mcp/tools/`:
  - iris_mcp.tools.namespaces : list_namespaces, get_namespace, create_namespace
  - iris_mcp.tools.webapps    : list_web_applications, create_web_application
  - iris_mcp.tools.documents  : create_class, get_document, delete_document, compile_documents
  - iris_mcp.tools.research   : search_classes, search_code, inspect_classes, list_jobs, run_sql_query
  - iris_mcp.tools.testing    : test_iris_endpoint, get_error_log, run_unit_tests
  - iris_mcp.tools.execution  : run_terminal_command, execute_class_method

Environment variables:
  IRIS_BASE_URL   Base Atelier URL (default: http://localhost:52773/api/atelier)
  IRIS_API_VER    Atelier API version (default: v8)
  IRIS_USER       IRIS username
  IRIS_PASSWORD   IRIS password
  IRIS_VERIFY_SSL Verify TLS certs ("true"/"false", default: "true")

Usage:
  Run MCP server : python iris_atelier_mcp.py
  Run live tests : python iris_atelier_mcp.py --test
"""

from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Ensure sibling `iris_mcp` package is importable even when launched from another CWD
_ROOT_DIR = str(Path(__file__).resolve().parent)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from fastmcp import FastMCP

from iris_mcp import register_all_tools
from iris_mcp.client import close_http_client
from iris_mcp.self_test import run_self_tests


@asynccontextmanager
async def _lifespan(_server: FastMCP):
    """Ensure the shared httpx client pool closes cleanly on server shutdown."""
    try:
        yield {}
    finally:
        await close_http_client()


mcp = FastMCP("IRIS Atelier", lifespan=_lifespan)
register_all_tools(mcp)


if __name__ == "__main__":
    if "--test" in sys.argv:
        raise SystemExit(asyncio.run(run_self_tests()))
    mcp.run()
