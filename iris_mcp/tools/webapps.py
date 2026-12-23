"""
CSP and REST Web Application management MCP tools for InterSystems IRIS.

Tools registered by this module:
  - list_web_applications   (GET /api/atelier/v8/%25SYS/cspapps[/{namespace}])
  - create_web_application  (%SYS terminal: Security.Applications.Create/Modify)
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import (
    atelier_request,
    enc,
    os_quote,
    run_terminal_impl,
    strip_cls_ext,
)
from iris_mcp.config import VALID_NS_RE


# ---------------------------------------------------------------------------
# Reusable Async Implementations
# ---------------------------------------------------------------------------


async def list_web_applications_impl(
    namespace: str = "",
    detail: bool = True,
) -> dict[str, Any]:
    """List defined CSP/REST web applications (all namespaces or filtered by namespace)."""
    params = {"detail": 1} if detail else None
    if namespace and namespace.strip():
        return await atelier_request(
            "GET", f"{enc('%SYS')}/cspapps/{enc(namespace.strip())}", params=params
        )
    return await atelier_request("GET", f"{enc('%SYS')}/cspapps", params=params)


async def create_web_application_impl(
    app_name: str,
    namespace: str,
    path: str = "",
    dispatch_class: str = "",
    authe_enabled: int = 96,
    csp_zen_enabled: bool = True,
    is_namespace_default: bool = False,
    serve_files: int = 2,
    description: str = "",
    match_roles: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create or modify an IRIS CSP/REST web application via Security.Applications."""
    ns = namespace.strip().upper()
    if not VALID_NS_RE.match(ns):
        return {"ok": False, "error": f"Invalid namespace name: {namespace!r}"}

    clean_app = app_name.strip()
    if not clean_app:
        return {"ok": False, "error": "app_name is required"}
    if not clean_app.startswith("/"):
        clean_app = "/" + clean_app
    clean_app = clean_app.rstrip("/") or "/"

    cookie_path = clean_app if clean_app.endswith("/") else clean_app + "/"
    norm_path = path.strip().replace("\\", "/") if path else ""

    cmd_parts = [
        f"Set app={os_quote(clean_app)}",
        "Kill props",
        f'Set props("NameSpace")={os_quote(ns)}',
        f'Set props("AutheEnabled")={int(authe_enabled)}',
        f'Set props("CSPZENEnabled")={1 if csp_zen_enabled else 0}',
        'Set props("Enabled")=1',
        f'Set props("IsNameSpaceDefault")={1 if is_namespace_default else 0}',
        f'Set props("CookiePath")={os_quote(cookie_path)}',
        f'Set props("ServeFiles")={int(serve_files)}',
        'Set props("Recurse")=1',
    ]
    if norm_path:
        cmd_parts.append(
            f"Set pdir=##class(%File).NormalizeDirectory({os_quote(norm_path)}) Do ##class(%File).CreateDirectoryChain(pdir)"
        )
        cmd_parts.append('Set props("Path")=pdir')
    if dispatch_class and dispatch_class.strip():
        cmd_parts.append(
            f'Set props("DispatchClass")={os_quote(strip_cls_ext(dispatch_class))}'
        )
    if description:
        cmd_parts.append(f'Set props("Description")={os_quote(description)}')
    if match_roles:
        cmd_parts.append(f'Set props("MatchRoles")={os_quote(match_roles)}')

    if overwrite:
        cmd_parts.append(
            'If ##class(Security.Applications).Exists(app) { Set sc=##class(Security.Applications).Modify(app,.props) Write "WebAppModify:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! } Else { Set sc=##class(Security.Applications).Create(app,.props) Write "WebAppCreate:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! }'
        )
    else:
        cmd_parts.append(
            'If ##class(Security.Applications).Exists(app) { Write "WebAppCreate:EXISTS (pass overwrite=True to update)",! } Else { Set sc=##class(Security.Applications).Create(app,.props) Write "WebAppCreate:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! }'
        )

    term_res = await run_terminal_impl(command=" ".join(cmd_parts), namespace="%SYS")
    apps_resp = await list_web_applications_impl(ns)
    apps = apps_resp.get("result", {}).get("content", []) if isinstance(apps_resp, dict) else []
    verified = any(
        (a == clean_app) or (isinstance(a, dict) and a.get("name") == clean_app)
        for a in apps
    )

    return {
        "ok": term_res.get("ok", False) and (":OK" in term_res.get("output", "") or verified),
        "app_name": clean_app,
        "namespace": ns,
        "verified": verified,
        "terminal_output": term_res.get("output", ""),
        "terminal_result": term_res,
    }


# ---------------------------------------------------------------------------
# FastMCP Tool Router Registration
# ---------------------------------------------------------------------------


def register(mcp: FastMCP) -> None:
    """Register all CSP/REST web application tools on the shared FastMCP instance."""

    @mcp.tool
    async def list_web_applications(namespace: str = "", detail: bool = True) -> dict[str, Any]:
        """List configured CSP and REST web applications on the IRIS server.

        Calls GET /api/atelier/v8/%25SYS/cspapps (or /cspapps/{namespace}) to discover URL paths
        where CSP pages and REST dispatch classes are served.

        Args:
            namespace: Optional namespace filter (e.g. 'TEST'). Leave empty to list all web apps.
            detail: If True (default), passes ?detail=1 to return app objects (name, default flag).

        Returns:
            Atelier JSON response listing matching CSP/REST web applications.
        """
        return await list_web_applications_impl(namespace=namespace, detail=detail)

    @mcp.tool
    async def create_web_application(
        app_name: str,
        namespace: str,
        path: str = "",
        dispatch_class: str = "",
        authe_enabled: int = 96,
        csp_zen_enabled: bool = True,
        is_namespace_default: bool = False,
        serve_files: int = 2,
        description: str = "",
        match_roles: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Create or update an IRIS CSP or REST web application via Security.Applications in %SYS.

        Use this to expose %CSP.Page web pages (set path + csp_zen_enabled=True) or %CSP.REST
        API dispatchers (set dispatch_class) at a URL prefix on the IRIS web server, then
        automatically verifies registration via list_web_applications.

        Args:
            app_name: URL prefix starting with '/' (e.g. '/csp/test' or '/api/myapp').
            namespace: Target IRIS namespace where the application executes (e.g. 'TEST').
            path: Optional server filesystem directory for CSP/static files (auto-created if given).
            dispatch_class: Optional %CSP.REST dispatch class name for REST APIs.
            authe_enabled: IRIS auth bitmask (32=Password, 64=Unauthenticated, 96=Both; default 96).
            csp_zen_enabled: Enable serving %CSP.Page classes and .csp files (default True).
            is_namespace_default: Mark as the default web application for the namespace.
            serve_files: Static file policy (0=No, 1=Always, 2=Always+Cached, 3=Session; default 2).
            description: Optional human-readable description shown in Management Portal.
            match_roles: Optional roles granted to sessions (e.g. ':%All' or ':%DB_TEST').
            overwrite: If True and app_name already exists, updates it via Modify() instead of skipping.

        Returns:
            Dict with ok, app_name, namespace, verified, and terminal_output.
        """
        return await create_web_application_impl(
            app_name=app_name,
            namespace=namespace,
            path=path,
            dispatch_class=dispatch_class,
            authe_enabled=authe_enabled,
            csp_zen_enabled=csp_zen_enabled,
            is_namespace_default=is_namespace_default,
            serve_files=serve_files,
            description=description,
            match_roles=match_roles,
            overwrite=overwrite,
        )
