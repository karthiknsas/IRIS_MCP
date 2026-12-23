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
    os_literal,
    run_terminal_impl,
    strip_cls_ext,
)
from iris_mcp.config import validate_namespace


async def list_web_applications(
    namespace: str = "",
    detail: bool = True,
) -> dict[str, Any]:
    """List configured CSP and REST web applications on the IRIS server.

    Calls GET /api/atelier/v8/%25SYS/cspapps (or /cspapps/{namespace}) to discover URL paths
    where CSP pages and REST dispatch classes are served.

    Args:
        namespace: Optional namespace filter (e.g. 'TEST'). Leave empty to list all web apps.
        detail: If True (default), passes ?detail=1 to return app objects (name, default flag).

    Returns:
        Dict with ok, namespace, count, and applications.
    """
    params = {"detail": 1} if detail else None
    ns_filter = (namespace or "").strip()
    if ns_filter:
        ns, err = validate_namespace(ns_filter)
        if err or not ns:
            return {"ok": False, "error": err}
        path = f"{enc('%SYS')}/cspapps/{enc(ns)}"
    else:
        ns = ""
        path = f"{enc('%SYS')}/cspapps"

    resp = await atelier_request("GET", path, params=params)
    if not resp.get("ok"):
        return resp
    apps = (resp.get("result") or {}).get("content") or []
    return {
        "ok": True,
        "namespace": ns or "ALL",
        "count": len(apps),
        "applications": apps,
    }


def _parse_webapp_status(output: str) -> tuple[str, str]:
    """Extract `(action, status_text)` from WebAppCreate/WebAppModify terminal output."""
    for raw_line in output.splitlines():
        line = raw_line.strip()
        for prefix in ("WebAppCreate:", "WebAppModify:"):
            if line.startswith(prefix):
                return prefix[:-1], line[len(prefix):].strip()
    return "", ""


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
        Dict with ok, app_name, namespace, action, verified, and output.
    """
    ns, err = validate_namespace(namespace, uppercase=True)
    if err or not ns:
        return {"ok": False, "error": err}

    clean_app = (app_name or "").strip()
    if not clean_app:
        return {"ok": False, "error": "app_name is required"}
    if not clean_app.startswith("/"):
        clean_app = "/" + clean_app
    clean_app = clean_app.rstrip("/") or "/"

    cookie_path = clean_app if clean_app.endswith("/") else clean_app + "/"
    norm_path = path.strip().replace("\\", "/") if path else ""

    cmd_parts = [
        f"Set app={os_literal(clean_app)}",
        "Kill props",
        f'Set props("NameSpace")={os_literal(ns)}',
        f'Set props("AutheEnabled")={int(authe_enabled)}',
        f'Set props("CSPZENEnabled")={1 if csp_zen_enabled else 0}',
        'Set props("Enabled")=1',
        f'Set props("IsNameSpaceDefault")={1 if is_namespace_default else 0}',
        f'Set props("CookiePath")={os_literal(cookie_path)}',
        f'Set props("ServeFiles")={int(serve_files)}',
        'Set props("Recurse")=1',
    ]
    if norm_path:
        cmd_parts.append(
            f"Set pdir=##class(%File).NormalizeDirectory({os_literal(norm_path)}) Do ##class(%File).CreateDirectoryChain(pdir)"
        )
        cmd_parts.append('Set props("Path")=pdir')
    if dispatch_class and dispatch_class.strip():
        cmd_parts.append(
            f'Set props("DispatchClass")={os_literal(strip_cls_ext(dispatch_class))}'
        )
    if description:
        cmd_parts.append(f'Set props("Description")={os_literal(description)}')
    if match_roles:
        cmd_parts.append(f'Set props("MatchRoles")={os_literal(match_roles)}')

    if overwrite:
        cmd_parts.append(
            'If ##class(Security.Applications).Exists(app) { Set sc=##class(Security.Applications).Modify(app,.props) Write "WebAppModify:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! } Else { Set sc=##class(Security.Applications).Create(app,.props) Write "WebAppCreate:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! }'
        )
    else:
        cmd_parts.append(
            'If ##class(Security.Applications).Exists(app) { Write "WebAppCreate:EXISTS",! } Else { Set sc=##class(Security.Applications).Create(app,.props) Write "WebAppCreate:",$Select(sc:"OK",1:$System.Status.GetErrorText(sc)),! }'
        )

    term_res = await run_terminal_impl(command=" ".join(cmd_parts), namespace="%SYS")
    output = term_res.get("output", "")
    action, status_text = _parse_webapp_status(output)

    apps_resp = await list_web_applications(ns)
    apps = apps_resp.get("applications", []) if apps_resp.get("ok") else []
    verified = any(
        (a == clean_app) or (isinstance(a, dict) and a.get("name") == clean_app)
        for a in apps
    )

    step_ok = status_text in ("OK", "EXISTS")
    ok = bool(term_res.get("ok")) and step_ok and verified

    result: dict[str, Any] = {
        "ok": ok,
        "app_name": clean_app,
        "namespace": ns,
        "action": action or "WebAppCreate",
        "already_exists": status_text == "EXISTS",
        "verified": verified,
        "output": output.strip(),
    }
    if not ok:
        result["error"] = (
            term_res.get("error")
            or (status_text if status_text and not step_ok else "")
            or "Web application operation failed verification"
        )
    return result


TOOLS = (list_web_applications, create_web_application)


def register(mcp: FastMCP) -> None:
    """Register all CSP/REST web application tools on the shared FastMCP instance."""
    for fn in TOOLS:
        mcp.tool(fn)
