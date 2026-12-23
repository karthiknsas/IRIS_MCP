"""
Live CSP/REST endpoint testing, %Api.Atelier.v8 unit testing, and error log MCP tools.

Tools registered by this module:
  - test_iris_endpoint  (Live HTTP client against IRIS origin for CSP & REST testing)
  - get_error_log       (Application ^ERRORS, Interoperability Ens_Util.Log, mgr/messages.log)
  - run_unit_tests      (%Api.Atelier.v8 async /work unittest runner via %UnitTest.Manager)
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from fastmcp import FastMCP

from iris_mcp.client import (
    atelier_work,
    auth_tuple,
    iris_origin,
    os_literal,
    run_terminal_impl,
    strip_cls_ext,
)
from iris_mcp.config import (
    CONFIG,
    VALID_CLASS_RE,
    validate_namespace,
    validate_positive_number,
)
from iris_mcp.tools.research import run_sql_query

_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_ALLOWED_SEVERITIES = frozenset({"error", "warning", "all"})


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
        path: Relative web path starting with '/' (e.g. '/csp/test/My.Page.cls' or '/api/myapp/items').
              Resolved against the IRIS server origin from IRIS_BASE_URL.
        method: HTTP verb — GET, POST, PUT, PATCH, DELETE, HEAD, or OPTIONS (default 'GET').
        params: Optional URL query string parameters.
        json_body: Optional JSON object/array body (sets Content-Type: application/json).
        form_data: Optional form-encoded body dict (ideal for testing CSP login/form POSTs).
        raw_body: Optional raw UTF-8 text body if not using json_body or form_data.
        headers: Optional additional HTTP request headers.
        use_auth: Attach configured IRIS_USER/IRIS_PASSWORD Basic Auth (default True;
                  set False to test unauthenticated public/login CSP pages).
        follow_redirects: Follow HTTP 3xx redirects automatically (default True).
        max_body_chars: Truncate response body preview after this many characters (default 8000;
                        pass 0 for unlimited).
        timeout: Request timeout in seconds (default 20.0).

    Returns:
        Dict with ok, status_code, reason, url, elapsed_ms, content_type, headers,
        parsed json (if JSON), body_length, truncated, and body preview.
    """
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

    http_method = (method or "GET").strip().upper()
    if http_method not in _ALLOWED_HTTP_METHODS:
        return {"ok": False, "error": f"Unsupported HTTP method: {method!r}"}

    timeout_err = validate_positive_number("timeout", timeout)
    if timeout_err:
        return {"ok": False, "error": timeout_err}

    body_count = sum(x is not None for x in (json_body, form_data, raw_body))
    if body_count > 1:
        return {
            "ok": False,
            "error": "Specify at most one of json_body, form_data, or raw_body.",
        }

    url = f"{iris_origin()}{clean_path}"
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
        # Use an isolated client so Atelier session cookies never leak into CSP tests
        async with httpx.AsyncClient(
            auth=auth_tuple() if use_auth else None,
            verify=CONFIG.verify_ssl,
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
      - 'messages': O(1) tail of the IRIS operator console log (mgr/messages.log) via %SYS terminal.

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
    src = (source or "application").strip().lower()
    limit = max(1, min(int(max_entries), 500))
    flt = (filter_text or "").strip().lower()

    if src == "application":
        ns, err = validate_namespace(namespace or "USER", uppercase=True)
        if err or not ns:
            return {"ok": False, "error": err}

        dates_to_check: list[str] = []
        if date and date.strip():
            dates_to_check = [date.strip()]
        else:
            date_res = await run_sql_query(
                "%SYS",
                "SELECT * FROM SYS.ApplicationError_DateList(?)",
                parameters=[ns],
                max_rows=10,
            )
            if not date_res.get("ok"):
                return {
                    "ok": False,
                    "source": src,
                    "namespace": ns,
                    "error": date_res.get("error") or "Failed to query error dates",
                }
            for row in date_res.get("rows", []):
                if isinstance(row, dict) and row:
                    val = row.get("Date") or row.get("ErrorDate") or next(iter(row.values()))
                    if val:
                        dates_to_check.append(str(val))
            dates_to_check.reverse()

        entries: list[dict[str, Any]] = []
        for d in dates_to_check:
            err_res = await run_sql_query(
                "%SYS",
                "SELECT * FROM SYS.ApplicationError_ErrorList(?, ?)",
                parameters=[ns, d],
                max_rows=limit,
            )
            if not err_res.get("ok"):
                continue
            for row in reversed(err_res.get("rows", [])):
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
        ns, err = validate_namespace(namespace or "USER", uppercase=True)
        if err or not ns:
            return {"ok": False, "error": err}

        sev = (severity or "error").strip().lower()
        if sev not in _ALLOWED_SEVERITIES:
            return {
                "ok": False,
                "error": f"Invalid severity {severity!r}. Use 'error', 'warning', or 'all'.",
            }

        where_clause = ""
        if sev == "error":
            where_clause = "WHERE Type = 'Error'"
        elif sev == "warning":
            where_clause = "WHERE Type IN ('Error', 'Warning')"

        sql = (
            "SELECT TimeLogged, Type, ConfigName, SourceClass, SourceMethod, SessionId, Text "
            f"FROM Ens_Util.Log {where_clause} ORDER BY ID DESC"
        )
        res = await run_sql_query(ns, sql, max_rows=limit * 3 if flt else limit)
        if not res.get("ok"):
            return {
                "ok": False,
                "source": "interop",
                "namespace": ns,
                "error": res.get("error") or "Failed to query Ens_Util.Log",
            }

        rows = res.get("rows", [])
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
        # Seek directly near the tail of mgr/messages.log so multi-hundred-MB logs stay O(1)
        tail_count = limit * 4 if flt else limit
        tail_bytes = max(65536, tail_count * 512)
        cmd = (
            f'Set fn=$System.Util.ManagerDirectory()_"messages.log", maxL={tail_count}, maxB={tail_bytes} '
            "Set s=##class(%Stream.FileCharacter).%New() Set sc=s.LinkToFile(fn) "
            'If $System.Status.IsError(sc) { Write "ERR:",$System.Status.GetErrorText(sc),! } '
            "Else { Set sz=s.Size If sz>maxB { Do s.MoveTo(sz-maxB) Do s.ReadLine() } "
            "Kill buf Set n=0 While 's.AtEnd { Set n=n+1, buf(n)=s.ReadLine() If n>maxL { Kill buf(n-maxL) } } "
            'Set k=$Order(buf("")) While k\'="" { Write buf(k),! Set k=$Order(buf(k)) } }'
        )
        term_res = await run_terminal_impl(command=cmd, namespace="%SYS", detect_errors=False)
        raw_lines = [ln for ln in term_res.get("output", "").splitlines() if ln.strip()]
        err_lines = [ln for ln in raw_lines if ln.startswith("ERR:")]
        if err_lines:
            return {
                "ok": False,
                "source": "messages",
                "count": 0,
                "lines": [],
                "error": err_lines[0][4:].strip(),
            }

        if flt:
            raw_lines = [ln for ln in raw_lines if flt in ln.lower()][-limit:]
        else:
            raw_lines = raw_lines[-limit:]

        out: dict[str, Any] = {
            "ok": bool(term_res.get("ok")),
            "source": "messages",
            "count": len(raw_lines),
            "lines": raw_lines,
        }
        if not out["ok"]:
            out["error"] = term_res.get("error") or "Failed to read messages.log"
        return out

    return {
        "ok": False,
        "error": f"Unknown source {source!r}. Use 'application', 'interop', or 'messages'.",
    }


def _strip_test_prefix(method_name: str) -> str:
    """Strip a leading 'Test' prefix because %Api.Atelier.v8 prepends 'Test' automatically."""
    m = method_name.strip()
    if len(m) > 4 and m[:4].lower() == "test":
        return m[4:]
    return m


async def run_unit_tests(
    namespace: str,
    test_classes: list[str],
    methods: list[str] | None = None,
    include_console: bool = False,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Run InterSystems IRIS %UnitTest.TestCase classes via %Api.Atelier.v8 async /work API.

    Queues a native `unittest` Work Queue Manager job (`POST /v8/{ns}/work`), polls
    incremental structured assertion results (`GET /v8/{ns}/work/{id}`), and cancels the
    worker cleanly if `timeout` is exceeded.

    Args:
        namespace: IRIS namespace containing the %UnitTest.TestCase classes.
        test_classes: List of test class names (with or without '.cls').
        methods: Optional list of test method names to filter (only valid when running a
                 single class; leading 'Test' prefix is accepted or omitted).
        include_console: If True, include raw %UnitTest console output lines (default False).
        timeout: Maximum seconds to wait for test completion (default 120.0).

    Returns:
        Dict with ok (True only when all executed tests pass), namespace, passed, failed,
        skipped, total, duration_ms, and per-method results with failure details/locations.
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not test_classes:
        return {"ok": False, "error": "test_classes list must not be empty"}
    if methods and len(test_classes) > 1:
        return {
            "ok": False,
            "error": "methods filter is only supported when running a single test class",
        }

    tests_spec: list[dict[str, Any]] = []
    for raw_cls in test_classes:
        cls = strip_cls_ext(raw_cls)
        if not VALID_CLASS_RE.match(cls):
            return {"ok": False, "error": f"Invalid test class name: {raw_cls!r}"}
        entry: dict[str, Any] = {"class": cls}
        if methods:
            entry["methods"] = [_strip_test_prefix(m) for m in methods if str(m).strip()]
        tests_spec.append(entry)

    work_payload: dict[str, Any] = {
        "request": "unittest",
        "tests": tests_spec,
        "console": bool(include_console),
    }
    work_res = await atelier_work(ns, work_payload, timeout=timeout)

    # Work around an IRIS %Api.Atelier.v8:UnitTestResultToJSON bug when ^UnitTestRoot
    # is unset or points to a missing directory (e.g. default U:\internal\testing\unit_tests\).
    if not work_res.get("ok") and "UnitTestResultToJSON" in str(work_res.get("error", "")):
        save_res = await run_terminal_impl(
            command=(
                'Set had=$Data(^UnitTestRoot)#2, old=$Get(^UnitTestRoot) '
                'Set ^UnitTestRoot=##class(%SYS.System).TempDirectory() '
                'Write had,"|",old,!'
            ),
            namespace=ns,
        )
        if save_res.get("ok"):
            saved_line = save_res.get("output", "").strip().splitlines()[-1] if save_res.get("output", "").strip() else "0|"
            had_root, _, old_root = saved_line.partition("|")
            try:
                work_res = await atelier_work(ns, work_payload, timeout=timeout)
            finally:
                restore_cmd = (
                    f"Set ^UnitTestRoot={os_literal(old_root)}"
                    if had_root == "1"
                    else "Kill ^UnitTestRoot"
                )
                await run_terminal_impl(command=restore_cmd, namespace=ns)

    if not work_res.get("ok"):
        return {
            "ok": False,
            "namespace": ns,
            "error": work_res.get("error") or "Unit test execution failed",
            **({"console": work_res["console"]} if include_console else {}),
        }

    raw_items = work_res.get("result")
    items = raw_items if isinstance(raw_items, list) else []
    method_results = [r for r in items if isinstance(r, dict) and "method" in r]
    class_results = [r for r in items if isinstance(r, dict) and "method" not in r]

    passed = sum(1 for r in method_results if r.get("status") == 1)
    failed = sum(1 for r in method_results if r.get("status") == 0)
    skipped = sum(1 for r in method_results if r.get("status") not in (0, 1))
    class_errors = [r for r in class_results if r.get("status") == 0 and r.get("error")]
    duration_ms = round(
        sum(float(r.get("duration") or 0.0) for r in (class_results or method_results)), 2
    )

    total = len(method_results)
    all_passed = total > 0 and failed == 0 and not class_errors

    out: dict[str, Any] = {
        "ok": all_passed,
        "namespace": ns,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "total": total,
        "duration_ms": duration_ms,
        "results": method_results,
    }
    if class_errors:
        out["class_errors"] = class_errors
    if include_console:
        out["console"] = work_res.get("console", [])
    if total == 0:
        out["error"] = (
            "No unit test methods were executed (verify the class exists and extends %UnitTest.TestCase)."
        )
    elif not all_passed:
        out["error"] = f"{failed} unit test method(s) failed"
    return out


TOOLS = (test_iris_endpoint, get_error_log, run_unit_tests)


def register(mcp: FastMCP) -> None:
    """Register live endpoint testing, unit testing, and error log tools on FastMCP."""
    for fn in TOOLS:
        mcp.tool(fn)
