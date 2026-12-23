# InterSystems IRIS Atelier MCP Server

A modular, production-grade **FastMCP** server for full agentic InterSystems IRIS development, powered by the **Atelier v8 REST API** (`%Api.Atelier.v8`) and **WebSocket Terminal** (`%Atelier.v7.TerminalAgent`, protocol v1).

This README is structured for **both human developers** (setup, config, architecture, troubleshooting) and **AI coding agents** (tool catalog, recommended workflows, and IRIS guardrails).

---

## 1. Quick Start (For Humans)

### Prerequisites
- **Python 3.10+**
- **InterSystems IRIS 2023.2+** (Atelier API `v7`/`v8` with `/api/atelier` enabled)
- Python dependencies:
  ```powershell
  pip install fastmcp httpx websockets
  ```

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `IRIS_BASE_URL` | `http://localhost:52773/api/atelier` | Base Atelier REST URL on your IRIS server |
| `IRIS_API_VER` | `v8` | Atelier API version (`v7` or `v8` required for WebSocket terminal) |
| `IRIS_USER` | `karthikn` | IRIS username with Atelier & `%SYS` permissions |
| `IRIS_PASSWORD` | `karthikn` | Password for `IRIS_USER` |
| `IRIS_VERIFY_SSL` | `true` | Set to `false` for self-signed `https://` / `wss://` dev servers |

### Verify Against Your Live IRIS Server
Run the built-in self-cleaning integration test suite before wiring up your MCP client:

```powershell
python E:\KArthik\OpenVino\iris_atelier_mcp.py --test
```

This tests namespace discovery, web apps, WebSocket terminal execution, class create/compile/read/delete, class & code search, class indexing, SQL queries, live HTTP endpoint testing, and error log inspection—automatically cleaning up its temporary `MCP.SelfTest.Probe` class afterward.

### Run the MCP Server
```powershell
python E:\KArthik\OpenVino\iris_atelier_mcp.py
```

### Example MCP Client Configuration
```json
{
  "mcpServers": {
    "iris-atelier": {
      "command": "python",
      "args": ["E:/KArthik/OpenVino/iris_atelier_mcp.py"],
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
E:\KArthik\OpenVino\
├── iris_atelier_mcp.py          # Base entrypoint & router (creates FastMCP, mounts all tool modules, handles --test)
├── README.md                    # Human + Agent documentation
└── iris_mcp/
    ├── __init__.py              # Package export: register_all_tools
    ├── config.py                # Env configuration & identifier validation regexes
    ├── client.py                # Pooled httpx REST client + serialized %Atelier.v7.TerminalAgent WS runner
    ├── self_test.py             # Live end-to-end integration test suite (--test)
    └── tools/
        ├── __init__.py          # Central category router (TOOL_MODULES)
        ├── namespaces.py        # Namespace discovery & creation
        ├── webapps.py           # CSP / REST web application management
        ├── documents.py         # Class/document CRUD & compilation
        ├── research.py          # Class search, code search, metadata indexing, SQL, jobs
        ├── testing.py           # Live HTTP endpoint tester & error log inspector
        └── execution.py         # Interactive WebSocket terminal & ClassMethod runner
```

### Design Highlights
- **Connection Pooling**: A shared `httpx.AsyncClient` handles all Atelier REST calls with structured `{ok, status_code, error, body}` responses instead of opaque tracebacks.
- **Reliable WebSocket Terminal (`%Atelier.v7.TerminalAgent`, protocol v1)**:
  1. Authenticates via `GET /api/atelier/` to acquire IRIS **CSP session cookies**.
  2. Upgrades `ws(s)://.../v8/%25SYS/terminal` with both `Authorization` and `Cookie` headers.
  3. Reads the initial `init` frame, sends `{"type": "config", "namespace": ..., "rawMode": false}`, waits for `prompt`, executes `{"type": "prompt", "input": command}`, and always halts (`"h"`) + closes (`1000`).
  4. Serialized with `asyncio.Lock` (`_terminal_lock`) so parallel tool calls never exhaust IRIS WebSocket/license slots.
- **FastMCP Version Safety**: All business logic lives in plain `*_impl()` async functions wrapped by thin `@mcp.tool` registrations, preventing `'FunctionTool' object is not callable` errors in FastMCP 2.x/3.x.

---

## 3. Complete MCP Tool Catalog (18 Tools)

### Namespaces (`iris_mcp/tools/namespaces.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `list_namespaces()` | `GET /api/atelier/` | List all namespaces, IRIS version, API level, and enabled features. |
| `get_namespace(namespace)` | `GET /v8/{ns}` | Inspect database mappings and features for one namespace. |
| `create_namespace(namespace, db_directory, enable_interop=False)` | `%SYS` terminal + REST verify | Create directory chain, `IRIS.DAT`, `Config.Databases`, `Config.Namespaces`, and optional Interoperability. |

### Web Applications (`iris_mcp/tools/webapps.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `list_web_applications(namespace="", detail=True)` | `GET /v8/%25SYS/cspapps[/{ns}]?detail=1` | List CSP/REST web apps globally or for one namespace. |
| `create_web_application(app_name, namespace, path="", dispatch_class="", authe_enabled=96, ...)` | `%SYS` terminal (`Security.Applications`) + REST verify | Create or update (`overwrite=True`) a CSP or `%CSP.REST` web application. |

### Documents & Compilation (`iris_mcp/tools/documents.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `create_class(namespace, class_name, source_lines, compile=True, ...)` | `PUT /v8/{ns}/doc/{doc}` + optional compile | Save (`.cls`) from `list[str]` or multiline `str` and optionally compile immediately. |
| `get_document(namespace, doc_name)` | `GET /v8/{ns}/doc/{doc}` | Read full source code of any `.cls`, `.mac`, `.inc`, `.int`, or `.csp` document. |
| `delete_document(namespace, doc_name)` | `DELETE /v8/{ns}/doc/{doc}` | Delete a document from a namespace. |
| `compile_documents(namespace, documents, flags="cuk", source=False)` | `POST /v8/{ns}/action/compile` | Compile one or more documents and return compiler console output. |

### Research & Discovery (`iris_mcp/tools/research.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `search_classes(namespace="USER", pattern="", ...)` | `GET /v8/{ns}/docnames/CLS` | Find classes by glob (`karthik.*`, `*Login*`) or case-insensitive substring. |
| `search_code(namespace, query, documents="*.cls", regex=False, ...)` | `GET /v8/{ns}/action/search` | Server-side literal or regex search across class/routine source code. |
| `inspect_classes(namespace, class_names)` | `POST /v8/{ns}/action/index` | Return structured class metadata (superclasses, methods, args, return types, properties) without downloading source. |
| `run_sql_query(namespace, sql, parameters=None, max_rows=100)` | `POST /v8/{ns}/action/query?max=...` | Run parameterized SQL against app tables, `%Dictionary.*`, `Security.*`, or `Ens_Util.Log`. |
| `list_jobs(system=False)` | `GET /v8/%25SYS/jobs` | List active IRIS jobs/PIDs, namespaces, routines, and states. |

### Live Testing & Error Logs (`iris_mcp/tools/testing.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `test_iris_endpoint(path, method="GET", json_body=None, form_data=None, use_auth=True, ...)` | Direct HTTP to IRIS origin | Live-test any CSP page or REST endpoint (`GET`/`POST`/`PUT`/`DELETE`, JSON/form bodies, latency, status, headers, body preview). |
| `get_error_log(source="application", namespace="USER", date="", severity="error", max_entries=30, filter_text="")` | REST SQL / `%SYS` terminal | Inspect `application` (`^ERRORS`), `interop` (`Ens_Util.Log`), or `messages` (`mgr/messages.log`). |

### Execution (`iris_mcp/tools/execution.py`)
| Tool | Backend | Purpose |
| :--- | :--- | :--- |
| `run_terminal_command(command, namespace="USER", ...)` | WebSocket `/v8/%25SYS/terminal` | Execute any single ObjectScript command line and return captured output. |
| `execute_class_method(namespace, class_name, method_name, args=None, write_return=None)` | WebSocket terminal | Invoke `##class(cls).method(args)`. `write_return=None` auto-detects `Write` vs `Do` via `%Dictionary.CompiledMethod`. |

---

## 4. Agent Playbook (For AI Agents)

### Standard Agentic Development Loops

1. **Research before writing**
   - Call `list_namespaces()` → `search_classes(ns, pattern=...)` → `inspect_classes(ns, [...])` (fast metadata without reading full files).
   - Use `get_document(ns, doc)` only on the specific files you need to read or modify, and `search_code(ns, query)` to trace call sites.

2. **Build, compile, and execute ObjectScript**
   - Call `create_class(ns, cls, source_lines, compile=True)` — saves and compiles in a single round-trip.
   - Run methods with `execute_class_method(ns, cls, method, args=[...])`. Keep `write_return=None` to auto-detect void vs returning methods; pass `write_return=True` only if a method returns a value without declaring `As <Type>` in its signature.

3. **Build and verify a CSP Page or REST API end-to-end**
   - Check existing apps with `list_web_applications(ns)`.
   - If needed, create one with `create_web_application(app_name="/csp/myapp", namespace=ns, path=..., authe_enabled=96)`.
   - Create and compile the `%CSP.Page` or `%CSP.REST` class with `create_class(...)`.
   - Verify live HTTP responses with `test_iris_endpoint("/csp/myapp/My.Page.cls", method="GET")` (and `method="POST", form_data={...}` or `json_body={...}`).
   - If the response is `500` or unexpected, immediately call `get_error_log(source="application", namespace=ns)` (and `source="messages"` for server-level errors).

### Important IRIS & ObjectScript Guardrails
- **Prefer REST tools over terminal** when possible (`search_classes`, `inspect_classes`, `run_sql_query`, `get_error_log(source="application"|"interop")` are faster and don't consume terminal slots).
- **No `$$$` macros in `run_terminal_command`**: Direct interactive terminal mode does not expand include macros (`$$$ISERR`, `$$$OK`). Use `$System.Status.IsError(sc)` and `1` instead.
- **`%CSP.Page` `&html<...>` blocks**: Never place bare `<` or `>` characters (such as JS arrow functions `=>` or comparisons `a < b`) inside `&html<...>`, as ObjectScript counts `<`/`>` nesting. Emit `<script>` blocks via `Write !,"..."` helper methods instead.
- **`AutheEnabled` bitmasks for `create_web_application`**:
  - `32` = Password
  - `64` = Unauthenticated
  - `96` = Password + Unauthenticated *(default)*
- **Windows paths**: Pass either forward slashes (`C:/InterSystems/IRISHealth/mgr/test123`) or backslashes (`C:\InterSystems\IRISHealth\mgr\test123`); `create_namespace` and `create_web_application` normalize directories via `##class(%File).NormalizeDirectory(...)`.

---

## 5. Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| WebSocket closes with `code: 1006` | Missing CSP session cookie, IIS WebSocket feature disabled, or exhausted IRIS terminal/license sessions | Verify `GET /api/atelier/` succeeds with `IRIS_USER`/`IRIS_PASSWORD`, check `list_jobs()` for stale sessions, and ensure WebSockets are enabled on your web gateway. |
| `401 Unauthorized` on REST or terminal | Invalid credentials or user lacks `%Development:USE` / `%Admin_Secure:USE` | Update `IRIS_USER` / `IRIS_PASSWORD` or grant required roles in Management Portal. |
| `404 Not Found` on `get_namespace` | Namespace does not exist yet | Create it first with `create_namespace(namespace, db_directory)`. |
| `get_error_log(source="interop")` fails | Namespace is not Interoperability-enabled (`Ens_Util.Log` missing) | Check `get_namespace(ns)` for `ENSEMBLE: enabled=true`, or use `source="application"`. |
| SSL certificate error on `https://`/`wss://` | Self-signed local dev certificate | Set `IRIS_VERIFY_SSL=false` in the MCP server `env`. |
