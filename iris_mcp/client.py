"""
Shared transport layer and ObjectScript helpers for InterSystems IRIS.

Provides:
  - Pooled async REST client (`atelier_request`) for %Api.Atelier.v8 endpoints
  - Serialized WebSocket Terminal runner (`run_terminal_impl`) speaking the
    %Atelier.v7.TerminalAgent protocol v1 (CSP cookie auth -> init -> config
    -> prompt -> output -> halt/close)
  - URL encoding, origin extraction, document normalization, and safe
    ObjectScript string quoting helpers
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
import ssl
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import websockets

from iris_mcp.config import (
    API_VER,
    BASE_URL,
    KNOWN_DOC_EXTS,
    PASSWORD,
    USERNAME,
    VERIFY_SSL,
)

# Shared pooled AsyncClient (lazily initialized on first REST call)
_http_client: httpx.AsyncClient | None = None

# Serialize WebSocket terminal sessions so concurrent agent calls do not
# exhaust IRIS license or WebSocket terminal slots.
_terminal_lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# String, URL, and ObjectScript Formatting Helpers
# ---------------------------------------------------------------------------


def enc(value: str) -> str:
    """URL-encode a single path segment (e.g., '%SYS' -> '%25SYS')."""
    return quote(value, safe="")


def ws_base_url() -> str:
    """Convert http(s):// Atelier base URL to ws(s)://."""
    if BASE_URL.startswith("https://"):
        return "wss://" + BASE_URL[len("https://"):]
    if BASE_URL.startswith("http://"):
        return "ws://" + BASE_URL[len("http://"):]
    return BASE_URL


def iris_origin() -> str:
    """Extract scheme://host[:port] origin from BASE_URL for CSP/REST endpoint testing."""
    parts = urlsplit(BASE_URL)
    return f"{parts.scheme}://{parts.netloc}"


def auth_tuple() -> tuple[str, str] | None:
    """Return (username, password) tuple for httpx Basic Auth, or None if unset."""
    return (USERNAME, PASSWORD) if (USERNAME and PASSWORD) else None


def auth_header() -> dict[str, str]:
    """Return HTTP Basic Authorization header dict for WebSocket/HTTP requests."""
    if not (USERNAME and PASSWORD):
        return {}
    token = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def os_quote(value: str) -> str:
    """Safely format a Python string as an ObjectScript double-quoted literal."""
    cleaned = value.replace("\r", " ").replace("\n", " ")
    return '"' + cleaned.replace('"', '""') + '"'


def os_format_arg(value: Any) -> str:
    """Format a typed Python value as a safe ObjectScript literal expression.

    - None   -> "" (empty slot so ObjectScript applies parameter default)
    - bool   -> "1" / "0"
    - int    -> numeric literal
    - float  -> finite numeric literal (raises ValueError on NaN/Inf)
    - str    -> ObjectScript string expression escaping quotes and control chars
    - other  -> JSON-serialized ObjectScript string expression
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(
                f"Non-finite float is not a valid ObjectScript numeric literal: {value!r}"
            )
        return str(value)
    if not isinstance(value, str):
        value = json.dumps(value)
    if value == "":
        return '""'

    parts: list[str] = []
    text_buf: list[str] = []
    ctrl_buf: list[str] = []

    def _flush_text() -> None:
        if text_buf:
            parts.append('"' + "".join(text_buf) + '"')
            text_buf.clear()

    def _flush_ctrl() -> None:
        if ctrl_buf:
            parts.append(f"$C({','.join(ctrl_buf)})")
            ctrl_buf.clear()

    for ch in value:
        code = ord(ch)
        if code < 32 or code == 127:
            _flush_text()
            ctrl_buf.append(str(code))
            if len(ctrl_buf) == 255:
                _flush_ctrl()
        else:
            _flush_ctrl()
            text_buf.append('""' if ch == '"' else ch)

    _flush_text()
    _flush_ctrl()
    return "_".join(parts)


def normalize_terminal_input(text: str) -> str:
    """Normalize LF/CR/CRLF line endings to CRLF for %Atelier.v7.TerminalAgent.

    TerminalAgent's SanitizePromptInput() and SyntaxCheckInput() split lines
    strictly on $CHAR(13,10) and strip other control characters via $ZSTRIP("*C").
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


_KNOWN_IRIS_ERRORS: frozenset[str] = frozenset(
    {
        "SYNTAX",
        "UNDEFINED",
        "DIVIDE",
        "EDITED",
        "INTERRUPT",
        "EXTERNAL INTERRUPT",
        "PROTECT",
        "COMMAND",
        "SUBSCRIPT",
        "FUNCTION",
        "MAXSTRING",
        "MAXNUMBER",
        "STORE",
        "FRAMESTACK",
        "READ",
        "WRITE",
        "NOTOPEN",
        "DISCONNECT",
        "NOROUTINE",
        "NOLINE",
        "INVALID OREF",
        "CLASS DOES NOT EXIST",
        "METHOD DOES NOT EXIST",
        "PROPERTY DOES NOT EXIST",
        "PARAMETER",
        "ILLEGAL VALUE",
        "VALUE OUT OF RANGE",
        "ZTRAP",
        "NETWORK",
        "LICENSE LIMIT EXCEEDED",
        "LOCKTABLEFULL",
        "DATABASE",
        "FILEFULL",
        "SYSTEM",
    }
)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SYS_ERR_RE = re.compile(r"^<([A-Z][A-Z0-9 ]{1,35})>(.*)$")
_STATUS_ERR_RE = re.compile(r"^ERROR #\d+:")


def _detect_terminal_error(output_text: str) -> str | None:
    """Detect syntax or uncaught ObjectScript runtime errors in terminal output."""
    if not output_text:
        return None
    cleaned = _ANSI_ESCAPE_RE.sub("", output_text)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return None

    # SyntaxCheckInput always emits <SYNTAX> on the first line
    if lines[0] == "<SYNTAX>":
        return " | ".join(lines)

    # ExceptionHandler emits a trailing ERROR #NNNN: or <SYSTEMERROR> line
    last = lines[-1]
    if _STATUS_ERR_RE.match(last):
        return last
    m = _SYS_ERR_RE.match(last)
    if m:
        err_name, rest = m.group(1), m.group(2)
        # Avoid false positives on uppercase XML/HTML tags like <TAG>val</TAG>
        if f"</{err_name}>" not in rest and (
            err_name in _KNOWN_IRIS_ERRORS
            or (rest and ("^" in rest or "+" in rest))
        ):
            return last
    return None


def normalize_doc_name(name: str, default_ext: str = ".cls") -> str:
    """Ensure a document name carries a known IRIS extension (defaults to '.cls')."""
    stripped = name.strip()
    if not stripped.lower().endswith(KNOWN_DOC_EXTS):
        return f"{stripped}{default_ext}"
    return stripped


def strip_cls_ext(class_name: str) -> str:
    """Remove a trailing '.cls' suffix (case-insensitive) from a class name."""
    name = class_name.strip()
    return name[:-4] if name.lower().endswith(".cls") else name


def _ws_is_open(ws: Any) -> bool:
    """Version-agnostic check for whether a websockets client connection is OPEN."""
    state = getattr(ws, "state", None)
    if state is not None and hasattr(state, "name"):
        return state.name == "OPEN"
    return not getattr(ws, "closed", True)


# ---------------------------------------------------------------------------
# Pooled HTTP REST Client (%Api.Atelier.v8)
# ---------------------------------------------------------------------------


def get_http_client() -> httpx.AsyncClient:
    """Return the shared, connection-pooled httpx.AsyncClient instance."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            auth=auth_tuple(),
            verify=VERIFY_SSL,
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _http_client


async def close_http_client() -> None:
    """Gracefully close the shared httpx.AsyncClient (used on shutdown/self-test exit)."""
    global _http_client
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None


async def atelier_request(
    method: str,
    path: str,
    *,
    versioned: bool = True,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | list[Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Unified async HTTP helper for %Api.Atelier endpoints with structured error handling."""
    client = get_http_client()
    clean_path = path.lstrip("/")
    if versioned:
        url = f"{BASE_URL}/{API_VER}/{clean_path}" if clean_path else f"{BASE_URL}/{API_VER}/"
    else:
        url = f"{BASE_URL}/{clean_path}" if clean_path else f"{BASE_URL}/"

    try:
        r = await client.request(
            method.upper(),
            url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "url": url,
        }

    content_type = r.headers.get("content-type", "")
    body: Any
    if "application/json" in content_type and r.content:
        try:
            body = r.json()
        except ValueError:
            body = r.text
    else:
        body = r.text

    if r.is_error:
        summary = ""
        if isinstance(body, dict):
            summary = body.get("status", {}).get("summary", "") or str(body.get("status", ""))
        return {
            "ok": False,
            "status_code": r.status_code,
            "url": str(r.url),
            "error": summary or r.reason_phrase,
            "body": body,
        }

    if isinstance(body, dict):
        return body

    return {
        "ok": True,
        "status_code": r.status_code,
        "headers": dict(r.headers),
        "text": body,
    }


async def _get_session_cookie_header(timeout: float = 15.0) -> str:
    """Authenticate against GET /api/atelier/ and extract IRIS CSP session cookies."""
    async with httpx.AsyncClient(
        auth=auth_tuple(),
        verify=VERIFY_SSL,
        timeout=timeout,
    ) as client:
        r = await client.get(f"{BASE_URL}/")
        r.raise_for_status()
        return "; ".join(f"{k}={v}" for k, v in client.cookies.items())


# ---------------------------------------------------------------------------
# WebSocket Terminal Runner (%Atelier.v7.TerminalAgent, protocol v1)
# ---------------------------------------------------------------------------


async def run_terminal_impl(
    command: str,
    namespace: str = "USER",
    read_timeout: float = 10.0,
    overall_timeout: float = 45.0,
    open_timeout: float = 20.0,
    close_timeout: float = 5.0,
    stdin: list[str] | str | None = None,
    raw_mode: bool = True,
    verbose: bool = False,
    detect_errors: bool = True,
) -> dict[str, Any]:
    """Execute an ObjectScript INT command over the IRIS WebSocket terminal.

    Protocol flow (%Atelier.v7.TerminalAgent, protocol v1):
      1. GET /api/atelier/ to obtain CSP session cookies.
      2. Upgrade ws(s)://.../v8/%25SYS/terminal with Basic Auth + Cookie headers.
      3. Read the initial {"type": "init", "protocol": 1, ...} frame.
      4. Send {"type": "config", "namespace": <ns>, "rawMode": 1} and wait for prompt.
      5. Normalize CRLF line endings, send {"type": "prompt", "input": <command>},
         handle output / interactive "read" / "error" / timeout interrupts until prompt.
      6. Send {"type": "prompt", "input": "h"} and close WebSocket cleanly (code 1000).
    """
    target_ns = (namespace or "USER").strip()
    for name, val in (
        ("read_timeout", read_timeout),
        ("overall_timeout", overall_timeout),
        ("open_timeout", open_timeout),
        ("close_timeout", close_timeout),
    ):
        if (
            isinstance(val, bool)
            or not isinstance(val, (int, float))
            or not math.isfinite(val)
            or val <= 0
        ):
            return {
                "ok": False,
                "namespace": target_ns,
                "output": "",
                "error": f"Invalid timeout: {name} must be > 0 (got {val!r})",
            }

    ws_url = f"{ws_base_url()}/{API_VER}/{enc('%SYS')}/terminal"
    headers = auth_header()
    normalized_cmd = normalize_terminal_input(command)

    stdin_queue: list[str] = []
    if isinstance(stdin, str):
        stdin_queue = [""] if stdin == "" else stdin.splitlines()
    elif isinstance(stdin, list):
        stdin_queue = [str(item) for item in stdin]

    async def _recv_msg(ws: Any, timeout: float | None = None) -> dict[str, Any] | None:
        eff_timeout = read_timeout if timeout is None else timeout
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=eff_timeout)
        except asyncio.TimeoutError:
            return None
        except websockets.exceptions.ConnectionClosed as exc:
            return {"type": "closed", "code": exc.code, "reason": exc.reason}

        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {"type": "raw", "text": text}
        except json.JSONDecodeError:
            return {"type": "raw", "text": text}

    async def _interrupt_and_drain(ws: Any, messages: list[dict[str, Any]]) -> None:
        """Send an interrupt frame and briefly drain any trailing output/prompt."""
        if not _ws_is_open(ws):
            return
        try:
            await asyncio.wait_for(
                ws.send(json.dumps({"type": "interrupt"})),
                timeout=2.0,
            )
        except Exception:
            return

        drain_deadline = asyncio.get_running_loop().time() + min(close_timeout, 2.5)
        while asyncio.get_running_loop().time() < drain_deadline:
            remaining = drain_deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            msg = await _recv_msg(ws, timeout=min(remaining, 1.0))
            if msg is None:
                break
            messages.append(msg)
            if msg.get("type") in ("prompt", "error", "closed"):
                break

    async def _read_until_prompt(
        ws: Any, *, allow_stdin: bool = False
    ) -> tuple[list[dict[str, Any]], str | None]:
        messages: list[dict[str, Any]] = []
        err_msg: str | None = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + overall_timeout

        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                err_msg = f"Command exceeded overall_timeout ({overall_timeout}s); sent interrupt."
                messages.append({"type": "timeout", "text": err_msg})
                await _interrupt_and_drain(ws, messages)
                break

            msg = await _recv_msg(ws, timeout=min(read_timeout, remaining))
            if msg is None:
                err_msg = f"Timed out waiting for terminal output after {read_timeout}s; sent interrupt."
                messages.append({"type": "timeout", "text": err_msg})
                await _interrupt_and_drain(ws, messages)
                break

            messages.append(msg)
            mtype = msg.get("type")

            if mtype == "prompt":
                break
            if mtype == "error":
                err_msg = msg.get("text") or "TerminalAgent returned an error"
                break
            if mtype == "closed":
                reason = msg.get("reason") or f"code={msg.get('code')}"
                err_msg = f"WebSocket closed unexpectedly ({reason})"
                break
            if mtype == "read":
                if allow_stdin and stdin_queue:
                    next_line = normalize_terminal_input(stdin_queue.pop(0))
                    await ws.send(json.dumps({"type": "read", "input": next_line}))
                else:
                    err_msg = (
                        "Command requested interactive READ input and no stdin was provided "
                        "(interrupted)."
                    )
                    await _interrupt_and_drain(ws, messages)
                    break

        return messages, err_msg

    banner_msgs: list[dict[str, Any]] = []
    config_msgs: list[dict[str, Any]] = []
    output_msgs: list[dict[str, Any]] = []
    protocol_error: str | None = None
    in_prompt_state: bool = False
    ws = None

    async with _terminal_lock:
        try:
            cookie_header = await _get_session_cookie_header(timeout=open_timeout)
            if cookie_header:
                headers["Cookie"] = cookie_header

            connect_kwargs: dict[str, Any] = {
                "open_timeout": open_timeout,
                "close_timeout": close_timeout,
                "ping_interval": None,
                "ping_timeout": None,
            }
            if ws_url.startswith("wss://") and not VERIFY_SSL:
                ssl_ctx = ssl.create_default_context()
                ssl_ctx.check_hostname = False
                ssl_ctx.verify_mode = ssl.CERT_NONE
                connect_kwargs["ssl"] = ssl_ctx

            if headers:
                # websockets >= 13 uses additional_headers; older releases use extra_headers
                try:
                    ws = await websockets.connect(
                        ws_url, additional_headers=headers, **connect_kwargs
                    )
                except TypeError:
                    ws = await websockets.connect(
                        ws_url, extra_headers=headers, **connect_kwargs
                    )
            else:
                ws = await websockets.connect(ws_url, **connect_kwargs)

            # Step 1: Read single 'init' handshake frame
            init_msg = await _recv_msg(ws)
            if init_msg is None:
                protocol_error = f"Timed out waiting for terminal init frame ({read_timeout}s)"
            else:
                banner_msgs.append(init_msg)
                if init_msg.get("type") == "error":
                    protocol_error = init_msg.get("text") or "Terminal init error"
                elif init_msg.get("type") == "closed":
                    protocol_error = f"WebSocket closed during init (code={init_msg.get('code')})"

            # Step 2: Configure namespace & rawMode, then wait for initial prompt
            if protocol_error is None and _ws_is_open(ws):
                await ws.send(
                    json.dumps(
                        {
                            "type": "config",
                            "namespace": target_ns,
                            "rawMode": 1 if raw_mode else 0,
                        }
                    )
                )
                config_msgs, cfg_err = await _read_until_prompt(ws, allow_stdin=False)
                in_prompt_state = bool(
                    config_msgs and config_msgs[-1].get("type") == "prompt"
                )
                if cfg_err:
                    protocol_error = cfg_err

            # Step 3: Send ObjectScript command and collect output until next prompt
            if protocol_error is None and _ws_is_open(ws):
                in_prompt_state = False
                await ws.send(json.dumps({"type": "prompt", "input": normalized_cmd}))
                output_msgs, run_err = await _read_until_prompt(ws, allow_stdin=True)
                in_prompt_state = bool(
                    output_msgs and output_msgs[-1].get("type") == "prompt"
                )
                if run_err:
                    protocol_error = run_err

        except (
            TimeoutError,
            OSError,
            httpx.HTTPError,
            websockets.exceptions.WebSocketException,
        ) as exc:
            in_prompt_state = False
            protocol_error = f"{type(exc).__name__}: {exc}"
            output_msgs.append({"type": "error", "text": protocol_error})
        finally:
            if ws is not None:
                if in_prompt_state and _ws_is_open(ws):
                    try:
                        await asyncio.wait_for(
                            ws.send(json.dumps({"type": "prompt", "input": "h"})),
                            timeout=2.0,
                        )
                    except Exception:
                        pass
                try:
                    await asyncio.wait_for(
                        ws.close(code=1000, reason="done"), timeout=close_timeout
                    )
                except Exception:
                    transport = getattr(ws, "transport", None)
                    if transport is not None and not transport.is_closing():
                        transport.close()

    output_text = "".join(
        m.get("text", "") for m in output_msgs if m.get("type") in ("output", "raw")
    )
    runtime_error = (
        _detect_terminal_error(output_text)
        if detect_errors and protocol_error is None
        else None
    )
    final_error = protocol_error or runtime_error

    result: dict[str, Any] = {
        "ok": final_error is None,
        "namespace": target_ns,
        "output": output_text,
    }
    if final_error is not None:
        result["error"] = final_error
    if verbose:
        result["command"] = normalized_cmd
        result["banner"] = banner_msgs
        result["config_messages"] = config_msgs
        result["raw_messages"] = output_msgs
    return result
