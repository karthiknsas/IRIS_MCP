"""
Live CSP/REST endpoint testing and IRIS error log inspection MCP tools.

Tools registered by this module:
  - test_iris_endpoint  (Live HTTP client against IRIS origin for CSP & REST testing)
  - get_error_log       (Application ^ERRORS, Interoperability Ens_Util.Log, mgr/messages.log)
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from fastmcp import FastMCP

from iris_mcp.client import auth_tuple, iris_origin, run_terminal_impl
from iris_mcp.config import VALID_NS_RE, VERIFY_SSL
from iris_mcp.tools.research import run_sql_query_impl


# ---------------------------------------------------------------------------
# Reusable Async Implementations
# ---------------------------------------------------------------------------


async def test_iris_endpoint_impl(
    path: str,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | list[Any] | None = None,
    form_data: dict[str, Any] | None = None,
    raw_body: str | None = None,
    headers: dict[str, str] | None = None,
    use_auth: bool = True,
    follow_redirects: bool = True,
    max_body_chars: int = 8000,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Send a live HTTP request to a CSP page or REST endpoint hosted on IRIS."""
    clean_path = (path or "").strip()
    if not clean_path:
        return {"ok": False, "error": "path is required (e.g. '/csp/test/my.page.cls')"}
    if clean_path.startswith(("http://", "https://")):
        return {
            "ok": False,
            "error": "Pass a relative path starting with '/' (e.g. '/csp/test/page.cls'), not an external URL.",
        }
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path

    url = f"{iris_origin()}{clean_path}"
    http_method = method.strip().upper()
    if http_method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
        return {"ok": False, "error": f"Unsupported HTTP method: {method!r}"}

    req_kwargs: dict[str, Any] = {
        "params": params,
        "headers": headers,
        "follow_redirects": follow_redirects,
        "timeout": timeout,
    }
    if json_body is not None:
        req_kwargs["json"] = json_body
    elif form_data is not None:
        req_kwargs["data"] = form_data
    elif raw_body is not None:
        req_kwargs["content"] = raw_body.encode("utf-8")

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            auth=auth_tuple() if use_auth else None,
            verify=VERIFY_SSL,
            timeout=timeout,
        ) as client:
            r = await client.request(http_method, url, **req_kwargs)
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "url": url,
            "method": http_method,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }

    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    content_type = r.headers.get("content-type", "")
    parsed_json: Any = None
    if "application/json" in content_type and r.content:
        try:
            parsed_json = r.json()
        except ValueError:
            parsed_json = None

    full_text = r.text
    limit = max(0, int(max_body_chars))
    truncated = limit > 0 and len(full_text) > limit
    body_preview = full_text[:limit] if truncated else full_text

    return {
        "ok": 200 <= r.status_code < 400,
        "method": http_method,
        "url": str(r.url),
        "status_code": r.status_code,
        "reason": r.reason_phrase,
        "elapsed_ms": elapsed_ms,
        "content_type": content_type,
        "headers": dict(r.headers),
        "json": parsed_json,
        "body_length": len(full_text),
        "truncated": truncated,
        "body": body_preview,
    }


async def get_error_log_impl(
    source: str = "application",
    namespace: str = "USER",
    date: str = "",
    severity: str = "error",
    max_entries: int = 30,
    filter_text: str = "",
) -> dict[str, Any]:
    """Inspect IRIS application errors (^ERRORS), Ens_Util.Log, or mgr/messages.log."""
    src = (source or "application").strip().lower()
    ns = (namespace or "USER").strip().upper()
    limit = max(1, min(int(max_entries), 500))
    flt = filter_text.strip().lower()

    if src == "application":
        if not VALID_NS_RE.match(ns):
            return {"ok": False, "error": f"Invalid namespace name: {namespace!r}"}

        dates_to_check: list[str] = []
        if date and date.strip():
            dates_to_check = [date.strip()]
        else:
            date_res = await run_sql_query_impl(
                "%SYS",
                "SELECT * FROM SYS.ApplicationError_DateList(?)",
                parameters=[ns],
                max_rows=10,
            )
            if date_res.get("ok") is False:
                return {"ok": False, "source": src, "namespace": ns, "details": date_res}
            rows = date_res.get("result", {}).get("content", [])
            for row in rows:
                if isinstance(row, dict) and row:
                    val = row.get("Date") or row.get("ErrorDate") or next(iter(row.values()))
                    if val:
                        dates_to_check.append(str(val))
            dates_to_check.reverse()

        entries: list[dict[str, Any]] = []
        for d in dates_to_check:
            err_res = await run_sql_query_impl(
                "%SYS",
                "SELECT * FROM SYS.ApplicationError_ErrorList(?, ?)",
                parameters=[ns, d],
                max_rows=limit,
            )
            if err_res.get("ok") is False:
                continue
            rows = err_res.get("result", {}).get("content", [])
            for row in reversed(rows):
                if isinstance(row, dict):
                    item = {"Date": d, **row}
                    if flt and flt not in json.dumps(item).lower():
                        continue
                    entries.append(item)
                    if len(entries) >= limit:
                        break
            if len(entries) >= limit:
                break

        return {
            "ok": True,
            "source": "application",
            "namespace": ns,
            "dates_checked": dates_to_check,
            "count": len(entries),
            "entries": entries,
        }

    if src == "interop":
        if not VALID_NS_RE.match(ns):
            return {"ok": False, "error": f"Invalid namespace name: {namespace!r}"}

        sev = (severity or "error").strip().lower()
        where_clause = ""
        if sev == "error":
            where_clause = "WHERE Type = 'Error'"
        elif sev == "warning":
            where_clause = "WHERE Type IN ('Error', 'Warning')"

        sql = (
            "SELECT TimeLogged, Type, ConfigName, SourceClass, SourceMethod, SessionId, Text "
            f"FROM Ens_Util.Log {where_clause} ORDER BY ID DESC"
        )
        res = await run_sql_query_impl(ns, sql, max_rows=limit * 3 if flt else limit)
        if res.get("ok") is False:
            return {"ok": False, "source": "interop", "namespace": ns, "details": res}

        rows = res.get("result", {}).get("content", [])
        if flt:
            rows = [r for r in rows if flt in json.dumps(r).lower()][:limit]
        else:
            rows = rows[:limit]

        return {
            "ok": True,
            "source": "interop",
            "namespace": ns,
            "severity": sev,
            "count": len(rows),
            "entries": rows,
        }

    if src == "messages":
        tail_count = limit * 4 if flt else limit
        cmd = (
            f'Set fn=$System.Util.ManagerDirectory()_"messages.log", maxL={tail_count} '
            "Set s=##class(%Stream.FileCharacter).%New() Set sc=s.LinkToFile(fn) "
            'If $System.Status.IsError(sc) { Write "ERR:",$System.Status.GetErrorText(sc),! } '
            "Else { Kill buf Set n=0 While 's.AtEnd { Set n=n+1, buf(n)=s.ReadLine() If n>maxL { Kill buf(n-maxL) } } "
            'Set k=$Order(buf("")) While k\'="" { Write buf(k),! Set k=$Order(buf(k)) } }'
        )
        term_res = await run_terminal_impl(command=cmd, namespace="%SYS", detect_errors=False)
        raw_lines = [ln for ln in term_res.get("output", "").splitlines() if ln.strip()]
        if flt:
            raw_lines = [ln for ln in raw_lines if flt in ln.lower()][-limit:]
        else:
            raw_lines = raw_lines[-limit:]

        return {
            "ok": term_res.get("ok", False) and not any(ln.startswith("ERR:") for ln in raw_lines),
            "source": "messages",
            "count": len(raw_lines),
            "lines": raw_lines,
        }

    return {
        "ok": False,
        "error": f"Unknown source {source!r}. Use 'application', 'interop', or 'messages'.",
    }


# ---------------------------------------------------------------------------
# FastMCP Tool Router Registration
# ---------------------------------------------------------------------------


def register(mcp: FastMCP) -> None:
    """Register live endpoint testing and error log inspection tools on FastMCP."""

    @mcp.tool
    async def test_iris_endpoint(
        path: str,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | list[Any] | None = None,
        form_data: dict[str, Any] | None = None,
        raw_body: str | None = None,
        headers: dict[str, str] | None = None,
        use_auth: bool = True,
        follow_redirects: bool = True,
        max_body_chars: int = 8000,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """Send a live HTTP request to any CSP page or REST API hosted on the IRIS server.

        Use this right after creating/compiling a %CSP.Page or %CSP.REST class to verify HTTP
        status codes, response headers, rendered HTML, JSON payloads, or form POST flows.

        Args:
            path: Relative web path starting with '/' (e.g. '/csp/test/karthik.test.agentictest.cls'
                  or '/api/myapp/items'). Resolved against the IRIS server origin from IRIS_BASE_URL.
            method: HTTP verb — GET, POST, PUT, PATCH, DELETE, HEAD, or OPTIONS (default 'GET').
            params: Optional URL query string parameters.
            json_body: Optional JSON object/array body (sets Content-Type: application/json).
            form_data: Optional form-encoded body dict (ideal for testing CSP login/form POSTs).
            raw_body: Optional raw UTF-8 text body if not using json_body or form_data.
            headers: Optional additional HTTP request headers.
            use_auth: Attach configured IRIS_USER/IRIS_PASSWORD Basic Auth (default True;
                      set False to test unauthenticated public/login CSP pages).
            follow_redirects: Follow HTTP 3xx redirects automatically (default True).
            max_body_chars: Truncate response body preview after this many characters (default 8000).
            timeout: Request timeout in seconds (default 20.0).

        Returns:
            Dict with ok, status_code, reason, url, elapsed_ms, content_type, headers,
            parsed json (if JSON), body_length, truncated, and body preview.
        """
        return await test_iris_endpoint_impl(
            path=path,
            method=method,
            params=params,
            json_body=json_body,
            form_data=form_data,
            raw_body=raw_body,
            headers=headers,
            use_auth=use_auth,
            follow_redirects=follow_redirects,
            max_body_chars=max_body_chars,
            timeout=timeout,
        )

    @mcp.tool
    async def get_error_log(
        source: str = "application",
        namespace: str = "USER",
        date: str = "",
        severity: str = "error",
        max_entries: int = 30,
        filter_text: str = "",
    ) -> dict[str, Any]:
        """Inspect recent InterSystems IRIS error logs for debugging runtime or server issues.

        Supports three built-in IRIS log sources:
          - 'application' (default): Namespace Application Error Log (^ERRORS) via
            SYS.ApplicationError_DateList / ErrorList in %SYS (pure REST SQL).
          - 'interop': Interoperability / Ensemble Event Log (Ens_Util.Log) in the target namespace.
          - 'messages': Tail of the IRIS operator console log (mgr/messages.log) via %SYS terminal.

        Args:
            source: Log source to query — 'application', 'interop', or 'messages' (default 'application').
            namespace: Target IRIS namespace for 'application' or 'interop' logs (default 'USER').
            date: Optional specific date string for 'application' logs (e.g. '12/22/2026').
                  Leave empty to automatically check the most recent dates with errors.
            severity: For 'interop' logs: 'error' (default), 'warning' (errors+warnings), or 'all'.
            max_entries: Maximum number of log entries or lines to return (default 30, max 500).
            filter_text: Optional case-insensitive substring filter applied to matching entries/lines.

        Returns:
            Dict with ok, source, count, and entries (for application/interop) or lines (for messages).
        """
        return await get_error_log_impl(
            source=source,
            namespace=namespace,
            date=date,
            severity=severity,
            max_entries=max_entries,
            filter_text=filter_text,
        )
