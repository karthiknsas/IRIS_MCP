"""
Shared HTTP REST, Async Work Queue, and WebSocket Terminal transport for IRIS.

Grounded directly in the `%SYS` server classes:
  - `%Api.Atelier` / `%Atelier.REST`: `Accept: application/json`, `UseSession=1`
    CSP session cookies, and `{status, console, result}` responses where HTTP 200
    may still carry non-empty `status.errors`.
  - `%Api.Atelier.v8`: Async Work Queue Manager endpoints (`POST /work`,
    `GET /work/:id` with `Retry-After` / `423 Locked`, `DELETE /work/:id`).
  - `%Atelier.v7.TerminalAgent` (protocol v1): WebSocket REPL over
    `ws(s)://.../v8/%25SYS/terminal` (`init` -> `config` -> `prompt` / `read` /
    `output` / `interrupt` / `error` -> `h` + close).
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
    CONFIG,
    KNOWN_DOC_EXTS,
    validate_namespace,
    validate_positive_number,
)

# Shared pooled AsyncClient (lazily initialized, maintains CSP session cookies)
_http_client: httpx.AsyncClient | None = None

# Serialize WebSocket terminal sessions so concurrent calls never exhaust
# IRIS WebSocket/license slots or collide on shared session state.
_terminal_lock = asyncio.Lock()


# ---------------------------------------------------------------------------
# URL, Auth, Document, and ObjectScript Literal Helpers
# ---------------------------------------------------------------------------


def enc(value: str) -> str:
    """URL-encode a single path segment (e.g., '%SYS' -> '%25SYS')."""
    return quote(value, safe="")


def ws_base_url() -> str:
    """Convert http(s):// Atelier base URL to ws(s)://."""
    if CONFIG.base_url.startswith("https://"):
        return "wss://" + CONFIG.base_url[len("https://"):]
    if CONFIG.base_url.startswith("http://"):
        return "ws://" + CONFIG.base_url[len("http://"):]
    return CONFIG.base_url


def iris_origin() -> str:
    """Extract scheme://host[:port] origin from BASE_URL for endpoint testing."""
    parts = urlsplit(CONFIG.base_url)
    return f"{parts.scheme}://{parts.netloc}"


def auth_tuple() -> tuple[str, str] | None:
    """Return `(username, password)` for httpx Basic Auth, or None if unset."""
    return (CONFIG.username, CONFIG.password) if (CONFIG.username and CONFIG.password) else None


def auth_header() -> dict[str, str]:
    """Return HTTP Basic Authorization header dict for WebSocket/HTTP upgrades."""
    if not (CONFIG.username and CONFIG.password):
        return {}
    token = base64.b64encode(
        f"{CONFIG.username}:{CONFIG.password}".encode("utf-8")
    ).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def normalize_doc_name(name: str, default_ext: str = ".cls") -> str:
    """Ensure a document name carries a known IRIS extension (defaults to `.cls`)."""
    stripped = name.strip()
    if not stripped.lower().endswith(KNOWN_DOC_EXTS):
        return f"{stripped}{default_ext}"
    return stripped


def strip_cls_ext(class_name: str) -> str:
    """Remove a trailing `.cls` suffix (case-insensitive) from a class name."""
    name = class_name.strip()
    return name[:-4] if name.lower().endswith(".cls") else name


def os_literal(value: Any) -> str:
    """Format a Python value as a safe ObjectScript literal expression.

    Escapes quotes and emits `$C(...)` for ASCII control characters so values survive
    `%Atelier.v7.TerminalAgent:SanitizePromptInput()` (`$ZSTRIP("*C")`) intact.

    - `None`  -> `""` (empty argument slot so ObjectScript uses parameter defaults)
    - `bool`  -> `"1"` / `"0"`
    - `int`   -> numeric literal
    - `float` -> finite numeric literal (raises `ValueError` on NaN/Inf)
    - `str`   -> ObjectScript string expression
    - other   -> JSON-serialized ObjectScript string expression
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


# Alias kept for readability/backwards compatibility
os_format_arg = os_literal


def normalize_terminal_input(text: str) -> str:
    """Normalize LF/CR/CRLF line endings to CRLF for `%Atelier.v7.TerminalAgent`.

    `SanitizePromptInput()` and `SyntaxCheckInput()` split lines strictly on `$CHAR(13,10)`.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


# ---------------------------------------------------------------------------
# Pooled HTTP REST Client (%Api.Atelier.v8)
# ---------------------------------------------------------------------------


def get_http_client() -> httpx.AsyncClient:
    """Return the shared, connection-pooled `httpx.AsyncClient` instance."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            auth=auth_tuple(),
            verify=CONFIG.verify_ssl,
            headers={"Accept": "application/json"},
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _http_client


async def close_http_client() -> None:
    """Gracefully close the shared `httpx.AsyncClient`."""
    global _http_client
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None


def parse_atelier_response(
    status_code: int,
    reason_phrase: str,
    url: str,
    headers: dict[str, str],
    body: Any,
) -> dict[str, Any]:
    """Normalize an Atelier HTTP response into a consistent dict with reliable `ok`.

    Crucially checks `body["status"]["errors"]` even on HTTP 200 responses, because
    `%Atelier.REST:RenderResponseBody` returns HTTP 200 for SQL errors (`Query`),
    compile errors (`Compile`), and document save errors (`PutDoc`).
    """
    is_http_err = status_code >= 400
    errors: list[str] = []
    summary = ""
    console: list[str] = []
    result: Any = None

    if isinstance(body, dict):
        status_obj = body.get("status")
        if isinstance(status_obj, dict):
            raw_errors = status_obj.get("errors") or []
            for err in raw_errors:
                if isinstance(err, dict):
                    errors.append(str(err.get("error") or err.get("summary") or err))
                elif err:
                    errors.append(str(err))
            summary = str(status_obj.get("summary") or "").strip()
        if isinstance(body.get("console"), list):
            console = body["console"]
        result = body.get("result")

    ok = (not is_http_err) and (not errors) and (not summary)
    resp: dict[str, Any] = {
        "ok": ok,
        "status_code": status_code,
        "headers": headers,
        "console": console,
        "result": result,
    }
    if not ok:
        resp["error"] = summary or "; ".join(errors) or reason_phrase or f"HTTP {status_code}"
        resp["url"] = url
        if errors:
            resp["errors"] = errors
        if not isinstance(body, dict) and body:
            resp["text"] = str(body)
    elif not isinstance(body, dict):
        resp["text"] = body
    return resp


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
    """Execute an async HTTP request against `%Api.Atelier` with unified error detection."""
    client = get_http_client()
    clean_path = path.lstrip("/")
    if versioned:
        url = (
            f"{CONFIG.base_url}/{CONFIG.api_ver}/{clean_path}"
            if clean_path
            else f"{CONFIG.base_url}/{CONFIG.api_ver}/"
        )
    else:
        url = f"{CONFIG.base_url}/{clean_path}" if clean_path else f"{CONFIG.base_url}/"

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

    return parse_atelier_response(
        status_code=r.status_code,
        reason_phrase=r.reason_phrase,
        url=str(r.url),
        headers=dict(r.headers),
        body=body,
    )


# ---------------------------------------------------------------------------
# %Api.Atelier.v8 Async Work Queue Runner (POST/GET/DELETE /{ns}/work)
# ---------------------------------------------------------------------------


def _header_ci(headers: dict[str, str], name: str) -> str | None:
    """Case-insensitive lookup in an HTTP headers dict."""
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


async def atelier_work(
    namespace: str,
    payload: dict[str, Any],
    *,
    timeout: float = 120.0,
    poll_interval: float = 0.4,
) -> dict[str, Any]:
    """Run an async Work Queue Manager job via `%Api.Atelier.v8` `/work` endpoints.

    Protocol (`%Api.Atelier.v8:QueueAsync`, `PollAsync`, `CancelAsync`):
      1. `POST /v8/{ns}/work` -> HTTP 202 with `Location: <work_id>`.
      2. Poll `GET /v8/{ns}/work/{work_id}` while `Retry-After` header is present
         (retrying briefly on `423 Locked`), merging streamed `console` and incremental
         list `result` batches (`unittest` & `search`).
      3. On timeout or cancellation, invoke `DELETE /v8/{ns}/work/{work_id}` to stop
         the worker job and clean up `^IRIS.TempAtelierAsyncQueue`.
    """
    err = validate_positive_number("timeout", timeout)
    if err:
        return {"ok": False, "error": err}

    ns_enc = enc(namespace)
    queue_resp = await atelier_request(
        "POST", f"{ns_enc}/work", json_body=payload, timeout=min(timeout, 30.0)
    )
    if not queue_resp.get("ok"):
        return queue_resp

    work_id = _header_ci(queue_resp.get("headers", {}), "Location")
    if not work_id:
        return {
            "ok": False,
            "error": "Atelier /work did not return a Location work ID header.",
        }

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    console_lines: list[str] = []
    merged_list_results: list[Any] = []
    final_result: Any = None
    work_finished = False
    last_error: str | None = None
    work_path = f"{ns_enc}/work/{enc(work_id)}"

    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                last_error = f"Async Atelier work timed out after {timeout}s (cancelled)."
                break

            poll_resp = await atelier_request(
                "GET", work_path, timeout=min(remaining, 30.0)
            )

            # PollAsync returns 423 Locked if the global node lock is momentarily held
            if poll_resp.get("status_code") == 423:
                await asyncio.sleep(min(0.25, max(0.05, deadline - loop.time())))
                continue

            if poll_resp.get("console"):
                console_lines.extend(poll_resp["console"])

            res_part = poll_resp.get("result")
            if isinstance(res_part, list):
                merged_list_results.extend(res_part)
            elif isinstance(res_part, dict):
                content = res_part.get("content")
                if isinstance(content, list):
                    merged_list_results.extend(content)
                elif content or res_part:
                    final_result = res_part

            retry_after = _header_ci(poll_resp.get("headers", {}), "Retry-After")
            if not poll_resp.get("ok"):
                last_error = poll_resp.get("error") or "Atelier async work failed"
                work_finished = retry_after is None
                break

            if retry_after is None:
                work_finished = True
                break

            # Server sends Retry-After: 3 as an arbitrary hint; poll responsively
            try:
                server_wait = max(0.1, float(retry_after))
            except ValueError:
                server_wait = poll_interval
            sleep_for = min(poll_interval, server_wait, max(0.05, deadline - loop.time()))
            await asyncio.sleep(sleep_for)
    finally:
        if not work_finished:
            # Best-effort server-side cleanup so worker jobs and temp globals don't leak
            try:
                await atelier_request("DELETE", work_path, timeout=5.0)
            except Exception:
                pass

    result_value: Any = merged_list_results if merged_list_results else (final_result or [])
    out: dict[str, Any] = {
        "ok": last_error is None,
        "console": console_lines,
        "result": result_value,
    }
    if last_error is not None:
        out["error"] = last_error
    return out


# ---------------------------------------------------------------------------
# WebSocket Terminal Runner (%Atelier.v7.TerminalAgent, protocol v1)
# ---------------------------------------------------------------------------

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
    """Detect syntax or uncaught ObjectScript runtime errors in terminal output.

    Matches the exact formats emitted by `%Atelier.v7.TerminalAgent`:
      - `SyntaxCheckInput`: leading `<SYNTAX>` line
      - `ExceptionHandler`: trailing `<SYSTEMERROR>` or `ERROR #NNNN:` line
    """
    if not output_text:
        return None
    cleaned = _ANSI_ESCAPE_RE.sub("", output_text)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return None

    if lines[0] == "<SYNTAX>":
        return " | ".join(lines)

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


def _ws_is_open(ws: Any) -> bool:
    """Version-agnostic check for whether a websockets client connection is OPEN."""
    state = getattr(ws, "state", None)
    if state is not None and hasattr(state, "name"):
        return state.name == "OPEN"
    return not getattr(ws, "closed", True)


async def _get_session_cookie_header(
    timeout: float = 15.0,
    *,
    force_refresh: bool = False,
) -> str:
    """Return CSP session cookies from the shared HTTP client, priming via `HEAD /` if needed.

    Reusing the pooled client's cookie jar avoids allocating a new CSP session license slot
    on every terminal call (`%Api.Atelier` sets `UseSession = 1`).
    """
    client = get_http_client()
    if force_refresh:
        client.cookies.clear()
    if not client.cookies:
        r = await client.head(f"{CONFIG.base_url}/", timeout=timeout)
        r.raise_for_status()
    return "; ".join(f"{k}={v}" for k, v in client.cookies.items())


async def _open_terminal_ws(
    ws_url: str,
    *,
    open_timeout: float,
    close_timeout: float,
    force_refresh_cookie: bool = False,
) -> Any:
    """Open an authenticated WebSocket connection to `%Atelier.v7.TerminalAgent`."""
    headers = auth_header()
    cookie_header = await _get_session_cookie_header(
        timeout=open_timeout, force_refresh=force_refresh_cookie
    )
    if cookie_header:
        headers["Cookie"] = cookie_header

    connect_kwargs: dict[str, Any] = {
        "open_timeout": open_timeout,
        "close_timeout": close_timeout,
        "ping_interval": None,
        "ping_timeout": None,
    }
    if ws_url.startswith("wss://") and not CONFIG.verify_ssl:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        connect_kwargs["ssl"] = ssl_ctx

    if not headers:
        return await websockets.connect(ws_url, **connect_kwargs)

    # websockets >= 13 uses additional_headers; older releases use extra_headers
    try:
        return await websockets.connect(
            ws_url, additional_headers=headers, **connect_kwargs
        )
    except TypeError:
        return await websockets.connect(
            ws_url, extra_headers=headers, **connect_kwargs
        )


async def _recv_ws_frame(ws: Any, timeout: float) -> dict[str, Any] | None:
    """Receive and JSON-decode one TerminalAgent frame, returning None on timeout."""
    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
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


async def _interrupt_and_drain(
    ws: Any,
    messages: list[dict[str, Any]],
    drain_timeout: float,
) -> None:
    """Send an `interrupt` frame and briefly drain any trailing output/prompt."""
    if not _ws_is_open(ws):
        return
    try:
        await asyncio.wait_for(
            ws.send(json.dumps({"type": "interrupt"})), timeout=2.0
        )
    except Exception:
        return

    loop = asyncio.get_running_loop()
    deadline = loop.time() + min(drain_timeout, 2.5)
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        msg = await _recv_ws_frame(ws, timeout=min(remaining, 1.0))
        if msg is None:
            break
        messages.append(msg)
        if msg.get("type") in ("prompt", "error", "closed"):
            break


async def _read_until_prompt(
    ws: Any,
    *,
    read_timeout: float,
    overall_timeout: float,
    close_timeout: float,
    stdin_queue: list[str] | None = None,
    allow_clean_exit: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    """Read TerminalAgent frames until `prompt`, handling `read`, `error`, `closed`, and timeouts."""
    messages: list[dict[str, Any]] = []
    err_msg: str | None = None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + overall_timeout

    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            err_msg = f"Command exceeded overall_timeout ({overall_timeout}s); sent interrupt."
            messages.append({"type": "timeout", "text": err_msg})
            await _interrupt_and_drain(ws, messages, close_timeout)
            break

        msg = await _recv_ws_frame(ws, timeout=min(read_timeout, remaining))
        if msg is None:
            err_msg = (
                f"Timed out waiting for terminal output after {read_timeout}s; sent interrupt."
            )
            messages.append({"type": "timeout", "text": err_msg})
            await _interrupt_and_drain(ws, messages, close_timeout)
            break

        messages.append(msg)
        mtype = msg.get("type")

        if mtype == "prompt":
            break
        if mtype == "error":
            err_msg = msg.get("text") or "TerminalAgent returned an error"
            break
        if mtype == "closed":
            # TerminalAgent:EndServer() closes with 1000 or 1005 (empty close frame)
            # when a command exits the child process cleanly (e.g. Halt).
            if allow_clean_exit and msg.get("code") in (1000, 1005):
                break
            reason = msg.get("reason") or f"code={msg.get('code')}"
            err_msg = f"WebSocket closed unexpectedly ({reason})"
            break
        if mtype == "read":
            if stdin_queue:
                next_line = normalize_terminal_input(stdin_queue.pop(0))
                await ws.send(json.dumps({"type": "read", "input": next_line}))
            else:
                err_msg = (
                    "Command requested interactive READ input and no stdin was provided "
                    "(interrupted)."
                )
                await _interrupt_and_drain(ws, messages, close_timeout)
                break

    return messages, err_msg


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
    """Execute an ObjectScript INT command over `%Atelier.v7.TerminalAgent` (protocol v1).

    Protocol flow:
      1. Reuse (or prime via `HEAD /api/atelier/`) CSP session cookies on the pooled client.
      2. Upgrade `ws(s)://.../v8/%25SYS/terminal` with Basic Auth + Cookie headers.
      3. Read `{"type": "init", "protocol": 1, "version": ...}`.
      4. Send `{"type": "config", "namespace": ns, "rawMode": 1|0}` and await `prompt`.
      5. Send `{"type": "prompt", "input": crlf_command}` and collect output / handle `read`.
      6. Record actual post-command namespace from `prompt["ns"]`, halt (`"h"`), and close.
    """
    target_ns, ns_err = validate_namespace(namespace or "USER")
    if ns_err or not target_ns:
        return {
            "ok": False,
            "namespace": (namespace or "").strip(),
            "output": "",
            "error": ns_err or "Invalid namespace",
        }
    if not command or not command.strip():
        return {
            "ok": False,
            "namespace": target_ns,
            "output": "",
            "error": "command is required",
        }

    for name, val in (
        ("read_timeout", read_timeout),
        ("overall_timeout", overall_timeout),
        ("open_timeout", open_timeout),
        ("close_timeout", close_timeout),
    ):
        err = validate_positive_number(name, val)
        if err:
            return {
                "ok": False,
                "namespace": target_ns,
                "output": "",
                "error": f"Invalid timeout: {err}",
            }

    ws_url = f"{ws_base_url()}/{CONFIG.api_ver}/{enc('%SYS')}/terminal"
    normalized_cmd = normalize_terminal_input(command)

    stdin_queue: list[str] = []
    if isinstance(stdin, str):
        stdin_queue = [""] if stdin == "" else stdin.splitlines()
    elif isinstance(stdin, list):
        stdin_queue = [str(item) for item in stdin]

    banner_msgs: list[dict[str, Any]] = []
    config_msgs: list[dict[str, Any]] = []
    output_msgs: list[dict[str, Any]] = []
    protocol_error: str | None = None
    in_prompt_state = False
    final_ns = target_ns
    ws = None

    async with _terminal_lock:
        try:
            try:
                ws = await _open_terminal_ws(
                    ws_url, open_timeout=open_timeout, close_timeout=close_timeout
                )
            except websockets.exceptions.WebSocketException:
                # Cached CSP session cookie may have expired; refresh once and retry
                ws = await _open_terminal_ws(
                    ws_url,
                    open_timeout=open_timeout,
                    close_timeout=close_timeout,
                    force_refresh_cookie=True,
                )

            # Step 1: Read the single 'init' handshake frame
            init_msg = await _recv_ws_frame(ws, timeout=read_timeout)
            if init_msg is None:
                protocol_error = f"Timed out waiting for terminal init frame ({read_timeout}s)"
            else:
                banner_msgs.append(init_msg)
                if init_msg.get("type") == "error":
                    protocol_error = init_msg.get("text") or "Terminal init error"
                elif init_msg.get("type") == "closed":
                    protocol_error = (
                        f"WebSocket closed during init (code={init_msg.get('code')})"
                    )

            # Step 2: Configure namespace & rawMode, then wait for opening prompt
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
                config_msgs, cfg_err = await _read_until_prompt(
                    ws,
                    read_timeout=read_timeout,
                    overall_timeout=overall_timeout,
                    close_timeout=close_timeout,
                )
                in_prompt_state = bool(
                    config_msgs and config_msgs[-1].get("type") == "prompt"
                )
                if in_prompt_state and config_msgs[-1].get("ns"):
                    final_ns = str(config_msgs[-1]["ns"])
                if cfg_err:
                    protocol_error = cfg_err

            # Step 3: Execute command and collect output until next prompt
            if protocol_error is None and _ws_is_open(ws):
                in_prompt_state = False
                await ws.send(json.dumps({"type": "prompt", "input": normalized_cmd}))
                output_msgs, run_err = await _read_until_prompt(
                    ws,
                    read_timeout=read_timeout,
                    overall_timeout=overall_timeout,
                    close_timeout=close_timeout,
                    stdin_queue=stdin_queue,
                    allow_clean_exit=True,
                )
                in_prompt_state = bool(
                    output_msgs and output_msgs[-1].get("type") == "prompt"
                )
                if in_prompt_state and output_msgs[-1].get("ns"):
                    final_ns = str(output_msgs[-1]["ns"])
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
        "namespace": final_ns,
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
