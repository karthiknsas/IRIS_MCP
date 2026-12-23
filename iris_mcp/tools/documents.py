"""
Class & document CRUD and compilation MCP tools for InterSystems IRIS.

Tools registered by this module:
  - create_class      (PUT /v8/{ns}/doc/{doc} + optional POST /action/compile)
  - get_document      (GET /v8/{ns}/doc/{doc} with line slicing & format support)
  - delete_document   (DELETE /v8/{ns}/doc/{doc})
  - compile_documents (POST /v8/{ns}/action/compile)
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import atelier_request, enc, normalize_doc_name
from iris_mcp.config import DOC_FORMATS, validate_namespace


async def compile_documents(
    namespace: str,
    documents: list[str],
    flags: str = "cuk",
    source: bool = False,
) -> dict[str, Any]:
    """Compile one or more InterSystems IRIS classes or routines and return compiler logs.

    Calls POST /api/atelier/v8/{namespace}/action/compile.

    Args:
        namespace: IRIS namespace where the documents live.
        documents: List of document names to compile (e.g. ['MyPkg.Hello.cls', 'MyPkg.Util.mac']).
        flags: IRIS compiler qualifiers (default 'cuk' = compile, update, keep source).
        source: If True, includes updated source/storage blocks in the response (default False).

    Returns:
        Dict with ok, namespace, documents, console, and error/errors if compilation failed.
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not documents:
        return {"ok": False, "error": "documents list must not be empty"}

    normalized = [normalize_doc_name(d, ".cls") for d in documents]
    resp = await atelier_request(
        "POST",
        f"{enc(ns)}/action/compile",
        params={"flags": flags, "source": 1 if source else 0},
        json_body=normalized,
    )
    out: dict[str, Any] = {
        "ok": bool(resp.get("ok")),
        "namespace": ns,
        "documents": normalized,
        "console": resp.get("console", []),
    }
    if source and resp.get("result"):
        out["sources"] = (resp.get("result") or {}).get("content", [])
    if not out["ok"]:
        out["error"] = resp.get("error") or "Compilation failed"
        if resp.get("errors"):
            out["errors"] = resp["errors"]
    return out


async def create_class(
    namespace: str,
    class_name: str,
    source_lines: list[str] | str,
    compile: bool = True,
    compile_flags: str = "cuk",
    ignore_conflict: bool = True,
) -> dict[str, Any]:
    """Create or overwrite an IRIS class (.cls) or routine/include/CSP document and optionally compile it.

    Saves source via PUT /api/atelier/v8/{namespace}/doc/{doc_name}. Defaults to '.cls' when
    no known extension is supplied, and supports '.mac', '.int', '.inc', '.csp', '.csr', '.dfi',
    and '.prj' when an explicit extension is given. When compile=True (default), compiles
    immediately via POST /action/compile so errors are returned in a single step.

    Args:
        namespace: Target IRIS namespace (e.g. 'TEST').
        class_name: Class or document name (e.g. 'MyPkg.Hello', 'MyPkg.Hello.cls', 'MyRtn.mac').
        source_lines: Source code as a list of lines OR a single multiline string.
        compile: Automatically compile the saved document (default True).
        compile_flags: IRIS compiler qualifiers used when compile=True (default 'cuk').
        ignore_conflict: Bypass server ETag conflict checks to overwrite safely (default True).

    Returns:
        Dict with ok, namespace, document, ts, saved, compiled, console, and error (if any).
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not class_name or not class_name.strip():
        return {"ok": False, "error": "class_name is required"}

    doc_name = normalize_doc_name(class_name, ".cls")
    lines = source_lines.splitlines() if isinstance(source_lines, str) else list(source_lines)
    if not lines:
        return {"ok": False, "error": "source_lines must not be empty"}

    params = {"ignoreConflict": 1} if ignore_conflict else None
    save_res = await atelier_request(
        "PUT",
        f"{enc(ns)}/doc/{enc(doc_name)}",
        params=params,
        json_body={"enc": False, "content": lines},
    )
    if not save_res.get("ok"):
        out: dict[str, Any] = {
            "ok": False,
            "namespace": ns,
            "document": doc_name,
            "saved": False,
            "compiled": False,
            "console": save_res.get("console", []),
            "error": save_res.get("error") or "Failed to save document",
        }
        if save_res.get("errors"):
            out["errors"] = save_res["errors"]
        return out

    saved_meta = save_res.get("result") or {}
    ts = saved_meta.get("ts", "") if isinstance(saved_meta, dict) else ""

    if not compile:
        return {
            "ok": True,
            "namespace": ns,
            "document": doc_name,
            "ts": ts,
            "saved": True,
            "compiled": False,
            "console": save_res.get("console", []),
        }

    compile_res = await compile_documents(
        namespace=ns,
        documents=[doc_name],
        flags=compile_flags,
        source=False,
    )
    out = {
        "ok": bool(compile_res.get("ok")),
        "namespace": ns,
        "document": doc_name,
        "ts": ts,
        "saved": True,
        "compiled": bool(compile_res.get("ok")),
        "console": compile_res.get("console", []),
    }
    if not out["ok"]:
        out["error"] = compile_res.get("error") or "Compilation failed"
        if compile_res.get("errors"):
            out["errors"] = compile_res["errors"]
    return out


async def get_document(
    namespace: str,
    doc_name: str,
    start_line: int = 1,
    end_line: int | None = None,
    format: str = "udl",
    storage_only: bool = False,
) -> dict[str, Any]:
    """Read source code of any IRIS document (class, routine, include, CSP) with optional slicing.

    Calls GET /api/atelier/v8/{namespace}/doc/{doc_name}. Supports line-range pagination so
    large classes (such as %SYS system classes) can be read cleanly in chunks without hitting
    output limits.

    Args:
        namespace: IRIS namespace containing the document (e.g. 'TEST' or '%SYS').
        doc_name: Document name (e.g. 'MyPkg.Hello.cls', 'MyRoutine.mac', 'MyMacros.inc').
        start_line: 1-based first line to return (default 1).
        end_line: Optional 1-based last line to return (inclusive; default None = end of file).
        format: Source representation — 'udl' (default), 'xml', '%RO', or 'udl-multiline'.
        storage_only: If True, returns only the Storage XML definition of a class (default False).

    Returns:
        Dict with ok, namespace, name, ts, total_lines, start_line, end_line, truncated, and source.
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not doc_name or not doc_name.strip():
        return {"ok": False, "error": "doc_name is required"}
    if format not in DOC_FORMATS:
        return {
            "ok": False,
            "error": f"Invalid format {format!r}. Use one of: {', '.join(sorted(DOC_FORMATS))}",
        }
    if start_line < 1:
        return {"ok": False, "error": f"start_line must be >= 1 (got {start_line})"}
    if end_line is not None and end_line < start_line:
        return {
            "ok": False,
            "error": f"end_line ({end_line}) must be >= start_line ({start_line})",
        }

    normalized = normalize_doc_name(doc_name, ".cls")
    params: dict[str, Any] = {}
    if format != "udl":
        params["format"] = format
    if storage_only:
        params["storageOnly"] = 1

    resp = await atelier_request(
        "GET",
        f"{enc(ns)}/doc/{enc(normalized)}",
        params=params or None,
    )
    if not resp.get("ok"):
        return resp

    result = resp.get("result") or {}
    content = result.get("content", [])
    if isinstance(content, list):
        total_lines = len(content)
        slice_end = total_lines if end_line is None else min(end_line, total_lines)
        sliced = content[start_line - 1 : slice_end] if start_line <= total_lines else []
        source_text = "\n".join(str(line) for line in sliced)
        actual_end = (start_line + len(sliced) - 1) if sliced else 0
        truncated = actual_end < total_lines
    else:
        source_text = str(content)
        total_lines = len(source_text.splitlines())
        actual_end = total_lines
        truncated = False

    return {
        "ok": True,
        "namespace": ns,
        "name": result.get("name", normalized),
        "ts": result.get("ts", ""),
        "total_lines": total_lines,
        "start_line": start_line if actual_end else 0,
        "end_line": actual_end,
        "truncated": truncated,
        "source": source_text,
    }


async def delete_document(namespace: str, doc_name: str) -> dict[str, Any]:
    """Delete a class, routine, or other document from an InterSystems IRIS namespace.

    Calls DELETE /api/atelier/v8/{namespace}/doc/{doc_name}. Use for cleaning up temporary
    or obsolete artifacts.

    Args:
        namespace: IRIS namespace containing the document.
        doc_name: Document name with or without '.cls' (e.g. 'Temp.Test.cls', 'Temp.mac').

    Returns:
        Dict with ok, namespace, document, deleted, and error (if any).
    """
    ns, err = validate_namespace(namespace)
    if err or not ns:
        return {"ok": False, "error": err}
    if not doc_name or not doc_name.strip():
        return {"ok": False, "error": "doc_name is required"}

    normalized = normalize_doc_name(doc_name, ".cls")
    resp = await atelier_request("DELETE", f"{enc(ns)}/doc/{enc(normalized)}")
    out: dict[str, Any] = {
        "ok": bool(resp.get("ok")),
        "namespace": ns,
        "document": normalized,
        "deleted": bool(resp.get("ok")),
    }
    if not out["ok"]:
        out["error"] = resp.get("error") or "Failed to delete document"
    return out


TOOLS = (create_class, get_document, delete_document, compile_documents)


def register(mcp: FastMCP) -> None:
    """Register all document CRUD and compilation tools on the shared FastMCP instance."""
    for fn in TOOLS:
        mcp.tool(fn)
