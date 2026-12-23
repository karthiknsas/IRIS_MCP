"""
Tool category router for the IRIS Atelier MCP server.

Imports each domain-specific tool module and mounts its `@mcp.tool` handlers
onto the shared `FastMCP` instance in a single call (`register_all_tools`).
"""

from __future__ import annotations

from fastmcp import FastMCP

from iris_mcp.tools import (
    documents,
    execution,
    namespaces,
    research,
    testing,
    webapps,
)

# Ordered list of domain tool modules mounted by the base MCP server.
TOOL_MODULES = (
    namespaces,  # list_namespaces, get_namespace, create_namespace
    webapps,     # list_web_applications, create_web_application
    documents,   # create_class, get_document, delete_document, compile_documents
    research,    # search_classes, search_code, inspect_classes, list_jobs, run_sql_query
    testing,     # test_iris_endpoint, get_error_log
    execution,   # run_terminal_command, execute_class_method
)


def register_all_tools(mcp: FastMCP) -> None:
    """Route and register every category module's tools onto `mcp`."""
    for module in TOOL_MODULES:
        module.register(mcp)


__all__ = ["TOOL_MODULES", "register_all_tools"]
