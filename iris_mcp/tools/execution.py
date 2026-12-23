"""
ObjectScript terminal and ClassMethod execution MCP tools for InterSystems IRIS.

Tools registered by this module:
  - run_terminal_command  (WebSocket %Atelier.v7.TerminalAgent, protocol v1)
  - execute_class_method  (Auto-detects Write vs Do via %Dictionary.CompiledMethod)
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import os_format_arg, os_quote, run_terminal_impl, strip_cls_ext
from iris_mcp.config import VALID_CLASS_RE, VALID_METHOD_RE


# ---------------------------------------------------------------------------
# Reusable Async Implementations
# ---------------------------------------------------------------------------


async def execute_class_method_impl(
    namespace: str,
    class_name: str,
    method_name: str,
    args: list[Any] | None = None,
    write_return: bool | None = None,
    raw_args: bool = False,
    verbose: bool = False,
    read_timeout: float = 10.0,
    overall_timeout: float = 45.0,
) -> dict[str, Any]:
    """Invoke a ClassMethod over the IRIS WebSocket terminal with return-type auto-detection."""
    cls = strip_cls_ext(class_name)
    method = method_name.strip()
    if not VALID_CLASS_RE.match(cls):
        return {"ok": False, "error": f"Invalid class_name: {class_name!r}"}
    if not VALID_METHOD_RE.match(method):
        return {"ok": False, "error": f"Invalid method_name: {method_name!r}"}

    if raw_args:
        formatted_args = [str(a) for a in (args or [])]
    else:
        try:
            formatted_args = [os_format_arg(a) for a in (args or [])]
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

    arg_str = ",".join(formatted_args)
    call_expr = f"##class({cls}).{method}({arg_str})"

    if write_return is True:
        cmd = f"Write {call_expr},!"
    elif write_return is False:
        cmd = f"Do {call_expr}"
    else:
        method_id = os_quote(f"{cls}||{method}")
        cmd = (
            f"Set %m=##class(%Dictionary.CompiledMethod).%OpenId({method_id}) "
            f'If $IsObject(%m),(%m.ReturnType\'="") {{ Kill %m Write {call_expr},! }} '
            f"Else {{ Kill %m Do {call_expr} }}"
        )

    return await run_terminal_impl(
        command=cmd,
        namespace=namespace,
        read_timeout=read_timeout,
        overall_timeout=overall_timeout,
        verbose=verbose,
    )


# ---------------------------------------------------------------------------
# FastMCP Tool Router Registration
# ---------------------------------------------------------------------------


def register(mcp: FastMCP) -> None:
    """Register terminal and ClassMethod execution tools on the shared FastMCP instance."""

    @mcp.tool
    async def run_terminal_command(
        command: str,
        namespace: str = "USER",
        read_timeout: float = 10.0,
        overall_timeout: float = 45.0,
        open_timeout: float = 20.0,
        close_timeout: float = 5.0,
        stdin: list[str] | str | None = None,
        verbose: bool = False,
    ) -> dict[str, Any]:
        """Execute an ObjectScript INT command in the IRIS WebSocket terminal (/%SYS/terminal).

        IMPORTANT: %Atelier.v7.TerminalAgent validates input with $$CHECK^%R and executes it
        via ZInsert into a private routine buffer — ObjectScript INT syntax only ($$$ MAC
        preprocessor macros such as $$$ISOK are NOT expanded; use $System.Status.IsOK() etc.).
        Multi-line commands are supported (line endings are automatically normalized to CRLF),
        ANSI escape sequences are suppressed via rawMode=1, interactive READ prompts consume
        optional `stdin` or are cleanly interrupted, and timeouts send an interrupt frame
        before closing.

        Args:
            command: ObjectScript INT command(s) to execute (single or multi-line).
            namespace: Target IRIS namespace for execution (default 'USER').
            read_timeout: Max seconds to wait for each WebSocket frame (default 10.0).
            overall_timeout: Max total seconds to wait for prompt completion (default 45.0).
            open_timeout: WebSocket connect/cookie handshake timeout in seconds (default 20.0).
            close_timeout: Graceful close handshake timeout in seconds (default 5.0).
            stdin: Optional input line(s) (str or list[str]) to feed if the command performs READ.
            verbose: If True, also include command, banner, config_messages, and raw_messages.

        Returns:
            Dict with ok, namespace, output, and (when applicable) error; plus diagnostic frames
            when verbose=True.
        """
        return await run_terminal_impl(
            command=command,
            namespace=namespace,
            read_timeout=read_timeout,
            overall_timeout=overall_timeout,
            open_timeout=open_timeout,
            close_timeout=close_timeout,
            stdin=stdin,
            verbose=verbose,
        )

    @mcp.tool
    async def execute_class_method(
        namespace: str,
        class_name: str,
        method_name: str,
        args: list[Any] | None = None,
        write_return: bool | None = None,
        raw_args: bool = False,
        verbose: bool = False,
        read_timeout: float = 10.0,
        overall_timeout: float = 45.0,
    ) -> dict[str, Any]:
        """Invoke an IRIS ClassMethod in the specified namespace and return its output.

        Uses the WebSocket terminal to execute ##class(class_name).method_name(args). When
        write_return is None (default), inspects %Dictionary.CompiledMethod automatically to
        use Write for methods with a return type and Do for void methods.

        By default (raw_args=False), args are typed Python values automatically formatted as
        safe ObjectScript literals (strings are quoted/escaped, ints/floats passed numerically,
        bools as 1/0, None omitted to use parameter default). Pass raw_args=True to splice raw
        ObjectScript expressions directly (e.g. ['$Namespace', '##class(%DynamicObject).%New()']).

        Args:
            namespace: IRIS namespace where the class lives (e.g. 'TEST').
            class_name: Class name with or without '.cls' (e.g. 'mypkg.hello').
            method_name: Name of the ClassMethod to run (e.g. 'say').
            args: Optional list of arguments (typed values by default; raw expressions if raw_args=True).
            write_return: None (default) auto-detects; True forces Write; False forces Do.
            raw_args: If True, treat args as raw ObjectScript expressions instead of literals.
            verbose: If True, include command, banner, config_messages, and raw_messages.
            read_timeout: Max seconds to wait for each WebSocket frame (default 10.0).
            overall_timeout: Max total seconds to wait for prompt completion (default 45.0).

        Returns:
            Terminal execution dict with ok, namespace, output, and (if any) error.
        """
        return await execute_class_method_impl(
            namespace=namespace,
            class_name=class_name,
            method_name=method_name,
            args=args,
            write_return=write_return,
            raw_args=raw_args,
            verbose=verbose,
            read_timeout=read_timeout,
            overall_timeout=overall_timeout,
        )
