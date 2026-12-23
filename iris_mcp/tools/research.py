"""
Codebase research, metadata indexing, SQL, and process inspection MCP tools.

Tools registered by this module:
  - search_classes  (GET /v8/{ns}/docnames/CLS + glob/substring filtering)
  - search_code     (GET /v8/{ns}/action/search)
  - inspect_classes (POST /v8/{ns}/action/index)
  - run_sql_query   (POST /v8/{ns}/action/query)
  - list_jobs       (GET /v8/%25SYS/jobs)
"""

from __future__ import annotations

import fnmatch
from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import atelier_request, enc, normalize_doc_name


# ---------------------------------------------------------------------------
# Reusable Async Implementations
# ---------------------------------------------------------------------------


async def search_classes_impl(
    namespace: str = "USER",
    pattern: str = "",
    generated: bool = False,
    system: bool = False,
    mapped: bool = True,
    max_results: int = 200,
) -> dict[str, Any]:
    """List and filter classes by wildcard or substring via GET /v8/{ns}/docnames/CLS."""
    resp = await atelier_request(
        "GET",
        f"{enc(namespace)}/docnames/CLS",
        params={
            "generated": 1 if generated else 0,
            "mapped": 1 if mapped else 0,
        },
    )
    if resp.get("ok") is False:
        return resp

    docs = resp.get("result", {}).get("content", [])
    pat = pattern.strip().lower()
    use_glob = any(ch in pat for ch in ("*", "?", "["))

    matches: list[dict[str, Any]] = []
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
            else:
                if pat not in lname:
                    continue
        matches.append(
            {
                "name": name,
                "class_name": name[:-4] if name.lower().endswith(".cls") else name,
                "db": doc.get("db", ""),
                "ts": doc.get("ts", ""),
            }
        )
        if len(matches) >= max_results:
            break

    return {
        "ok": True,
        "namespace": namespace,
        "pattern": pattern,
        "count": len(matches),
        "truncated": len(matches) >= max_results,
        "classes": matches,
    }


async def search_code_impl(
    namespace: str,
    query: str,
    documents: str = "*.cls",
    regex: bool = False,
    system: bool = False,
    generated: bool = False,
    max_results: int = 100,
) -> dict[str, Any]:
    """Search inside IRIS document source code via GET /v8/{ns}/action/search."""
    return await atelier_request(
        "GET",
        f"{enc(namespace)}/action/search",
        params={
            "query": query,
            "documents": documents,
            "regex": 1 if regex else 0,
            "sys": 1 if system else 0,
            "gen": 1 if generated else 0,
            "max": max(1, int(max_results)),
        },
    )


async def inspect_classes_impl(namespace: str, class_names: list[str]) -> dict[str, Any]:
    """Fetch structured class metadata (methods, args, properties) via POST /action/index."""
    normalized = [normalize_doc_name(c, ".cls") for c in class_names]
    return await atelier_request(
        "POST",
        f"{enc(namespace)}/action/index",
        json_body=normalized,
    )


async def list_jobs_impl(system: bool = False) -> dict[str, Any]:
    """List running IRIS processes via GET /v8/%25SYS/jobs."""
    return await atelier_request(
        "GET",
        f"{enc('%SYS')}/jobs",
        params={"system": 1 if system else 0},
    )


async def run_sql_query_impl(
    namespace: str,
    sql: str,
    parameters: list[Any] | None = None,
    max_rows: int = 100,
) -> dict[str, Any]:
    """Execute a SQL query via POST /v8/{ns}/action/query."""
    payload: dict[str, Any] = {
        "query": sql,
        "parameters": list(parameters) if parameters else [],
    }
    params = {"max": int(max_rows)} if max_rows and max_rows > 0 else None
    return await atelier_request(
        "POST",
        f"{enc(namespace)}/action/query",
        params=params,
        json_body=payload,
    )


# ---------------------------------------------------------------------------
# FastMCP Tool Router Registration
# ---------------------------------------------------------------------------


def register(mcp: FastMCP) -> None:
    """Register all research, search, SQL, and job tools on the shared FastMCP instance."""

    @mcp.tool
    async def search_classes(
        namespace: str = "USER",
        pattern: str = "",
        generated: bool = False,
        system: bool = False,
        mapped: bool = True,
        max_results: int = 200,
    ) -> dict[str, Any]:
        """Find and list classes by name pattern in an IRIS namespace for code research.

        Calls GET /api/atelier/v8/{namespace}/docnames/CLS and filters class names locally
        using case-insensitive substring or wildcard matching.

        Args:
            namespace: IRIS namespace to search (default 'USER').
            pattern: Optional filter: supports glob wildcards ('karthik.*', '*Login*') or substring
                     ('agentic'). Leave empty to list classes up to max_results.
            generated: Include compiler-generated classes (default False).
            system: Include '%' system classes (default False).
            mapped: Include classes mapped from other databases (default True).
            max_results: Maximum number of matching classes to return (default 200).

        Returns:
            Dict with ok, namespace, pattern, count, truncated, and classes (name, class_name, db, ts).
        """
        return await search_classes_impl(
            namespace=namespace,
            pattern=pattern,
            generated=generated,
            system=system,
            mapped=mapped,
            max_results=max_results,
        )

    @mcp.tool
    async def search_code(
        namespace: str,
        query: str,
        documents: str = "*.cls",
        regex: bool = False,
        system: bool = False,
        generated: bool = False,
        max_results: int = 100,
    ) -> dict[str, Any]:
        """Full-text or regex search inside IRIS class/routine source code on the server.

        Calls GET /api/atelier/v8/{namespace}/action/search to locate references, method calls,
        error strings, or patterns across many documents without downloading them.

        Args:
            namespace: IRIS namespace to search (e.g. 'TEST').
            query: Text string or regular expression to search for.
            documents: Comma-separated wildcard mask of target files (default '*.cls'; e.g. '*.cls,*.mac').
            regex: If True, interpret query as a regex; if False (default), literal text search.
            system: Include '%' system documents (default False).
            generated: Include generated documents (default False).
            max_results: Maximum number of matches returned (default 100).

        Returns:
            Atelier JSON response containing console summary and structured per-document matches.
        """
        return await search_code_impl(
            namespace=namespace,
            query=query,
            documents=documents,
            regex=regex,
            system=system,
            generated=generated,
            max_results=max_results,
        )

    @mcp.tool
    async def inspect_classes(namespace: str, class_names: list[str]) -> dict[str, Any]:
        """Retrieve structured metadata for one or more classes without reading full source code.

        Calls POST /api/atelier/v8/{namespace}/action/index to return class descriptions,
        superclasses, methods (scope, arguments, return types), properties, and parameters.
        Ideal for rapid API discovery before writing or invoking ObjectScript.

        Args:
            namespace: IRIS namespace containing the classes.
            class_names: List of class names with or without '.cls' (e.g. ['MyPkg.Hello']).

        Returns:
            Atelier JSON index payload describing each requested class's structure.
        """
        return await inspect_classes_impl(namespace=namespace, class_names=class_names)

    @mcp.tool
    async def list_jobs(system: bool = False) -> dict[str, Any]:
        """List currently running InterSystems IRIS jobs/processes.

        Calls GET /api/atelier/v8/%25SYS/jobs to inspect active PIDs, namespaces, routines,
        states, and devices—useful for diagnosing hung sessions or background workers.

        Args:
            system: Set True to include IRIS internal system daemons (default False).

        Returns:
            Atelier JSON list of active job descriptors.
        """
        return await list_jobs_impl(system=system)

    @mcp.tool
    async def run_sql_query(
        namespace: str,
        sql: str,
        parameters: list[Any] | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        """Execute a SQL query against an IRIS namespace via Atelier REST (/action/query).

        Useful for querying application tables, %Dictionary.* class/method metadata,
        Security.* tables in %SYS, or Ens_Util.Log in Interoperability namespaces.

        Args:
            namespace: IRIS namespace in which to execute the SQL statement.
            sql: SQL query string (use '?' placeholders for parameters).
            parameters: Optional positional parameter values for '?' placeholders.
            max_rows: Server-side row cap (?max=, default 100; pass 0 for unlimited).

        Returns:
            Atelier JSON response with rows in result.content.
        """
        return await run_sql_query_impl(
            namespace=namespace,
            sql=sql,
            parameters=parameters,
            max_rows=max_rows,
        )
