# InterSystems IRIS Atelier MCP Server

A clean, production-grade **FastMCP** server for full agentic InterSystems IRIS development, powered by the **Atelier v8 REST & Async Work Queue API** (`%Api.Atelier.v8`) and **WebSocket Terminal** (`%Atelier.v7.TerminalAgent`, protocol v1).

This README is structured for **both human developers** (setup, config, architecture, troubleshooting) and **AI coding agents** (tool catalog, unified response contract, recommended workflows, and IRIS guardrails).

---

## 1. Quick Start (For Humans)

### Prerequisites
- **Python 3.10+**
- **InterSystems IRIS 2023.2+** (Atelier API `v7`/`v8` with `/api/atelier` enabled; `%Development_Debug:USE` required for WebSocket terminal)
- Python dependencies:
  ```powershell
  pip install fastmcp httpx websockets
  ```

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `IRIS_BASE_URL` | `http://localhost:52773/api/atelier` | Base Atelier REST URL on your IRIS server |
| `IRIS_API_VER` | `v8` | Atelier API version (`v7` for terminal; `v8` for async `/work` unit testing & search) |
| `IRIS_USER` | `karthikn` | IRIS username with Atelier, `%Development_Debug`, & `%SYS` permissions |
| `IRIS_PASSWORD` | `karthikn` | Password for `IRIS_USER` |
| `IRIS_VERIFY_SSL` | `true` | Set to `false` for self-signed `https://` / `wss://` dev servers |

### Verify Against Your Live IRIS Server
Run the built-in self-cleaning unit + integration test suite (56 checks) before wiring up your MCP client:

```powershell
python E:\KArthik\IRIS_MCP\iris_atelier_mcp.py --test
```

This verifies offline helpers, FastMCP tool registration, namespaces, web apps, WebSocket terminal execution (`rawMode`, `ZN` tracking, `Halt`, `READ` + `stdin`, error detection, timeout interrupts), class/document CRUD & pagination, v2 & v8 async code search, class indexing, SQL error handling, native `%Api.Atelier.v8` unit testing, live HTTP endpoint testing, and O(1) log tailing — automatically cleaning up temporary probe classes afterward.

### Run the MCP Server
```powershell
python E:\KArthik\IRIS_MCP\iris_atelier_mcp.py
```

### Example MCP Client Configuration
```json
{
  "mcpServers": {
    "iris-atelier": {
      "command": "E:/KArthik/OpenVino/ov/Scripts/python.exe",
      "args": ["E:/KArthik/IRIS_MCP/iris_atelier_mcp.py"],
      "env": {
        "IRIS_BASE_URL": "http://localhost:52773/api/atelier",
        "IRIS_API_VER": "v8",
        "IRIS_USER": "karthikn",
        "IRIS_PASSWORD": "your-password",
        "IRIS_VERIFY_SSL": "true"
      }
    }
  }
}
```

---

## 2. Project Architecture

```text
E:\KArthik\IRIS_MCP\
├── iris_atelier_mcp.py          # Entrypoint, lifespan cleanup, FastMCP router, --test runner
├── README.md                    # Human + Agent documentation
└── iris_mcp/
    ├── __init__.py              # Package export: register_all_tools
    ├── config.py                # Frozen IrisConfig, regexes, category/format sets & validators
    ├── client.py                # Pooled httpx REST client, v8 /work runner, WS TerminalAgent client
    ├── self_test.py             # Offline unit + live 56-check integration test suite (--test)
    └── tools/
        ├── __init__.py          # Central category router (TOOL_MODULES)
        ├── namespaces.py        # Namespace discovery & %SYS provisioning
        ├── webapps.py           # CSP / REST web application management
        ├── documents.py         # Class/routine/CSP CRUD, line-sliced reads & compilation
        ├── research.py          # Document search, v2/v8 code search, indexing, SQL, jobs
        ├── testing.py           # Live HTTP tester, error log inspector, v8 %UnitTest runner
        └── execution.py         # Interactive WebSocket terminal & ClassMethod runner
```

### Key Architectural Highlights (Grounded in `%Api.Atelier.v8` & `%Atelier.v7.TerminalAgent`)

- **Unified `{ok, ...}` Contract & Accurate Atelier Error Detection**:
  `%Atelier.REST:RenderResponseBody` often returns **HTTP 200** even when `status.errors` is non-empty (e.g., SQL syntax errors in `Query`, save failures in `PutDoc`, compile failures in `Compile`). `parse_atelier_response()` inspects both HTTP status codes and `status.errors` / `status.summary`, so every tool reliably returns `{"ok": true|false, ...}` with a concise `"error"` on failure and no duplicate raw payload blobs.
- **Native `%Api.Atelier.v8` Async Work Queue (`atelier_work`)**:
  Supports `POST /v8/{ns}/work` -> `GET /v8/{ns}/work/{id}` polling (respecting `Retry-After`, retrying `423 Locked`, merging incremental results) -> `DELETE /v8/{ns}/work/{id}` cancellation on timeout so `%SYSTEM.WorkMgr` workers and `^IRIS.TempAtelierAsyncQueue` globals never leak. Powers `run_unit_tests` (with automatic workaround for the IRIS `UnitTestResultToJSON` `<SUBSCRIPT>` bug when `^UnitTestRoot` is unset) and advanced v8 `search_code` filters (`mapped=False`, `include`, `exclude`).
- **Session-Aware WebSocket Terminal (`%Atelier.v7.TerminalAgent`, protocol v1)**:
  1. Reuses CSP session cookies from the shared pooled `httpx.AsyncClient` (priming once via lightweight `HEAD /api/atelier/`, retrying once on expired cookie) instead of leaking a new CSP session slot on every call (`%Api.Atelier` uses `UseSession = 1`).
  2. Upgrades `ws(s)://.../v8/%25SYS/terminal`, reads `init`, sends `{"type": "config", "namespace": ns, "rawMode": 1}`, executes CRLF-normalized INT commands, handles interactive `read` frames (`stdin`) and `interrupt` on timeout, tracks the final post-command namespace from `prompt["ns"]`, handles clean `Halt` exits (`1000`/`1005`), and serializes access with `asyncio.Lock`.
  3. Formats ObjectScript literals safely via `os_literal()`, escaping quotes and control bytes into `$C(...)` so values survive `TerminalAgent:SanitizePromptInput()` (`$ZSTRIP("*C")`).
- **Zero-Duplication Tool Registration**:
  Each tool is defined once as a directly callable `async def` function and registered via `mcp.tool(fn)` with FastMCP lifespan shutdown cleanup (`close_http_client()`).

---

## 3. Complete MCP Tool Catalog (19 Tools)

### Namespaces (`iris_mcp/tools/namespaces.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `list_namespaces()` | `GET /api/atelier/` | List all namespaces, IRIS version, API level, and enabled features. |
| `get_namespace(namespace="USER")` | `GET /v8/{ns}` | Inspect attached databases (`db`) and features for one namespace. |
| `create_namespace(namespace, db_directory, enable_interop=False)` | `%SYS` terminal + REST verify | Idempotently create directory chain, `IRIS.DAT`, `Config.Databases`, `Config.Namespaces`, and optional Interoperability, verifying every step. |

### Web Applications (`iris_mcp/tools/webapps.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `list_web_applications(namespace="", detail=True)` | `GET /v8/%25SYS/cspapps[/{ns}]?detail=1` | List CSP/REST web apps globally or for one namespace. |
| `create_web_application(app_name, namespace, path="", dispatch_class="", authe_enabled=96, overwrite=False, ...)` | `%SYS` terminal (`Security.Applications`) + REST verify | Create or modify a CSP or `%CSP.REST` web application with strict step-status and registration verification. |

### Documents & Compilation (`iris_mcp/tools/documents.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `create_class(namespace, class_name, source_lines, compile=True, ...)` | `PUT /v8/{ns}/doc/{doc}` + optional compile | Save a `.cls` (or `.mac`/`.int`/`.inc`/`.csp`/`.csr`/`.dfi`/`.prj`) from `list[str]` or `str` and optionally compile immediately. |
| `get_document(namespace, doc_name, start_line=1, end_line=None, format="udl", storage_only=False)` | `GET /v8/{ns}/doc/{doc}` | Read document source with optional line-range pagination (`start_line`/`end_line`), format (`udl`, `xml`, `%RO`, `udl-multiline`), and `storage_only`. |
| `delete_document(namespace, doc_name)` | `DELETE /v8/{ns}/doc/{doc}` | Delete a class, routine, or document from a namespace. |
| `compile_documents(namespace, documents, flags="cuk", source=False)` | `POST /v8/{ns}/action/compile` | Compile one or more documents and return compiler console output and errors. |

### Research & Discovery (`iris_mcp/tools/research.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `search_classes(namespace="USER", pattern="", category="CLS", doc_type="", ...)` | `GET /v8/{ns}/docnames/{cat}[/{type}]` | Find classes (`CLS`), routines (`RTN`), CSP (`CSP`), `OTH`, or `*` by glob (`karthik.*`, `*Login*`) or substring. |
| `search_code(namespace, query, documents="*.cls", regex=False, case_sensitive=True, whole_word=False, mapped=True, include="", exclude="", ...)` | `GET /v8/{ns}/action/search` or v8 `POST /work` | Server-side literal or regex search; auto-upgrades to v8 async `FindInFilesAtelierv6` when `mapped=False`, `include`, or `exclude` is used. |
| `inspect_classes(namespace, class_names)` | `POST /v8/{ns}/action/index` | Return structured class metadata (superclasses, methods, args, return types, properties) without downloading source. |
| `run_sql_query(namespace, sql, parameters=None, max_rows=100)` | `POST /v8/{ns}/action/query?max=...` | Run parameterized SQL against app tables, `%Dictionary.*`, `Security.*`, or `Ens_Util.Log` with accurate error detection. |
| `list_jobs(system=False)` | `GET /v8/%25SYS/jobs` | List active IRIS jobs/PIDs, namespaces, routines, and states. |

### Testing, Unit Tests & Error Logs (`iris_mcp/tools/testing.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `run_unit_tests(namespace, test_classes, methods=None, include_console=False, timeout=120.0)` | `%Api.Atelier.v8` `POST/GET/DELETE /v8/{ns}/work` | Run `%UnitTest.TestCase` classes/methods asynchronously and return structured pass/fail counts, durations, and assertion failure locations. |
| `test_iris_endpoint(path, method="GET", json_body=None, form_data=None, use_auth=True, ...)` | Isolated HTTP client to IRIS origin | Live-test any CSP page or REST endpoint (`GET`/`POST`/`PUT`/`PATCH`/`DELETE`, JSON/form/raw bodies, latency, status, headers, body preview). |
| `get_error_log(source="application", namespace="USER", date="", severity="error", max_entries=30, filter_text="")` | REST SQL / `%SYS` O(1) tail | Inspect `application` (`^ERRORS`), `interop` (`Ens_Util.Log`), or `messages` (O(1) tail of `mgr/messages.log`). |

### Execution (`iris_mcp/tools/execution.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `run_terminal_command(command, namespace="USER", stdin=None, raw_mode=True, detect_errors=True, verbose=False, ...)` | WebSocket `/v8/%25SYS/terminal` | Execute single or multi-line ObjectScript INT commands and return captured output and final `namespace`. |
| `execute_class_method(namespace, class_name, method_name, args=None, write_return=None, raw_args=False, ...)` | WebSocket terminal | Invoke `##class(cls).method(args)` with safe typed literal formatting and automatic `Write` vs `Do` detection via `%Dictionary.CompiledMethod`. |

---

## 4. Agent Playbook (For AI Agents)

### Standard Agentic Development Loops

1. **Research before writing**
   - Call `list_namespaces()` -> `search_classes(ns, pattern=..., category="CLS"|"RTN"|"CSP")` -> `inspect_classes(ns, [...])` for fast API discovery without downloading source.
   - Use `get_document(ns, doc, start_line=1, end_line=200)` to read large classes in clean slices without overflowing context.
   - Use `search_code(ns, query, case_sensitive=False)` to locate references across classes and routines.

2. **Build, compile, unit-test, and execute**
   - Call `create_class(ns, cls, source_lines, compile=True)` — saves and compiles in a single call, returning `ok=False` immediately on save or compile errors.
   - Verify behavior with `run_unit_tests(ns, ["MyPkg.MyTest"])` (for `%UnitTest.TestCase` suites) or `execute_class_method(ns, cls, method, args=[...])`.
   - Keep `write_return=None` on `execute_class_method` to auto-detect void vs returning methods; pass `raw_args=True` only when passing ObjectScript expressions like `$Namespace`.

3. **Build and verify a CSP Page or REST API end-to-end**
   - Check existing apps with `list_web_applications(ns)` and create one if needed with `create_web_application(...)`.
   - Create and compile the `%CSP.Page` or `%CSP.REST` class via `create_class(...)`.
   - Verify live HTTP responses with `test_iris_endpoint("/csp/myapp/My.Page.cls", method="GET")` (or `POST` with `form_data`/`json_body`).
   - On `500` or unexpected errors, inspect `get_error_log(source="application", namespace=ns)` and `get_error_log(source="messages")`.

### Important IRIS & ObjectScript Guardrails
- **Prefer REST tools over terminal** when possible (`search_classes`, `inspect_classes`, `run_sql_query`, `run_unit_tests`, `get_error_log(source="application"|"interop")` do not consume WebSocket terminal slots).
- **No `$$$` macros in `run_terminal_command`**: `%Atelier.v7.TerminalAgent` validates commands with `$$CHECK^%R` (INT mode) and does not expand MAC include macros (`$$$ISERR`, `$$$OK`). Use `$System.Status.IsError(sc)` and `1` instead.
- **`%CSP.Page` `&html<...>` blocks**: Avoid bare `<` or `>` characters (such as JS arrow functions `=>` or `a < b`) inside `&html<...>`, as ObjectScript counts `<`/`>` nesting. Emit `<script>` blocks via `Write !,"..."` helper methods instead.
- **`AutheEnabled` bitmasks for `create_web_application`**:
  - `32` = Password
  - `64` = Unauthenticated
  - `96` = Password + Unauthenticated *(default)*
- **Windows paths**: Forward slashes (`C:/InterSystems/IRISHealth/mgr/test123`) and backslashes are both accepted and normalized via `##class(%File).NormalizeDirectory(...)`.

---

## 5. Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| WebSocket fails / closes with `code: 1006` | Missing `%Development_Debug:USE` permission, IIS WebSocket feature disabled, expired CSP session, or exhausted license slots | Ensure `IRIS_USER` holds `%Development_Debug:USE`, verify `GET /api/atelier/` succeeds, check `list_jobs()` for stale sessions, and enable WebSockets on the web gateway. |
| `401 Unauthorized` on REST or terminal | Invalid credentials or insufficient roles (`%Development:USE`, `%Admin_Secure:USE`) | Update `IRIS_USER` / `IRIS_PASSWORD` or grant required roles in Management Portal. |
| `404 Not Found` on `get_namespace` | Namespace does not exist yet | Create it first with `create_namespace(namespace, db_directory)`. |
| `get_error_log(source="interop")` fails | Namespace is not Interoperability-enabled (`Ens_Util.Log` missing) | Check `get_namespace(ns)` for `ENSEMBLE: enabled=true`, or use `source="application"`. |
| SSL certificate error on `https://`/`wss://` | Self-signed local dev certificate | Set `IRIS_VERIFY_SSL=false` in the MCP server `env`. |
