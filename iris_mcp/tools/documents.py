"""
Class & document CRUD and compilation MCP tools for InterSystems IRIS.

Tools registered by this module:
  - create_class      (PUT /v8/{ns}/doc/{doc} + optional POST /action/compile)
  - get_document      (GET /v8/{ns}/doc/{doc})
  - delete_document   (DELETE /v8/{ns}/doc/{doc})
  - compile_documents (POST /v8/{ns}/action/compile)
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import atelier_request, enc, normalize_doc_name


# ---------------------------------------------------------------------------
# Reusable Async Implementations
# ---------------------------------------------------------------------------


async def compile_documents_impl(
    namespace: str,
    documents: list[str],
    flags: str = "cuk",
    source: bool = False,
) -> dict[str, Any]:
    """Compile one or more IRIS documents via POST /v8/{ns}/action/compile."""
    normalized = [normalize_doc_name(d, ".cls") for d in documents]
    return await atelier_request(
        "POST",
        f"{enc(namespace)}/action/compile",
        params={"flags": flags, "source": 1 if source else 0},
        json_body=normalized,
    )


async def create_class_impl(
    namespace: str,
    class_name: str,
    source_lines: list[str] | str,
    compile: bool = True,
    compile_flags: str = "cuk",
    ignore_conflict: bool = True,
) -> dict[str, Any]:
    """Create or replace an IRIS class (.cls) and optionally compile it immediately."""
    doc_name = normalize_doc_name(class_name, ".cls")
    lines = source_lines.splitlines() if isinstance(source_lines, str) else list(source_lines)
    params = {"ignoreConflict": 1} if ignore_conflict else None

    save_res = await atelier_request(
        "PUT",
        f"{enc(namespace)}/doc/{enc(doc_name)}",
        params=params,
        json_body={"enc": False, "content": lines},
    )
    if save_res.get("ok") is False or not compile:
        return save_res

    compile_res = await compile_documents_impl(
        namespace=namespace,
        documents=[doc_name],
        flags=compile_flags,
        source=False,
    )
    compile_ok = compile_res.get("ok", True) and not compile_res.get("status", {}).get("errors")
    return {
        "ok": compile_ok,
        "document": doc_name,
        "namespace": namespace,
        "save": save_res,
        "compile": compile_res,
    }


async def get_document_impl(namespace: str, doc_name: str) -> dict[str, Any]:
    """Read full source code of an IRIS document via GET /v8/{ns}/doc/{doc}."""
    normalized = normalize_doc_name(doc_name, ".cls")
    resp = await atelier_request("GET", f"{enc(namespace)}/doc/{enc(normalized)}")
    if resp.get("ok") is False:
        return resp
    result = resp.get("result", {})
    content = result.get("content", [])
    return {
        "ok": True,
        "namespace": namespace,
        "name": result.get("name", normalized),
        "ts": result.get("ts", ""),
        "line_count": len(content) if isinstance(content, list) else 0,
        "content": content,
        "source": "\n".join(content) if isinstance(content, list) else str(content),
    }


async def delete_document_impl(namespace: str, doc_name: str) -> dict[str, Any]:
    """Delete an IRIS document via DELETE /v8/{ns}/doc/{doc}."""
    normalized = normalize_doc_name(doc_name, ".cls")
    return await atelier_request("DELETE", f"{enc(namespace)}/doc/{enc(normalized)}")


# ---------------------------------------------------------------------------
# FastMCP Tool Router Registration
# ---------------------------------------------------------------------------


def register(mcp: FastMCP) -> None:
    """Register all document CRUD and compilation tools on the shared FastMCP instance."""

    @mcp.tool
    async def create_class(
        namespace: str,
        class_name: str,
        source_lines: list[str] | str,
        compile: bool = True,
        compile_flags: str = "cuk",
        ignore_conflict: bool = True,
    ) -> dict[str, Any]:
        """Create or overwrite an InterSystems IRIS class (.cls) and optionally compile it.

        Saves ObjectScript source via PUT /api/atelier/v8/{namespace}/doc/{class_name}.cls and,
        when compile=True (default), immediately compiles it via POST /action/compile so errors
        are returned in a single step.

        Args:
            namespace: Target IRIS namespace (e.g. 'TEST').
            class_name: Class name with or without '.cls' suffix (e.g. 'MyPkg.Hello').
            source_lines: ObjectScript source as a list of lines OR a single multiline string.
            compile: Automatically compile the saved class (default True).
            compile_flags: IRIS compiler qualifiers used when compile=True (default 'cuk').
            ignore_conflict: Bypass server ETag conflict checks to overwrite safely (default True).

        Returns:
            Dict with ok, document, namespace, save result, and compile output/errors.
        """
        return await create_class_impl(
            namespace=namespace,
            class_name=class_name,
            source_lines=source_lines,
            compile=compile,
            compile_flags=compile_flags,
            ignore_conflict=ignore_conflict,
        )

    @mcp.tool
    async def get_document(namespace: str, doc_name: str) -> dict[str, Any]:
        """Read the complete source code of any IRIS document (class, routine, include, CSP).

        Calls GET /api/atelier/v8/{namespace}/doc/{doc_name} to retrieve both the line array
        and a joined source string for inspection or editing.

        Args:
            namespace: IRIS namespace containing the document (e.g. 'TEST').
            doc_name: Document name (e.g. 'MyPkg.Hello.cls', 'MyRoutine.mac', 'MyMacros.inc').

        Returns:
            Dict with ok, namespace, name, ts, line_count, content (list[str]), and source (str).
        """
        return await get_document_impl(namespace=namespace, doc_name=doc_name)

    @mcp.tool
    async def delete_document(namespace: str, doc_name: str) -> dict[str, Any]:
        """Delete a class, routine, or other document from an InterSystems IRIS namespace.

        Calls DELETE /api/atelier/v8/{namespace}/doc/{doc_name}. Use for cleaning up temporary
        or obsolete artifacts.

        Args:
            namespace: IRIS namespace containing the document.
            doc_name: Document name with or without '.cls' (e.g. 'Temp.Test.cls').

        Returns:
            Atelier JSON deletion status response.
        """
        return await delete_document_impl(namespace=namespace, doc_name=doc_name)

    @mcp.tool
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
            documents: List of document names to compile (e.g. ['MyPkg.Hello.cls', 'MyPkg.Util.cls']).
            flags: IRIS compiler qualifiers (default 'cuk' = compile, update, keep source).
            source: If True, includes updated source/storage blocks in the response (default False).

        Returns:
            Atelier JSON response with console compiler output and any compilation errors.
        """
        return await compile_documents_impl(
            namespace=namespace,
            documents=documents,
            flags=flags,
            source=source,
        )
