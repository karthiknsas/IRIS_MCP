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

from iris_mcp.client import atelier_request, enc, os_literal, run_terminal_impl
from iris_mcp.config import validate_namespace


async def list_namespaces() -> dict[str, Any]:
    """List every namespace on the InterSystems IRIS server along with server metadata.

    Use this first to discover available namespaces, the IRIS version, Atelier API level,
    and enabled platform features (such as ENSEMBLE / Interoperability) via GET /api/atelier/.

    Returns:
        Dict containing ok, namespaces (list[str]), version, api_version, and features.
    """
    resp = await atelier_request("GET", "", versioned=False)
    if not resp.get("ok"):
        return resp
    content = (resp.get("result") or {}).get("content") or {}
    return {
        "ok": True,
        "namespaces": content.get("namespaces", []),
        "version": content.get("version", ""),
        "api_version": content.get("api"),
        "features": content.get("features", []),
    }


async def get_namespace(namespace: str = "USER") -> dict[str, Any]:
    """Inspect a single InterSystems IRIS namespace's database mappings and features.

    Calls GET /api/atelier/v8/{namespace} to show attached databases (default and mapped)
    and whether features like ENSEMBLE are enabled.

    Args:
        namespace: Name of the IRIS namespace to inspect (default 'USER').

    Returns:
        Dict with ok, namespace, databases, and features.
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}

    resp = await atelier_request("GET", enc(ns))
    if not resp.get("ok"):
        return resp
    content = (resp.get("result") or {}).get("content") or {}
    return {
        "ok": True,
        "namespace": content.get("name", ns),
        "databases": content.get("db", []),
        "features": content.get("features", []),
    }


def _parse_step_output(output: str) -> tuple[dict[str, str], list[str]]:
    """Parse `StepName:STATUS` lines emitted by %SYS provisioning commands."""
    steps: dict[str, str] = {}
    errors: list[str] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip(), val.strip()
        if key in ("CreateDB", "ConfigDB", "ConfigNS", "Interop"):
            steps[key] = val
            if val not in ("OK", "EXISTS"):
                errors.append(f"{key}: {val}")
    return steps, errors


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
        Dict with ok, namespace, db_directory, verified, steps, databases, and output.
    """
    ns, err = validate_namespace(namespace, uppercase=True)
    if err or not ns:
        return {"ok": False, "error": err}
    if not db_directory or not db_directory.strip():
        return {"ok": False, "error": "db_directory is required"}

    dir_input = db_directory.strip().replace("\\", "/")
    cmd_parts = [
        f"Set dir=##class(%File).NormalizeDirectory({os_literal(dir_input)}), ns={os_literal(ns)}",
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
    output = term_res.get("output", "")
    steps, step_errors = _parse_step_output(output)
    verify = await get_namespace(ns)
    verified = bool(verify.get("ok"))

    ok = bool(term_res.get("ok")) and not step_errors and verified
    result: dict[str, Any] = {
        "ok": ok,
        "namespace": ns,
        "db_directory": dir_input,
        "verified": verified,
        "steps": steps,
        "databases": verify.get("databases", []) if verified else [],
        "output": output.strip(),
    }
    if not ok:
        result["error"] = (
            term_res.get("error")
            or "; ".join(step_errors)
            or verify.get("error")
            or "Namespace creation failed verification"
        )
    return result


TOOLS = (list_namespaces, get_namespace, create_namespace)


def register(mcp: FastMCP) -> None:
    """Register all namespace management tools on the shared FastMCP instance."""
    for fn in TOOLS:
        mcp.tool(fn)
