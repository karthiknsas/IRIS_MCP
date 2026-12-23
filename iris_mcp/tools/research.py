"""
Codebase research, metadata indexing, SQL, and process inspection MCP tools.

Tools registered by this module:
  - search_classes  (GET /v8/{ns}/docnames/{cat}[/{type}] + glob/substring filtering)
  - search_code     (GET /v8/{ns}/action/search or v8 POST /work async search)
  - inspect_classes (POST /v8/{ns}/action/index)
  - run_sql_query   (POST /v8/{ns}/action/query)
  - list_jobs       (GET /v8/%25SYS/jobs)
"""

from __future__ import annotations

import fnmatch
from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import (
    atelier_request,
    atelier_work,
    enc,
    normalize_doc_name,
    strip_cls_ext,
)
from iris_mcp.config import DOC_CATEGORIES, validate_namespace


async def search_classes(
    namespace: str = "USER",
    pattern: str = "",
    category: str = "CLS",
    doc_type: str = "",
    generated: bool = False,
    system: bool = False,
    mapped: bool = True,
    max_results: int = 200,
) -> dict[str, Any]:
    """Find and list classes, routines, CSP files, or other documents by name pattern.

    Calls GET /api/atelier/v8/{namespace}/docnames/{category}[/{doc_type}] and filters
    document names locally using case-insensitive substring or glob wildcard matching.

    Args:
        namespace: IRIS namespace to search (default 'USER').
        pattern: Optional filter: glob wildcards ('karthik.*', '*Login*') or substring
                 ('agentic'). Leave empty to list documents up to max_results.
        category: Atelier document category — 'CLS' (default), 'RTN' (routines/includes),
                  'CSP' (web files), 'OTH', or '*' (all).
        doc_type: Optional comma-separated subtype filter for RTN/OTH (e.g. 'mac,inc').
        generated: Include compiler-generated documents (default False).
        system: Include '%' system documents (default False).
        mapped: Include documents mapped from other databases (default True).
        max_results: Maximum number of matching entries to return (default 200).

    Returns:
        Dict with ok, namespace, category, pattern, count, truncated, and classes.
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}

    cat = (category or "CLS").strip().upper()
    if cat not in DOC_CATEGORIES:
        return {
            "ok": False,
            "error": f"Invalid category {category!r}. Use one of: {', '.join(sorted(DOC_CATEGORIES))}",
        }
    cap = max(1, int(max_results))

    path = f"{enc(ns)}/docnames"
    if cat != "*":
        path = f"{path}/{enc(cat)}"
        clean_type = (doc_type or "").strip()
        if clean_type and cat != "CLS":
            path = f"{path}/{enc(clean_type)}"

    resp = await atelier_request(
        "GET",
        path,
        params={
            "generated": 1 if generated else 0,
            "mapped": 1 if mapped else 0,
        },
    )
    if not resp.get("ok"):
        return resp

    docs = (resp.get("result") or {}).get("content") or []
    pat = (pattern or "").strip().lower()
    use_glob = any(ch in pat for ch in ("*", "?", "["))

    matches: list[dict[str, Any]] = []
    truncated = False
    for doc in docs:
        name = doc.get("name", "")
        if not system and name.startswith("%"):
            continue
        if pat:
            lname = name.lower()
            base_lname = lname[:-4] if lname.endswith(".cls") else lname
            if use_glob:
                if not (fnmatch.fnmatch(lname, pat) or fnmatch.fnmatch(base_lname, pat)):
                    continue
            elif pat not in lname:
                continue

        if len(matches) >= cap:
            truncated = True
            break
        matches.append(
            {
                "name": name,
                "class_name": strip_cls_ext(name),
                "db": doc.get("db", ""),
                "ts": doc.get("ts", ""),
            }
        )

    return {
        "ok": True,
        "namespace": ns,
        "category": cat,
        "pattern": pattern,
        "count": len(matches),
        "truncated": truncated,
        "classes": matches,
    }


async def search_code(
    namespace: str,
    query: str,
    documents: str = "*.cls",
    regex: bool = False,
    case_sensitive: bool = True,
    whole_word: bool = False,
    system: bool = False,
    generated: bool = False,
    mapped: bool = True,
    include: str = "",
    exclude: str = "",
    max_results: int = 100,
) -> dict[str, Any]:
    """Full-text or regex search inside IRIS class/routine source code on the server.

    Uses GET /v8/{ns}/action/search for fast single-round-trip searches and automatically
    upgrades to %Api.Atelier.v8 POST /v8/{ns}/work (FindInFilesAtelierv6) when advanced
    v8 filters (`mapped=False`, `include`, or `exclude`) are requested.

    Args:
        namespace: IRIS namespace to search (e.g. 'TEST').
        query: Text string or regular expression to search for.
        documents: Comma-separated wildcard mask of target files (default '*.cls'; e.g. '*.cls,*.mac').
        regex: If True, interpret query as a regex; if False (default), literal text search.
        case_sensitive: Match exact case (default True).
        whole_word: Match whole words only (default False).
        system: Include '%' system documents (default False).
        generated: Include generated documents (default False).
        mapped: Include mapped documents from other databases (default True).
        include: Optional v8 regex filter — only include documents matching this pattern.
        exclude: Optional v8 regex filter — exclude documents matching this pattern.
        max_results: Maximum number of matches returned (default 100).

    Returns:
        Dict with ok, namespace, query, document_count, match_count, and results.
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not query:
        return {"ok": False, "error": "query is required"}

    cap = max(1, int(max_results))
    use_v8_work = (not mapped) or bool(include.strip()) or bool(exclude.strip())

    if use_v8_work:
        payload: dict[str, Any] = {
            "request": "search",
            "query": query,
            "documents": documents,
            "regex": bool(regex),
            "case": bool(case_sensitive),
            "word": bool(whole_word),
            "system": bool(system),
            "generated": bool(generated),
            "mapped": bool(mapped),
            "max": cap,
            "console": False,
        }
        if include.strip():
            payload["include"] = include.strip()
        if exclude.strip():
            payload["exclude"] = exclude.strip()
        resp = await atelier_work(ns, payload)
    else:
        resp = await atelier_request(
            "GET",
            f"{enc(ns)}/action/search",
            params={
                "query": query,
                "documents": documents,
                "regex": 1 if regex else 0,
                "case": 1 if case_sensitive else 0,
                "word": 1 if whole_word else 0,
                "sys": 1 if system else 0,
                "gen": 1 if generated else 0,
                "max": cap,
            },
        )

    if not resp.get("ok"):
        return resp

    raw_results = resp.get("result")
    results = raw_results if isinstance(raw_results, list) else []
    match_count = sum(
        len(doc.get("matches", [])) for doc in results if isinstance(doc, dict)
    )
    return {
        "ok": True,
        "namespace": ns,
        "query": query,
        "document_count": len(results),
        "match_count": match_count,
        "results": results,
    }


async def inspect_classes(namespace: str, class_names: list[str]) -> dict[str, Any]:
    """Retrieve structured metadata for one or more classes without reading full source code.

    Calls POST /api/atelier/v8/{namespace}/action/index to return class descriptions,
    superclasses, methods (scope, arguments, return types), properties, and parameters.
    Ideal for rapid API discovery before writing or invoking ObjectScript.

    Args:
        namespace: IRIS namespace containing the classes.
        class_names: List of class names with or without '.cls' (e.g. ['MyPkg.Hello']).

    Returns:
        Dict with ok, namespace, count, and classes (structured Atelier index objects).
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not class_names:
        return {"ok": False, "error": "class_names list must not be empty"}

    normalized = [normalize_doc_name(c, ".cls") for c in class_names]
    resp = await atelier_request(
        "POST",
        f"{enc(ns)}/action/index",
        json_body=normalized,
    )
    if not resp.get("ok"):
        return resp

    items = (resp.get("result") or {}).get("content") or []
    return {
        "ok": True,
        "namespace": ns,
        "count": len(items),
        "classes": items,
    }


async def list_jobs(system: bool = False) -> dict[str, Any]:
    """List currently running InterSystems IRIS jobs/processes.

    Calls GET /api/atelier/v8/%25SYS/jobs to inspect active PIDs, namespaces, routines,
    states, and devices—useful for diagnosing hung sessions or background workers.

    Args:
        system: Set True to include IRIS internal system daemons (default False).

    Returns:
        Dict with ok, count, and jobs.
    """
    resp = await atelier_request(
        "GET",
        f"{enc('%SYS')}/jobs",
        params={"system": 1 if system else 0},
    )
    if not resp.get("ok"):
        return resp

    jobs = (resp.get("result") or {}).get("content") or []
    return {
        "ok": True,
        "count": len(jobs),
        "jobs": jobs,
    }


async def run_sql_query(
    namespace: str,
    sql: str,
    parameters: list[Any] | None = None,
    max_rows: int = 100,
) -> dict[str, Any]:
    """Execute a parameterized SQL query against an IRIS namespace via Atelier REST.

    Calls POST /api/atelier/v8/{namespace}/action/query. Useful for querying application
    tables, %Dictionary.* metadata, Security.* tables in %SYS, or Ens_Util.Log.

    Args:
        namespace: IRIS namespace in which to execute the SQL statement.
        sql: SQL query string (use '?' placeholders for parameters).
        parameters: Optional positional parameter values for '?' placeholders.
        max_rows: Server-side row cap (?max=, default 100; pass 0 for unlimited).

    Returns:
        Dict with ok, namespace, row_count, and rows (or error if SQL failed).
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not sql or not sql.strip():
        return {"ok": False, "error": "sql is required"}

    payload: dict[str, Any] = {
        "query": sql,
        "parameters": list(parameters) if parameters else [],
    }
    params = {"max": int(max_rows)} if max_rows and max_rows > 0 else None
    resp = await atelier_request(
        "POST",
        f"{enc(ns)}/action/query",
        params=params,
        json_body=payload,
    )
    if not resp.get("ok"):
        return resp

    rows = (resp.get("result") or {}).get("content") or []
    return {
        "ok": True,
        "namespace": ns,
        "row_count": len(rows),
        "rows": rows,
    }


TOOLS = (search_classes, search_code, inspect_classes, list_jobs, run_sql_query)


def register(mcp: FastMCP) -> None:
    """Register all research, search, SQL, and job tools on the shared FastMCP instance."""
    for fn in TOOLS:
        mcp.tool(fn)
