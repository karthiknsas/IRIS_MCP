"""
Namespace management MCP tools for InterSystems IRIS.

Tools registered by this module:
  - list_namespaces   (GET /api/atelier/)
  - get_namespace     (GET /api/atelier/v8/{namespace})
  - create_namespace  (%SYS terminal: SYS.Database + Config.Databases + Config.Namespaces)
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import atelier_request, enc, os_quote, run_terminal_impl
from iris_mcp.config import VALID_NS_RE


# ---------------------------------------------------------------------------
# Reusable Async Implementations
# ---------------------------------------------------------------------------


async def list_namespaces_impl() -> dict[str, Any]:
    """Fetch all IRIS namespaces and server capabilities via GET /api/atelier/."""
    resp = await atelier_request("GET", "", versioned=False)
    if resp.get("ok") is False:
        return resp
    content = resp.get("result", {}).get("content", {})
    return {
        "ok": True,
        "namespaces": content.get("namespaces", []),
        "version": content.get("version", ""),
        "api_version": content.get("api"),
        "features": content.get("features", []),
    }


async def get_namespace_impl(namespace: str = "USER") -> dict[str, Any]:
    """Fetch database mappings and feature flags for a single IRIS namespace."""
    return await atelier_request("GET", enc(namespace))


async def create_namespace_impl(
    namespace: str,
    db_directory: str,
    enable_interop: bool = False,
) -> dict[str, Any]:
    """Create a database (IRIS.DAT) and namespace in %SYS, then verify via REST."""
    ns = namespace.strip().upper()
    if not VALID_NS_RE.match(ns):
        return {"ok": False, "error": f"Invalid namespace name: {namespace!r}"}
    if not db_directory or not db_directory.strip():
        return {"ok": False, "error": "db_directory is required"}

    dir_input = db_directory.strip().replace("\\", "/")
    cmd_parts = [
        f"Set dir=##class(%File).NormalizeDirectory({os_quote(dir_input)}), ns={os_quote(ns)}",
        "Do ##class(%File).CreateDirectoryChain(dir)",
        'If \'##class(%File).Exists(dir_"IRIS.DAT") { Set sc=##class(SYS.Database).CreateDatabase(dir) Write "CreateDB:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! } Else { Write "CreateDB:EXISTS",! }',
        'If \'##class(Config.Databases).Exists(ns) { Kill props Set props("Directory")=dir Set sc=##class(Config.Databases).Create(ns,.props) Write "ConfigDB:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! } Else { Write "ConfigDB:EXISTS",! }',
        'If \'##class(Config.Namespaces).Exists(ns) { Kill nsprops Set nsprops("Globals")=ns, nsprops("Routines")=ns Set sc=##class(Config.Namespaces).Create(ns,.nsprops) Write "ConfigNS:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! } Else { Write "ConfigNS:EXISTS",! }',
    ]
    if enable_interop:
        cmd_parts.append(
            'Set sc=##class(%EnsembleMgr).EnableNamespace(ns,1) Write "Interop:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),!'
        )

    term_res = await run_terminal_impl(command=" ".join(cmd_parts), namespace="%SYS")
    verify = await get_namespace_impl(ns)
    created = verify.get("ok") is not False and "result" in verify

    return {
        "ok": term_res.get("ok", False) and created,
        "namespace": ns,
        "db_directory": dir_input,
        "verified": created,
        "terminal_output": term_res.get("output", ""),
        "namespace_info": verify if created else None,
        "terminal_result": term_res,
    }


# ---------------------------------------------------------------------------
# FastMCP Tool Router Registration
# ---------------------------------------------------------------------------


def register(mcp: FastMCP) -> None:
    """Register all namespace management tools on the shared FastMCP instance."""

    @mcp.tool
    async def list_namespaces() -> dict[str, Any]:
        """List every namespace on the InterSystems IRIS server along with server metadata.

        Use this first to discover available namespaces, the IRIS version, Atelier API level,
        and enabled platform features (such as ENSEMBLE / Interoperability) via GET /api/atelier/.

        Returns:
            Dict containing ok, namespaces (list[str]), version, api_version, and features.
        """
        return await list_namespaces_impl()

    @mcp.tool
    async def get_namespace(namespace: str = "USER") -> dict[str, Any]:
        """Inspect a single InterSystems IRIS namespace's database mappings and features.

        Calls GET /api/atelier/v8/{namespace} to show attached databases (default and mapped)
        and whether features like ENSEMBLE are enabled.

        Args:
            namespace: Name of the IRIS namespace to inspect (default 'USER').

        Returns:
            Atelier JSON payload with namespace name, db list, and features.
        """
        return await get_namespace_impl(namespace=namespace)

    @mcp.tool
    async def create_namespace(
        namespace: str,
        db_directory: str,
        enable_interop: bool = False,
    ) -> dict[str, Any]:
        """Create a new InterSystems IRIS database (IRIS.DAT) and namespace in %SYS.

        Runs idempotent ObjectScript in %SYS to create the directory chain, initialize IRIS.DAT
        via SYS.Database.CreateDatabase, register Config.Databases and Config.Namespaces,
        optionally enable Interoperability (%EnsembleMgr), and verifies the namespace via REST.

        Args:
            namespace: Name of the new namespace (e.g. 'TEST123'). Automatically uppercased.
            db_directory: Server filesystem path for IRIS.DAT (e.g. 'C:/InterSystems/IRISHealth/mgr/test123').
            enable_interop: Set True to enable Interoperability (Ensemble) in the new namespace.

        Returns:
            Dict with ok, namespace, db_directory, verified, terminal_output, and namespace_info.
        """
        return await create_namespace_impl(
            namespace=namespace,
            db_directory=db_directory,
            enable_interop=enable_interop,
        )
